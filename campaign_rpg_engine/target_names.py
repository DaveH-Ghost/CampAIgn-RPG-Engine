"""Targets may be names as well as ids (Dave, Jan 1, 2027).

A model sometimes writes "Ceramic Ball" or "Garrick" where an id belongs. Before a
turn runs, a target that isn't an id here but matches a name (case ignored)
becomes that id. Several with the same name: the first in the area wins.
Carried items are matched by the plugin that owns them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

TargetResolver = Callable[[Any, "Agent", "Area", "AgentCompoundTurn"], "str | None"]
"""``(session, agent, area, turn) -> new target or None``: a plugin's own names
(carried items, "<person> <item>" for give)."""

_RESOLVERS: list[TargetResolver] = []


def register_target_resolver(resolver: TargetResolver) -> None:
    """Let a plugin swap names it owns for ids; runs after the area names, only
    when they didn't match. Registering the same function twice is a no-op."""
    if resolver not in _RESOLVERS:
        _RESOLVERS.append(resolver)


def _id_for_name(area: Area, name: str, *, agents_first: bool) -> str | None:
    key = name.strip().lower()
    if not key:
        return None
    agents = [(a.id, a.name) for a in area.agents]
    objects = [(o.id, o.name) for o in area.get_objects()]
    ordered = (agents + objects) if agents_first else (objects + agents)
    if any(entity_id.lower() == key for entity_id, _ in ordered):
        return None  # already an id
    for entity_id, entity_name in ordered:
        if str(entity_name or "").strip().lower() == key:
            return entity_id
    return None


def resolve_target_names(
    area: Area,
    turn: AgentCompoundTurn,
    *,
    session: Any = None,
    agent: Agent | None = None,
) -> AgentCompoundTurn:
    """*turn* with a named look / target swapped for its id (unchanged when
    nothing matches, so the usual error still explains what went wrong).
    Plugin resolvers (:func:`register_target_resolver`) get the rest when a
    *session* and *agent* are given."""
    from campaign_rpg_engine.speech import is_everyone_target

    update: dict[str, str] = {}
    if turn.look:
        found = _id_for_name(area, turn.look, agents_first=False)
        if found:
            update["look"] = found
    target = (turn.target or "").strip()
    if target and not is_everyone_target(target) and turn.action in ("interact", "listen", "verb"):
        found = _id_for_name(area, target, agents_first=turn.action != "interact")
        if found:
            update["target"] = found
        elif session is not None and agent is not None:
            for resolver in _RESOLVERS:
                found = resolver(session, agent, area, turn)
                if found and found != target:
                    update["target"] = found
                    break
    return turn.model_copy(update=update) if update else turn
