"""Targets may be names as well as ids (Dave, Jan 1, 2027).

A model sometimes writes "Ceramic Ball" or "Garrick" where an id belongs. Before a
turn runs, a target that isn't an id here but matches a name (case ignored)
becomes that id. Several with the same name: the first in the area wins.
Carried items are matched by the plugin that owns them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.llm.schemas import AgentCompoundTurn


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


def resolve_target_names(area: Area, turn: AgentCompoundTurn) -> AgentCompoundTurn:
    """*turn* with a named look / target swapped for its id (unchanged when
    nothing matches, so the usual error still explains what went wrong)."""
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
    return turn.model_copy(update=update) if update else turn
