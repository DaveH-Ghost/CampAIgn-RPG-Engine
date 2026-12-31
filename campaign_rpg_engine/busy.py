"""Actions that take time (Dave, Jan 1 2027).

An object action with ``rounds`` > 1 doesn't happen at once. Using it makes the
actor **busy**: the turn it starts is round 1, each of the actor's later turns is
one more round, and the action's result lands at the end of the last round.
Each character acts once per round, so its own turns match the world clock.

While busy the character still gets a full turn every round and is held in
place: it can talk, look, emote, listen and use anything within reach (sip a
drink while the latte brews), but moving, reaching for something out of range
and starting a *different* timed action are refused with a note. Repeating the
same action just carries on (models re-send it). To quit early it uses the
``stop`` verb (registered the first time anyone is busy, so other games' prompts
don't change); a handler can also call ``stop_busy``. The state lives on
``Agent.busy`` and is saved with the game, so undo keeps it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from campaign_rpg_engine.action_outcome import ActionOutcome

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

STOP_VERB = "stop"
KEEP_GOING = (
    "You can't walk away, but you can talk and use things within reach; "
    'to quit early: "action": "verb", "verb": "stop".'
)


def action_words(action_name: str) -> str:
    """``make_latte`` -> ``make latte``."""
    return action_name.replace("_", " ").strip()


def time_text(rounds: int, session: Any = None, *, more: bool = False) -> str:
    """How long *rounds* take, for lines that go into memory (Dave, Jan 1: memories
    keep game time; rounds are for the moment, in Current Situation). "about 15
    minutes" with the world clock on, else "3 rounds"; *more*: "about 15 more minutes"."""
    extra = "more " if more else ""
    clock = getattr(session, "world_clock", None)
    if clock is None or not clock.enabled:
        return f"{rounds} {extra}round{'s' if rounds != 1 else ''}"
    minutes = round(rounds * clock.seconds_per_round / 60)
    if minutes >= 120 and minutes % 60 == 0:
        return f"about {minutes // 60} {extra}hours"
    if minutes < 1:
        return "under a minute"
    return f"about {minutes} {extra}minute{'s' if minutes != 1 else ''}"


def progress_text(done: int, rounds: int, session: Any = None) -> str:
    """ "2 of 3 rounds", or "about 5 minutes left" with the clock on."""
    clock = getattr(session, "world_clock", None)
    if clock is None or not clock.enabled:
        return f"{done} of {rounds} rounds"
    return f"{time_text(rounds - done, session)} left"


def start_busy(agent: Agent, object_id: str, action_name: str, rounds: int) -> None:
    agent.busy = {"object_id": object_id, "action": action_name, "rounds": rounds, "done": 1}
    register_stop_verb()


def stop_busy(agent: Agent, area: Area | None) -> ActionOutcome | None:
    """End *agent*'s timed action early (it doesn't happen). Returns what the
    agent and onlookers are told, or None when it wasn't busy."""
    busy = agent.busy
    if not busy:
        return None
    label = busy_label(agent, area)
    if busy.get("group") and area is not None:
        from campaign_rpg_engine.group import leave_group

        return ActionOutcome(result=f"You stop: {label}.", passive_result=leave_group(agent, area))
    agent.busy = None
    words = action_words(str(busy.get("action", "")))
    return ActionOutcome(
        result=f"You stop: {label}; it isn't done.",
        passive_result=f"{agent.name} stops {words} before it's done.",
    )


def _stop_executor(session: Any, agent: Agent, area: Any, turn: Any) -> ActionOutcome | str:
    del session, turn
    out = stop_busy(agent, area)
    return out if out is not None else "You aren't busy with anything."


def register_stop_verb() -> None:
    """Add the ``stop`` verb the first time anyone is busy (or a save with a busy
    character loads). Registering again is harmless."""
    from campaign_rpg_engine.turn_verbs.registry import register_turn_verb

    register_turn_verb(
        STOP_VERB,
        _stop_executor,
        description="Quit the timed action you're busy with (it won't finish)",
    )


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


def held_in_place(
    agent: Agent, area: Area, turn: AgentCompoundTurn, session: Any = None
) -> tuple[AgentCompoundTurn, list[str]]:
    """While busy: carry on when the same action is repeated, and refuse what a
    busy character can't do (walk away, reach out of range, start a different
    timed action). Returns the turn without those parts and the notes for the
    character."""
    busy = agent.busy
    if not busy:
        return turn, []
    label = busy_label(agent, area)
    object_id = str(busy.get("object_id", ""))
    update: dict[str, Any] = {}
    notes: list[str] = []
    move = str(turn.move or "").strip()
    if move and move != object_id:
        notes.append(f"(You're busy: {label}, so you stay put. To leave, stop it first.)")
    if move:
        update["move"] = None
    no_action = {"action": "none", "target": None, "verb": None}
    if repeats_busy(turn, busy):
        update.update(no_action)
    elif turn.action == "interact":
        problem = _interact_problem(agent, area, turn, label)
        if problem:
            notes.append(problem)
            update.update(no_action)
    elif turn.action == "verb" and (turn.verb or "").strip() != STOP_VERB:
        problem = _verb_problem(agent, area, turn, session, label)
        if problem:
            notes.append(problem)
            update.update(no_action)
    return (turn.model_copy(update=update) if update else turn), notes


def _interact_problem(agent: Agent, area: Area, turn: AgentCompoundTurn, label: str) -> str | None:
    from campaign_rpg_engine.group import is_group_action
    from campaign_rpg_engine.object import chebyshev_distance_to_object

    obj = area.get_object_by_id((turn.target or "").strip())
    action = obj.actions.get((turn.verb or "").strip()) if obj is not None else None
    if obj is None or action is None:
        return None  # the normal error says what's wrong
    if action.rounds > 1 or is_group_action(action):
        return f"(You're already busy: {label}. Stop it first to start something else.)"
    if chebyshev_distance_to_object(agent.position, obj) > action.range:
        return f"({obj.name} is out of reach, and you're busy: {label}.)"
    return None


def _verb_problem(
    agent: Agent, area: Area, turn: AgentCompoundTurn, session: Any, label: str
) -> str | None:
    """A verb that would walk the character over (untie, wake) is refused when
    its target is out of reach."""
    from campaign_rpg_engine.grid import chebyshev_distance
    from campaign_rpg_engine.object import chebyshev_distance_to_object
    from campaign_rpg_engine.turn_verbs.registry import (
        get_turn_verb_registration,
        resolve_verb_path_range,
    )

    reg = get_turn_verb_registration((turn.verb or "").strip())
    if reg is None or reg.path_target_from_turn is None:
        return None
    target_id = reg.path_target_from_turn(turn)
    reach = resolve_verb_path_range(session, agent, area, turn, reg)
    if not target_id or reach is None:
        return None
    other = area.get_agent_by_id(target_id) if hasattr(area, "get_agent_by_id") else None
    if other is None:
        other = next((a for a in area.agents if a.id == target_id), None)
    if other is not None:
        far, name = chebyshev_distance(agent.position, other.position) > reach, other.name
    else:
        obj = area.get_object_by_id(target_id)
        if obj is None:
            return None
        far, name = chebyshev_distance_to_object(agent.position, obj) > reach, obj.name
    return f"({name} is out of reach, and you're busy: {label}.)" if far else None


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
        f"to finish. {KEEP_GOING}"
    )
