import time

from scripts.elevator_controller import Controller
from .hardware import Hardware, address, player_inside, validate_config, validate_region


def validate_moving_config(config):
    validate_config(config)
    used = {values[action] for values in config['floors'].values()
            for action in ('door_open_controller', 'door_close_controller')}
    for floor, values in config['floors'].items():
        region = values['cabin_door_region']
        validate_region(region, f'{floor}.cabin_door_region')
        if region.get('closed_block') != 'minecraft:glass_pane':
            raise ValueError('moving cabin door must use minecraft:glass_pane')
        target = address(values['target_controller'])
        if (target['dimension'] != values['cabin_bounds']['dimension']
                or region['dimension'] != target['dimension']):
            raise ValueError('cabin, cabin door and target controller must share a dimension')
        if values['target_controller'] in used:
            raise ValueError('each landing target requires its own controller')
        used.add(values['target_controller'])
        command = values.get('target_command_block')
        if command and address(command)['dimension'] != target['dimension']:
            raise ValueError('target command block and controller must share a dimension')


class MovingCabinHardware(Hardware):
    def __init__(self, config):
        validate_moving_config(config)
        super().__init__(config)

    def _region_state(self, floor, region, action='door_open_controller'):
        payload = dict(cmd='elevator_controller_get',
                       **address(self.floors[floor][action]), door_region=region)
        command = self.command_position(floor, action)
        if command is not None:
            payload['command_block'] = command
        return self.client.request(payload)

    def current_floor(self):
        observed = []
        with self.lock:
            for floor, values in self.floors.items():
                cabin = values['cabin_bounds']
                for height in (cabin['min'][1] - 1, cabin['max'][1] + 1):
                    region = dict(dimension=cabin['dimension'],
                                  min=[cabin['min'][0], height, cabin['min'][2]],
                                  max=[cabin['max'][0], height, cabin['max'][2]],
                                  closed_block=values['door_region']['closed_block'])
                    state = self._region_state(floor, region)['door_region']
                    # Both full planes identify the moving cabin independently
                    # of its door state, material and the robot's loaded map.
                    if not state['total_blocks'] or state['air_blocks']:
                        break
                else:
                    observed.append(floor)
        if len(observed) > 1:
            raise RuntimeError('multiple cabin locations observed; check the elevator shaft')
        return observed[0] if observed else ''

    def _cabin_state(self, floor, action='door_open_controller'):
        return self._door_state(self._region_state(
            floor, self.floors[floor]['cabin_door_region'], action))

    def _door_states(self, floor, action):
        hall = self._door_state(self.state(floor, action))
        cabin = self._cabin_state(floor, action) if self.current_floor() == floor else None
        return hall, cabin

    def is_open(self, floor):
        with self.lock:
            hall, cabin = self._door_states(floor, 'door_open_controller')
            return hall == cabin == 'open'

    def door(self, floor, opened, canceled):
        if canceled.is_set():
            raise RuntimeError('door operation stopped')
        action = 'door_open_controller' if opened else 'door_close_controller'
        desired = 'open' if opened else 'closed'
        with self.lock:
            before = self.state(floor, action)
            hall = self._door_state(before)
            cabin = self._cabin_state(floor, action) if self.current_floor() == floor else None
            if opened and cabin is None:
                raise RuntimeError('cannot open a landing without the cabin')
            if hall == desired and cabin in (None, desired):
                return
            if 'command_tick' not in before:
                raise RuntimeError('door command execution feedback is unavailable')
        data = address(self.floors[floor][action])
        controller = Controller(self.client, data['dimension'],
                                [data[k] for k in ('x', 'y', 'z')],
                                command_block=self.command_position(floor, action))
        controller.pulse(4, self.config.get('wait_timeout', 90), canceled)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        while time.monotonic() < deadline:
            if canceled.is_set():
                raise RuntimeError('door operation stopped')
            after = self.state(floor, action)
            actual_hall = self._door_state(after)
            actual_cabin = self._cabin_state(floor, action) if cabin is not None else None
            if (after['command_tick'] > before['command_tick']
                    and (after['command_success'] > 0 or hall == desired)
                    and actual_hall == desired and actual_cabin in (None, desired)):
                return
            canceled.wait(0.1)
        raise TimeoutError('landing and cabin doors did not reach the requested state')

    def inside(self, robot_id, floor):
        if robot_id != self.config['robot_id']:
            return False
        state = self.state(floor)
        return (state.get('player_online', True) and 'player' in state
                and player_inside(self._player(state), self.floors[floor]['cabin_bounds'])
                and self.annotations.inside(floor))

    def outside(self, robot_id, floor):
        if robot_id != self.config['robot_id']:
            return False
        state = self.state(floor)
        if not state.get('player_online', True) or 'player' not in state:
            return False
        player = self._player(state)
        cabin = self.floors[floor]['cabin_bounds']
        disjoint = any(player['bounds']['max'][i] <= cabin['min'][i]
                       or player['bounds']['min'][i] >= cabin['max'][i] + 1
                       for i in range(3))
        return (player['dimension'] == cabin['dimension'] and disjoint
                and self.annotations.outside(floor))

    def move(self, source, target, canceled):
        if canceled.is_set():
            raise RuntimeError('transport stopped')
        if self.current_floor() != source:
            raise RuntimeError('observed cabin does not match the source landing')
        if source == target:
            return
        for floor in self.floors:
            if self._door_state(self.state(floor)) != 'closed':
                raise RuntimeError('all landing doors must be closed before transport')
        if self._cabin_state(source) != 'closed':
            raise RuntimeError('cabin door must be closed before transport')
        values = self.floors[target]
        data = address(values['target_controller'])
        command = address(values['target_command_block']) if values.get('target_command_block') else None
        controller = Controller(self.client, data['dimension'],
                                [data[k] for k in ('x', 'y', 'z')],
                                command_block={k: command[k] for k in ('x', 'y', 'z')} if command else None)
        before = controller.get()
        previous = self._player(before) if before.get('player_online', 'player' in before) else None
        loaded = previous is not None and player_inside(previous, self.floors[source]['cabin_bounds'])
        bounds = self.floors[source]['cabin_bounds']
        if (previous is not None and not loaded and previous['dimension'] == bounds['dimension']
                and all(previous['bounds']['max'][i] > bounds['min'][i]
                        and previous['bounds']['min'][i] < bounds['max'][i] + 1 for i in range(3))):
            raise RuntimeError('robot is only partly inside the source cabin')
        if loaded:
            listing = self.capabilities.mcp('robonix/system/scene/list_regions', 'list_regions')
            if listing['map_id'] != source:
                raise RuntimeError('robot map does not match its observed cabin floor')
        if 'command_tick' not in before:
            raise RuntimeError('target command execution feedback is unavailable')
        controller.pulse(4, self.config.get('wait_timeout', 90), canceled)
        deadline = time.monotonic() + self.config.get('wait_timeout', 90)
        stable_since = None
        while time.monotonic() < deadline:
            if canceled.is_set():
                raise RuntimeError('transport stopped; cabin may finish its commanded closed-door movement')
            after = controller.get()
            cargo_arrived = True
            if loaded:
                player = self._player(after)
                if player['uuid'] != previous['uuid']:
                    raise RuntimeError('controlled player changed during transport')
                cargo_arrived = player_inside(player, self.floors[target]['cabin_bounds'])
            if (after['command_tick'] > before['command_tick'] and after['command_success'] > 0
                    and self.current_floor() == target and cargo_arrived):
                if stable_since is None:
                    stable_since = after['game_time']
                # Passing an intermediate landing lasts one 20-tick step.
                if after['game_time'] - stable_since >= 21:
                    return
            else:
                stable_since = None
            canceled.wait(0.1)
        raise TimeoutError('moving cabin did not settle at the requested landing')
