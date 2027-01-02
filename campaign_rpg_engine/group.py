"""Group actions (Dave, Jan 1 2027).

An object action with ``people`` > 1 needs several characters. The first to use
it gets ready and waits; others use the same action to join (up to
``max_people``, 0 = no limit). Once ``people`` are there, the ``rounds``
countdown starts on the shared round count, so it ends for everyone together:
it finishes on the first member's turn in its last round, and the action's
handler runs once. Handlers can ask who took part with ``group_members``
(e.g. a team roll or a contest in the RPG plugin), and ``{actor}`` in the
action's texts names them all ("Bram and Ivy").

Members are busy (``campaign_rpg_engine.busy``): held in place, they can talk
and use things within reach; the ``stop`` verb means they give up. If the
group drops below ``people`` before the end, the countdown stops and it waits
again. The group is just the characters whose ``Agent.busy`` names the same
object and action with ``group`` set, so it is saved with the game and undo
keeps it.
"""

from __future__ import annotations

from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.busy import KEEP_GOING, action_words, register_stop_verb, time_text

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.object import Object
    from campaign_rpg_engine.object_action import ObjectAction

_finishing: ContextVar[tuple[Any, ...]] = ContextVar("group_finishing", default=())


def is_group_action(action: ObjectAction) -> bool:
    return action.people > 1 or action.max_people > 1


def group_members(agent: Agent) -> list[Agent]:
    """Who took part in the group action now finishing (just *agent* otherwise)."""
    members = list(_finishing.get())
    return members or [agent]


def names_text(names: list[str]) -> str:
    """ "Bram", "Bram and Ivy", "Bram, Ivy and Holt"."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def actor_text(agent: Agent) -> str:
    """``{actor}`` in an action's texts: everyone taking part."""
    return names_text([member.name for member in group_members(agent)])


def current_round(session: Any) -> int:
    clock = getattr(session, "world_clock", None)
    return int(clock.round) if clock is not None else 1


def members_of(area: Area, object_id: str, action_name: str) -> list[Agent]:
    """Characters in *area* taking part in this group action, in joining order."""
    found = [
        agent
        for agent in area.agents
        if agent.busy
        and agent.busy.get("group")
        and agent.busy.get("object_id") == object_id
        and agent.busy.get("action") == action_name
    ]
    return sorted(found, key=lambda agent: int(agent.busy.get("joined", 0)))


def _set_start(members: list[Agent], start: int | None) -> None:
    for member in members:
        member.busy = {**member.busy, "start_round": start}


def _others(members: list[Agent], agent: Agent) -> str:
    return names_text([m.name for m in members if m.id != agent.id])


def rounds_left(busy: dict[str, Any], session: Any) -> int:
    """Rounds still to go after this one (0 = finishes this round)."""
    start = busy.get("start_round")
    if start is None:
        return int(busy.get("rounds", 1))
    end = int(start) + int(busy.get("rounds", 1)) - 1
    return max(0, end - current_round(session))


