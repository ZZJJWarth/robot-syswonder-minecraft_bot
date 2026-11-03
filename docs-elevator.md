# Elevator integration with saved maps and annotations

The current local deployment uses the moving-cabin adapter with `moving_cabin:
true`. Each mapped floor binds `target_controller`, optional
`target_command_block`, and `cabin_door_region` alongside its landing-door and
navigation bindings. The adapter observes full floor/ceiling planes to locate
the cabin, verifies both doors, and physically moves an empty cabin for pickup.
It requires a 21-game-tick stable destination observation for the current
20-tick movement interval. The saved-map IDs are now `lab_1f`, `lab_2f`,
`lab_3f`, and `lab_4f`; `lab_2f_` is only an input alias. Startup and live
verification are documented in the sibling design directory's
`robonix-four-floor-ready.zh-CN.md`. The fixed-cabin configuration described
below remains supported when `moving_cabin` is absent or false.

The robot uses the existing generic Mapping + Nav2 + Scene annotation stack.
Prepare each floor's map and mark its elevator waiting area and cabin as Scene
regions. The ride configuration references those region IDs or unique names;
it does not contain navigation coordinates. A floor ID is its saved map ID.
The currently loaded map supplies the source floor at runtime.

## Before a scene exists

The integration can be built and its tests run without scene coordinates.
`config/elevator.example.json` shows the required bindings using placeholders.
Fill the saved-map and region IDs after building and annotating the scene.
Bind the door and transport controllers after placing the game objects.
The example itself is not a ready-to-run scene.

## Game objects: six controllers, fill doors and direct server control (0.3.0)

Install `robonix_minecraft-0.3.0.jar` on the dedicated server and use the
matching client Mod for robot gameplay. The server starts an independent
JSON-lines control interface on `127.0.0.1:25577`. Configure
`elevator_mod_host` and `elevator_mod_port`; there is no fallback to the
robot client's 25576 port, and no extra game client is launched by the elevator.
The server endpoint supports controller operations, region observation,
named-player observation and command-block feedback. It does not execute
arbitrary commands. `RBNX_MINECRAFT_ELEVATOR_PORT` changes the server port;
zero disables it. Client-side camera and movement keep their existing interface.

Use `initial_floor` to choose the initially serviced landing; absent that,
the first configured landing is selected. Fixed cabins exist at all landings.
Elevator initialization does not read the robot's map. The robot itself still
gets its current floor from Scene's loaded map. A named robot must be online
for transportation, but door operations and their verification need no player.
Keep facility chunks loaded and ticking, using server forceload if needed.

Each floor has three separate impulse command circuits: open door, close
door, and transport to the other floor. Bind their native controller IDs in
`door_open_controller`, `door_close_controller` and `transport[target]`.
All six controllers use pulses. Each powers an impulse, unconditional,
needs-redstone command block. For redstone-wire circuits set
`door_open_command_block`, `door_close_command_block` and the optional
`transport_command_blocks[target]` to the command blocks' native IDs; omit
these only when each command block is directly on its controller output face.
This selects the actual execution feedback without changing the circuit.
Keep `UpdateLastExecution:1b`.

Opening clears the configured door body with `fill ... air replace glass`;
closing restores it with `fill ... glass replace air` (or another configured
material). The effect persists after the pulse ends. Use `door_region` to
bind the actual door volume:

```json
{"dimension":"minecraft:overworld","min":[10,64,20],"max":[11,66,20],"closed_block":"minecraft:glass"}
```

Both corners are inclusive, matching `fill`; at most 4096 blocks may be
observed. All air means open, all `closed_block` means closed, and mixed or
unexpected material means an error. The region must match the command's fill
coordinates. The adapter observes these blocks on the server instead of
reading an iron door's `open` property. A fresh successful command execution
and the requested actual state are required after an action. Already being
in the requested state succeeds without retriggering the command.

Set `minecraft_player` to the actual connected Minecraft username, separately
from Robonix `robot_id`. Configure `cabin_bounds` for each floor with
`dimension`, integer `min` and `max` (also inclusive block corners). This is a
world-space observation binding; the existing saved-map `cabin` annotation
still supplies navigation and localization, without converting map points to
Minecraft teleport coordinates. Source and destination cabin volumes must
not overlap. Both doors must be closed before transport.

The transport command must select the intended player in the source cabin,
and teleport it into the correct target cabin with the configured arrival
yaw. The adapter requires the entire server-observed player bounding box to
be inside the source before pulsing, then inside the target after a fresh
successful execution. Merely matching the destination door's height or
moving somewhere outside the cabin is insufficient. Name and UUID checks
prevent reporting another player's transport as success.

Native IDs can be written directly as `dimension@x,y,z`; no game client is
needed to bind known coordinates. Optionally, a running robot client can
observe controllers nearby and list their IDs from the primitive repository:

