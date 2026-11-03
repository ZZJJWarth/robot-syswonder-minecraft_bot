import re
import math
import logging
import threading
import time

from scripts.elevator_controller import ModClient, Controller
from .clients import Capabilities
from .annotations import Annotations

log = logging.getLogger(__name__)


def address(identifier):
    match = (re.fullmatch(r'([a-z0-9_.-]+:[a-z0-9_./-]+)@(-?\d+),(-?\d+),(-?\d+)', identifier)
             if isinstance(identifier, str) else None)
    if not match:
        raise ValueError('select the native controller object ID recorded after placement')
    result = dict(dimension=match[1], x=int(match[2]), y=int(match[3]), z=int(match[4]))
    if not (-30000000 <= result['x'] < 30000000 and -30000000 <= result['z'] < 30000000
            and -2048 <= result['y'] <= 2047):
        raise ValueError('controller is outside encodable world bounds')
    return result


def validate_region(region, label):
    if (not isinstance(region, dict) or not isinstance(region.get('dimension'), str)
            or not re.fullmatch(r'[a-z0-9_.-]+:[a-z0-9_./-]+', region['dimension'])):
        raise ValueError(f'{label} requires a dimension')
    for name in ('min', 'max'):
        values = region.get(name)
        if not isinstance(values, list) or len(values) != 3 or any(type(v) is not int for v in values):
            raise ValueError(f'{label}.{name} must contain three integer block coordinates')
        if not (-30000000 <= values[0] < 30000000 and -30000000 <= values[2] < 30000000
                and -2048 <= values[1] <= 2047):
            raise ValueError(f'{label}.{name} is outside encodable world bounds')
    if any(region['min'][i] > region['max'][i] for i in range(3)):
        raise ValueError(f'{label} has reversed bounds')


def player_inside(player, region):
    """Whole server-observed bounding box inside inclusive Minecraft block bounds."""
    return player['dimension'] == region['dimension'] and all(
        region['min'][i] <= player['bounds']['min'][i]
        and player['bounds']['max'][i] <= region['max'][i] + 1 for i in range(3))


def validate_config(config):
    if not isinstance(config.get('preserve_heading', False), bool):
        raise ValueError('preserve_heading must be a boolean')
    if (not isinstance(config.get('minecraft_player'), str)
            or not re.fullmatch(r'[A-Za-z0-9_]{3,16}', config['minecraft_player'])):
        raise ValueError('minecraft_player must identify the robot username')
    floors = config['floors']
    used = set()
    for floor, values in floors.items():
        frame = values.get('map_from_native')
        if frame is not None and (not isinstance(frame, dict)
                or set(frame) != {'x', 'y', 'yaw'}
                or any(type(frame[key]) not in (int, float) or not math.isfinite(frame[key])
                       for key in ('x', 'y', 'yaw'))):
            raise ValueError(f'{floor}.map_from_native requires finite numeric x, y and yaw')
        validate_region(values.get('door_region'), f'{floor}.door_region')
        validate_region(values.get('cabin_bounds'), f'{floor}.cabin_bounds')
        door = values['door_region']
        volume = 1
        for i in range(3):
            volume *= door['max'][i] - door['min'][i] + 1
        if volume > 4096:
            raise ValueError('door_region exceeds 4096 blocks')
        if (not isinstance(door.get('closed_block'), str)
                or not re.fullmatch(r'[a-z0-9_.-]+:[a-z0-9_./-]+', door['closed_block'])):
            raise ValueError('door_region requires closed_block')
        if door['closed_block'] in ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air'):
            raise ValueError('closed_block must not be air')
        if door['dimension'] != values['cabin_bounds']['dimension']:
            raise ValueError('door and cabin must share a dimension')
        routes = values.get('transport', {})
        if any(target not in floors or target == floor for target in routes):
            raise ValueError('transport route must name another configured floor')
        for identifier in [values['door_open_controller'], values['door_close_controller'], *routes.values()]:
            controller = address(identifier)
            if controller['dimension'] != door['dimension']:
                raise ValueError('floor controllers and door must share a dimension')
            if identifier in used:
                raise ValueError('each door action and transport route requires a distinct controller')
            used.add(identifier)
    for floor, source in floors.items():
        for target in source.get('transport', {}):
            a, b = source['cabin_bounds'], floors[target]['cabin_bounds']
            if a['dimension'] == b['dimension'] and all(
                    max(a['min'][i], b['min'][i]) <= min(a['max'][i], b['max'][i]) for i in range(3)):
                raise ValueError(f'cabin bounds overlap on route {floor} -> {target}')


