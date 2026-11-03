from pathlib import Path
import unittest
import xml.etree.ElementTree as ET

import yaml


ROOT = Path(__file__).resolve().parents[1]


def load_yaml(relative_path: str) -> dict:
    with (ROOT / relative_path).open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def service_names(manifest: dict) -> set[str]:
    return {entry["name"] for entry in manifest["service"]}


def skill_names(manifest: dict) -> set[str]:
    return {entry["name"] for entry in manifest["skill"]}


class GenericIntegrationProfilesTest(unittest.TestCase):
    def test_profiles_keep_independent_rollback_stages(self) -> None:
        local = load_yaml("robonix_manifest.local.yaml")
        generic_map = load_yaml("robonix_manifest.generic-map.yaml")
        generic_map_nav = load_yaml("robonix_manifest.generic-map-nav.yaml")

        self.assertIn("minecraft_costmap", service_names(local))
        self.assertIn("minecraft_navigation", service_names(local))
        self.assertIn("mapping", service_names(generic_map))
        self.assertIn("minecraft_navigation", service_names(generic_map))
        self.assertIn("mapping", service_names(generic_map_nav))
        self.assertIn("navigation", service_names(generic_map_nav))
        self.assertNotIn("minecraft_navigation", service_names(generic_map_nav))

    def test_generic_navigation_binds_exact_minecraft_providers(self) -> None:
        manifest = load_yaml("robonix_manifest.generic-map-nav.yaml")
        navigation = next(
            entry for entry in manifest["service"] if entry["name"] == "navigation"
        )
        config = navigation["config"]

        self.assertEqual(navigation["path"], "../service-navigation-rbnx")
        self.assertEqual(
            config["provider_ids"],
            {
                "map": "mapping",
                "odom": "minecraft_mod",
                "scan": "minecraft_mod",
            },
        )
        self.assertEqual(config["velocity_output_topic"], "/cmd_vel")
        self.assertEqual(config["path_output_frame"], "minecraft_odom")
        self.assertTrue(config["use_sim_time"])
        self.assertTrue((ROOT / config["params_file"]).is_file())
        self.assertTrue((ROOT / config["bt_xml_file"]).is_file())

    def test_nav2_attempt_keeps_one_path_until_failure(self) -> None:
        manifest = load_yaml("robonix_manifest.generic-map-nav.yaml")
        navigation = next(
            entry for entry in manifest["service"] if entry["name"] == "navigation"
        )
        params = load_yaml(navigation["config"]["params_file"])
        self.assertEqual(
            params["bt_navigator"]["ros__parameters"][
                "default_nav_to_pose_bt_xml"
            ],
            "__ROBONIX_BT_XML__",
        )

        tree = ET.parse(ROOT / navigation["config"]["bt_xml_file"])
        tags = [element.tag for element in tree.iter()]
        self.assertEqual(tags.count("ComputePathToPose"), 1)
        self.assertEqual(tags.count("FollowPath"), 1)
        self.assertIn("Sequence", tags)
        self.assertNotIn("PipelineSequence", tags)
        self.assertNotIn("IsPathValid", tags)
        self.assertNotIn("RateController", tags)

    def test_generic_mapping_profiles_select_their_validated_sensor_sets(self) -> None:
        expected = {
            "robonix_manifest.generic-map.yaml": (
                {"lidar2d": "minecraft_mod", "odom": "minecraft_mod"},
                ["lidar", "odom"],
                ["lidar"],
                False,
            ),
            "robonix_manifest.generic-map-nav.yaml": (
                {
                    "lidar2d": "minecraft_mod",
                    "rgb": "minecraft_mod",
                    "depth": "minecraft_mod",
                    "camera_info": "minecraft_mod",
                    "odom": "minecraft_mod",
                },
                ["lidar", "rgbd", "odom"],
                ["lidar", "depth"],
                True,
            ),
        }
        for manifest_name, values in expected.items():
            with self.subTest(manifest=manifest_name):
                manifest = load_yaml(manifest_name)
                mapping = next(
                    entry for entry in manifest["service"]
                    if entry["name"] == "mapping"
                )
                config = mapping["config"]
                providers, inputs, occupancy, sim_time = values
                self.assertEqual(config["sensor_providers"], providers)
                self.assertEqual(config["rtabmap_inputs"], inputs)
                self.assertEqual(config["occupancy_sources"], occupancy)
                self.assertIs(config["use_sim_time"], sim_time)
                if manifest_name == "robonix_manifest.generic-map-nav.yaml":
                    self.assertEqual(config["rtabmap_params"]["Reg/Strategy"], 0)

    def test_sim_profile_drives_every_input_from_one_minecraft_clock(self) -> None:
        manifest = load_yaml("robonix_manifest.generic-map-nav.yaml")
        env = manifest["env"]
        self.assertEqual(env["RBNX_MINECRAFT_CAPTURE_INTERVAL_MS"], "50")
        self.assertEqual(env["RBNX_MINECRAFT_CAMERA_STREAM_HZ"], "20")
        self.assertEqual(env["RBNX_MINECRAFT_ODOM_HZ"], "20")
        self.assertEqual(env["RBNX_MINECRAFT_LIDAR_HZ"], "10")
        primitive = next(item for item in manifest["primitive"] if item["name"] == "minecraft_mod")
        self.assertTrue(primitive["config"]["use_sim_time"])

    def test_generic_profiles_use_portable_explore_with_minecraft_frame(self) -> None:
        expected_config = {
            "robonix_manifest.generic-map.yaml": (0, 3),
            "robonix_manifest.generic-map-nav.yaml": (16, 5),
        }
        for manifest_name, (max_distance, min_cells) in expected_config.items():
            with self.subTest(manifest=manifest_name):
                manifest = load_yaml(manifest_name)
                explore = next(
                    entry for entry in manifest["skill"]
                    if entry["name"] == "explore"
                )
                self.assertEqual(explore["name"], "explore")
                self.assertEqual(explore["path"], "../skill-explore-rbnx")
                self.assertEqual(
                    explore["config"]["base_frame"],
                    "minecraft_view_base",
                )
                self.assertFalse(explore["config"]["sweep_enabled"])
                self.assertEqual(
                    explore["config"]["max_frontier_distance_m"],
                    max_distance,
                )
                self.assertEqual(explore["config"]["done_quiet_seconds"], 30)
                self.assertEqual(
                    explore["config"]["min_frontier_cells"], min_cells
                )

    def test_local_profiles_include_scene_navigation_skills(self) -> None:
        for manifest_name in (
            "robonix_manifest.local.yaml",
            "robonix_manifest.generic-map.yaml",
            "robonix_manifest.generic-map-nav.yaml",
        ):
            with self.subTest(manifest=manifest_name):
                manifest = load_yaml(manifest_name)
                self.assertIn("navigate_to_object", skill_names(manifest))
                skill = next(
                    entry for entry in manifest["skill"]
                    if entry["name"] == "navigate_to_object"
                )
                self.assertEqual(
                    skill["path"],
                    "../skill-navigate-to-object-rbnx",
                )
                self.assertIn("navigate_to_room", skill_names(manifest))
                room_skill = next(
                    entry for entry in manifest["skill"]
                    if entry["name"] == "navigate_to_room"
                )
                self.assertEqual(
                    room_skill["path"],
                    "../skill-navigate-to-room-rbnx",
                )

    def test_local_profile_registers_floor_patrol_skill(self) -> None:
        manifest = load_yaml("robonix_manifest.local.yaml")
        self.assertIn("patrol_floor", skill_names(manifest))
        patrol = next(
            entry for entry in manifest["skill"]
            if entry["name"] == "patrol_floor"
        )
        self.assertEqual(patrol["path"], "../skill-patrol-floor-rbnx")
        self.assertEqual(patrol["config"]["default_timeout_sec"], 600.0)
        self.assertEqual(patrol["config"]["max_zombies_per_run"], 64)

    def test_nav2_profile_has_required_tokens_frames_and_limits(self) -> None:
        params_path = ROOT / "config/nav2_params.minecraft.yaml"
        text = params_path.read_text(encoding="utf-8")
        params = yaml.safe_load(text)

        for token in (
            "__ROBONIX_MAP_TOPIC__",
            "__ROBONIX_ODOM_TOPIC__",
            "__ROBONIX_SCAN_TOPIC__",
            "__ROBONIX_FOOTPRINT__",
        ):
            self.assertIn(token, text)

        local = params["local_costmap"]["local_costmap"]["ros__parameters"]
        global_ = params["global_costmap"]["global_costmap"]["ros__parameters"]
        controller = params["controller_server"]["ros__parameters"]
        smoother = params["velocity_smoother"]["ros__parameters"]

        self.assertEqual(local["global_frame"], "minecraft_odom")
        self.assertEqual(global_["global_frame"], "map")
        self.assertEqual(local["robot_base_frame"], "minecraft_view_base")
        self.assertEqual(global_["robot_base_frame"], "minecraft_view_base")
        self.assertEqual(local["resolution"], 0.25)
        self.assertEqual(global_["resolution"], 0.25)
        # Humble declares rolling costmap width/height as integer parameters;
        # YAML 8.0 is a double and makes controller_server abort at startup.
        self.assertIs(type(local["width"]), int)
        self.assertIs(type(local["height"]), int)
        self.assertFalse(
            params["planner_server"]["ros__parameters"]["GridBased"]["allow_unknown"]
        )
        self.assertLessEqual(controller["FollowPath"]["max_vel_x"], 1.2)
        self.assertLessEqual(controller["FollowPath"]["max_vel_theta"], 1.0)
        self.assertLessEqual(smoother["max_velocity"][0], 1.2)
        self.assertLessEqual(smoother["max_velocity"][2], 1.0)

    def test_rtabmap_depth_projection_excludes_floor_and_ceiling(self) -> None:
        """Keep the eye-relative floor band and exclude overhead depth points."""
        params = load_yaml("config/rtabmap_params.minecraft.yaml")
        self.assertIs(params["Grid/NormalsSegmentation"], False)
        self.assertLess(params["Grid/MinGroundHeight"], -1.62)
        self.assertGreater(params["Grid/MaxGroundHeight"], -1.62)
        self.assertLess(
            params["Grid/MaxGroundHeight"], params["Grid/MaxObstacleHeight"]
        )
        self.assertLess(params["Grid/MaxObstacleHeight"], 1.0)

    def test_dwb_rejects_a_stationary_trajectory(self) -> None:
        params = load_yaml("config/nav2_params.minecraft.yaml")
        follow_path = params["controller_server"]["ros__parameters"]["FollowPath"]
        self.assertEqual(follow_path["min_vel_x"], 0.0)
        self.assertGreater(follow_path["min_speed_xy"], 0.0)
        self.assertGreater(follow_path["min_speed_theta"], 0.0)

    def test_navigation_recovery_can_change_pose_before_retrying(self) -> None:
        root = ET.parse(ROOT / "config/navigate_to_pose.minecraft.xml").getroot()
        recovery = root.find(".//RecoveryNode[@name='NavigateRecovery']")
        self.assertIsNotNone(recovery)
        self.assertGreaterEqual(int(recovery.attrib["number_of_retries"]), 4)
        self.assertIsNotNone(root.find(".//RoundRobin/Spin"))
        self.assertIsNotNone(root.find(".//RoundRobin/BackUp"))


if __name__ == "__main__":
    unittest.main()