```bash
python3 scripts/elevator_controller.py list
```

Fill the null region corners and controller placeholders in
`config/elevator.example.json` with the real scene bindings. Validation occurs
before connecting. Legacy `door_controller` and `doors` bindings must be
migrated to the new fields. Keep the controller, door and cabin chunks loaded.
See the [Mod guide](../primitive-syswonder-minecraft_bot-rbnx/docs/elevator-controller.md)
for all six command examples and region-query debugging flags.

## Maps and annotations

Use the existing UI to build and save a map for each floor, then annotate:

- A waiting region outside the door, large enough for the robot footprint.
- A cabin region inside the door, with a safe interior pose.
- An optional destination region for navigation after exit.

Build the navigable map with the elevator passage traversable; a door recorded
as a permanent occupied wall can prevent planning even after the real door
opens. Set the cabin region's orientation to the arrival yaw so its annotation
can seed localization after the trusted arrival report. `robot_radius_m` is
the conservative horizontal footprint half-width used to verify full entry
and full exit. The source and target maps may have different origins.

During the ride, the robot takes over floor selection. It navigates to the
waiting annotation and waits for the elevator to open the actual door, then
uses `scene/goal_region` and ordinary Navigation to enter. Once inside, Mapping
pauses RTAB-Map processing and Navigation rejects further transport-stage goals.
At trusted arrival, Mapping loads the target saved map in localization mode,
Scene binds its annotations, and the robot seeds its observed arrival pose.
Localization runs to support exit while map growth stays frozen. After full
exit, acknowledgement and confirmed arrival-door closure, the previous mapping mode is restored.

Each floor can define `map_from_native: {"x": 0, "y": 0, "yaw": 0}`: a planar
transform from Minecraft ENU `(native_x, -native_z)` to that saved map's frame.
Translation is in metres and yaw in radians. The lab maps were built in this
same ENU frame, so their configured transforms are identity. An occupancy-grid
origin is its lower-left cell location, not a native-to-map translation. Maps
built in a different frame need their own calibrated transform.

With this transform, arrival localization uses the server-observed player's
actual position and the client's observed heading. It preserves where the
robot stands inside the cabin, checks the same player's identity and floor,
and waits for fresh Scene poses within 0.2 m and 0.2 rad of that observation.
The entry waypoint is inside the cabin, away from its door. A previous
centre-based localization offset is corrected before another ride starts.
No game entity is teleported by this localization correction.

Deployments without `map_from_native` retain the cabin-annotation seed. For
relative vertical commands, `preserve_heading: true` reuses the observed
source-map yaw in that legacy path; otherwise it uses the annotation yaw.

Entry and exit require 0.3 seconds of continuous full-footprint confirmation,
allowing transient Scene updates for up to 8 seconds. Pre-entry recovery has a
90-second default budget, bounded by the deployment wait timeout. Failed confirmation
includes native and map position evidence. Before confirmed entry, a failed
ride can return to its waiting area, report verified departure at the pickup
floor, wait for door closure, and release its transport holds. An ambiguous
entry acknowledgement or possible transport retains the hold. Cancellation
does not automatically drive an occupied robot out of the cabin.


## Build and run

Build the primitive Mod and regenerate the modified generic Mapping and
Navigation packages' bindings with their normal package build commands.
Also build the sibling `elevator—impl` project. Its Python environment supplies
`grpcio-tools`, FastMCP and Shapely for the coordination process.
The running deployment should use `robonix_manifest.generic-map-nav.yaml` or an
equivalent existing saved-map/annotation deployment; the separate experimental
Minecraft costmap/stair navigator is not used by this integration.

Start the existing robot deployment and Minecraft client as usual. To start
the independent elevator deployment from the sibling implementation directory:

```bash
export ELEVATOR_CONFIG=/absolute/path/to/elevator.json
export PYTHONPATH=/path/to/robot-syswonder-minecraft_bot:/path/to/primitive-syswonder-minecraft_bot-rbnx:${PYTHONPATH:-}
export ROBONIX_PROVIDER_BIND_HOST=127.0.0.1
export ROBONIX_ADVERTISE_HOST=127.0.0.1
# Export ELEVATOR_VLM_BASE_URL, ELEVATOR_VLM_API_KEY and ELEVATOR_VLM_MODEL,
# or reuse the already-exported VLM_BASE_URL, VLM_API_KEY and VLM_MODEL.
bash scripts/boot-elevator.sh -v
```

The generic saved-map/navigation manifest also starts the persistent robot
elevator skill from the sibling project's `package_manifest.robot.yaml`, with
`autorun: false`. Its `ride_elevator` capability and `/describe`, `/status`,
`/cancel` companions are discoverable by the main robot Pilot. The manifest
enables the existing room and object navigation skills as well. Submit delivery
instructions through the robot's normal Liaison/chat entry point; no lifecycle
ride launcher is required for each task.

