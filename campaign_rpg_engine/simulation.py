"""
simulation.py

Compound turn execution for V0.2.5.

Pipeline per agent turn:
  optional move → optional look → optional say/shout → optional turn action
  (interact / emote / verb / listen)
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.actions import (
    do_emote,
    do_interact_phases,
    do_listen,
    do_move,
    do_speak,
)
from campaign_rpg_engine.actions.interact import explicit_move_reaches_interact
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory import StepKind, TurnRecord, TurnStep
from campaign_rpg_engine.perception import perform_look as do_look
from campaign_rpg_engine.turn_verbs.phases import (
    explicit_move_reaches_agent_range,
    run_turn_verb_phases,
    verb_turn_has_pathing,
)
from campaign_rpg_engine.turn_verbs.registry import (
    get_turn_verb_registration,
    resolve_verb_path_range,
)

if TYPE_CHECKING:
    from campaign_rpg_engine.session import Session


def next_turn_number_for_agent(agent: Agent) -> int:
    """Return the next per-agent sequential turn number for TurnRecord."""
    return agent.memory.turn_count + 1


def _composite_result(steps: list[TurnStep]) -> str:
    if not steps:
        return "You took no actions this turn."
    return "\n".join(step.result for step in steps)


def _make_step(
    kind: StepKind,
    reasoning: str,
    outcome: ActionOutcome,
    *,
    target: str | None = None,
    content: str | None = None,
) -> TurnStep:
    return TurnStep(
        kind=kind,
        reasoning=reasoning,
        target=target,
        content=content,
        result=outcome.result,
        passive_result=outcome.passive_result,
        passive_witness_exclude_agent_ids=outcome.passive_witness_exclude_agent_ids,
        fact=outcome.fact,
        about=tuple(outcome.about),
        speech=outcome.speech,
    )


def execute_nav_phase(
    agent: Agent,
    area: Area,
    turn: AgentCompoundTurn,
    *,
    session: Session | None = None,
    trigger_fired: set[tuple[str, str, str]] | None = None,
) -> list[TurnStep]:
    """Run optional move from compound turn. Commits position changes."""
    if verb_turn_has_pathing(turn):
        # Auto-pathing inside the verb usually owns movement. Honor an explicit
        # move when it would already put the agent in verb range this turn.
        if not turn.move:
            return []
        verb_id = (turn.verb or "").strip()
        reg = get_turn_verb_registration(verb_id)
        if reg is None or reg.path_target_from_turn is None:
            return []
        target_id = (reg.path_target_from_turn(turn) or "").strip()
        action_range = resolve_verb_path_range(session, agent, area, turn, reg)
        if (
            not target_id
            or action_range is None
            or not explicit_move_reaches_agent_range(
                agent,
                area,
                move=turn.move,
                target_id=target_id,
                action_range=action_range,
            )
        ):
            return []
    elif not turn.move:
        return []
    elif turn.action == "interact":
        # Auto-pathing inside interact usually owns movement. Honor an explicit
        # move when it would already put the agent in interact range this turn
        # (important for intentional positioning).
        if (
            not turn.target
            or not turn.verb
            or not explicit_move_reaches_interact(
                agent,
                area,
                move=turn.move,
                target_id=str(turn.target).strip(),
                action_name=str(turn.verb).strip(),
            )
        ):
            return []

    if not turn.move:
        return []

    outcome = do_move(
        agent,
        area,
        turn.move,
        session=session,
        trigger_fired=trigger_fired,
    )
    if session is not None:
        area_id = session.agent_area.get(agent.id)
        session._emit_event("agent_moved", agent=agent, area_id=area_id)
    return [
        _make_step(
            "move",
            turn.reasoning,
            outcome,
            target=turn.move,
        )
    ]


def _busy_carry_on(agent: Agent, turn: AgentCompoundTurn) -> AgentCompoundTurn:
    """While busy, repeating the action (or a move to its object) means carrying
    on: drop them from *turn* so they don't run again."""
    from campaign_rpg_engine.busy import repeats_busy

    busy = agent.busy
    if not busy:
        return turn
    update: dict[str, object] = {}
    if repeats_busy(turn, busy):
        update.update(action="none", target=None, verb=None)
    if str(turn.move or "").strip() == str(busy.get("object_id", "")):
        update["move"] = None
    return turn.model_copy(update=update) if update else turn