def join_group(
    agent: Agent,
    area: Area,
    obj: Object,
    action: ObjectAction,
    action_name: str,
    session: Any,
) -> ActionOutcome | None:
    """*agent* uses a group action. Returns the outcome, or None when the group is
    now complete and the action should run this turn (``rounds`` 1)."""
    words = action_words(action_name)
    members = members_of(area, obj.id, action_name)
    if action.max_people and len(members) >= action.max_people:
        return ActionOutcome(
            result=f"There's no room to {words} ({obj.name}): "
            f"{names_text([m.name for m in members])} already are.",
            nothing_happened=True,
        )
    start = members[0].busy.get("start_round") if members else None
    joined = int(getattr(session, "session_turn", 0)) * 1000 + len(members)
    register_stop_verb()
    agent.busy = {
        "object_id": obj.id,
        "action": action_name,
        "rounds": action.rounds,
        "group": True,
        "joined": joined,
        "start_round": start,
    }
    others = _others(members, agent)
    members.append(agent)
    lead = (
        f"You join {others} to {words} ({obj.name})"
        if others
        else (f"You get ready to {words} ({obj.name})")
    )
    passive_lead = (
        f"{agent.name} joins {others} to {words} ({obj.name})"
        if others
        else f"{agent.name} gets ready to {words} ({obj.name})"
    )
    if start is None and len(members) >= action.people:
        _set_start(members, current_round(session))
        if action.rounds <= 1:
            return None
        return ActionOutcome(
            result=f"{lead}; everyone's here. It takes {time_text(action.rounds, session)}.",
            passive_result=f"{passive_lead}; they start.",
        )
    if start is None:
        need = action.people - len(members)
        return ActionOutcome(
            result=f"{lead}; waiting for {need} more.",
            passive_result=f"{passive_lead} and waits for {need} more.",
        )
    left = rounds_left(agent.busy, session)
    if left <= 0:
        return None
    return ActionOutcome(
        result=f"{lead}; {time_text(left, session, more=True)} to finish.",
        passive_result=f"{passive_lead}.",
    )


def leave_group(agent: Agent, area: Area) -> str:
    """*agent* gives up. Returns the passive line for others. The countdown stops
    if the group drops below the people needed."""
    busy = agent.busy or {}
    agent.busy = None
    obj = area.get_object_by_id(str(busy.get("object_id", "")))
    action = obj.actions.get(str(busy.get("action", ""))) if obj is not None else None
    rest = members_of(area, str(busy.get("object_id", "")), str(busy.get("action", "")))
    if action is not None and rest and len(rest) < action.people:
        _set_start(rest, None)
    words = action_words(str(busy.get("action", "")))
    where = f" ({obj.name})" if obj is not None else ""
    return f"{agent.name} gives up on {words}{where}."


def finish_group(agent: Agent, area: Area, run) -> Any:
    """Run the group action once for everyone: clear their busy state and call
    *run* (which runs the action for *agent*) with ``group_members`` set."""
    busy = agent.busy or {}
    members = members_of(area, str(busy.get("object_id", "")), str(busy.get("action", "")))
    if agent not in members:
        members.append(agent)
    for member in members:
        member.busy = None
    token = _finishing.set(tuple(members))
    try:
        return run()
    finally:
        _finishing.reset(token)


def group_situation_line(session: Any, agent: Agent, area: Area, label: str) -> str:
    busy = agent.busy or {}
    members = members_of(area, str(busy.get("object_id", "")), str(busy.get("action", "")))
    others = _others(members, agent)
    with_text = f" with {others}" if others else ""
    keep = KEEP_GOING
    if busy.get("start_round") is None:
        obj = area.get_object_by_id(str(busy.get("object_id", "")))
        action = obj.actions.get(str(busy.get("action", ""))) if obj is not None else None
        need = (action.people if action is not None else 2) - len(members)
        return f"You're waiting to {label}{with_text}: {max(1, need)} more needed. {keep}"
    left = rounds_left(busy, session)
    return (
        f"You're busy: {label}{with_text}, {left} more round{'s' if left != 1 else ''} "
        f"to finish. {keep}"
    )


def group_vision_note(agent: Agent, area: Area, obj: Object, action_name: str) -> str:
    """Extra words for the action line in vision ("needs 2 people", "Bram waiting
    for 1 more, join", "full")."""
    action = obj.actions[action_name]
    members = members_of(area, obj.id, action_name)
    if agent in members:
        return "you're in"
    if not members:
        return f"needs {action.people} people" if action.people > 1 else "others can join"
    names = names_text([m.name for m in members])
    if action.max_people and len(members) >= action.max_people:
        return f"full: {names}"
    if members[0].busy.get("start_round") is None:
        need = action.people - len(members)
        return f"{names} waiting for {need} more, join"
    return f"{names} at it, join"
