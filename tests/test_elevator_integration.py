import sys
import io
import json
from pathlib import Path
import threading
import unittest
from urllib.error import HTTPError
from types import SimpleNamespace
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from minecraft_elevator_integration.annotations import Annotations, _region_geometry
from minecraft_elevator_integration.hardware import Hardware, DoorControls, address, validate_config, player_inside
from minecraft_elevator_integration.robot import Robot


class AnnotationTests(unittest.TestCase):
    def test_crossed_ring_preserves_both_filled_lobes_and_full_footprint_check(self):
        from shapely.geometry import box
        polygon = _region_geometry({'points_xy': [0, 0, 4, 4, 0, 4, 4, 0]})
        self.assertTrue(polygon.covers(box(1.9, .4, 2.1, .6)))
        self.assertTrue(polygon.covers(box(1.9, 3.4, 2.1, 3.6)))
        self.assertFalse(polygon.covers(box(1.5, 1.5, 2.5, 2.5)))

    def test_collapsed_annotation_still_fails(self):
        with self.assertRaisesRegex(RuntimeError, 'valid region'):
            _region_geometry({'points_xy': [0, 0, 1, 0, 2, 0]})

    def test_named_map_regions_require_full_entry_and_full_exit(self):
        capabilities = Mock()
        position = {'x': 1.0, 'y': 1.0, 'pose_known': True, 'stale': False}
        def call(contract, tool):
            if tool == 'get_robot_context':
                return position
            return dict(map_id='floor', regions=[dict(id='cabin-id', name='Cabin', stale=False,
                                                    points_xy=[0, 0, 2, 0, 2, 2, 0, 2])])
        capabilities.mcp.side_effect = call
        annotations = Annotations(capabilities, dict(floors={'floor': {'cabin': 'Cabin'}}))
        self.assertTrue(annotations.inside('floor'))
        self.assertFalse(annotations.outside('floor'))
        position['x'] = 2.1
        self.assertFalse(annotations.inside('floor'))
        self.assertFalse(annotations.outside('floor'))
        position['x'] = 3.0
        self.assertTrue(annotations.outside('floor'))

    def test_game_objects_are_selected_by_native_id(self):
        self.assertEqual(address('minecraft:overworld@4,64,1'),
                         dict(dimension='minecraft:overworld', x=4, y=64, z=1))
        with self.assertRaises(ValueError):
            address('unbound controller')


