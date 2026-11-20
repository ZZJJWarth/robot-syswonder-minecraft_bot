# SPDX-License-Identifier: MulanPSL-2.0
"""Project Minecraft's native object observations into the deployed Scene."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Optional

try:
    from scene_service import clock
except ImportError:  # upstream dropped scene_service.clock with the Chronos refactor
    class _WallClock:
        @staticmethod
        def time() -> float:
            return time.time()

        @staticmethod
        def reference_time() -> SimpleNamespace:
            return SimpleNamespace(timestamp_ns=int(time.time() * 1_000_000_000), generation=0)

    clock = _WallClock()

from scene_service.state import BBox3D, ObjectRegistry, Pose3D

from .floors import FloorScope

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class StructuredObject:
    """One validated source-frame object from a complete snapshot."""

    object_id: str
    label: str
    x: float
    y: float
    z: float
    yaw: float
    last_seen_unix: float
    size_x: float
    size_y: float
    size_z: float


@dataclass(frozen=True)
class ObjectSnapshot:
    """One ordered, complete snapshot in an explicitly named frame."""

    frame_id: str
    timestamp: float
    objects: tuple[StructuredObject, ...]


def _finite_float(raw: Any, field: str) -> float:
    """Parse a finite float and report the offending contract field."""
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError(f"{field} must be finite")
    return value


def parse_object_snapshot(message: Any) -> ObjectSnapshot:
    """Validate one provider-neutral JSON String object snapshot."""
    payload = json.loads(str(message.data))
    if not isinstance(payload, dict) or not isinstance(payload.get("objects"), list):
        raise ValueError("structured object snapshot must contain an objects list")
    frame_id = str(payload.get("frame_id") or "").strip()
    if not frame_id:
        raise ValueError("structured object snapshot frame_id must be non-empty")
    timestamp = _finite_float(payload.get("timestamp"), "timestamp")
    if timestamp < 0.0:
        raise ValueError("timestamp must be non-negative")

    objects: list[StructuredObject] = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(payload["objects"]):
        if not isinstance(raw, dict):
            raise ValueError(f"objects[{index}] must be an object")
        object_id = str(raw.get("id") or "").strip()
        label = str(raw.get("label") or "").strip()
        if not object_id or not label:
            raise ValueError(f"objects[{index}] id and label must be non-empty")
        if object_id in seen_ids:
            raise ValueError(f"duplicate structured object id: {object_id}")
        seen_ids.add(object_id)
        sizes = tuple(
            _finite_float(raw.get(field, 0.1), f"objects[{index}].{field}")
            for field in ("size_x", "size_y", "size_z")
        )
        if any(value <= 0.0 for value in sizes):
            raise ValueError(f"objects[{index}] sizes must be greater than zero")
        last_seen_unix = _finite_float(
            raw.get("last_seen_unix"), f"objects[{index}].last_seen_unix",
        )
        if last_seen_unix < 0.0:
            raise ValueError(f"objects[{index}].last_seen_unix must be non-negative")
        objects.append(StructuredObject(
            object_id=object_id,
            label=label,
            x=_finite_float(raw.get("x"), f"objects[{index}].x"),
            y=_finite_float(raw.get("y"), f"objects[{index}].y"),
            z=_finite_float(raw.get("z"), f"objects[{index}].z"),
            yaw=_finite_float(raw.get("yaw"), f"objects[{index}].yaw"),
            last_seen_unix=last_seen_unix,
            size_x=sizes[0],
            size_y=sizes[1],
            size_z=sizes[2],
        ))
    return ObjectSnapshot(frame_id=frame_id, timestamp=timestamp, objects=tuple(objects))


class ExactObjectIngestor:
    """Normalize structured snapshots into Scene's occupancy-grid frame."""

    def __init__(self, hub: Any, registry: ObjectRegistry, *, period_s: float = 0.2,
                 coordinator: Any = None, floors: FloorScope | None = None) -> None:
        """Retain the latest snapshot until its generic TF becomes available."""
        self._hub = hub
        self._registry = registry
        self._period_s = period_s
        self._last_count = 0
        self._last_applied_timestamp = -1.0
        self._pending: Optional[ObjectSnapshot] = None
        self._owned_ids: set[str] = set()
        self._coordinator = coordinator
        self._ops_lock = coordinator.ops_lock if coordinator else asyncio.Lock()
        self._floors = floors
        self._epoch = None
        self._started_at = clock.time()
        self._last_wait_signature: Optional[tuple[str, str]] = None

    def _canonical_frame(self) -> str:
        """Read Scene's canonical frame from the occupancy-grid contract."""
        message, _stamp, _count = self._hub.latest("occupancy_grid")
        return str(
            getattr(getattr(message, "header", None), "frame_id", "") or ""
        ).strip()

    async def run(self) -> None:
        """Parse new samples and retry the newest unapplied snapshot."""
        while True:
            message, _stamp, count = self._hub.latest("objects")
            epoch_changed = (self._coordinator is not None
                             and self._coordinator.current_epoch() != self._epoch)
            if message is not None and (count != self._last_count or epoch_changed):
                self._last_count = count
                try:
                    snapshot = parse_object_snapshot(message)
                    newest_timestamp = max(
                        self._last_applied_timestamp,
                        self._pending.timestamp if self._pending is not None else -1.0,
                    )
                    if snapshot.timestamp >= newest_timestamp:
                        self._pending = snapshot
                    else:
                        log.warning(
                            "[scene-objects] rejected out-of-order snapshot %.6f < %.6f",
                            snapshot.timestamp,
                            newest_timestamp,
                        )
                except (TypeError, ValueError, json.JSONDecodeError) as exc:
                    log.warning("[scene-objects] rejected snapshot: %s", exc)
            if self._pending is not None:
                try:
                    await self._try_apply_pending()
                except ValueError as exc:
                    log.warning("[scene-objects] rejected snapshot: %s", exc)
                    self._pending = None
            await asyncio.sleep(self._period_s)

    async def _try_apply_pending(self) -> bool:
        """Transform and atomically reconcile the pending complete snapshot."""
        async with self._ops_lock:
            if not self._ready():
                return False
            return await self._apply_pending_locked()

    def _ready(self) -> bool:
        if self._coordinator is None:
            return True
        if self._coordinator.semantic_hold.get("reason"):
            return False
        epoch = self._coordinator.current_epoch()
        lifecycle, _stamp, _count = self._hub.latest("map_lifecycle")
        if (lifecycle is not None and str(lifecycle.map_id)
                and (str(lifecycle.map_id), int(lifecycle.generation)) != epoch):
            return False
        if epoch != self._epoch:
            self._owned_ids.clear()
            self._epoch = epoch
        return True

    async def _apply_pending_locked(self) -> bool:
        snapshot = self._pending
        if snapshot is None:
            return True
        canonical_frame = self._canonical_frame()
        if not canonical_frame:
            self._log_wait(snapshot.frame_id, "occupancy-grid frame unavailable")
            return False

        transform = None
        if snapshot.frame_id != canonical_frame:
            transform = self._hub.lookup_transform_4x4(snapshot.frame_id, canonical_frame)
            if transform is None:
                self._log_wait(snapshot.frame_id, canonical_frame)
                return False
        normalized = self._normalize(snapshot, canonical_frame, transform)
        await self._apply_snapshot_locked(snapshot, normalized)
        self._pending = None
        self._last_applied_timestamp = snapshot.timestamp
        self._last_wait_signature = None
        return True

    def _log_wait(self, source_frame: str, target_frame: str) -> None:
        """Log one warning per unavailable frame pair while retries continue."""
        signature = (source_frame, target_frame)
        if signature != self._last_wait_signature:
            log.warning(
                "[scene-objects] retaining snapshot while transform %s→%s is unavailable",
                source_frame,
                target_frame,
            )
            self._last_wait_signature = signature

    @staticmethod
    def _normalize(
        snapshot: ObjectSnapshot,
        canonical_frame: str,
        transform: Any,
    ) -> list[tuple[StructuredObject, Pose3D, BBox3D]]:
        """Return canonical-frame poses and axis-aligned box extents."""
        import numpy as np

        normalized = []
        for item in snapshot.objects:
            point = np.array([item.x, item.y, item.z, 1.0], dtype=np.float64)
            if transform is not None:
                point = transform @ point
                heading = transform[:3, :3] @ np.array(
                    [math.cos(item.yaw), math.sin(item.yaw), 0.0], dtype=np.float64,
                )
                yaw = math.atan2(float(heading[1]), float(heading[0]))
                extents = np.abs(transform[:3, :3]) @ np.array(
                    [item.size_x, item.size_y, item.size_z], dtype=np.float64,
                )
                size_x, size_y, size_z = extents
            else:
                yaw = item.yaw
                size_x, size_y = item.size_x, item.size_y
                size_z = item.size_z
            pose = Pose3D(
                x=float(point[0]), y=float(point[1]), z=float(point[2]),
                yaw=yaw, frame_id=canonical_frame,
            )
            bbox = BBox3D(
                size_x=float(size_x), size_y=float(size_y), size_z=float(size_z),
                yaw=yaw, frame_id=canonical_frame,
            )
            normalized.append((item, pose, bbox))
        return normalized

    async def apply_snapshot(
        self,
        snapshot: ObjectSnapshot,
        normalized: list[tuple[StructuredObject, Pose3D, BBox3D]],
    ) -> None:
        async with self._ops_lock:
            if self._ready():
                await self._apply_snapshot_locked(snapshot, normalized)

    async def _apply_snapshot_locked(
        self,
        snapshot: ObjectSnapshot,
        normalized: list[tuple[StructuredObject, Pose3D, BBox3D]],
    ) -> None:
        """Atomically replace only records owned by this structured input."""
        map_id = self._epoch[0] if self._epoch is not None else ""
        if self._floors is not None:
            normalized = [(item, pose, bbox) for item, pose, bbox in normalized
                          if self._floors.contains(map_id, item.object_id, item.z)]
        # A source can replay its cache from before this Scene session. Admit
        # newly observed objects first, then retain their genuine observations.
        normalized = [(item, pose, bbox) for item, pose, bbox in normalized
                      if item.object_id in self._owned_ids or item.last_seen_unix >= self._started_at]
        live_ids = {item.object_id for item, _pose, _bbox in normalized}
        async with self._registry.lock():
            if self._floors is not None:
                # A saved snapshot may itself contain the pre-fix pollution.
                # Remove only native Minecraft records, preserving other inputs.
                for object_id, obj in list(self._registry._objects.items()):
                    if (object_id.startswith("minecraft_mod/")
                            and not self._floors.restored_belongs(map_id, obj)):
                        self._registry.delete_derived_object(object_id)
                        if self._coordinator is not None:
                            self._coordinator._invalidate_graph(object_id)
            collisions = [
                object_id for object_id in live_ids - self._owned_ids
                if self._registry.get_object(object_id) is not None
                and self._registry.get_object(object_id).attributes.get("source") != "structured"
            ]
            if collisions:
                raise ValueError(
                    "structured object IDs collide with existing Scene records: "
                    + ", ".join(sorted(collisions))
                )
            for object_id in self._owned_ids - live_ids:
                self._registry._objects.pop(object_id, None)  # noqa: SLF001
            for item, pose, bbox in normalized:
                existing = self._registry.get_object(item.object_id)
                if existing is None:
                    created = self._registry.insert_object(
                        label=item.label,
                        pose=pose,
                        bbox=bbox,
                        confidence=1.0,
                        now=item.last_seen_unix,
                        source="structured",
                    )
                    # Native interactions require the Mod's identity. Keep
                    # this deployment-specific registry adaptation here.
                    self._registry._objects.pop(created.object_id)
                    created.object_id = item.object_id
                    self._registry._objects[item.object_id] = created
                    if self._floors is not None:
                        created.attributes["minecraft_map_id"] = map_id
                    continue
                if item.last_seen_unix > existing.last_seen:
                    existing.observation_count += 1
                existing.label = item.label
                existing.pose = pose
                existing.bbox = bbox
                existing.confidence = 1.0
                existing.last_seen = item.last_seen_unix
                existing.missing = False
                if self._floors is not None:
                    existing.attributes["minecraft_map_id"] = map_id
                reading = clock.reference_time()
                existing._reference_receipt = (reading.timestamp_ns, reading.generation)
            self._owned_ids = live_ids
