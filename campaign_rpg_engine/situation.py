"""Current situation: short lines about the agent's present state, rebuilt every turn.

Shown in the user prompt (``current_situation`` slot) under "Current situation:".
Built from the live scene each time the prompt is built and **never stored in
memory**: a line disappears as soon as it stops being true ("You are shut in by
the Iron bars and the Cage door" goes away once the door is open).

The engine adds its own lines first: the time, when the world clock is on
("It is Day 2, 9:40 AM (morning)."), and shut in (the agent can't walk out of a
small enclosed spot). Plugins add their own with :func:`register_situation_provider`
(for example "You are downed.").
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable, Iterable
from typing import TYPE_CHECKING

from campaign_rpg_engine.object import object_footprint_tiles
from campaign_rpg_engine.occupancy import NEIGHBOR_DELTAS

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.object import Object
    from campaign_rpg_engine.session import Session

logger = logging.getLogger(__name__)

CURRENT_SITUATION_HEADING = "Current situation:"

# Provider: (session, agent, area) -> one line, several lines, or nothing.
SituationProvider = Callable[["Session", "Agent", "Area"], "str | Iterable[str] | None"]

_PROVIDERS: dict[str, SituationProvider] = {}

_MAX_NAMED_BLOCKERS = 4


def register_situation_provider(name: str, provider: SituationProvider) -> None:
    """Add (or replace) a source of current-situation lines, keyed by *name*."""
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("situation provider name must not be empty")
    _PROVIDERS[cleaned] = provider


def unregister_situation_provider(name: str) -> None:
    _PROVIDERS.pop(name.strip(), None)


def list_situation_providers() -> list[str]:
    return sorted(_PROVIDERS)


def clear_situation_providers_for_tests() -> None:
    _PROVIDERS.clear()


def _blocking_tiles(area: Area, mover_id: str) -> dict[tuple[int, int], list[Object]]:
    """Tiles holding a wall or blocking object for *mover_id* (people don't count)."""
    blocked: dict[tuple[int, int], list[Object]] = {}
    for obj in area.get_objects():
        if not obj.blocks_movement or mover_id in obj.movement_exceptions:
            continue
        for tile in object_footprint_tiles(obj):
            if area.is_valid_position(tile):
                blocked.setdefault(tile, []).append(obj)
    return blocked


def _region(
    area: Area,
    start: tuple[int, int],
    blocked: dict[tuple[int, int], list[Object]],
) -> set[tuple[int, int]]:
    """Tiles reachable on foot from *start* (same step rules as movement, people ignored)."""

    def is_blocked(tile: tuple[int, int]) -> bool:
        return not area.is_valid_position(tile) or tile in blocked

    seen = {start}
    queue = deque([start])
    while queue:
        x, y = queue.popleft()
        for dx, dy in NEIGHBOR_DELTAS:
            nxt = (x + dx, y + dy)
            if nxt in seen or is_blocked(nxt):
                continue
            # No diagonal squeeze between two blocked corners (see occupancy).
            if dx and dy and is_blocked((x + dx, y)) and is_blocked((x, y + dy)):
                continue
            seen.add(nxt)
            queue.append(nxt)
    return seen


def _join_names(names: list[str]) -> str:
    named = [f"the {name}" for name in names]
    if len(named) == 1:
        return named[0]
    return ", ".join(named[:-1]) + " and " + named[-1]


def shut_in_line(agent: Agent, area: Area) -> str:
    """
    "You are shut in by the Iron bars and the Cage door; you can't walk out." or "".

    True when the agent can't walk out of its spot and that spot is smaller than
    another open part of the area (so a closed room as a whole doesn't count, but a
    cage inside it does). Hidden objects are never named.
    """
    if not area.is_valid_position(agent.position):
        return ""
    blocked = _blocking_tiles(area, agent.id)
    mine = _region(area, agent.position, blocked)

    open_tiles = {
        (x, y)
        for x in range(area.min_x, area.max_x + 1)
        for y in range(area.min_y, area.max_y + 1)
        if (x, y) not in blocked
    }
    rest = open_tiles - mine
    if not rest:
        return ""
    biggest_other = 0
    while rest:
        other = _region(area, next(iter(rest)), blocked)
        biggest_other = max(biggest_other, len(other & rest))
        rest -= other
    if len(mine) >= biggest_other:
        return ""

    border: dict[int, Object] = {}
    for x, y in mine:
        for dx, dy in NEIGHBOR_DELTAS:
            for obj in blocked.get((x + dx, y + dy), []):
                border.setdefault(id(obj), obj)
    # Things you can do something with (a door, a lever) first, then the rest.
    names: list[str] = []
    for obj in sorted(border.values(), key=lambda obj: (not obj.actions, obj.name.lower())):
        if obj.hidden or obj.name in names:
            continue
        names.append(obj.name)
    if not names:
        return "You are shut in; you can't walk out of this spot."
    return f"You are shut in by {_join_names(names[:_MAX_NAMED_BLOCKERS])}; you can't walk out."


def _as_lines(value: str | Iterable[str] | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    return [line.strip() for line in value if line and line.strip()]


def build_current_situation(
    agent: Agent,
    area: Area,
    session: Session | None = None,
) -> list[str]:
    """All current-situation lines for *agent*, engine first, then providers by name."""
    lines: list[str] = []
    if session is not None:
        from campaign_rpg_engine.world_clock import world_clock_situation_line

        lines.extend(_as_lines(world_clock_situation_line(session, agent, area)))
    from campaign_rpg_engine.busy import busy_situation_line

    lines.extend(_as_lines(busy_situation_line(session, agent, area)))
    lines.extend(_as_lines(shut_in_line(agent, area)))
    if session is not None:
        for name in sorted(_PROVIDERS):
            try:
                found = _as_lines(_PROVIDERS[name](session, agent, area))
            except Exception:
                # A broken plugin provider must not stop the turn.
                logger.exception("situation provider %r failed", name)
                continue
            for line in found:
                if line not in lines:
                    lines.append(line)
    return lines


def render_current_situation(
    agent: Agent | None,
    area: Area | None,
    session: Session | None = None,
) -> str:
    """The prompt block text ("Current situation:" plus lines), or "" when there is none."""
    if agent is None or area is None:
        return ""
    lines = build_current_situation(agent, area, session)
    if not lines:
        return ""
    return "\n".join([CURRENT_SITUATION_HEADING, *lines])
