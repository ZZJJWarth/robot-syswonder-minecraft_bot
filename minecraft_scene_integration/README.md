# Minecraft Scene deployment

This package owns native Minecraft object ingestion. It composes the existing
Scene runtime with the Mod's `robonix/primitive/perception/objects` stream and
serves the existing Scene contracts under provider `scene`. It adds no public
RPCs. The generic saved-map/navigation manifest disables the built-in Scene
entry and selects this package instead.

`runtime.py` waits for Scene's registry and ROS hub, then attaches a subscription
on the hub's existing ROS node. `objects.py` validates snapshots, transforms
geometry, retains native identities for container interaction and filters old
source caches. It is entirely owned by this repository. Upstream Scene files
are mounted read-only; no source files or functions are patched at launch.

The multi-floor profile sets `SCENE_MINECRAFT_ELEVATOR_CONFIG` to the existing
elevator configuration inside the container. Its `floors` keys identify saved
maps; `cabin_bounds` supplies each floor's Minecraft dimension and vertical
interval, from one block below `min.y` up to (excluding) one block above
`max.y`. No cabin X/Z restriction is applied to room objects. Overlapping
intervals in one dimension are rejected.
Maps not in this directory, including `.live`, do not accept native objects.
Single-floor deployments can omit this setting to retain unscoped ingestion.

The Mod publishes a world-wide discovery cache, so filtering runs on every
update, before transforming positions into the current map. Ingestion takes
Scene's existing map-operation lock and waits while semantic state is held or
the Mapping lifecycle disagrees with the committed Scene binding. A map epoch
change resets input ownership; returning to a floor can reacquire its earlier
discoveries without inventing a new observation timestamp. Native records from
other floors in legacy saved snapshots are removed from the live registry and
their cached graph entries invalidated. Other inputs and room annotations are
preserved; persisted map snapshots are not rewritten by this cleanup.

Scene currently has no external object-write API. The adapter therefore uses
its in-process registry, hub and lifecycle interfaces, including private
members. Changes to those interfaces require updating this package. The
isolated ROS/MCP test verifies native object discovery, identity and removal.

The Docker launcher reuses the installed Scene/DualMap image and the upstream
Scene package resolved through `rbnx path robonix-api`. It regenerates protobuf
bindings with that image into this package's `rbnx-build`. Persistent Scene
data lives in `rbnx-build/data/robonix`, or `SCENE_DATA_DIR` when explicitly set.
The existing local annotations and memory were copied from the former Scene
data directory during migration; the original data remains as a backup.

Build and validate:

```bash
bash minecraft_scene_integration/scripts/build.sh
rbnx validate minecraft_scene_integration
```

Run the existing robot deployment with
`rbnx boot -f robonix_manifest.generic-map-nav.yaml`. Mapping, Navigation and
Pilot still use the same Scene contract IDs, map IDs and room annotations.