class DoorControls:
    def __init__(self, config):
        self.config = config
        self.floors = config['floors']
        self.lock = threading.RLock()
        self.client = ModClient(config.get('elevator_mod_port', 25577), timeout=10,
                               host=config.get('elevator_mod_host', '127.0.0.1'),
                               player=config.get('minecraft_player'))

    def command_position(self, floor, action):
        name = action.replace('_controller', '_command_block')
        identifier = self.floors[floor].get(name)
        if identifier is None:
            return None
        command = address(identifier)
        if command['dimension'] != address(self.floors[floor][action])['dimension']:
            raise ValueError('command block and controller must share a dimension')
        return {k: command[k] for k in ('x', 'y', 'z')}

    @staticmethod
    def _door_state(state):
        value = state['door_region']['state']
        if value not in ('open', 'closed'):
            raise RuntimeError('door region is mixed or contains unexpected blocks')
        return value

    def state(self, floor, action='door_open_controller'):
        values = self.floors[floor]
        payload = dict(cmd='elevator_controller_get', **address(values[action]), door_region=values['door_region'])
        command = self.command_position(floor, action)
        if command is not None:
            payload['command_block'] = command
        return self.client.request(payload)

    def is_open(self, floor):
        with self.lock:
            return self._door_state(self.state(floor)) == 'open'

    def door(self, floor, opened, canceled):
        if canceled.is_set():
            raise RuntimeError('door operation stopped')
        action = 'door_open_controller' if opened else 'door_close_controller'
        desired = 'open' if opened else 'closed'
        with self.lock:
            before = self.state(floor, action)
            if self._door_state(before) == desired:
                log.info('door %s already %s; no pulse', floor, desired)
                return
            if 'command_tick' not in before:
                raise RuntimeError('bind the door command block position when using a redstone wire')
        data = address(self.floors[floor][action])
        log.info('door %s requested %s', floor, desired)
        controller = Controller(self.client, data['dimension'], [data[k] for k in ('x', 'y', 'z')],
                                command_block=self.command_position(floor, action))
        controller.pulse(4, self.config.get('wait_timeout', 90), canceled)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        while time.monotonic() < deadline:
            if canceled.is_set():
                raise RuntimeError('door operation stopped')
            with self.lock:
                after = self.state(floor, action)
            actual = self._door_state(after)
            if (actual == desired and after['command_tick'] > before['command_tick']
                    and after['command_success'] > 0):
                log.info('door %s confirmed %s (command_tick=%d)', floor, desired, after['command_tick'])
                return
            canceled.wait(0.1)
        raise TimeoutError('fill command did not produce the requested door state')


class Hardware(DoorControls):
    def __init__(self, config):
        validate_config(config)
        super().__init__(config)
        self.capabilities = Capabilities(config)
        self.annotations = Annotations(self.capabilities, config)
        self.floor = config.get('initial_floor', next(iter(self.floors)))
        if self.floor not in self.floors:
            raise ValueError('initial_floor must name a configured landing')

    def _player(self, state):
        if 'player' not in state or state.get('player_online') is False:
            raise RuntimeError('configured robot player is offline')
        player = state['player']
        if player['name'] != self.config['minecraft_player']:
            raise RuntimeError('server-observed Minecraft player does not match minecraft_player')
        return player

    def current_floor(self):
        with self.lock:
            return self.floor

    def inside(self, robot_id, floor):
        if robot_id != self.config['robot_id']:
            return False
        return self.annotations.inside(floor)

    def outside(self, robot_id, floor):
        if robot_id != self.config['robot_id']:
            return False
        return self.annotations.outside(floor)

    def move(self, source, target, canceled):
        if canceled.is_set():
            raise RuntimeError('transport stopped')
        if source == target:
            return
        observed_floor = self.capabilities.mcp('robonix/system/scene/list_regions', 'list_regions')['map_id']
        if observed_floor != source:
            # Fixed cabins: an empty pickup selects the landing where the robot is waiting.
            if observed_floor != target:
                raise RuntimeError('robot map does not match the requested pickup floor')
            with self.lock:
                self.floor = target
            return
        if not self.inside(self.config['robot_id'], source):
            raise RuntimeError('robot is not fully inside the source cabin')
        data = address(self.floors[source]['transport'][target])
        command_id = self.floors[source].get('transport_command_blocks', {}).get(target)
        command = address(command_id) if command_id else None
        if command is not None and command['dimension'] != data['dimension']:
            raise ValueError('transport command block and controller must share a dimension')
        controller = Controller(self.client, data['dimension'], [data[k] for k in ('x', 'y', 'z')],
                                command_block={k: command[k] for k in ('x', 'y', 'z')} if command else None)
        with self.lock:
            for floor in (source, target):
                if self._door_state(self.state(floor)) != 'closed':
                    raise RuntimeError('source and target doors must be closed before transport')
            before = controller.get()
            previous = self._player(before)
            if not player_inside(previous, self.floors[source]['cabin_bounds']):
                raise RuntimeError('server player is not fully inside the source cabin bounds')
            if 'command_tick' not in before:
                raise RuntimeError('transport controller must directly power its bound command block')
            self.floor = ''
        controller.pulse(4, self.config.get('wait_timeout', 90), canceled)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        while time.monotonic() < deadline:
            if canceled.is_set():
                raise RuntimeError('transport stopped')
            after = controller.get()
            player = self._player(after)
            if player['uuid'] != previous['uuid']:
                raise RuntimeError('controlled player changed during transport')
            if (after['command_tick'] > before['command_tick'] and after['command_success'] > 0
                    and player_inside(player, self.floors[target]['cabin_bounds'])
                    and any(player[k] != previous[k] for k in ('dimension', 'x', 'y', 'z'))):
                with self.lock:
                    self.floor = target
                return
            canceled.wait(0.1)
        raise TimeoutError('command-block transport did not produce an observed cabin arrival')

    def close(self):
        self.capabilities.close()


def create(config):
    if config.get('moving_cabin', False):
        from .moving import MovingCabinHardware
        return MovingCabinHardware(config)
    return Hardware(config)