def _busy_phase(agent: Agent, area: Area, turn: AgentCompoundTurn, session=None):
    """A busy character's turn (``campaign_rpg_engine.busy``): moving or another
    action stops the action in progress; otherwise it counts one more round and,
    on the last one, the action runs for real. Returns the steps that go before
    this turn's action and a function giving the steps that go after it."""
    from campaign_rpg_engine.busy import busy_label, stops_busy

    busy = agent.busy

    def nothing(_session, _source_area_id) -> list[TurnStep]:
        return []

    if not busy:
        return [], nothing
    label = busy_label(agent, area)
    if busy.get("group"):
        return _group_busy_phase(agent, area, turn, session, label)
    if stops_busy(turn):
        agent.busy = None
        stopped = ActionOutcome(result=f"(You stopped: {label}; it isn't done.)", passive_result="")
        return [_make_step("verb", turn.reasoning, stopped)], nothing
    done = int(busy.get("done", 1)) + 1
    rounds = int(busy.get("rounds", 1))
    if done < rounds:
        agent.busy = {**busy, "done": done}
        going = ActionOutcome(
            result=f"You keep at it: {label} ({done} of {rounds} rounds).", passive_result=""
        )
        return [], lambda _s, _a: [_make_step("verb", turn.reasoning, going)]

    def finish(session, source_area_id) -> list[TurnStep]:
        agent.busy = None
        phases = do_interact_phases(
            agent,
            area,
            str(busy.get("object_id", "")),
            str(busy.get("action", "")),
            session=session,
            source_area_id=source_area_id,
            finish_busy=True,
        )
        return [
            _make_step(
                "interact",
                turn.reasoning,
                phases.outcome,
                target=str(busy.get("object_id", "")),
                content=str(busy.get("action", "")),
            )
        ]

    return [], finish


def _group_busy_phase(agent: Agent, area: Area, turn: AgentCompoundTurn, session, label: str):
    """A group action member's turn (``campaign_rpg_engine.group``)."""
    from campaign_rpg_engine.busy import stops_busy
    from campaign_rpg_engine.group import (
        finish_group,
        leave_group,
        members_of,
        names_text,
        rounds_left,
    )

    busy = agent.busy or {}

    def nothing(_session, _source_area_id) -> list[TurnStep]:
        return []

    def say(text: str):
        line = ActionOutcome(result=text, passive_result="")
        return lambda _s, _a: [_make_step("verb", turn.reasoning, line)]

    if stops_busy(turn):
        passive = leave_group(agent, area)
        gave_up = ActionOutcome(result=f"(You gave up: {label}.)", passive_result=passive)
        return [_make_step("verb", turn.reasoning, gave_up)], nothing
    object_id, action_name = str(busy.get("object_id", "")), str(busy.get("action", ""))
    others = names_text(
        [m.name for m in members_of(area, object_id, action_name) if m.id != agent.id]
    )
    with_text = f" with {others}" if others else ""
    if busy.get("start_round") is None:
        return [], say(f"You're still waiting to {label}{with_text}.")
    left = rounds_left(busy, session)
    if left > 0:
        rounds = int(busy.get("rounds", 1))
        return [], say(f"You keep at it: {label}{with_text} ({rounds - left} of {rounds} rounds).")

    def finish(session_, source_area_id) -> list[TurnStep]:
        phases = finish_group(
            agent,
            area,
            lambda: do_interact_phases(
                agent,
                area,
                object_id,
                action_name,
                session=session_,
                source_area_id=source_area_id,
                finish_busy=True,
            ),
        )
        return [
            _make_step(
                "interact", turn.reasoning, phases.outcome, target=object_id, content=action_name
            )
        ]

    return [], finish


