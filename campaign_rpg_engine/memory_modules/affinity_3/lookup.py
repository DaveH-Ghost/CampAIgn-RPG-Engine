"""Affinity 3 lookup stack: a desk part for when someone asks the character to remember.

When a heard line asks to recall something (the line reader labelled it with a
tag and/or a position), the listener's next desk gets a small extra section:

    Looked up in your memory for what you were just asked, oldest first:
    - You talked with Anne about espresso.
    - You were at Table 2.
      - You served the couple at Table 2 two lattes.
    - You were at Table 1.

- the memories found by searching with the line itself (meaning search);
- the visits to places with the line's tag (``visits.py``), each with its most
  important memories;

all in one time line, so what came before and after shows without turn
numbers (the desk's recent turns number the character's own turns, memories
use game turns: showing both would mislead).

The code never picks the answer: it puts the material on the desk and the
character's own turn answers. Each lookup stays for :data:`LOOKUP_OWN_TURNS`
of the character's turns, then leaves. Plain code, no AI call (the meaning
search is one small embedding call per asked line).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence

from campaign_rpg_engine.memory_modules.affinity_3.desk import line_cost
from campaign_rpg_engine.memory_modules.affinity_3.graph import GraphMemory
from campaign_rpg_engine.memory_modules.affinity_3.line_reader import LineReading
from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry
from campaign_rpg_engine.memory_modules.affinity_3.visits import (
    Visit,
    memories_in_visit,
    ordinal,
)

LOOKUP_SHARE = 0.15
"""Most of the desk budget the lookup stack may use (it comes out of the recent
turns' room, so the desk never grows)."""
LOOKUP_OWN_TURNS = 2
"""A lookup stays on the desk for this many of the character's own turns."""
MAX_LOOKUPS = 2
"""Newest asked lines looked up at once."""
MAX_VISITS_SHOWN = 6
MEMORIES_PER_VISIT = 2
LOOKUP_SEARCH_LIMIT = 3
LOOKUP_SEARCH_MIN = 0.5
LOOKUP_SEARCH_WITHIN = 0.12
LOOKUP_HEADING = "Looked up in your memory for what you were just asked, oldest first:"


def active_readings(
    entries: Sequence[NotebookEntry], readings: Mapping[int, LineReading]
) -> list[int]:
    """Notebook indexes of the lookups still on the desk, newest first.

    A line counts from when it's heard until :data:`LOOKUP_OWN_TURNS` own turns
    have passed since then (so it's shown for the next two turns).
    """
    if not readings:
        return []
    start = 0
    seen = 0
    for entry in reversed(entries):
        if entry.source == "own_turn":
            seen += 1
            if seen == LOOKUP_OWN_TURNS:
                start = entry.index
                break
    return sorted((i for i in readings if i >= start), reverse=True)[:MAX_LOOKUPS]


def shown_visits(visits: list[Visit], order: int) -> tuple[int, list[Visit]]:
    """Which visits to show (start index, visits): all of them when few; else
    the first ones for "first/second...", around the asked one for a later
    position, and the newest for "last" or no position."""
    total = len(visits)
    if total <= MAX_VISITS_SHOWN:
        return 0, visits
    if order > 0:
        start = 0 if order <= MAX_VISITS_SHOWN else order - 1 - MAX_VISITS_SHOWN // 2
        start = max(0, min(start, total - MAX_VISITS_SHOWN))
    else:
        start = total - MAX_VISITS_SHOWN
    return start, visits[start : start + MAX_VISITS_SHOWN]


def _by_importance(memories: Iterable[GraphMemory]) -> list[GraphMemory]:
    return sorted(memories, key=lambda m: (-m.importance, m.created_turn, m.id))


def _visit_line(visit: Visit) -> str:
    again = f" ({ordinal(visit.number)} visit)" if visit.number > 1 else ""
    return f"- You were at {visit.name}{again}."


def build_lookup_lines(
    lookups: Sequence[tuple[LineReading, Sequence[str]]],
    *,
    memories: Sequence[GraphMemory],
    visits_for: Callable[[str], list[Visit]],
    on_desk: set[str],
    budget: int,
) -> tuple[list[str], tuple[str, ...]]:
    """The lookup stack's lines and the ids of the memories it shows.

    *lookups* is (reading, memory ids found by searching with the line), newest
    first. *visits_for(tag)* gives the character's visits to that tag. Memories
    already on the desk aren't repeated as search hits. Empty when nothing was
    found (no heading on its own).
    """
    by_id = {m.id: m for m in memories}
    # Time line items: (turn, rank, lines, memory ids). Rank orders a visit
    # before a memory from the turn it started.
    items: list[tuple[int, int, list[str], list[str]]] = []
    in_visits: set[str] = set()
    tags_done: set[str] = set()
    for reading, _hits in lookups:
        if not reading.tag or reading.tag in tags_done:
            continue
        tags_done.add(reading.tag)
        visits = visits_for(reading.tag)
        if not visits:
            continue
        start, part = shown_visits(visits, reading.order)
        if start:
            note = f"- ({start} earlier visits to a {reading.tag} not shown.)"
            items.append((part[0].first_turn, -1, [note], []))
        for visit in part:
            notes = _by_importance(memories_in_visit(memories, visit))[:MEMORIES_PER_VISIT]
            in_visits.update(m.id for m in notes)
            items.append(
                (
                    visit.first_turn,
                    0,
                    [_visit_line(visit), *(f"  - {m.text}" for m in notes)],
                    [m.id for m in notes],
                )
            )
        later = len(visits) - start - len(part)
        if later:
            note = f"- ({later} later visits to a {reading.tag} not shown.)"
            items.append((part[-1].last_turn, 2, [note], []))
    hit_ids: list[str] = []
    for _reading, hits in lookups:
        hit_ids.extend(h for h in hits if h not in hit_ids)
    for memory_id in hit_ids:
        memory = by_id.get(memory_id)
        if memory is None or memory_id in on_desk or memory_id in in_visits:
            continue
        turn = min(memory.turns) if memory.turns else memory.created_turn
        items.append((turn, 1, [f"- {memory.text}"], [memory_id]))
    if not items:
        return [], ()

    lines = [LOOKUP_HEADING]
    used = line_cost(LOOKUP_HEADING)
    shown: list[str] = []
    for _turn, _rank, item_lines, ids in sorted(items, key=lambda it: (it[0], it[1])):
        cost = sum(line_cost(line) for line in item_lines)
        if used + cost > budget:
            continue
        lines.extend(item_lines)
        used += cost
        shown.extend(i for i in ids if i not in shown)
    if len(lines) == 1:
        return [], ()
    return lines, tuple(shown)
