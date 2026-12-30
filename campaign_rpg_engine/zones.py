"""Zones: the tagged places someone is "at" right now (for memory lookups).

A zone is an area (always, when its id is known) or an object with tags whose
footprint covers the person's tile, such as a café table covering its chairs.
Position decides: nothing is added or removed when someone sits down or leaves.

Zone ids are ``"area:<area id>"`` and ``"object:<object id>"``. :func:`zones_at`
returns :class:`Zone` values: plain id strings that also carry the zone's name
and tags at that moment, so memory can keep a small directory of the zones it
has seen. Store them with ``str(zone)``.
"""

from __future__ import annotations

from campaign_rpg_engine.area import Area
from campaign_rpg_engine.occupancy import objects_at

AREA_ZONE_PREFIX = "area:"
OBJECT_ZONE_PREFIX = "object:"


class Zone(str):
    """A zone id (a ``str``) that also carries ``name``, ``tags`` and, for an
    area, its ``description`` (what the room looks like)."""

    name: str
    tags: tuple[str, ...]
    description: str

    def __new__(
        cls, zone_id: str, name: str = "", tags: tuple[str, ...] = (), description: str = ""
    ) -> Zone:
        zone = super().__new__(cls, zone_id)
        zone.name = name or zone_id
        zone.tags = tuple(tags)
        zone.description = description
        return zone

    def __reduce__(self):  # copy/pickle keep name, tags and description
        return (Zone, (str(self), self.name, self.tags, self.description))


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
    zones: list[Zone] = []
    if area_id:
        zones.append(
            Zone(area_zone(area_id), area_id, tuple(area.tags), area.get_area_description())
        )
    if position is not None and area.is_valid_position(position):
        for obj in objects_at(area, position):
            if obj.tags:
                zones.append(Zone(object_zone(obj.id), obj.name, tuple(obj.tags)))
    return tuple(zones)


def area_tags(area: Area) -> tuple[str, ...]:
    """Every tag in *area*: its own, its objects' and its agents', sorted."""
    tags: set[str] = set(area.tags)
    for obj in area.get_objects():
        tags.update(obj.tags)
    for agent in area.agents:
        tags.update(agent.tags)
    return tuple(sorted(tags))


def area_id_of(areas: dict[str, Area], area: Area) -> str | None:
    """The id *area* is stored under in *areas* (None when it isn't there)."""
    for area_id, candidate in areas.items():
        if candidate is area:
            return area_id
    return None
