"""Fact mark on action outcomes and object actions (item taken, door opened)."""

from __future__ import annotations

from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.actions.move import move as do_move
from campaign_rpg_engine.area import Area, GridBounds
from campaign_rpg_engine.area_edit import create_object_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory_modules.serialization import (
    deserialize_turn_step,
    serialize_turn_step,
)
from campaign_rpg_engine.object import Object
from campaign_rpg_engine.object_action import ObjectAction
from campaign_rpg_engine.observations import broadcast_actor_turn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import build_save_snapshot
from campaign_rpg_engine.simulation import _make_step
from campaign_rpg_engine.snapshot import DEFAULT_AREA_ID
from campaign_rpg_engine.turn_record import TurnStep


def _session() -> tuple[Session, object, object]:
    session = Session.from_default()
    session.create_agent(name="Goblin", position=(2, 2), personality="Watches.")
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    explorer.position = (1, 1)
    return session, explorer, goblin


def _kick(session, explorer):
    return session.run_compound_turn(
        AgentCompoundTurn(reasoning="Kick.", action="interact", target="obj_ball_01", verb="kick"),
        agent_id=explorer.id,
    )


def _witnessed(agent) -> list:
    return list(agent.memory.module._pending)


def test_object_action_marked_as_fact_reaches_witnesses():
    session, explorer, goblin = _session()
    session.area.get_object_by_id("obj_ball_01").actions["kick"].fact = True

    result = _kick(session, explorer)
    assert result.ok, result.message
    (step,) = [s for s in result.record.steps if s.kind != "move"]
    assert step.fact is True
    assert step.about == (explorer.id,)

    (event,) = _witnessed(goblin)
    assert event.fact is True
    assert event.about == (explorer.id,)


def test_object_action_without_fact_is_unchanged():
    session, explorer, goblin = _session()
    assert _kick(session, explorer).ok
    (event,) = _witnessed(goblin)
    assert event.fact is False
    assert event.about == ()


def test_outcome_fact_and_about_go_into_the_step_and_witnesses():
    session, explorer, goblin = _session()
    outcome = ActionOutcome(
        result="You take the key from Goblin.",
        passive_result="Explorer takes the key from Goblin.",
        fact=True,
        about=(explorer.id, goblin.id),
    )
    step = _make_step("verb", "Take.", outcome, target=goblin.id)
    assert (step.fact, step.about) == (True, (explorer.id, goblin.id))

    broadcast_actor_turn(session.area, explorer, session_turn=1, steps=[step])
    (event,) = _witnessed(goblin)
    assert event.fact is True
    assert event.about == (explorer.id, goblin.id)


def test_emote_is_never_a_fact():
    session, explorer, goblin = _session()
    step = TurnStep(
        kind="emote",
        reasoning="",
        target=None,
        content=None,
        result="[emote] Explorer waves.",
        passive_result="[emote] Explorer waves.",
        fact=True,
    )
    broadcast_actor_turn(session.area, explorer, session_turn=1, steps=[step])
    (event,) = _witnessed(goblin)
    assert event.fact is False


def test_turn_step_fact_survives_memory_serialization():
    step = TurnStep(
        kind="interact",
        reasoning="r",
        target="obj_door",
        content=None,
        result="You unlock the door.",
        passive_result="Bran unlocks the door.",
        fact=True,
        about=("agent_bran",),
    )
    data = serialize_turn_step(step)
    assert data["fact"] is True and data["about"] == ["agent_bran"]
    assert deserialize_turn_step(data) == step

    plain = TurnStep(kind="look", reasoning="", target=None, content=None, result="x")
    assert "fact" not in serialize_turn_step(plain)
    assert "about" not in serialize_turn_step(plain)


def test_trigger_marked_as_fact_sends_a_fact_area_event():
    session = Session.from_default()
    agent = session.get_active_agent()
    agent.position = (0, 0)
    agent.move_speed = 4
    session.area.add_object(
        Object(
            id="obj_gate_01",
            name="Gate plate",
            description="",
            position=(2, 0),
            passive_description="",
            blocks_movement=False,
            hidden=True,
            actions={
                "open": ObjectAction(
                    name="open",
                    range=0,
                    result="(trigger)",
                    passive_result="{actor} steps on the plate and the gate opens.",
                    kind="trigger",
                    fact=True,
                )
            },
        )
    )
    do_move(agent, area=session.area, target="4,0", session=session, trigger_fired=set())
    (record,) = session.area.recent_events
    assert record.fact is True
    assert record.about == (agent.id,)


def test_action_fact_survives_save_snapshot_and_cli():
    session, _explorer, _goblin = _session()
    ball = session.area.get_object_by_id("obj_ball_01")
    ball.actions["kick"].fact = True

    snap_ball = next(
        o for o in session.snapshot()["areas"][DEFAULT_AREA_ID]["objects"] if o["id"] == ball.id
    )
    assert snap_ball["actions_detail"]["kick"]["fact"] is True

    restored = Session.from_snapshot(build_save_snapshot(session))
    assert restored.area.get_object_by_id(ball.id).actions["kick"].fact is True

    area = Area(bounds=GridBounds(0, 0, 5, 5))
    obj, msg = create_object_from_args(
        area,
        'name "Cage door" pdesc "A door." at 1,1 '
        'action unlock range 1 fact yes result "You unlock it." passive "{actor} unlocks it."',
    )
    assert obj is not None, msg
    assert obj.actions["unlock"].fact is True