class HeadingTests(unittest.TestCase):
    def robot(self, preserve=True, pose_ok=True, yaw=1.25):
        robot = Robot.__new__(Robot)
        robot.config = {'preserve_heading': preserve, 'wait_timeout': 1}
        robot.floor = 'source'
        robot.arrival_yaw = None
        robot.canceled = threading.Event()
        robot.context = Mock()
        robot.annotations = Mock()
        robot.inside = Mock(return_value=True)
        robot.annotations.seed_pose.return_value = (10., 20., 0.)
        robot.capabilities = Mock()
        robot.capabilities.mcp.return_value = {'map_id': 'target'}
        robot.capabilities.grpc.side_effect = lambda contract, method, request: (
            SimpleNamespace(ok=pose_ok, theta=yaw) if method == 'GetPose'
            else SimpleNamespace(ok=True))
        return robot

    def test_relative_vertical_transport_keeps_observed_entry_heading(self):
        robot = self.robot()
        robot.pause_navigation(robot.canceled)
        robot.select_floor('target')
        contract, method, request = robot.capabilities.grpc.call_args.args
        self.assertEqual(method, 'PoseEstimate')
        self.assertEqual((request.x, request.y), (10., 20.))
        self.assertEqual(request.theta, 1.25)

    def test_missing_or_invalid_heading_prevents_freezing_and_transport(self):
        for ok, yaw in ((False, 0.), (True, float('nan'))):
            with self.subTest(ok=ok, yaw=yaw):
                robot = self.robot(pose_ok=ok, yaw=yaw)
                with self.assertRaisesRegex(RuntimeError, 'valid source pose'):
                    robot.pause_navigation(robot.canceled)
                robot.context.assert_not_called()

    def test_preserved_heading_requires_capture_before_map_switch(self):
        robot = self.robot()
        with self.assertRaisesRegex(RuntimeError, 'not captured'):
            robot.select_floor('target')
        robot.context.assert_not_called()

    def test_fixed_heading_transport_keeps_annotation_behavior(self):
        robot = self.robot(preserve=False)
        robot.pause_navigation(robot.canceled)
        robot.select_floor('target')
        self.assertEqual(robot.capabilities.grpc.call_args.args[2].theta, 0.)
        self.assertEqual(robot.capabilities.grpc.call_count, 1)

    def test_scene_load_binds_target_before_arrival_context(self):
        robot = self.robot(preserve=False)
        robot.config['scene_web_url'] = 'http://127.0.0.1:50107'
        events = []
        robot.context.side_effect = lambda *args: events.append('context')
        def load(request, **kwargs):
            self.assertEqual(json.loads(request.data)['map_id'], 'target')
            events.append('scene-load')
            return io.BytesIO(b'{"ok":true}')
        with patch('minecraft_elevator_integration.robot.urlopen', side_effect=load):
            robot.select_floor('target')
        self.assertEqual(events, ['scene-load', 'context'])

    def test_failed_scene_load_does_not_report_target_floor(self):
        for http_error in (False, True):
            with self.subTest(http_error=http_error):
                robot = self.robot(preserve=False)
                robot.config['scene_web_url'] = 'http://127.0.0.1:50107'
                body = io.BytesIO(b'{"ok":false,"detail":"map unavailable"}')
                options = ({'side_effect': HTTPError(robot.config['scene_web_url'], 502,
                            'Bad Gateway', {}, body)} if http_error else {'return_value': body})
                with patch('minecraft_elevator_integration.robot.urlopen', **options):
                    with self.assertRaisesRegex(RuntimeError, 'map unavailable'):
                        robot.select_floor('target')
                self.assertEqual(robot.floor, 'source')
                self.assertTrue(robot.selecting_floor)
                robot.context.assert_not_called()

    def test_elevator_waypoints_face_the_goal_before_driving(self):
        for region in ('hall', 'cabin'):
            with self.subTest(region=region):
                robot = self.robot()
                robot.config['floors'] = {'source': {'waiting': 'hall'}}
                robot.capabilities.mcp.return_value = {'reachable': True, 'x': 0., 'y': 2., 'yaw': 0.}
                robot.capabilities.grpc.return_value = SimpleNamespace(ok=True, x=5., y=2.)
                robot.capabilities.grpc.side_effect = None
                robot.inside = Mock(return_value=False)
                robot._navigate_pose = Mock()
                robot.navigate(region, robot.canceled)
                self.assertEqual(robot._navigate_pose.call_args_list[0].args[:3], (5., 2., 3.141592653589793))
                self.assertEqual(robot._navigate_pose.call_args_list[1].args[:3], (0., 2., 0.))

    def test_failed_heading_does_not_start_translation(self):
        robot = self.robot()
        robot.capabilities.mcp.return_value = {'reachable': True, 'x': 0., 'y': 2., 'yaw': 0.}
        robot.capabilities.grpc.side_effect = None
        robot.capabilities.grpc.return_value = SimpleNamespace(ok=True, x=5., y=2.)
        robot._navigate_pose = Mock(side_effect=RuntimeError('turn failed'))
        with self.assertRaisesRegex(RuntimeError, 'turn failed'):
            robot.navigate('hall', robot.canceled)
        self.assertEqual(robot._navigate_pose.call_count, 1)

    def test_arrival_waits_for_the_post_seed_pose(self):
        robot = self.robot(preserve=False)
        robot.inside.side_effect = [False, True]
        robot.select_floor('target')
        self.assertEqual(robot.inside.call_count, 2)

    def test_arrival_does_not_accept_a_pose_remaining_outside(self):
        robot = self.robot(preserve=False)
        robot.config['wait_timeout'] = .01
        robot.inside.return_value = False
        with self.assertRaisesRegex(TimeoutError, 'inside the cabin'):
            robot.select_floor('target')


def floor_config(y, other):
    return dict(door_open_controller=f'minecraft:overworld@4,{y},1',
                door_close_controller=f'minecraft:overworld@4,{y},3',
                door_region=dict(dimension='minecraft:overworld', min=[10, y, 0], max=[11, y + 2, 0],
                                 closed_block='minecraft:glass'),
                cabin_bounds=dict(dimension='minecraft:overworld', min=[0, y, 0], max=[2, y + 2, 2]),
                transport={other: f'minecraft:overworld@4,{y},5'})


