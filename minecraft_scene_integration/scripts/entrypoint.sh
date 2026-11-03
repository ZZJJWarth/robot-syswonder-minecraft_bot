#!/usr/bin/env bash
set -eo pipefail
source "/opt/ros/${ROS_DISTRO:-humble}/setup.bash"
if [[ -f /scene/rbnx-build/codegen/ros2_idl/install/setup.bash ]]; then
  source /scene/rbnx-build/codegen/ros2_idl/install/setup.bash
fi
export PYTHONPATH="/minecraft:/robonix-api:/scene:/scene/rbnx-build/codegen/proto_gen:/scene/rbnx-build/codegen/robonix_mcp_types:${PYTHONPATH:-}"
cd /scene
exec python3 -m minecraft_scene_integration