def execute_action_phase(
    agent: Agent,
    area: Area,
    turn: AgentCompoundTurn,
    *,
    session: Session | None = None,
    source_area_id: str | None = None,
    trigger_fired: set[tuple[str, str, str]] | None = None,
) -> list[TurnStep]:
    """Run optional look and turn action from compound turn."""
    steps: list[TurnStep] = []

    if turn.look:
        outcome = do_look(agent, area, turn.look)
        steps.append(
            _make_step(
                "look",
                turn.reasoning,
                outcome,
                target=turn.look,
            )
        )

    speech_state = session.speech if session is not None else None
    if speech_state is not None:
        # A new turn ends the agent's listening and their "is talking" state.
        speech_state.start_turn(agent.id)

    say = str(turn.say or "").strip()
    shout = str(turn.shout or "").strip()
    if say or shout:
        # One speech per turn: a say wins over a shout sent with it.
        outcome = do_speak(
            agent,
            area,
            say or shout,
            to=turn.to,
            shout=not say,
            tone=turn.tone,
        )
        if say and shout:
            outcome = replace(
                outcome,
                result=outcome.result
                + " (Only one of say or shout per turn: the shout was dropped.)",
            )
        if speech_state is not None and outcome.speech is not None and not outcome.speech.shout:
            speech_state.talking[agent.id] = outcome.speech
            speech_state.refresh_attention(agent.id, outcome.speech.to_ids)
        steps.append(
            _make_step(
                "speak",
                turn.reasoning,
                outcome,
                target=",".join(outcome.speech.to_ids) if outcome.speech else None,
                content=say or shout,
            )
        )

    if turn.action == "interact":
        phases = do_interact_phases(
            agent,
            area,
            turn.target or "",
            turn.verb or "",
            session=session,
            source_area_id=source_area_id,
            trigger_fired=trigger_fired,
        )
        if phases.path_move is not None:
            steps.append(
                _make_step(
                    "move",
                    turn.reasoning,
                    phases.path_move,
                    target=turn.target,
                )
            )
        steps.append(
            _make_step(
                "interact",
                turn.reasoning,
                phases.outcome,
                target=turn.target,
                content=turn.verb,
            )
        )
    elif turn.action == "emote":
        outcome = do_emote(
            agent,
            area,
            turn.target or "",
            turn.verb or "",
        )
        steps.append(
            _make_step(
                "emote",
                turn.reasoning,
                outcome,
                target=turn.target,
                content=turn.verb,
            )
        )
    elif turn.action == "listen":
        outcome = do_listen(agent, area, turn.target or "", speech_state)
        steps.append(
            _make_step(
                "listen",
                turn.reasoning,
                outcome,
                target=turn.target,
            )
        )
    elif turn.action == "verb":
        phases = run_turn_verb_phases(
            session,
            agent,
            area,
            turn,
            trigger_fired=trigger_fired,
        )
        if phases.path_move is not None:
            steps.append(
                _make_step(
                    "move",
                    turn.reasoning,
                    phases.path_move,
                    target=turn.target,
                )
            )
        verb_result = phases.outcome
        if isinstance(verb_result, str):
            outcome = ActionOutcome(result=verb_result, passive_result="")
        else:
            outcome = verb_result
        steps.append(
            _make_step(
                "verb",
                turn.reasoning,
                outcome,
                target=turn.target,
                content=turn.verb,
            )
        )

    if turn.dropped_action:
        # The AI's action was broken; the rest of the turn ran (Dave, Jan 1).
        # Only the character is told (no passive result, so nobody sees it).
        steps.append(
            _make_step(
                "verb",
                turn.reasoning,
                ActionOutcome(result=f"({turn.dropped_action}.)", passive_result=""),
            )
        )

    return steps


def _pick_passive_from_steps(steps: list[TurnStep]) -> str:
    """Priority: interact > verb > emote > listen > speak > look > move."""
    interact_passive = ""
    listen_passive = ""
    verb_passive = ""
    emote_passive = ""
    speak_passive = ""
    look_passive = ""
    move_passive = ""

    for step in steps:
        if not step.passive_result:
            continue
        if step.kind == "interact":
            interact_passive = step.passive_result
        elif step.kind == "verb":
            verb_passive = step.passive_result
        elif step.kind == "emote":
            emote_passive = step.passive_result
        elif step.kind == "listen":
            listen_passive = step.passive_result
        elif step.kind == "speak":
            speak_passive = step.passive_result
        elif step.kind == "look":
            look_passive = step.passive_result
        elif step.kind == "move":
            move_passive = step.passive_result

    return (
        interact_passive
        or verb_passive
        or emote_passive
        or listen_passive
        or speak_passive
        or look_passive
        or move_passive
    )


def finalize_turn_record(
    turn: AgentCompoundTurn,
    nav_steps: list[TurnStep],
    action_steps: list[TurnStep],
    turn_number: int,
) -> TurnRecord:
    """Assemble a TurnRecord from completed sub-phases."""
    steps = nav_steps + action_steps
    return TurnRecord(
        turn_number=turn_number,
        steps=steps,
        result=_composite_result(steps),
        reasoning=turn.reasoning,
    )