def player(y=64, x=1.5, name='robonix_agent', uuid='robot-uuid'):
    return dict(name=name, uuid=uuid, dimension='minecraft:overworld', x=x, y=y, z=1.5,
                bounds=dict(min=[x - 0.3, y, 1.2], max=[x + 0.3, y + 1.8, 1.8]))


def state(door='closed', tick=1, observed=None):
    return dict(door_region=dict(state=door), command_tick=tick, command_success=1,
                player=observed or player())


def hardware():
    result = Hardware.__new__(Hardware)
    result.config = dict(robot_id='robot', minecraft_player='robonix_agent', wait_timeout=0.01,
                         floors={'source': floor_config(64, 'target'), 'target': floor_config(72, 'source')})
    result.floors = result.config['floors']
    result.lock = threading.RLock()
    result.client = Mock()
    result.capabilities = Mock()
    result.capabilities.mcp.return_value = {'map_id': 'source'}
    result.inside = Mock(return_value=True)
    result.floor = 'source'
    return result


class ConfigTests(unittest.TestCase):
    def test_six_controllers_and_inclusive_regions_are_valid(self):
        value = hardware()
        validate_config(value.config)
        self.assertTrue(player_inside(player(), value.floors['source']['cabin_bounds']))
        self.assertFalse(player_inside(player(x=2.9), value.floors['source']['cabin_bounds']))

    def test_invalid_or_unbound_configuration_fails_before_connecting(self):
        for change in ('duplicate', 'air', 'null_bounds', 'overlap', 'wrong_dimension', 'oversized'):
            with self.subTest(change=change):
                value = hardware()
                source = value.floors['source']
                if change == 'duplicate': source['door_close_controller'] = source['door_open_controller']
                if change == 'air': source['door_region']['closed_block'] = 'minecraft:air'
                if change == 'null_bounds': source['cabin_bounds']['min'] = None
                if change == 'overlap': value.floors['target']['cabin_bounds'] = source['cabin_bounds']
                if change == 'wrong_dimension': source['door_region']['dimension'] = 'minecraft:the_nether'
                if change == 'oversized': source['door_region']['max'] = [4096, 4096, 4096]
                with self.assertRaises(ValueError): validate_config(value.config)


class DoorTests(unittest.TestCase):
    def test_region_is_sent_to_the_server(self):
        value = hardware()
        value.client.request.return_value = state()
        self.assertFalse(value.is_open('source'))
        payload = value.client.request.call_args.args[0]
        self.assertEqual(payload['door_region'], value.floors['source']['door_region'])
        self.assertNotIn('doors', payload)

    def test_doors_do_not_require_a_player(self):
        value = hardware()
        value.client.request.return_value = dict(door_region=dict(state='closed'), player_online=False)
        self.assertFalse(value.is_open('source'))

    def test_wired_command_feedback_position_is_sent(self):
        value = hardware()
        value.floors['source']['door_open_command_block'] = 'minecraft:overworld@4,64,-4'
        value.client.request.return_value = state()
        value.state('source')
        self.assertEqual(value.client.request.call_args.args[0]['command_block'], dict(x=4,y=64,z=-4))

    def test_full_hardware_starts_without_scene_or_client(self):
        config = hardware().config
        config['initial_floor'] = 'target'
        with patch('minecraft_elevator_integration.hardware.ModClient') as factory, \
             patch('minecraft_elevator_integration.hardware.Capabilities') as capabilities:
            instance = Hardware(config)
        capabilities.return_value.mcp.assert_not_called()
        self.assertEqual(instance.current_floor(), 'target')
        self.assertEqual(factory.call_args.args[0], 25577)

    def test_separate_open_and_close_controllers_pulse(self):
        for opened in (True, False):
            with self.subTest(opened=opened):
                value = hardware()
                value.state = Mock(side_effect=[state('closed' if opened else 'open'),
                                                state('open' if opened else 'closed', tick=2)])
                with patch('minecraft_elevator_integration.hardware.Controller') as factory:
                    value.door('source', opened, threading.Event())
                action = 'door_open_controller' if opened else 'door_close_controller'
                binding = address(value.floors['source'][action])
                self.assertEqual(factory.call_args.args[2], [binding[k] for k in ('x', 'y', 'z')])
                factory.return_value.pulse.assert_called_once()
                self.assertEqual(value.state.call_args.args, ('source', action))

    def test_existing_requested_state_does_not_retrigger(self):
        value = hardware()
        value.state = Mock(return_value=state('open'))
        with patch('minecraft_elevator_integration.hardware.Controller') as factory:
            value.door('source', True, threading.Event())
        factory.assert_not_called()

    def test_partial_fill_is_neither_open_nor_closed(self):
        value = hardware()
        value.state = Mock(return_value=state('unknown'))
        with self.assertRaisesRegex(RuntimeError, 'mixed'): value.is_open('source')
        with patch('minecraft_elevator_integration.hardware.Controller') as factory:
            with self.assertRaisesRegex(RuntimeError, 'mixed'):
                value.door('source', False, threading.Event())
        factory.assert_not_called()

    def test_fill_acknowledgement_or_stale_execution_is_not_completion(self):
        for after in (state('closed', tick=2), state('open', tick=1)):
            value = hardware()
            import itertools
            value.state = Mock(side_effect=itertools.chain([state('closed')], itertools.repeat(after)))
            with patch('minecraft_elevator_integration.hardware.Controller'):
                with self.assertRaises(TimeoutError): value.door('source', True, threading.Event())

    def test_canceled_door_does_not_trigger(self):
        value = hardware()
        canceled = threading.Event(); canceled.set()
        with patch('minecraft_elevator_integration.hardware.Controller') as factory:
            with self.assertRaisesRegex(RuntimeError, 'stopped'):
                value.door('source', True, canceled)
        factory.assert_not_called()


