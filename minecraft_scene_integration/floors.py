# SPDX-License-Identifier: MulanPSL-2.0
"""Keep the Mod's world-wide discovery cache inside the selected floor map."""
from __future__ import annotations

from dataclasses import dataclass
import math


def native_dimension(object_id: str) -> str:
    native = object_id.removeprefix("minecraft_mod/").removeprefix("entity:")
    return native.partition("@")[0] if "@" in native else ""


@dataclass(frozen=True)
class Floor:
    dimension: str
    bottom: float
    top: float

    def contains(self, object_id: str, height: float) -> bool:
        return (native_dimension(object_id) == self.dimension
                and self.bottom <= height < self.top)


class FloorScope:
    def __init__(self, config: dict) -> None:
        self.floors: dict[str, Floor] = {}
        for map_id, values in config["floors"].items():
            bounds = values["cabin_bounds"]
            low, high = float(bounds["min"][1]), float(bounds["max"][1])
            dimension = str(bounds["dimension"]).strip()
            if not dimension or not math.isfinite(low) or not math.isfinite(high) or low >= high:
                raise ValueError(f"invalid cabin height/dimension for {map_id}")
            # Include the floor slab and cabin interior. X/Z are unrestricted:
            # the rooms extend far beyond the elevator cabin.
            self.floors[map_id] = Floor(dimension, low - 1.0, high + 1.0)
        if not self.floors:
            raise ValueError("floor-scoped observation requires configured floors")
        items = list(self.floors.items())
        for index, (map_id, floor) in enumerate(items):
            for other_id, other in items[index + 1:]:
                if (floor.dimension == other.dimension
                        and max(floor.bottom, other.bottom) < min(floor.top, other.top)):
                    raise ValueError(f"overlapping observation heights: {map_id}, {other_id}")

    def contains(self, map_id: str, object_id: str, height: float) -> bool:
        floor = self.floors.get(map_id)
        return floor is not None and floor.contains(object_id, height)

    def restored_belongs(self, map_id: str, obj) -> bool:
        """Check legacy block identity without trusting an old map projection."""
        native = obj.object_id.removeprefix("minecraft_mod/")
        if native.startswith("entity:"):
            # Entities can move between floors. Only a new live observation
            # may re-acquire them after restoring a semantic snapshot.
            return obj.attributes.get("minecraft_map_id") == map_id
        try:
            coordinates = native.rsplit("@", 1)[1].split(",")
            if len(coordinates) != 3:
                return False
            height = int(coordinates[1]) + 0.5
        except (IndexError, ValueError):
            return False
        return self.contains(map_id, obj.object_id, height)
