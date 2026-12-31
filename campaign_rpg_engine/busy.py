"""Actions that take time (Dave, Jan 1 2027).

An object action with ``rounds`` > 1 doesn't happen at once. Using it makes the
actor **busy**: the turn it starts is round 1, each of the actor's later turns is
one more round, and the action's result lands at the end of the last round.
Each character acts once per round, so its own turns match the world clock.

While busy the character still gets a full turn every round. Saying, looking,
emoting and listening keep it going; moving, interacting or using a verb stops
it (the result doesn't happen, and the character is told). The state lives on
``Agent.busy`` and is saved with the game, so undo keeps it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

STOPPING_ACTIONS = ("interact", "verb")


def action_words(action_name: str) -> str:
    """``make_latte`` -> ``make latte``."""
    return action_name.replace("_", " ").strip()


def duration_text(rounds: int, session: Any = None) -> str:
    """ "3 rounds" or, with the world clock on, "3 rounds, about 15 minutes"."""
    text = f"{rounds} rounds"
    clock = getattr(session, "world_clock", None)
    if clock is not None and clock.enabled:
        minutes = round(rounds * clock.seconds_per_round / 60)
        if minutes >= 120 and minutes % 60 == 0:
            text += f", about {minutes // 60} hours"
        elif minutes >= 1:
            text += f", about {minutes} minute{'s' if minutes != 1 else ''}"
    return text


def start_busy(agent: Agent, object_id: str, action_name: str, rounds: int) -> None:
    agent.busy = {"object_id": object_id, "action": action_name, "rounds": rounds, "done": 1}


def busy_label(agent: Agent, area: Area | None) -> str:
    """ "make latte (Espresso Machine)" for *agent*'s action in progress."""
    busy = agent.busy or {}
    words = action_words(str(busy.get("action", "")))
    obj = area.get_object_by_id(str(busy.get("object_id", ""))) if area is not None else None
    return f"{words} ({obj.name})" if obj is not None else words


def repeats_busy(turn: AgentCompoundTurn, busy: dict[str, Any]) -> bool:
    """The same action on the same object again: carrying on, not a new start
    (live tavern test, Jan 1: models re-send the action to keep at it)."""
    return (
        turn.action == "interact"
        and (turn.target or "").strip() == str(busy.get("object_id", ""))
        and (turn.verb or "").strip() == str(busy.get("action", ""))
    )


def stops_busy(turn: AgentCompoundTurn) -> bool:
    """Moving or another real action stops a busy action (a repeat of the same
    action was already turned into "carry on" by the simulation)."""
    return bool(str(turn.move or "").strip()) or turn.action in STOPPING_ACTIONS


def busy_situation_line(session: Any, agent: Agent, area: Area) -> str | None:
    """Current-situation line while busy."""
    busy = agent.busy
    if not busy:
        return None
    if busy.get("group"):
        from campaign_rpg_engine.group import group_situation_line

        return group_situation_line(session, agent, area, busy_label(agent, area))
    left = int(busy.get("rounds", 1)) - int(busy.get("done", 1))
    return (
        f"You're busy: {busy_label(agent, area)}, {left} more round{'s' if left != 1 else ''} "
        "to finish. You can talk, look, emote or listen; moving or another action stops it."
    )