def commit_turn_record(
    agent: Agent,
    record: TurnRecord,
    turn: AgentCompoundTurn,
    area: Area,
    *,
    session_turn: int | None = None,
    session: Session | None = None,
) -> TurnRecord:
    """Apply passive_result, memory, and last_action side effects."""
    passive = _pick_passive_from_steps(record.steps)
    if passive:
        agent.passive_result = passive

    # Prefer the agent's current area: transfer_agent / move_area may have moved
    # them mid-turn, leaving the turn-start ``area`` stale for nearby/witnesses.
    commit_area = area
    if session is not None:
        commit_area = session.get_area_for_agent(agent)

    from campaign_rpg_engine.zones import area_id_of, zones_at

    commit_area_id = area_id_of(session.areas, commit_area) if session is not None else None
    agent.memory.record_turn(
        record,
        agent_id=agent.id,
        agent_name=agent.name,
        nearby_agents=tuple(
            (other.id, other.name) for other in commit_area.agents if other.id != agent.id
        ),
        personality=agent.personality,
        appearance=agent.passive_description,
        other_agents=tuple(
            (other.name, other.passive_description)
            for other in commit_area.agents
            if other.id != agent.id
        ),
        session_turn=session_turn,
        zones=zones_at(commit_area, agent.position, commit_area_id),
    )

    witness_session = session_turn if session_turn is not None else record.turn_number
    from campaign_rpg_engine.observations import broadcast_actor_turn, broadcast_arrival

    departure = session.pop_departure(agent.id) if session is not None else None
    # Relative coordinate mode: no grid positions in what others remember.
    show_position = session is None or not session.uses_relative_coordinates()
    if commit_area is not area:
        # They left during the turn (door, trap): the room they left saw the
        # turn; the room they reached sees them arrive.
        broadcast_actor_turn(
            area,
            agent,
            session_turn=witness_session,
            steps=record.steps,
            departed_from=departure[1] if departure else agent.position,
            area_id=departure[0] if departure else area_id_of(session.areas, area),
            speech_state=session.speech,
            show_position=show_position,
        )
        broadcast_arrival(
            commit_area,
            agent,
            session_turn=witness_session,
            area_id=commit_area_id,
            show_position=show_position,
        )
    else:
        broadcast_actor_turn(
            commit_area,
            agent,
            session_turn=witness_session,
            steps=record.steps,
            area_id=commit_area_id,
            speech_state=session.speech if session is not None else None,
            show_position=show_position,
        )

    agent.last_action = record.steps[-1].kind if record.steps else None
    if session is not None:
        session._emit_event(
            "turn_committed",
            agent=agent,
            area=commit_area,
            record=record,
            turn=turn,
        )
    return record


def run_compound_turn(
    agent: Agent,
    area: Area,
    turn: AgentCompoundTurn,
    turn_number: int,
    *,
    nav_steps: list[TurnStep] | None = None,
    session_turn: int | None = None,
    session: Session | None = None,
    source_area_id: str | None = None,
) -> TurnRecord:
    """
    Run a compound agent turn: move, then look/action.

    Pass ``nav_steps`` when navigation was already executed (e.g. debug step-nav).
    """
    from campaign_rpg_engine.triggers import (
        hold_trigger_lines,
        release_trigger_lines,
        take_trigger_results,
    )

    def add_trigger_results(steps: list[TurnStep]) -> None:
        # A trigger fired while walking: its result joins the step that walked.
        results = take_trigger_results(agent.id)
        if results and steps:
            steps[-1].result = "\n".join([steps[-1].result, *results]).strip()

    from campaign_rpg_engine.target_names import resolve_target_names

    # A target written as a name ("Ceramic Ball") becomes its id (Dave, Jan 1).
    turn = resolve_target_names(area, turn, session=session, agent=agent)
    turn = _busy_carry_on(agent, turn)
    if session is not None:
        hold_trigger_lines(agent.id)
    try:
        if nav_steps is None:
            trigger_fired: set[tuple[str, str, str]] = set()
            nav_steps = execute_nav_phase(
                agent,
                area,
                turn,
                session=session,
                trigger_fired=trigger_fired,
            )
        else:
            trigger_fired = set()
        add_trigger_results(nav_steps)

        busy_before, busy_after = _busy_phase(agent, area, turn, session)
        action_steps = execute_action_phase(
            agent,
            area,
            turn,
            session=session,
            source_area_id=source_area_id,
            trigger_fired=trigger_fired,
        )
        action_steps = busy_before + action_steps + busy_after(session, source_area_id)
        add_trigger_results(action_steps)

        record = finalize_turn_record(turn, nav_steps, action_steps, turn_number)
        return commit_turn_record(
            agent, record, turn, area, session_turn=session_turn, session=session
        )
    finally:
        if session is not None:
            release_trigger_lines(session, agent.id)


# Checklist name alias
step_agent_turn = run_compound_turn
