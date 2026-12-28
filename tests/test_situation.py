"""Current situation line: rebuilt from the live scene each turn, never stored in memory."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import create_area
from campaign_rpg_engine.object import Object
from campaign_rpg_engine.object_action import ObjectAction
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.situation import (
    build_current_situation,
    clear_situation_providers_for_tests,
    register_situation_provider,
    render_current_situation,
    shut_in_line,
)
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep

CAGE_RING = [(0, 0), (1, 0), (2, 0), (0, 1), (0, 2), (1, 2), (2, 2)]
DOOR = (2, 1)


@pytest.fixture(autouse=True)
def _no_providers():
    clear_situation_providers_for_tests()
    yield
    clear_situation_providers_for_tests()


def _cage_session(*, hidden_bars: bool = False) -> tuple[Session, Agent, Agent, Object]:
    """Mira in a 1-tile cage at (1, 1); Bran outside at (6, 2). The door has an action."""
    area = create_area(width=9, height=5)
    for i, pos in enumerate(CAGE_RING):
        area.add_object(
            Object(
                id=f"obj_bars_{i}",
                name="Iron bars",
                description="Rusty bars.",
                position=pos,
                blocks_movement=True,
                hidden=hidden_bars,
            )
        )
    door = Object(
        id="obj_cage_door",
        name="Cage door",
        description="A barred door.",
        position=DOOR,
        blocks_movement=True,
        actions={"unlock": ObjectAction(name="unlock", range=1, result="Open.", passive_result="")},
    )
    area.add_object(door)
    mira = Agent(id="agent_mira", name="Mira", personality="Caged.", position=(1, 1))
    bran = Agent(id="agent_bran", name="Bran", personality="Rescuer.", position=(6, 2))
    area.add_agent(mira)
    area.add_agent(bran)
    return Session(area), mira, bran, door


def test_caged_agent_gets_a_shut_in_line_naming_the_door_first():
    session, mira, _bran, _door = _cage_session()
    assert (
        shut_in_line(mira, session.area)
        == "You are shut in by the Cage door and the Iron bars; you can't walk out."
    )


def test_agent_outside_the_cage_is_not_shut_in():
    session, _mira, bran, _door = _cage_session()
    assert shut_in_line(bran, session.area) == ""


def test_line_goes_away_once_the_door_is_open():
    session, mira, _bran, door = _cage_session()
    door.blocks_movement = False
    assert shut_in_line(mira, session.area) == ""
    assert render_current_situation(mira, session.area, session) == ""


def test_open_room_with_no_blockers_is_not_shut_in():
    area = create_area(width=5, height=5)
    agent = Agent(id="agent_a", name="A", personality="", position=(2, 2))
    area.add_agent(agent)
    assert shut_in_line(agent, area) == ""


def test_hidden_blockers_are_not_named():
    session, mira, _bran, _door = _cage_session(hidden_bars=True)
    assert (
        shut_in_line(mira, session.area) == "You are shut in by the Cage door; you can't walk out."
    )


def test_movement_exception_lets_the_agent_out():
    session, mira, _bran, door = _cage_session()
    door.movement_exceptions = [mira.id]
    assert shut_in_line(mira, session.area) == ""


def test_providers_add_lines_and_a_broken_one_is_skipped():
    session, mira, bran, _door = _cage_session()
    register_situation_provider(
        "combat", lambda s, agent, area: "You are downed." if agent.id == mira.id else None
    )

    def broken(s, agent, area):
        raise RuntimeError("plugin bug")

    register_situation_provider("broken", broken)
    assert build_current_situation(mira, session.area, session) == [
        "You are shut in by the Cage door and the Iron bars; you can't walk out.",
        "You are downed.",
    ]
    assert build_current_situation(bran, session.area, session) == []


def test_prompt_shows_current_situation_between_memory_and_vision():
    session, mira, bran, _door = _cage_session()
    user = session.build_prompt_messages(mira.id).user
    assert "Current situation:\nYou are shut in by the Cage door" in user
    assert user.index("Memory:") < user.index("Current situation:") < user.index("Passive Vision:")
    assert "Current situation:" not in session.build_prompt_messages(bran.id).user


def test_current_situation_is_never_stored_in_memory():
    session, mira, _bran, door = _cage_session()
    assert "shut in" in session.build_prompt_messages(mira.id).user
    record = TurnRecord(
        turn_number=1,
        result="",
        reasoning="",
        steps=[
            TurnStep(
                kind="speak", reasoning="", target=None, content="Help!", result='You said: "Help!"'
            )
        ],
    )
    mira.memory.record_turn(record, agent_id=mira.id, agent_name=mira.name)
    door.blocks_movement = False
    user = session.build_prompt_messages(mira.id).user
    assert "Turn 1:" in user  # the turn is in memory
    assert "shut in" not in user  # the situation line is gone with the bars
