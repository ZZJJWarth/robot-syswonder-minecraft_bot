import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from minecraft_elevator_integration.moving import MovingCabinHardware, validate_moving_config
from test_elevator_integration import floor_config, player, state


def hardware():
    value = MovingCabinHardware.__new__(MovingCabinHardware)
    floors = {'source': floor_config(64, 'target'), 'target': floor_config(72, 'source')}
    for key, floor in floors.items():
        floor['target_controller'] = next(iter(floor.pop('transport').values()))
        bounds = floor['cabin_bounds']
        floor['cabin_door_region'] = dict(dimension=bounds['dimension'],
            min=[0, bounds['min'][1], 0], max=[0, bounds['max'][1], 2],
            closed_block='minecraft:glass_pane')
    value.config = dict(floors=floors, initial_floor='source', minecraft_player='robonix_agent',
                        robot_id='robot', moving_cabin=True, wait_timeout=.1)
    value.floors = floors
    value.lock = threading.RLock()
    value.client = Mock()
    value.capabilities = Mock()
    value.annotations = Mock()
    return value


def canceled():
    result = Mock()
    result.is_set.return_value = False
    result.wait.return_value = False
    return result


def feedback(tick, game_time, observed=None):
    value = state(tick=tick, observed=observed)
    value['game_time'] = game_time
    value['player_online'] = observed is not None
    if observed is None:
        value.pop('player')
    return value


class MovingElevatorTests(unittest.TestCase):
    def test_each_target_is_bound_once_and_duplicate_devices_are_rejected(self):
        value = hardware()
        validate_moving_config(value.config)
        value.floors['target']['target_controller'] = value.floors['source']['target_controller']
        with self.assertRaisesRegex(ValueError, 'own controller'):
            validate_moving_config(value.config)

    def test_cabin_position_does_not_depend_on_initial_floor_player_or_scene(self):
        value = hardware()
        def region(floor, region, action='door_open_controller'):
            return {'door_region': {'total_blocks': 9, 'air_blocks': 0 if floor == 'target' else 9}}
        value._region_state = Mock(side_effect=region)
        self.assertEqual(value.current_floor(), 'target')
        value.capabilities.mcp.assert_not_called()

    def test_missing_or_ambiguous_cabin_does_not_fall_back_to_initial_floor(self):
        value = hardware()
        value._region_state = Mock(return_value={'door_region': {'total_blocks': 9, 'air_blocks': 9}})
        self.assertEqual(value.current_floor(), '')
        value._region_state.return_value = {'door_region': {'total_blocks': 9, 'air_blocks': 0}}
        with self.assertRaisesRegex(RuntimeError, 'multiple cabin'):
            value.current_floor()

    def test_open_hall_with_closed_cabin_is_not_an_open_elevator(self):
        value = hardware()
        value.current_floor = Mock(return_value='source')
        value.state = Mock(return_value=state('open'))
        value._cabin_state = Mock(return_value='closed')
        self.assertFalse(value.is_open('source'))
        value._cabin_state.return_value = 'open'
        self.assertTrue(value.is_open('source'))

    def test_door_chain_runs_when_hall_is_already_open(self):
        value = hardware()
        value.current_floor = Mock(return_value='source')
        after = state('open', tick=2)
        after['command_success'] = 0
        value.state = Mock(side_effect=[state('open'), after])
        value._cabin_state = Mock(side_effect=['closed', 'open'])
        with patch('minecraft_elevator_integration.moving.Controller') as controller:
            value.door('source', True, canceled())
        controller.return_value.pulse.assert_called_once()

    def test_empty_landing_closes_only_its_hall(self):
        value = hardware()
        value.current_floor = Mock(return_value='source')
        value.state = Mock(side_effect=[state('open'), state('closed', tick=2)])
        value._cabin_state = Mock()
        with patch('minecraft_elevator_integration.moving.Controller'):
            value.door('target', False, canceled())
        value._cabin_state.assert_not_called()
        value.state = Mock(return_value=state('closed'))
        with self.assertRaisesRegex(RuntimeError, 'without the cabin'):
            value.door('target', True, canceled())

    def move_hardware(self):
        value = hardware()
        value.state = Mock(return_value=state())
        value._cabin_state = Mock(return_value='closed')
        value.current_floor = Mock(side_effect=['source', 'target', 'target'])
        controller = Mock()
        controller.get.side_effect = [feedback(1,100), feedback(2,105), feedback(2,126)]
        return value, controller

    def test_empty_pickup_really_pulses_target_and_waits_without_scene_or_player(self):
        value, controller = self.move_hardware()
        with patch('minecraft_elevator_integration.moving.Controller', return_value=controller) as factory:
            value.move('source', 'target', canceled())
        self.assertEqual(factory.call_args.args[2], [4,72,5])
        controller.pulse.assert_called_once()
        self.assertEqual(controller.get.call_count, 3)
        value.capabilities.mcp.assert_not_called()

    def test_passing_target_does_not_count_as_settled_arrival(self):
        value, controller = self.move_hardware()
        value.current_floor.side_effect = ['source', 'target', '', 'target', 'target']
        controller.get.side_effect = [feedback(1,100), feedback(2,105), feedback(2,125),
                                      feedback(2,140), feedback(2,162)]
        with patch('minecraft_elevator_integration.moving.Controller', return_value=controller):
            value.move('source', 'target', canceled())
        self.assertEqual(controller.get.call_count, 5)

    def test_loaded_ride_requires_same_player_and_target_bounds(self):
        value, controller = self.move_hardware()
        value.capabilities.mcp.return_value = {'map_id': 'source'}
        controller.get.side_effect = [feedback(1,100,player()),
                                      feedback(2,105,player(72)), feedback(2,126,player(72))]
        with patch('minecraft_elevator_integration.moving.Controller', return_value=controller):
            value.move('source', 'target', canceled())
        value, controller = self.move_hardware()
        value.capabilities.mcp.return_value = {'map_id': 'source'}
        controller.get.side_effect = [feedback(1,100,player()), feedback(2,105,player(72,uuid='other'))]
        with patch('minecraft_elevator_integration.moving.Controller', return_value=controller):
            with self.assertRaisesRegex(RuntimeError, 'player changed'):
                value.move('source', 'target', canceled())

    def test_partial_robot_entry_is_not_treated_as_an_empty_cabin(self):
        value, controller = self.move_hardware()
        controller.get.side_effect = [feedback(1,100,player(x=2.9))]
        with patch('minecraft_elevator_integration.moving.Controller', return_value=controller):
            with self.assertRaisesRegex(RuntimeError, 'partly inside'):
                value.move('source', 'target', canceled())
        controller.pulse.assert_not_called()

    def test_exit_requires_the_whole_server_bounding_box_outside(self):
        value = hardware()
        value.annotations.outside.return_value = True
        value.state = Mock(return_value=state(observed=player(x=2.9)))
        self.assertFalse(value.outside('robot', 'source'))
        value.state.return_value = state(observed=player(x=3.5))
        self.assertTrue(value.outside('robot', 'source'))
        value.state.return_value['player_online'] = False
        self.assertFalse(value.outside('robot', 'source'))


if __name__ == '__main__':
    unittest.main()
