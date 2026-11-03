# Robonix Minecraft bot deployment

This repository assembles a Minecraft Forge client primitive, Minecraft
costmap and navigation services, the frontier exploration skill, and Robonix
system components into one autonomous Minecraft player deployment. It owns the
player body description, runtime configuration, and selected package versions.

This is a community integration and is not an official Mojang or Microsoft
product.

## Supported versions

- Minecraft Java 1.20.4
- Forge 49.2.0
- Eclipse Temurin OpenJDK 17.0.19+10
- ROS 2 Jazzy with Fast DDS
- Robonix development baseline
  `74b4ca0f7c0db3c237730321753501e12646c626`

The deployment tracks the latest Robonix development version. Compatibility
is verified again for every deployment release.

## Packages

- `syswonder/primitive-syswonder-minecraft_bot-rbnx` provides camera,
  chassis, exact perception, live player state, inventory, automatic aiming,
  block breaking, and item deposit.
- `syswonder/service-minecraft-costmap-rbnx` converts depth and exact odometry
  into an occupancy grid and map pose.
- `syswonder/service-minecraft-navigation-rbnx` plans and follows bounded A*
  paths through the occupancy grid and exposes a Minecraft-world coordinate
  adapter. Generic navigation consumes ROS ENU `x/y`; native Minecraft
  `x/y/z` targets use `navigation/navigate_world`, while registered objects
  use `scene/goal_near`.
- `syswonder/skill-minecraft-explore-rbnx` explores reachable frontiers and
  observes the surroundings.
- `skill-navigate-to-object-rbnx` turns a registered Scene `object_id` into one
  collision-safe Navigation run, avoiding placeholder coordinates between
  `scene/goal_near` and `navigation/navigate`.
- `skill-navigate-to-room-rbnx` turns a stable Scene room annotation ID into
  one map-frame Navigation run, avoiding placeholder coordinates between
  `scene/goal_room` and `navigation/navigate`.

For Minecraft route recovery, the generic Navigation profile requests its
`PATH_BLOCKED` planner snapshot in `minecraft_odom`. A recovery caller should
cancel the blocked run, read `data.plan.points`, get the current `body_y` from
`robonix/primitive/minecraft/get_state`, and pass those points with the
configured 0.35 m footprint half-width to
`minecraft/inspect_route_path`. Only the returned dirt handle may be passed to
`minecraft/clear_route_path`; after the map and costmap update, submit the
original goal again. Navigation and the Mod never infer target coordinates from
camera images or Scene objects.

All runtime dependencies are selected by capability contracts through Atlas;
the repository names above identify the implementations chosen by this
deployment.

## Prerequisites

Install a Rust toolchain, ROS 2 Jazzy, JDK 17, a Forge-compatible OpenGL
environment, and Git. The bot also needs access to a Minecraft 1.20.4 server.
NVIDIA unattended rendering additionally requires a usable NVIDIA driver and
permission to start the configured Xorg display.

## Quick start

### 1. Install Robonix

The following commands install the Robonix revision validated for this
deployment. Skip this step when that revision is already installed and
registered with `rbnx setup`.

```bash
git clone --recursive https://github.com/syswonder/robonix.git
cd robonix
git fetch origin 74b4ca0f7c0db3c237730321753501e12646c626
git checkout 74b4ca0f7c0db3c237730321753501e12646c626
git submodule update --init --recursive
curl -LsSf https://astral.sh/uv/install.sh | sh
export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
make install
cd ..
```

### 2. Clone and configure the deployment

Only this repository is required. `rbnx build` downloads the four selected
primitive, service, and skill packages at their published `v0.1.0` tags.

```bash
git clone https://github.com/syswonder/robot-syswonder-minecraft_bot.git
cd robot-syswonder-minecraft_bot
cp .env.example .env
```

Edit `.env` before continuing. At minimum, set `VLM_API_KEY`, point
`JAVA17_HOME` at a Temurin 17 installation, and set `MC_HOST` and `MC_PORT` to
the Minecraft server. The provided host setup path uses ROS 2 Lyrical on Ubuntu 26.04.
For Ubuntu 24.04, select Jazzy and use Python 3.12. After a system Python
upgrade, rebuild the package virtual environments before booting. Set
`RBNX_MINECRAFT_USE_NVIDIA=1` for rootless off-screen rendering alongside the
local desktop. This requires the native Xorg binary and NVIDIA Xorg/GLX modules;
it does not require sudo. An off-screen display is started automatically, or
can be kept running with the primitive's `scripts/run-nvidia-display.sh`.

