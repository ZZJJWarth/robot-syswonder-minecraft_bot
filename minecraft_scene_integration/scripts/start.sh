#!/usr/bin/env bash
set -euo pipefail
PKG="$(cd "$(dirname "$0")/.." && pwd)"
ROBOT="$(cd "$PKG/.." && pwd)"
CORE="$(cd "$(rbnx path robonix-api)/../../system/scene" && pwd)"
IMG="${ROBONIX_SCENE_IMAGE:-robonix-scene-dualmap}"
CT="${ROBONIX_SCENE_CONTAINER:-robonix_scene}"
GEN="$PKG/rbnx-build/codegen/proto_gen"
DATA="${SCENE_DATA_DIR:-$PKG/rbnx-build/data/robonix}"
bash "$PKG/scripts/build.sh"
mkdir -p "$DATA"
declare -a ENV_ARGS=()
while IFS= read -r name; do
  case "$name" in
    SCENE_*|VLM_*|ROBONIX_ZENOH_*|CYCLONEDDS_URI|RMW_IMPLEMENTATION|ROS_DOMAIN_ID|SCRIBE_LOG_DIR)
      ENV_ARGS+=(-e "$name") ;;
  esac
done < <(compgen -e)
declare -a GPU_ARGS=()
if [[ "${ROBONIX_FORCE_CPU:-0}" != 1 ]] && command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
  GPU_ARGS=(--gpus all -e NVIDIA_DRIVER_CAPABILITIES=all)
fi
declare -a LOG_ARGS=()
if [[ -n "${SCRIBE_LOG_DIR:-}" && -d "$SCRIBE_LOG_DIR" ]]; then
  LOG_ARGS=(-v "$SCRIBE_LOG_DIR:$SCRIBE_LOG_DIR:ro")
fi
# Upstream Scene imports generated MCP models (semantic_map_mcp) from its
# codegen tree; rbnx codegen --mcp writes them next to the package source.
declare -a MCP_ARGS=()
MCP_GEN="$CORE/rbnx-build/codegen/robonix_mcp_types"
if [[ -d "$MCP_GEN" ]]; then
  MCP_ARGS=(-v "$MCP_GEN:/scene/rbnx-build/codegen/robonix_mcp_types:ro")
fi
cleanup() { docker stop -t 15 "$CT" >/dev/null 2>&1 || true; }
trap cleanup EXIT
trap 'exit 0' INT TERM
docker run --rm --name "$CT" --network host --ipc host \
  --entrypoint /minecraft/minecraft_scene_integration/scripts/entrypoint.sh \
  "${GPU_ARGS[@]}" "${ENV_ARGS[@]}" "${LOG_ARGS[@]}" \
  -e ROBONIX_ATLAS="${ROBONIX_ATLAS:-127.0.0.1:50051}" \
  -e ROBONIX_CAPABILITY_ID=scene \
  -e ROBONIX_PROVIDER_BIND_HOST="${ROBONIX_PROVIDER_BIND_HOST:-127.0.0.1}" \
  -e ROBONIX_ADVERTISE_HOST="${ROBONIX_ADVERTISE_HOST:-127.0.0.1}" \
  -e ROBONIX_PKG_HOST_DIR="$CORE" \
  -v "$CORE:/scene:ro" \
  -v "$ROBOT:/minecraft:ro" \
  -v "$GEN:/scene/rbnx-build/codegen/proto_gen:ro" \
  "${MCP_ARGS[@]+"${MCP_ARGS[@]}"}" \
  -v "$(rbnx path robonix-api):/robonix-api:ro" \
  -v "$DATA:/data/robonix" "$IMG"
