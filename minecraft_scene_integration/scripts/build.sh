#!/usr/bin/env bash
set -euo pipefail
PKG="$(cd "$(dirname "$0")/.." && pwd)"
CORE="$(cd "$(rbnx path robonix-api)/../../system/scene" && pwd)"
IMG="${ROBONIX_SCENE_IMAGE:-robonix-scene-dualmap}"
GEN="$PKG/rbnx-build/codegen/proto_gen"
mkdir -p "$GEN"
docker run --rm --network none --entrypoint sh \
  --user "$(id -u):$(id -g)" -e HOME=/tmp \
  -v "$(rbnx path runtime-proto):/runtime-proto:ro" \
  -v "$CORE/rbnx-build/proto-staging:/proto-staging:ro" \
  -v "$GEN:/proto-gen" "$IMG" -ec '
    python3 -m grpc_tools.protoc -I/runtime-proto -I/proto-staging \
      --python_out=/proto-gen --grpc_python_out=/proto-gen \
      /runtime-proto/*.proto /proto-staging/*.proto
    PYTHONPATH=/proto-gen python3 -c '\''import atlas_pb2, robonix_contracts_pb2_grpc'\''
  '