Load the environment and check the two required runtime installations:

```bash
set -a
. ./.env
set +a
"$JAVA17_HOME/bin/java" -version
test -f "$RBNX_MINECRAFT_ROS_SETUP"
```

### 3. Build and start

Build the deployment from the five remote package tags, then start it:

```bash
rbnx build -f robonix_manifest.yaml
rbnx boot -f robonix_manifest.yaml
```

The build succeeds when its summary reports zero failed packages. The Forge
client then joins `MC_HOST:MC_PORT`; the framebuffer viewer is available at
`http://127.0.0.1:8765`, and Scene is available at
`http://127.0.0.1:50107`.

### 4. Verify and stop

In another terminal with the same `.env` loaded, inspect the registered
capabilities or start a chat session:

```bash
rbnx caps -v
rbnx chat
```

`rbnx chat` is optional. With the default
`RBNX_MINECRAFT_CHAT_ENABLED=1`, an authorized server player can use
`@bot <instruction>` directly in Minecraft. The bot acknowledges the request,
reports throttled progress, and posts the final answer in server chat. Use
`@bot stop` to cancel that player's active turn. On shared servers, configure
`RBNX_MINECRAFT_CHAT_ALLOWED_PLAYERS` with comma-separated player UUIDs or
exact names.

Press Ctrl-C in the boot terminal for an orderly lifecycle shutdown. If that
terminal was lost, load `.env` and run:

```bash
rbnx shutdown -f robonix_manifest.yaml
```

## Local development

To test unpublished changes, place the repositories referenced by the local
manifest as siblings under one directory and use that manifest:

```bash
rbnx build -f robonix_manifest.local.yaml
rbnx boot -f robonix_manifest.local.yaml
```

The local manifest configures Pilot to fetch the Minecraft primitive's current
state before every VLM planning round. This transient snapshot supersedes stale
positions in conversation history and is not itself retained as memory.
The manual service is temporarily excluded from all deployment manifests.
Its source remains in the sibling `service-minecraft-manual-rbnx` repository
for later re-enablement.

Stop that deployment with its matching manifest:

```bash
rbnx shutdown -f robonix_manifest.local.yaml
```

### Generic Mapping integration profile

`robonix_manifest.generic-map.yaml` replaces the Minecraft-specific costmap
with the generic `service-map-rbnx` RTAB-Map provider while retaining the
existing Minecraft navigation controller for staged validation:

```bash
rbnx build -f robonix_manifest.generic-map.yaml
rbnx boot -f robonix_manifest.generic-map.yaml
```

This profile consumes the collision LaserScan and exact Minecraft odometry
using `config/rtabmap_params.minecraft.yaml`. The primitive publishes
`minecraft_odom → minecraft_view_base`, and generic Mapping completes the TF
chain with `map → minecraft_odom`. Do not boot this profile together with the
default manifest because both mapping implementations own
`robonix/service/map/*`. Use `robonix_manifest.local.yaml` to return to the
Minecraft-specific map and navigation stack.

### Generic Mapping and Navigation integration profile

`robonix_manifest.generic-map-nav.yaml` is the full Robonix ecosystem profile.
It uses both generic `service-map-rbnx` and generic
`service-navigation-rbnx`. Mapping fuses RGB-D with the collision LaserScan for
its occupancy grid, while Navigation resolves Mapping, chassis odometry, and
the same LaserScan through Atlas. Its guarded `/cmd_vel` output is consumed by
the Minecraft primitive:

```bash
rbnx build -f robonix_manifest.generic-map-nav.yaml
rbnx boot -f robonix_manifest.generic-map-nav.yaml --no-update-check
```

This profile sets `RBNX_MINECRAFT_USE_NVIDIA=1` and `MC_NVIDIA_DISPLAY=:48`
in its own `env` block. No `DISPLAY` prefix or rendering-related shell export
is needed. Boot reuses the off-screen NVIDIA display in tmux if it is running,
or starts one automatically.

