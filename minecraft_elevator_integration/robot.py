import math
import json
import threading
import time
import logging
import grpc

from shapely.geometry import box
from urllib.request import Request, urlopen
from urllib.error import HTTPError

import elevator_context_pb2 as context_pb
import navigation_pb2
import map_pb2

from .clients import Capabilities
from .hardware import create as create_hardware
from .hardware import player_inside

log = logging.getLogger(__name__)


class Robot:
    def __init__(self, config):
        self.config = config
        self.hardware = create_hardware(config)
        self.capabilities = self.hardware.capabilities
        self.annotations = self.hardware.annotations
        self.floor = self.capabilities.mcp('robonix/system/scene/list_regions', 'list_regions')['map_id']
        self.canceled = threading.Event()
        self.engaged = False
        self.finished = False
        self.selecting_floor = False
        self.arrival_yaw = None
        self.departure_uuid = None
        self.interaction_source = None
        self.pre_entry_recovered = False

    def current_floor(self):
        return self.floor

    def ready(self, canceled):
        self.canceled = canceled
        self.annotations.footprint()
        if self.config['floors'][self.floor].get('map_from_native') is not None:
            # Repair a previous centre-based seed before starting another ride.
            expected = self.native_map_pose(self.floor)
            context = self.capabilities.mcp('robonix/system/scene/get_robot_context', 'get_robot_context')
            heading_error = abs(math.atan2(math.sin(context['yaw'] - expected[2]),
                                           math.cos(context['yaw'] - expected[2])))
            if math.hypot(context['x'] - expected[0], context['y'] - expected[1]) > .15 or heading_error > .15:
                self.seed_native_pose(self.floor, expected)

    def position(self):
        context = self.capabilities.mcp('robonix/system/scene/get_robot_context', 'get_robot_context')
        return context['x'], 0, context['y']

    def at_waiting(self, floor):
        return self.annotations.inside(floor, 'waiting')

    def inside(self, floor):
        return self.hardware.inside(self.config['robot_id'], floor)

    def outside(self, floor):
        return self.hardware.outside(self.config['robot_id'], floor)

    def native_map_pose(self, floor):
        """Project this player's observed position through a configured floor frame."""
        frame = self.config['floors'][floor]['map_from_native']
        values = tuple(float(frame[key]) for key in ('x', 'y', 'yaw'))
        if not all(math.isfinite(value) for value in values):
            raise RuntimeError('floor map_from_native must contain finite x, y and yaw')
        state = self.capabilities.mcp('robonix/primitive/minecraft/get_state', 'get_state')
        native = self.hardware._player(self.hardware.state(floor))
        bounds = self.config['floors'][floor]['cabin_bounds']
        if (state['coordinate_frame'] != 'minecraft_world'
                or state['dimension'] != bounds['dimension']
                or native['dimension'] != bounds['dimension']
                or abs(native['y'] - bounds['min'][1]) > .5
                or math.hypot(state['x'] - native['x'], state['z'] - native['z']) > .15):
            raise RuntimeError('native player observations do not agree on the selected floor')
        if self.departure_uuid is not None and native['uuid'] != self.departure_uuid:
            raise RuntimeError('controlled player changed during elevator transport')
        x, y, yaw = values
        c, s = math.cos(yaw), math.sin(yaw)
        px, py = native['x'], -native['z']
        heading = yaw + float(state['navigation_yaw_rad'])
        result = (x + c * px - s * py, y + s * px + c * py,
                  math.atan2(math.sin(heading), math.cos(heading)))
        if not all(math.isfinite(value) for value in result):
            raise RuntimeError('native map pose is not finite')
        return result

    def seed_native_pose(self, floor, expected):
        started = time.time()
        reply = self.capabilities.grpc('robonix/service/map/pose_estimate', 'PoseEstimate',
            map_pb2.PoseEstimate_Request(x=expected[0], y=expected[1], theta=expected[2],
                                        cov_xy=.1, cov_theta=.05))
        if not reply.ok:
            raise RuntimeError(reply.detail)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        stable = None
        while time.monotonic() < deadline:
            if self.canceled.is_set():
                raise RuntimeError('arrival localization stopped')
            pose = self.capabilities.mcp('robonix/system/scene/get_robot_context', 'get_robot_context')
            error = math.hypot(pose['x'] - expected[0], pose['y'] - expected[1])
            yaw_error = abs(math.atan2(math.sin(pose['yaw'] - expected[2]),
                                       math.cos(pose['yaw'] - expected[2])))
            if (pose['pose_known'] and not pose['stale'] and pose['map_id'] == floor
                    and pose['observed_at_unix'] >= started and error <= .2 and yaw_error <= .2):
                stable = time.monotonic() if stable is None else stable
                if time.monotonic() - stable >= .3:
                    log.info('native pose verified floor=%s expected=%s observed=(%.3f, %.3f) error=%.3fm',
                             floor, expected, pose['x'], pose['y'], error)
                    return
            else:
                stable = None
            self.canceled.wait(.1)
        raise TimeoutError(f'floor localization did not converge to native player pose on {floor}')

    def position_diagnostic(self, floor):
        context = self.capabilities.mcp('robonix/system/scene/get_robot_context', 'get_robot_context')
        native = self.hardware._player(self.hardware.state(floor))
        return json.dumps(dict(floor=floor, map=context['map_id'],
            map_position=[context['x'], context['y']], stale=context['stale'],
            native_position=[native['x'], native['y'], native['z']],
            native_inside=player_inside(native, self.config['floors'][floor]['cabin_bounds']),
            annotation_inside=self.annotations.inside(floor)), ensure_ascii=False)

    def door_open(self, floor):
        return self.hardware.is_open(floor)

    def context(self, active, frozen, floor):
        request = context_pb.SetElevatorContext_Request(active=active, mapping_frozen=frozen, floor=floor)
        for domain in ('navigation', 'map'):
            response = self.capabilities.grpc(f'robonix/service/{domain}/set_elevator_context',
                                             'SetElevatorContext', request)
            if not response.ok:
                raise RuntimeError(response.detail)

    def begin_interaction(self, floor, canceled):
        self.engaged = True
        self.interaction_source = floor
        self.context(True, False, floor)

    def pause_navigation(self, canceled):
        if self.config.get('preserve_heading', False):
            pose = self.capabilities.grpc('robonix/service/map/get_pose', 'GetPose',
                                          map_pb2.GetPose_Request())
            if not pose.ok or not math.isfinite(pose.theta):
                raise RuntimeError('cannot preserve transport heading without a valid source pose')
            self.arrival_yaw = pose.theta
        if self.config.get('moving_cabin', False):
            self.departure_uuid = self.hardware._player(self.hardware.state(self.floor))['uuid']
        self.context(True, True, self.floor)

    def select_floor(self, floor):
        if self.config.get('preserve_heading', False) and self.arrival_yaw is None:
            raise RuntimeError('transport heading was not captured before freezing the source map')
        self.selecting_floor = True
        scene_url = self.config.get('scene_web_url')
        if scene_url:
            request = Request(scene_url.rstrip('/') + '/api/maps/load',
                              data=json.dumps({'map_id': floor, 'mode': 'localization'}).encode(),
                              headers={'Content-Type': 'application/json'})
            try:
                with urlopen(request, timeout=self.config.get('wait_timeout', 90)) as response:
                    loaded = json.load(response)
            except HTTPError as error:
                try:
                    body = json.loads(error.read(16384))
                    detail = body.get('detail') if isinstance(body, dict) else None
                except (ValueError, UnicodeError):
                    detail = None
                raise RuntimeError(
                    f'Scene map load failed (HTTP {error.code}): {detail or error.reason}') from error
            if not loaded.get('ok'):
                raise RuntimeError(loaded.get('detail') or 'Scene map load failed')
        self.context(True, True, floor)
        self.floor = floor
        self.selecting_floor = False
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        while time.monotonic() < deadline:
            if self.canceled.is_set():
                raise RuntimeError('map switch stopped')
            listing = self.capabilities.mcp('robonix/system/scene/list_regions', 'list_regions')
            if listing['map_id'] == floor:
                break
            self.canceled.wait(0.1)
        else:
            raise TimeoutError('Scene did not bind the target floor map')
        if self.config.get('floors', {}).get(floor, {}).get('map_from_native') is not None:
            # The cabin moves vertically; the player's position inside it is
            # observed, rather than replaced with an annotation centre.
            self.seed_native_pose(floor, self.native_map_pose(floor))
            return
        # Legacy deployments without a calibrated native-to-map frame.
        x, y, yaw = self.annotations.seed_pose(floor)
        if self.config.get('preserve_heading', False):
            yaw = self.arrival_yaw
        pose = self.capabilities.grpc('robonix/service/map/pose_estimate', 'PoseEstimate',
            map_pb2.PoseEstimate_Request(x=x, y=y, theta=yaw, cov_xy=0.25, cov_theta=0.1))
        if not pose.ok:
            raise RuntimeError(pose.detail)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        while time.monotonic() < deadline:
            if self.canceled.is_set():
                raise RuntimeError('arrival localization stopped')
            try:
                if self.inside(floor):
                    return
            except RuntimeError as error:
                if str(error) != 'current map pose is unavailable or stale':
                    raise
            self.canceled.wait(0.1)
        raise TimeoutError('target-floor localization did not place the robot inside the cabin')

    def finish_interaction(self):
        self.context(False, False, self.floor)
        self.finished = True

    def navigate(self, region_id, canceled):
        goal = self.capabilities.mcp('robonix/system/scene/goal_region', 'goal_region', dict(region_id=region_id))
        if not goal['reachable']:
            raise RuntimeError(goal['reason'])
        floor = self.config.get('floors', {}).get(self.floor, {})
        if region_id == floor.get('cabin') and floor.get('map_from_native') is not None:
            bounds, frame = floor['cabin_bounds'], floor['map_from_native']
            px = (bounds['min'][0] + bounds['max'][0] + 1) / 2
            pz = (bounds['min'][2] + bounds['max'][2] + 1) / 2
            door = floor['cabin_door_region']
            dx = px - (door['min'][0] + door['max'][0] + 1) / 2
            dz = pz - (door['min'][2] + door['max'][2] + 1) / 2
            length = math.hypot(dx, dz)
            if length:
                px, pz = px + .25 * dx / length, pz + .25 * dz / length
            c, s = math.cos(frame['yaw']), math.sin(frame['yaw'])
            x, y = frame['x'] + c * px + s * pz, frame['y'] + s * px - c * pz
            radius = self.annotations.radius
            if not self.annotations.region(self.floor, 'cabin').covers(
                    box(x-radius, y-radius, x+radius, y+radius)):
                raise RuntimeError('calibrated cabin entry point is outside its map annotation')
            goal = dict(goal, x=x, y=y)
        pose = self.capabilities.grpc('robonix/service/map/get_pose', 'GetPose',
                                      map_pb2.GetPose_Request())
        if not pose.ok:
            raise RuntimeError(pose.detail)
        if math.hypot(goal['x'] - pose.x, goal['y'] - pose.y) > 0.75:
            # A forward-only controller can oscillate when the path starts
            # behind the robot, including on the approach to the waiting area.
            yaw = math.atan2(goal['y'] - pose.y, goal['x'] - pose.x)
            self._navigate_pose(pose.x, pose.y, yaw, canceled)
        self._navigate_pose(goal['x'], goal['y'], goal['yaw'], canceled)

    def _navigate_pose(self, x, y, yaw, canceled):
        request = navigation_pb2.Navigate_Request()
        request.goal.pose.position.x = x
        request.goal.pose.position.y = y
        request.goal.pose.orientation.z = math.sin(yaw / 2)
        request.goal.pose.orientation.w = math.cos(yaw / 2)
        reply = self.capabilities.grpc('robonix/service/navigation/navigate', 'Navigate', request)
        if not reply.accepted:
            raise RuntimeError(reply.detail)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        try:
            while time.monotonic() < deadline:
                if canceled.is_set():
                    raise RuntimeError('navigation stopped')
                status = self.capabilities.grpc('robonix/service/navigation/navigate/status', 'GetNavigationStatus',
                    navigation_pb2.GetNavigationStatus_Request(run_id=reply.run_id), timeout=10)
                if status.state == 'SUCCEEDED':
                    return
                if not status.known or status.state in ('FAILED', 'TIMEOUT', 'CANCELED'):
                    raise RuntimeError(status.detail)
                canceled.wait(0.1)
            raise TimeoutError('annotated-region navigation timed out')
        finally:
            self.capabilities.grpc('robonix/service/navigation/navigate/cancel', 'CancelNavigation',
                                  navigation_pb2.CancelNavigation_Request(run_id=reply.run_id), timeout=5)

    def recover_before_entry(self, ride):
        """Withdraw only our own stationary, unentered ride and release its holds."""
        if not self.engaged or self.finished:
            return
        floor = self.floor
        progress = None
        if ride.calls:
            try:
                progress = ride.call('get_progress', request_id=ride.request_id)
            except grpc.RpcError as error:
                if error.code() != grpc.StatusCode.NOT_FOUND:
                    raise
        if progress is None:
            if self.hardware.outside(self.config['robot_id'], floor):
                self.finish_interaction()
                self.pre_entry_recovered = True
            return
        if (progress.entered or progress.failed or not progress.stopped
                or progress.current_floor != floor or not progress.door_open
                or self.hardware.current_floor() != floor or not self.hardware.is_open(floor)):
            raise RuntimeError('pre-entry recovery cannot confirm an open stationary source cabin')
        # A user cancellation stops motion. Do not walk out as a side effect of
        # cancellation; retain the hold if the robot is still inside.
        outside = self.outside(floor)
        if self.canceled.is_set() and not outside:
            raise RuntimeError('ride canceled inside the cabin; transport hold retained')
        self.context(True, False, floor)
        recovery = threading.Event()
        budget = min(self.config.get('recovery_timeout_s', 90), self.config.get('wait_timeout', 90))
        timer = threading.Timer(budget, recovery.set)
        timer.daemon = True
        timer.start()
        try:
            if not outside:
                self.navigate(self.config['floors'][floor]['waiting'], recovery)
                ride.wait_position(floor, False, canceled=recovery)
            reply = ride.call('report_exited', request_id=ride.request_id)
            if not reply.accepted:
                raise RuntimeError(reply.detail)
            ride.wait_complete(canceled=recovery, timeout=budget)
            self.finish_interaction()
            self.pre_entry_recovered = True
            log.info('withdrawn unentered request=%s; returned to %s waiting area', ride.request_id, floor)
        finally:
            timer.cancel()

    def close(self):
        try:
            if self.engaged and not self.finished:
                if self.selecting_floor:
                    # A failed map load must not be retried or rolled back by cleanup.
                    self.capabilities.grpc('robonix/service/navigation/set_elevator_context',
                        'SetElevatorContext', context_pb.SetElevatorContext_Request(
                            active=True, mapping_frozen=True, floor=self.floor), timeout=5)
                else:
                    if self.floor != getattr(self, 'interaction_source', self.floor):
                        # The normal arrival context permits exit navigation.
                        # A failed arrival must instead hold on this new floor.
                        try:
                            self.context(False, False, self.floor)
                        finally:
                            self.context(True, True, self.floor)
                    else:
                        self.context(True, True, self.floor)
        finally:
            self.hardware.close()


def create(config):
    return Robot(config)
