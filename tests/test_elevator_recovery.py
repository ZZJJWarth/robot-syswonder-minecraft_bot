import math
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from minecraft_elevator_integration.robot import Robot


class NativePoseTests(unittest.TestCase):
    def robot(self):
        robot = Robot.__new__(Robot)
        robot.config = {'floors': {'target': {
            'map_from_native': {'x': 10., 'y': -20., 'yaw': math.pi/2},
            'cabin_bounds': {'dimension': 'minecraft:overworld', 'min': [0, 64, 0]},
        }}, 'wait_timeout': 1, 'preserve_heading': False}
        robot.departure_uuid = 'same-player'
        robot.canceled = threading.Event()
        robot.capabilities = Mock()
        robot.hardware = Mock()
        robot.hardware._player.return_value = dict(
            x=1.2, y=64., z=4., dimension='minecraft:overworld', uuid='same-player')
        robot.capabilities.mcp.return_value = dict(
            x=1.2, z=4., navigation_yaw_rad=.4, coordinate_frame='minecraft_world',
            dimension='minecraft:overworld')
        return robot

    def test_floor_frame_preserves_observed_off_center_position_and_rotates_heading(self):
        robot = self.robot()
        x, y, yaw = robot.native_map_pose('target')
        self.assertAlmostEqual(x, 14.)
        self.assertAlmostEqual(y, -18.8)
        self.assertAlmostEqual(yaw, math.pi/2 + .4)

    def test_changed_player_wrong_height_or_disagreeing_observations_are_rejected(self):
        for field, value in [('uuid', 'other'), ('y', 69.), ('x', 2.)]:
            with self.subTest(field=field):
                robot = self.robot()
                robot.hardware._player.return_value[field] = value
                with self.assertRaises(RuntimeError):
                    robot.native_map_pose('target')

    def test_map_switch_does_not_replace_player_with_annotation_center(self):
        robot = self.robot()
        robot.floor = 'source'
        robot.arrival_yaw = None
        robot.context = Mock()
        robot.annotations = Mock()
        robot.capabilities.mcp.return_value = {'map_id': 'target'}
        robot.native_map_pose = Mock(return_value=(1.2, -4., .4))
        robot.seed_native_pose = Mock()
        robot.select_floor('target')
        robot.seed_native_pose.assert_called_once_with('target', (1.2, -4., .4))
        robot.annotations.seed_pose.assert_not_called()

    def test_localization_waits_for_fresh_pose_near_the_seed_not_just_cabin_membership(self):
        robot = self.robot()
        robot.capabilities.grpc.return_value = SimpleNamespace(ok=True)
        good = dict(pose_known=True, stale=False, map_id='target', x=1.2, y=-4.,
                    yaw=.4, observed_at_unix=101.)
        robot.capabilities.mcp.side_effect = [dict(good, observed_at_unix=99.),
                                             dict(good, x=2.)] + [good]*10
        with patch('minecraft_elevator_integration.robot.time.time', return_value=100.):
            robot.seed_native_pose('target', (1.2, -4., .4))
        request = robot.capabilities.grpc.call_args.args[2]
        self.assertEqual((request.x, request.y), (1.2, -4.))
        self.assertGreaterEqual(robot.capabilities.mcp.call_count, 5)


class RecoveryTests(unittest.TestCase):
    def robot(self):
        robot = Robot.__new__(Robot)
        robot.config = dict(robot_id='robot', wait_timeout=1,
                            floors={'source': {'waiting': 'hall'}})
        robot.engaged, robot.finished = True, False
        robot.floor = 'source'
        robot.canceled = threading.Event()
        robot.hardware = Mock()
        robot.hardware.current_floor.return_value = 'source'
        robot.hardware.is_open.return_value = True
        robot.outside = Mock(return_value=False)
        robot.navigate, robot.context = Mock(), Mock()
        robot.ride = Mock()
        robot.ride.calls = {'get_progress': True}
        robot.ride.request_id = 'ours'
        progress = SimpleNamespace(entered=False, failed=False, stopped=True,
                                   current_floor='source', door_open=True)
        robot.ride.call.side_effect = [progress, SimpleNamespace(accepted=True)]
        return robot

    def test_safe_pre_entry_failure_exits_withdraws_then_releases_holds(self):
        robot = self.robot()
        robot.recover_before_entry(robot.ride)
        self.assertTrue(robot.finished)
        robot.navigate.assert_called_once()
        robot.ride.wait_position.assert_called_once()
        self.assertEqual(robot.ride.call.call_args.args, ('report_exited',))
        self.assertEqual(robot.context.call_args.args, (False, False, 'source'))
        robot.close()
        self.assertEqual(robot.context.call_count, 2)

    def test_cancellation_inside_and_possible_transport_retain_the_hold(self):
        for committed in [False, True]:
            with self.subTest(committed=committed):
                robot = self.robot()
                if committed:
                    robot.ride.call.side_effect = [SimpleNamespace(entered=True, failed=False,
                        stopped=True, current_floor='source', door_open=True)]
                else:
                    robot.canceled.set()
                with self.assertRaises(RuntimeError):
                    robot.recover_before_entry(robot.ride)
                self.assertFalse(robot.finished)
                robot.navigate.assert_not_called()
                robot.context.assert_not_called()

    def test_rejection_before_admission_outside_cabin_does_not_leave_a_hold(self):
        robot = self.robot()
        robot.ride.calls = {}
        robot.hardware.outside.return_value = True
        robot.recover_before_entry(robot.ride)
        self.assertTrue(robot.finished)
        robot.navigate.assert_not_called()
        robot.context.assert_called_once_with(False, False, 'source')

    def test_failed_arrival_reestablishes_the_hold_on_the_target_floor(self):
        robot = self.robot()
        robot.interaction_source = 'source'
        robot.floor = 'target'
        robot.selecting_floor = False
        robot.close()
        self.assertEqual([call.args for call in robot.context.call_args_list],
                         [(False, False, 'target'), (True, True, 'target')])


if __name__ == '__main__':
    unittest.main()