The robot package manifest supplies the adapter and primitive Python paths.
Do not rely on a diagnostic shell's exported `PYTHONPATH`: a missing
`minecraft_elevator_integration` module prevents the ride from even starting
its waiting-area navigation. The deployment's `config_file` is relative to
the elevator package's invocation directory; its checked-in value points back
to this robot's `config/elevator.local.json`.

For a configured diagnostic ride against the already-running robot Atlas:

```bash
/path/to/elevator—impl/.venv/bin/python scripts/ride_elevator.py --config /absolute/path/to/elevator.json
```

This starts and activates only the elevator skill on the existing robot Atlas.
It does not start a game server, replace the game client or restart Mapping,
Scene or Navigation. The final result is printed as JSON. The service remains
owned by its separate deployment.

Ride admission defaults to `request_mode: "pilot"`. At the waiting area the
robot discovers `robonix/system/liaison/submit` through the remote elevator
Atlas (`elevator_liaison_id` defaults to `liaison`). The independent elevator
Pilot calls its model API, and Executor invokes MCP `describe` / `request_ride`.
Acceptance requires the correlated tool result and an actual service record;
model text alone is insufficient. Progress, observed entry/exit and map switching
remain deterministic. `model_timeout` defaults to 90 seconds; failures never
silently bypass the model. `--diagnostic-grpc` explicitly enables the old direct
gRPC diagnostic path. No Mod update is required for these Python/deployment changes.

The elevator boot script uses independent Pilot/Liaison ports 53071/53081,
device instructions and session storage. Set `initial_floor` to the last known
parked landing before restarting the elevator deployment. The local config now
records `lab_1f`, matching the last completed delivery's parked floor. A ride
reads the robot's current Scene map; it does not use this initial device-floor
setting as proof of the robot's location.

## Verification boundary

The Forge build and headless server game tests exercise controller output,
command-block round-trip transport, server permissions and actual fill-door region observation. Python
tests exercise annotation geometry, protocol calls and ride ordering with test
doubles. Real model-admitted transport, saved-map switching and externally
orchestrated chest-to-chest delivery passed in the user's world. Main Pilot
completion from one natural-language instruction remains under verification;
the externally scripted delivery does not establish that outcome.

The user's later single-instruction chat run on 2026-10-23 completed with
source bread 63 -> 62, destination bread 1 -> 2 and player bread 0 -> 1 -> 0.
That evidence is preserved in the sibling elevator project's
`runtime/robot-pilot-acceptance/success-20261023/`.

On 2026-10-24, native object ingestion was moved out of the Robonix core into
this repository's `minecraft_scene_integration` package. The saved-map/navigation
manifest now disables built-in Scene and starts this Minecraft-owned deployment
under the existing `scene` provider. Core Scene source is mounted read-only;
the external package owns object subscription, source-cache filtering and native
identity adaptation. Its README documents the in-process interface dependency.
Existing annotations and memory were copied into the package's own data
directory. Nineteen regressions, a real ROS-to-MCP integration test and isolated
process registration/INIT/SHUTDOWN passed. Full delivery has not been rerun after
this extraction.


## Door-only server check

`config/elevator-door.local.json` records the user's real single-door circuit.
It needs no map or cabin bindings and is used with the same `DoorControls`
implementation that the full `Hardware` adapter inherits. The Robonix
lifecycle diagnostic under `runtime/door-test/` was activated through an
isolated Atlas and completed closed -> open -> closed with the client port
25576 closed. The full ride adapter is separate from this door-only check;
full saved-map transport still requires the robot deployment and annotations.

For current Scene releases, set `scene_web_url` to its existing web service
(e.g. `http://127.0.0.1:50107`). Arrival first uses Scene’s `/api/maps/load`
workflow to load Mapping and bind the matching saved annotations, then
updates elevator context and seeds the cabin pose. Mapping-only external
loads leave Scene’s semantic state on hold and cannot complete the ride.

Elevator waypoint navigation first submits an in-place heading goal toward the
destination when outside its position tolerance, then drives to that region.
This handles both cabin egress and a waiting-area approach whose path begins
behind the player. After seeding arrival pose, the
robot waits until Scene reports its full footprint inside the target cabin.
Hand-drawn rings are made valid at read time without changing saved annotations.

Floor configuration may name maps and known rooms. It must not prepopulate
chest coordinates or contents to make a delivery task succeed. Scene discovery
is local: the Pilot should visit the requested floor and room before concluding
that a container is absent. Structured perception ignores pre-session source
cache entries until the robot actually observes them again.

Adapters resolve a new Atlas connection on each capability call and release
the previous connection for that contract, so a Scene or Mapping restart does
not leave a long-lived elevator process using its previous endpoint.
