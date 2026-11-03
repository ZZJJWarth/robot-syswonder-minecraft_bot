# SPDX-License-Identifier: MulanPSL-2.0
"""Minecraft's external Scene adapter preserves local discovery and identity."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import numpy as np

from minecraft_scene_integration.objects import ExactObjectIngestor, parse_object_snapshot
from minecraft_scene_integration.floors import FloorScope
from scene_service.state import BBox3D, ObjectRegistry, Pose3D


def _message(*, timestamp: float | None = None, objects: list[dict] | None = None):
    timestamp = time.time() if timestamp is None else timestamp
    payload = {
        "frame_id": "provider_odom",
        "timestamp": timestamp,
        "objects": objects if objects is not None else [{
            "id": "fixture.world@4,2,-3",
            "label": "fixture:storage",
            "x": 4.5,
            "y": 3.5,
            "z": 2.5,
            "yaw": 0.0,
            "last_seen_unix": timestamp,
            "size_x": 2.0,
            "size_y": 1.0,
            "size_z": 0.5,
        }],
    }
    return SimpleNamespace(data=json.dumps(payload))


class _Hub:
    def __init__(self) -> None:
        self.grid_frame = ""
        self.transform = None
        self.lifecycle = None

    def latest(self, kind: str):
        if kind == "map_lifecycle":
            return self.lifecycle, 1.0, 1
        if kind == "occupancy_grid" and self.grid_frame:
            message = SimpleNamespace(header=SimpleNamespace(frame_id=self.grid_frame))
            return message, 1.0, 1
        return None, 0.0, 0

    def lookup_transform_4x4(self, target_frame: str, source_frame: str):
        assert target_frame == "provider_odom"
        assert source_frame == self.grid_frame
        return self.transform


class _Coordinator:
    def __init__(self, map_id="lab_1f", generation=1):
        self.epoch = (map_id, generation)
        self.ops_lock = asyncio.Lock()
        self.semantic_hold = {}
        self.invalidated = []

    def current_epoch(self):
        return self.epoch

    def _invalidate_graph(self, object_id):
        self.invalidated.append(object_id)


def _floors():
    return FloorScope({"floors": {
        f"lab_{number}f": {"cabin_bounds": {
            "dimension": "minecraft:overworld",
            "min": [84, height, 25], "max": [87, height + 3, 29],
        }} for number, height in [(1, -60), (2, -55), (3, -50)]
    }})


def _chest(height, *, seen=None, dimension="minecraft:overworld"):
    return dict(id=f"minecraft_mod/{dimension}@74,{height},20",
                label="minecraft:chest", x=74.5, y=-20.5, z=height + .5,
                yaw=0., last_seen_unix=time.time() if seen is None else seen,
                size_x=1., size_y=1., size_z=1.)


def test_floor_filter_uses_native_height_and_dimension_not_map_projection_or_cabin_xy():
    async def scenario():
        registry = ObjectRegistry()
        hub = _Hub()
        hub.grid_frame = "map"
        hub.transform = np.eye(4)
        hub.transform[2, 3] = 100.  # Map z is not Minecraft height.
        coordinator = _Coordinator("lab_3f")
        ingestor = ExactObjectIngestor(hub, registry, coordinator=coordinator, floors=_floors())
        first, third, other_dimension = _chest(-60), _chest(-50), _chest(-50, dimension="minecraft:the_nether")
        ingestor._pending = parse_object_snapshot(_message(objects=[first, third, other_dimension]))
        assert await ingestor._try_apply_pending()
        objects = await registry.snapshot()
        assert set(objects) == {third["id"]}
        assert objects[third["id"]].pose.z == 50.5
    asyncio.run(scenario())


def test_floor_round_trip_cannot_replay_other_floor_cache_and_retains_own_discoveries():
    async def scenario():
        registry = ObjectRegistry()
        hub = _Hub()
        hub.grid_frame = "provider_odom"
        coordinator = _Coordinator()
        ingestor = ExactObjectIngestor(hub, registry, coordinator=coordinator, floors=_floors())
        first = _chest(-60)
        unknown_old = _chest(-50, seen=ingestor._started_at - 60)
        async def deliver(items):
            snapshot = parse_object_snapshot(_message(objects=items))
            await ingestor.apply_snapshot(snapshot, ingestor._normalize(snapshot, hub.grid_frame, None))
        await deliver([first, unknown_old])
        assert set(await registry.snapshot()) == {first["id"]}
        coordinator.epoch = ("lab_3f", 2)
        await deliver([first, unknown_old])
        assert not await registry.snapshot()
        third = _chest(-50)
        await deliver([first, third])
        assert set(await registry.snapshot()) == {third["id"]}
        coordinator.epoch = ("lab_1f", 3)
        await deliver([first, third])
        objects = await registry.snapshot()
        assert set(objects) == {first["id"]}
        assert objects[first["id"]].last_seen == first["last_seen_unix"]
        coordinator.epoch = ("lab_3f", 4)
        await deliver([first, third])
        assert set(await registry.snapshot()) == {third["id"]}
    asyncio.run(scenario())


def test_pollution_in_restored_snapshot_is_removed_without_losing_valid_record_or_other_input():
    async def scenario():
        registry = ObjectRegistry()
        coordinator = _Coordinator("lab_3f")
        ingestor = ExactObjectIngestor(_Hub(), registry, coordinator=coordinator, floors=_floors())
        first, third = _chest(-60), _chest(-50)
        async with registry.lock():
            local = registry.insert_object(label="other-input", pose=Pose3D(0, 0, 0),
                                           bbox=BBox3D(), confidence=1., now=time.time())
            for item in [first, third]:
                obj = registry.insert_object(label=item["label"], pose=Pose3D(74.5, -20.5, 0),
                                             bbox=BBox3D(), confidence=1., now=time.time() - 60,
                                             source="structured")
                registry._objects.pop(obj.object_id)
                obj.object_id = item["id"]
                registry._objects[obj.object_id] = obj
        snapshot = parse_object_snapshot(_message(objects=[first, third]))
        await ingestor.apply_snapshot(snapshot, ingestor._normalize(snapshot, "map", None))
        objects = await registry.snapshot()
        assert set(objects) == {third["id"], local.object_id}
        assert objects[third["id"]].pose.z == -49.5
        assert first["id"] in coordinator.invalidated
    asyncio.run(scenario())


def test_map_load_lock_prevents_transforming_before_new_map_commits_and_hold_blocks_ingest():
    async def scenario():
        registry = ObjectRegistry()
        coordinator = _Coordinator()
        hub = _Hub()
        hub.grid_frame = "map"
        hub.transform = np.eye(4)
        ingestor = ExactObjectIngestor(hub, registry, coordinator=coordinator, floors=_floors())
        third = _chest(-50)
        ingestor._pending = parse_object_snapshot(_message(objects=[_chest(-60), third]))
        async with coordinator.ops_lock:
            task = asyncio.create_task(ingestor._try_apply_pending())
            await asyncio.sleep(0)
            assert not task.done()
            coordinator.epoch = ("lab_3f", 2)
            hub.transform[0, 3] = 123.
        assert await task
        obj = (await registry.snapshot())[third["id"]]
        assert obj.pose.x == 197.5
        coordinator.semantic_hold["reason"] = "map load incomplete"
        ingestor._pending = parse_object_snapshot(_message(objects=[]))
        assert not await ingestor._try_apply_pending()
        assert third["id"] in await registry.snapshot()
        coordinator.semantic_hold.clear()
        assert await ingestor._try_apply_pending()
        assert not await registry.snapshot()
    asyncio.run(scenario())


def test_unconfigured_map_does_not_acquire_native_world_cache():
    async def scenario():
        registry = ObjectRegistry()
        ingestor = ExactObjectIngestor(_Hub(), registry,
            coordinator=_Coordinator(".live"), floors=_floors())
        snapshot = parse_object_snapshot(_message(objects=[_chest(-60)]))
        await ingestor.apply_snapshot(snapshot, ingestor._normalize(snapshot, "map", None))
        assert not await registry.snapshot()
    asyncio.run(scenario())


def test_lifecycle_must_match_scene_binding_before_acquiring_target_floor_objects():
    async def scenario():
        registry = ObjectRegistry()
        coordinator = _Coordinator("lab_3f", 2)
        hub = _Hub()
        hub.grid_frame = "provider_odom"
        hub.lifecycle = SimpleNamespace(map_id="lab_1f", generation=1)
        ingestor = ExactObjectIngestor(hub, registry, coordinator=coordinator, floors=_floors())
        third = _chest(-50)
        ingestor._pending = parse_object_snapshot(_message(objects=[third]))
        assert not await ingestor._try_apply_pending()
        assert not await registry.snapshot()
        hub.lifecycle = SimpleNamespace(map_id="lab_3f", generation=2)
        assert await ingestor._try_apply_pending()
        assert set(await registry.snapshot()) == {third["id"]}
    asyncio.run(scenario())


def test_latched_world_cache_is_reprocessed_on_map_change_without_a_new_source_message():
    async def scenario():
        registry = ObjectRegistry()
        coordinator = _Coordinator()
        hub = _Hub()
        hub.grid_frame = "provider_odom"
        ingestor = ExactObjectIngestor(hub, registry, coordinator=coordinator,
                                      floors=_floors(), period_s=.01)
        first, third = _chest(-60), _chest(-50)
        message = _message(objects=[first, third])
        original_latest = hub.latest
        hub.latest = lambda kind: (message, 1., 1) if kind == "objects" else original_latest(kind)
        worker = asyncio.create_task(ingestor.run())
        async def wait_for(object_id):
            for _ in range(100):
                assert not worker.done()
                if set(await registry.snapshot()) == {object_id}:
                    return
                await asyncio.sleep(.01)
            raise AssertionError("latched snapshot was not rebound to the current floor")
        try:
            await wait_for(first["id"])
            async with coordinator.ops_lock:
                registry.clear_objects()
                coordinator.epoch = ("lab_3f", 2)
            await wait_for(third["id"])
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
    asyncio.run(scenario())


def test_parser_requires_explicit_frame_and_accepts_optional_geometry() -> None:
    snapshot = parse_object_snapshot(_message())
    assert snapshot.frame_id == "provider_odom"
    assert snapshot.objects[0].size_x == 2.0

    payload = json.loads(_message().data)
    payload["frame_id"] = ""
    try:
        parse_object_snapshot(SimpleNamespace(data=json.dumps(payload)))
    except ValueError as exc:
        assert "frame_id" in str(exc)
    else:
        raise AssertionError("missing frame_id was accepted")


def test_snapshot_waits_for_tf_then_preserves_id_in_canonical_frame() -> None:
    async def scenario() -> None:
        registry = ObjectRegistry()
        hub = _Hub()
        ingestor = ExactObjectIngestor(hub, registry)
        async with registry.lock():
            local = registry.insert_object(
                label="fixture:local",
                pose=Pose3D(0.0, 0.0, 0.0, frame_id="provider_odom"),
                bbox=BBox3D(frame_id="provider_odom"),
                confidence=1.0,
                now=10.0,
            )
        ingestor._pending = parse_object_snapshot(_message())  # noqa: SLF001

        assert not await ingestor._try_apply_pending()  # noqa: SLF001
        remaining = await registry.snapshot()
        assert set(remaining) == {local.object_id}

        hub.grid_frame = "fixture_map"
        transform = np.eye(4)
        transform[0, 3] = 10.0
        hub.transform = transform
        assert await ingestor._try_apply_pending()  # noqa: SLF001

        objects = await registry.snapshot()
        obj = objects["fixture.world@4,2,-3"]
        assert obj.label == "fixture:storage"
        assert obj.pose.frame_id == "fixture_map"
        assert (obj.pose.x, obj.pose.y, obj.pose.z) == (14.5, 3.5, 2.5)
        assert (obj.bbox.size_x, obj.bbox.size_y, obj.bbox.size_z) == (2.0, 1.0, 0.5)
        assert obj.attributes["source"] == "structured"

    asyncio.run(scenario())


def test_pre_session_cache_is_not_current_discovery_but_real_observations_are_retained() -> None:
    async def scenario() -> None:
        registry = ObjectRegistry()
        hub = _Hub()
        hub.grid_frame = 'provider_odom'
        ingestor = ExactObjectIngestor(hub, registry)
        old = parse_object_snapshot(_message(timestamp=time.time() - 60))
        await ingestor.apply_snapshot(old, ingestor._normalize(old, 'provider_odom', None))
        assert not await registry.snapshot()
        fresh = parse_object_snapshot(_message())
        await ingestor.apply_snapshot(fresh, ingestor._normalize(fresh, 'provider_odom', None))
        obj = (await registry.snapshot())[fresh.objects[0].object_id]
        assert obj.last_seen == fresh.objects[0].last_seen_unix
        count = obj.observation_count
        # Replayed source data must neither invent a newer sighting nor erase
        # an object actually observed within this Scene session.
        await ingestor.apply_snapshot(fresh, ingestor._normalize(fresh, 'provider_odom', None))
        obj = (await registry.snapshot())[fresh.objects[0].object_id]
        assert obj.observation_count == count
        assert obj.last_seen == fresh.objects[0].last_seen_unix
    asyncio.run(scenario())


def test_complete_empty_snapshot_removes_only_structured_records() -> None:
    async def scenario() -> None:
        registry = ObjectRegistry()
        hub = _Hub()
        hub.grid_frame = "provider_odom"
        ingestor = ExactObjectIngestor(hub, registry)
        async with registry.lock():
            local = registry.insert_object(
                label="fixture:local",
                pose=Pose3D(0.0, 0.0, 0.0, frame_id="provider_odom"),
                bbox=BBox3D(frame_id="provider_odom"),
                confidence=1.0,
                now=10.0,
            )

        first = parse_object_snapshot(_message())
        await ingestor.apply_snapshot(
            first, ingestor._normalize(first, "provider_odom", None),  # noqa: SLF001
        )
        empty = parse_object_snapshot(_message(timestamp=11.0, objects=[]))
        await ingestor.apply_snapshot(empty, [])
        remaining = await registry.snapshot()
        assert set(remaining) == {local.object_id}

    asyncio.run(scenario())
