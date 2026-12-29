"""Affinity 3 visits: the tagged places a character has been, in time order.

A **visit** is an unbroken stretch at one zone (an area, or a tagged object such
as a café table). It ends only when the character goes to *another* zone with
the same tag: leaving Table 1 for the kitchen doesn't end the Table 1 visit,
sitting down at Table 2 does. Coming back to Table 1 later is a new visit.

Only the character's own zones count (``NotebookEntry.zones``): watching
someone at a table is not being there. Visits are worked out from the
notebook when needed; nothing extra is saved.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from campaign_rpg_engine.memory_modules.affinity_3.graph import GraphMemory
from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry


@dataclass(frozen=True)
class ZoneInfo:
    """What a zone was called and tagged when the character last saw it."""

    name: str
    tags: tuple[str, ...] = ()

    def export_state(self) -> dict[str, object]:
        return {"name": self.name, "tags": list(self.tags)}

    @classmethod
    def from_state(cls, data: Mapping[str, object]) -> ZoneInfo:
        tags = data.get("tags") or ()
        return cls(name=str(data.get("name") or ""), tags=tuple(str(t) for t in tags))  # type: ignore[union-attr]


@dataclass(frozen=True)
class Visit:
    zone: str
    """Zone id (``area:<id>`` or ``object:<id>``)."""
    name: str
    first_turn: int
    last_turn: int
    """Last session turn the character was actually in the zone during this visit."""
    number: int
    """1 for the first visit to this zone, 2 for coming back, ..."""


def zones_with_tag(directory: Mapping[str, ZoneInfo], tag: str) -> set[str]:
    wanted = tag.strip().lower()
    return {zone for zone, info in directory.items() if wanted in info.tags}


def build_visits(
    entries: Iterable[NotebookEntry],
    tag: str,
    directory: Mapping[str, ZoneInfo],
) -> list[Visit]:
    """Visits to zones tagged *tag*, oldest first (tags as in *directory*)."""
    tagged = zones_with_tag(directory, tag)
    if not tagged:
        return []
    visits: list[Visit] = []
    counts: dict[str, int] = {}
    current: str | None = None
    first = last = 0
    for entry in entries:
        here = [zone for zone in entry.zones if zone in tagged]
        if not here:
            continue  # elsewhere (kitchen, or nothing saved): the visit goes on
        if current in here:
            last = entry.session_turn
            continue
        if current is not None:
            visits.append(_visit(current, first, last, counts, directory))
        current, first, last = here[0], entry.session_turn, entry.session_turn
    if current is not None:
        visits.append(_visit(current, first, last, counts, directory))
    return visits


def _visit(
    zone: str, first: int, last: int, counts: dict[str, int], directory: Mapping[str, ZoneInfo]
) -> Visit:
    counts[zone] = counts.get(zone, 0) + 1
    info = directory.get(zone)
    return Visit(zone, info.name if info else zone, first, last, counts[zone])


def memories_in_visit(memories: Iterable[GraphMemory], visit: Visit) -> list[GraphMemory]:
    """Memories linked to the visit's zone from turns during the visit."""
    return [
        m
        for m in memories
        if visit.zone in m.zones and any(visit.first_turn <= t <= visit.last_turn for t in m.turns)
    ]


def people_in_visit(entries: Iterable[NotebookEntry], visit: Visit) -> list[str]:
    """Names of the others seen acting in the visit's zone during the visit, in
    the order first seen (from witnessed lines; the GM's narration doesn't count)."""
    from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID

    names: list[str] = []
    for entry in entries:
        if entry.session_turn > visit.last_turn:
            break
        event = entry.event
        if (
            event is None
            or entry.session_turn < visit.first_turn
            or visit.zone not in entry.actor_zones
            or event.actor_id == AREA_EVENT_ACTOR_ID
        ):
            continue
        name = (event.actor_name or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def turns_label(turns: Iterable[int]) -> str:
    """``turn 5`` or ``turns 5-9`` (empty when there are none)."""
    ordered = sorted(int(t) for t in turns)
    if not ordered:
        return ""
    first, last = ordered[0], ordered[-1]
    return f"turn {first}" if first == last else f"turns {first}-{last}"


def visit_line(visit: Visit) -> str:
    """``- Table 4, turns 15-18 (2nd visit)``."""
    again = f" ({ordinal(visit.number)} visit)" if visit.number > 1 else ""
    return f"- {visit.name}, {turns_label((visit.first_turn, visit.last_turn))}{again}"


def format_visits(visits: list[Visit], tag: str) -> str:
    """Plain lines for the desk, e.g. ``- Table 4, turns 15-18 (2nd visit)``."""
    if not visits:
        return ""
    return "\n".join([f"Your visits ({tag}), oldest first:", *(visit_line(v) for v in visits)])


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
