"""Declarative object interaction definitions for V0.2 / V0.6.1."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

ActionKind = Literal["interact", "trigger"]


def migrate_legacy_effects_to_handler(
    effects: list[dict[str, Any]],
) -> tuple[str | None, dict[str, str]]:
    """Convert v3 ``effects`` array to handler fields (first effect only)."""
    if not effects:
        return None, {}
    first = effects[0]
    handler_id = str(first.get("name", "")).strip() or None
    params = {str(k): str(v) for k, v in dict(first.get("params", {})).items()}
    return handler_id, params


@dataclass
class ObjectAction:
    """One named interaction or trigger on an object."""

    name: str
    range: int
    result: str
    passive_result: str
    handler_id: str | None = None
    handler_params: dict[str, str] = field(default_factory=dict)
    kind: ActionKind = "interact"
    """``interact`` — LLM compound-turn action; ``trigger`` — engine path step."""

    halt_movement: bool = False
    """When ``kind`` is ``trigger``, stop the mover on the firing tile."""

    delete_after_trigger: bool = True
    """When ``kind`` is ``trigger``, remove the object after it fires."""

    trigger_exceptions: list[str] = field(default_factory=list)
    """Agent ids that do not fire this trigger."""

    enabled: bool = True
    """When False, the action is hidden from vision and cannot be used or fire."""

    rounds: int = 1
    """
    How many rounds an ``interact`` takes (Dave, Jan 1 2027). 1 = happens on the
    turn it's used (every action before timed actions). 2+ = the actor is busy
    for the following turns and the result lands at the end of the last round;
    moving or another action stops it (``campaign_rpg_engine.busy``).
    """

    people: int = 1
    """
    People needed before it starts (Dave, Jan 1 2027). 2+ makes it a group action
    (``campaign_rpg_engine.group``): the first to use it waits, others join, and
    the ``rounds`` countdown starts once enough people are there.
    """

    max_people: int = 0
    """Most people who can join a group action (0 = no limit)."""

    fact: bool = False
    """
    The passive line is an engine fact (e.g. "Bran unlocks the cage door").

    Witnesses' memories get it with the fact mark, about the actor. Applies to
    the action's own passive text (interact) and to trigger area events.
    """