class TransportTests(unittest.TestCase):
    def run_transport(self, after):
        import itertools
        value = hardware()
        value.state = Mock(return_value=state())
        controller = Mock()
        controller.get.side_effect = itertools.chain([state()], itertools.repeat(after))
        return value, controller

    def test_command_execution_and_full_target_cabin_confirm_arrival(self):
        value, controller = self.run_transport(state(tick=2, observed=player(72)))
        with patch('minecraft_elevator_integration.hardware.Controller', return_value=controller):
            value.move('source', 'target', threading.Event())
        self.assertEqual(value.current_floor(), 'target')

    def test_acknowledgement_wrong_horizontal_location_and_partial_entry_are_rejected(self):
        for observed in (player(), player(72, x=100), player(72, x=2.9)):
            with self.subTest(observed=observed):
                value, controller = self.run_transport(state(tick=2, observed=observed))
                with patch('minecraft_elevator_integration.hardware.Controller', return_value=controller):
                    with self.assertRaises(TimeoutError): value.move('source', 'target', threading.Event())
                self.assertEqual(value.current_floor(), '')

    def test_changed_identity_is_rejected(self):
        value, controller = self.run_transport(state(tick=2, observed=player(72, uuid='different')))
        with patch('minecraft_elevator_integration.hardware.Controller', return_value=controller):
            with self.assertRaisesRegex(RuntimeError, 'player changed'):
                value.move('source', 'target', threading.Event())
        self.assertEqual(value.current_floor(), '')

    def test_open_source_door_prevents_transport(self):
        value, controller = self.run_transport(state(tick=2, observed=player(72)))
        value.state.return_value = state('open')
        with patch('minecraft_elevator_integration.hardware.Controller', return_value=controller):
            with self.assertRaisesRegex(RuntimeError, 'doors must be closed'):
                value.move('source', 'target', threading.Event())
        controller.pulse.assert_not_called()

    def test_wrong_connected_player_prevents_transport(self):
        value, controller = self.run_transport(state(tick=2, observed=player(72)))
        controller.get.side_effect = None
        controller.get.return_value = state(observed=player(name='human'))
        with patch('minecraft_elevator_integration.hardware.Controller', return_value=controller):
            with self.assertRaisesRegex(RuntimeError, 'minecraft_player'):
                value.move('source', 'target', threading.Event())
        controller.pulse.assert_not_called()

    def test_empty_pickup_selects_only_the_robot_waiting_floor(self):
        value = hardware()
        value.capabilities.mcp.return_value = {'map_id': 'target'}
        value.move('source', 'target', threading.Event())
        self.assertEqual(value.current_floor(), 'target')
        value.capabilities.mcp.return_value = {'map_id': 'unknown'}
        with self.assertRaisesRegex(RuntimeError, 'pickup floor'):
            value.move('source', 'target', threading.Event())


if __name__ == '__main__':
    unittest.main()
