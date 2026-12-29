"""Zones: the tagged places someone is "at" right now (for memory lookups).

A zone is an area (always, when its id is known) or an object with tags whose
footprint covers the person's tile, such as a café table covering its chairs.
Position decides: nothing is added or removed when someone sits down or leaves.

Zone ids are ``"area:<area id>"`` and ``"object:<object id>"``.
"""

from __future__ import annotations

from campaign_rpg_engine.area import Area
from campaign_rpg_engine.occupancy import objects_at

AREA_ZONE_PREFIX = "area:"
OBJECT_ZONE_PREFIX = "object:"


def area_zone(area_id: str) -> str:
    return f"{AREA_ZONE_PREFIX}{area_id}"


def object_zone(object_id: str) -> str:
    return f"{OBJECT_ZONE_PREFIX}{object_id}"


def zones_at(
    area: Area,
    position: tuple[int, int] | None,
    area_id: str | None = None,
) -> tuple[str, ...]:
    """Zones at *position* in *area*: the area itself, then tagged objects there."""
    zones: list[str] = [area_zone(area_id)] if area_id else []
    if position is not None and area.is_valid_position(position):
        for obj in objects_at(area, position):
            if obj.tags:
                zones.append(object_zone(obj.id))
    return tuple(zones)


def area_id_of(areas: dict[str, Area], area: Area) -> str | None:
    """The id *area* is stored under in *areas* (None when it isn't there)."""
    for area_id, candidate in areas.items():
        if candidate is area:
            return area_id
    return None