The deployment-owned `config/nav2_params.minecraft.yaml` defines the Minecraft
frames, Soma footprint, 0.25 m costmaps, conservative Nav2 behavior, and motion
limits. Rotation Shim aligns the player with a new path before DWB tracks it,
using separate entry and exit heading thresholds. DWB still handles the final
goal heading. The behavior tree retains one path per attempt and its existing
bounded recovery sequence.

Start only one profile at a time because the profiles intentionally provide
the same Mapping and Navigation capability contracts.

The three local profiles form independent rollback stages:

- `robonix_manifest.local.yaml`: Minecraft costmap and Minecraft navigation;
- `robonix_manifest.generic-map.yaml`: generic Mapping and Minecraft
  navigation;
- `robonix_manifest.generic-map-nav.yaml`: generic Mapping and generic
  Navigation.

Generic Navigation accepts ROS ENU `map`-frame `x/y` goals and exposes
`navigate`, `navigate/status`, and `navigate/cancel`. It does not expose the
Minecraft-specific `navigate_world` coordinate adapter. The default
single-floor exploration configuration uses the generic interface and remains
compatible; native Minecraft `x/y/z` targets and configured multi-floor
exploration should continue to use the local profile for now.

## Acceptance checks

Before publishing a release, verify:

- the Minecraft client joins the selected world and the Mod command port is
  reachable only on loopback;
- RGB, depth, camera calibration, odometry, and exact block observations are
  available;
- the occupancy grid and map pose update while the player moves;
- navigation reaches a free goal and supports status and cancellation;
- navigation reports position success within an inclusive three-block planar
  radius of the originally requested target;
- native Minecraft coordinates are converted by `navigation/navigate_world`
  and rejected navigation never falls back to a long direct chassis move;
- exploration starts, reports status, expands the map, and cancels cleanly;
- inventory, supported block breaking, and supported item deposit succeed;
- every Pilot planning round receives a newly captured player-state snapshot;
- addressed server chat reaches Liaison and returns progress/final text without
  running `rbnx chat`;
- Ctrl-C stops the client, viewer, primitive, services, skill, and system
  components without leaving their ports occupied.

## Optional multi-floor deployment

The mapping, navigation, and exploration packages support calibrated
multi-floor buildings while preserving single-floor defaults. Start from
`MULTI_FLOOR_CONFIG.example.yaml`, measure the actual player-feet height bands,
stair entries, safety corridor, and 3-D centreline, and save the edited copy as
one shared file. Do not deploy the example coordinates unchanged.

Point every component at that file once, preferably with an absolute path:

```bash
export RBNX_MINECRAFT_MULTI_FLOOR_CONFIG=/absolute/path/MULTI_FLOOR_CONFIG.yaml
rbnx boot -f robonix_manifest.local.yaml
```

Costmap reads `costmap_config`, navigation reads `navigation_config`, and
explore reads `explore_config`. An alternative is the
`multi_floor_config_file` lifecycle field; direct manifest values override
values from the shared file.

Costmap and navigation must receive identical `floors`, `transitions`, and
`eye_height_m`. During a stair transition mapping freezes, navigation owns
movement until the target landing is stable, and the active saved floor map is
then restored. Configure `exploration_floor_targets` only after direct
`navigate_world` tests pass in both directions.

Build and runtime logs are written under `rbnx-boot/logs/` and are intentionally
ignored by Git.

## Repository layout

```text
.
├── robonix_manifest.yaml        # Published remote package selection
├── robonix_manifest.local.yaml  # Local sibling-repository development
├── robonix_manifest.generic-map.yaml
│                                  # Generic Mapping integration stage
├── robonix_manifest.generic-map-nav.yaml
│                                  # Generic Mapping + Navigation stage
├── ../skill-navigate-to-room-rbnx/
│                                  # Deterministic Scene room navigation
├── config/                       # Deployment-owned Mapping/Nav2 parameters
├── soma.yaml                    # Minecraft player body and capability ownership
├── minecraft_player.urdf        # Complete player URDF
├── .env.example                 # Non-secret environment template
└── README.md
```

## Provenance and license

This deployment was extracted from `examples/minecraft-mod` in
`syswonder/robonix` at commit
`e30b99b4ca606d5a3463e9c42d7df2de81d680c4`. It is distributed under the
MulanPSL-2.0 license included in this repository.
