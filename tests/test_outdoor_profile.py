# SPDX-License-Identifier: MulanPSL-2.0
"""Outdoor profile wiring for the sensor-only rolling local map."""
from __future__ import annotations

from pathlib import Path
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = "robonix_manifest.outdoor.yaml"
PARAMS = "config/nav2_params.minecraft_outdoor.yaml"


def load_yaml(relative_path: str) -> dict:
    with (ROOT / relative_path).open(encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def service(manifest: dict, name: str) -> dict:
    return next(entry for entry in manifest["service"] if entry["name"] == name)


class OutdoorProfileTest(unittest.TestCase):
    def test_manifest_switches_only_the_outdoor_navigation_profile(self) -> None:
        manifest = load_yaml(MANIFEST)
        navigation = service(manifest, "navigation")
        self.assertEqual(
            navigation["config"]["params_file"],
            PARAMS,
        )
        self.assertEqual(
            navigation["config"]["bt_xml_file"],
            "config/navigate_to_pose.minecraft_outdoor.xml",
        )
        bt_text = (ROOT / "config/navigate_to_pose.minecraft_outdoor.xml").read_text(
            encoding="utf-8"
        )
        self.assertIn("PipelineSequence", bt_text)
        self.assertIn("RateController", bt_text)
        self.assertTrue((ROOT / PARAMS).is_file())
        indoor = load_yaml("config/nav2_params.minecraft.yaml")
        indoor_local = indoor["local_costmap"]["local_costmap"]["ros__parameters"]
        self.assertEqual(indoor_local["plugins"], ["obstacle_layer", "inflation_layer"])

    def test_manifest_adds_sensor_only_local_mapping(self) -> None:
        manifest = load_yaml(MANIFEST)
        local_mapping = service(manifest, "local_mapping")
        self.assertEqual(local_mapping["path"], "../service-local-mapping-rbnx")
        config = local_mapping["config"]
        providers = config["sensor_providers"]
        self.assertEqual(set(providers.values()), {"minecraft_mod"})
        self.assertEqual(
            set(providers),
            {
                "scan_rings",
                "scan_low",
                "scan_high",
                "scan",
                "depth",
                "rgb",
                "intrinsics",
                "extrinsics",
                "odom",
            },
        )
        self.assertEqual(config["map_frame"], "minecraft_odom")
        self.assertEqual(
            config["allowed_input_frames"], ["minecraft_camera_optical_frame"]
        )
        self.assertEqual(config["grid_size_m"], 80)
        self.assertEqual(config["publish_size_m"], 64)
        self.assertEqual(config["resolution_m"], 0.2)
        self.assertEqual(config["observation_radius_m"], 15.0)
        self.assertEqual(config["stale_obstacle_cost"], 82)
        self.assertEqual(config["wall_aversion_radius_m"], 0.65)
        self.assertEqual(config["wall_aversion_max_cost"], 68)
        self.assertFalse(config["semantic_model_path"])
        self.assertEqual(config["webui_host"], "127.0.0.1")
        self.assertEqual(config["webui_port"], 8092)
        self.assertEqual(config["visual_object_url"], "http://127.0.0.1:8094")
        self.assertNotIn("ground_truth", str(config).lower())

    def test_primitive_requests_two_rings_at_outdoor_range(self) -> None:
        manifest = load_yaml(MANIFEST)
        primitive = next(
            item for item in manifest["primitive"] if item["name"] == "minecraft_mod"
        )
        config = primitive["config"]
        self.assertEqual(config["lidar_ray_count"], 360)
        self.assertEqual(config["lidar_range_max"], 32.0)
        self.assertEqual(config["lidar_rings"], [
            {"name": "low", "height_m": 0.6},
            {"name": "high", "height_m": 1.5},
        ])
        self.assertTrue(config["rtk_enabled"])
        self.assertEqual(config["rtk_max_range_m"], 256.0)
        env = manifest["env"]
        self.assertEqual(env["RBNX_MINECRAFT_LIDAR_HZ"], "10")
        self.assertEqual(env["RBNX_MINECRAFT_CAMERA_STREAM_HZ"], "10")

    def test_manifest_adds_campus_nav_service(self) -> None:
        manifest = load_yaml(MANIFEST)
        campus = service(manifest, "campus_nav")
        self.assertEqual(campus["path"], "../service-campus-nav-rbnx")
        cfg = campus["config"]
        self.assertEqual(cfg["webui_port"], 8093)
        self.assertEqual(cfg["rtk_fix_topic"], "/minecraft/gnss/rtk_fix")
        self.assertEqual(cfg["local_cost_grid_topic"], "/robonix/local_mapping/cost_grid")
        self.assertEqual(cfg["lookahead_m"], 14.0)
        self.assertEqual(cfg["advance_radius_m"], 4.5)

    def test_local_costmap_layers_max_merge_the_local_map(self) -> None:
        params = load_yaml(PARAMS)
        local = params["local_costmap"]["local_costmap"]["ros__parameters"]
        self.assertEqual(local["plugins"], [
            "obstacle_layer",
            "local_map_layer",
            "inflation_layer",
        ])
        self.assertEqual(local["global_frame"], "minecraft_odom")
        self.assertEqual(local["robot_base_frame"], "minecraft_view_base")
        self.assertEqual(local["width"], 64)
        self.assertEqual(local["height"], 64)
        self.assertEqual(local["resolution"], 0.20)
        self.assertTrue(local["rolling_window"])
        self.assertFalse(local["track_unknown_space"])
        self.assertEqual(local["update_frequency"], 10.0)

        layer = local["local_map_layer"]
        self.assertEqual(layer["plugin"], "robonix_nav2_terminal::LocalMapLayer")
        self.assertEqual(layer["topic"], "/robonix/local_mapping/cost_grid")
        self.assertEqual(layer["lethal_threshold"], 100)
        self.assertEqual(layer["unknown_policy"], "ignore")
        self.assertAlmostEqual(local["inflation_layer"]["inflation_radius"], 0.65)

    def test_docker_runtime_builds_and_loads_terminal_plugins(self) -> None:
        nav = ROOT.parent / "service-navigation-rbnx"
        build = (nav / "scripts/build.sh").read_text(encoding="utf-8")
        self.assertIn(
            "--install-base /nav2/rbnx-build/terminal_controller/install",
            build,
        )
        self.assertIn("--packages-select robonix_nav2_terminal", build)
        entrypoint = (nav / "docker/entrypoint.sh").read_text(encoding="utf-8")
        self.assertIn(
            "/nav2/rbnx-build/terminal_controller/install/setup.bash",
            entrypoint,
        )

    def test_outdoor_params_keep_required_navigation_tokens(self) -> None:
        text = (ROOT / PARAMS).read_text(encoding="utf-8")
        for token in (
            "__ROBONIX_ODOM_TOPIC__",
            "__ROBONIX_SCAN_TOPIC__",
            "__ROBONIX_FOOTPRINT__",
            "__ROBONIX_BT_XML__",
        ):
            self.assertIn(token, text)
        params = yaml.safe_load(text)
        bt_nav = params["bt_navigator"]["ros__parameters"]
        self.assertEqual(bt_nav["global_frame"], "minecraft_odom")
        global_cm = params["global_costmap"]["global_costmap"]["ros__parameters"]
        self.assertEqual(global_cm["global_frame"], "minecraft_odom")
        self.assertTrue(global_cm["rolling_window"])
        self.assertEqual(global_cm["width"], 64)
        self.assertEqual(global_cm["height"], 64)
        self.assertEqual(global_cm["plugins"], ["local_map_layer", "inflation_layer"])
        controller = params["controller_server"]["ros__parameters"]
        self.assertEqual(controller["controller_frequency"], 10.0)
        self.assertEqual(controller["FollowPath"]["sim_time"], 2.5)
        self.assertGreater(controller["FollowPath"]["min_speed_xy"], 0.0)
        self.assertGreater(controller["FollowPath"]["min_speed_theta"], 0.0)


if __name__ == "__main__":
    unittest.main()