"""Sleep and wake (Dave, Jan 1 2027)."""

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.sleep import put_to_sleep
from campaign_rpg_engine.turn_verbs import registry


@pytest.fixture(autouse=True)
def _no_wake_verb_after():
    yield
    registry._REGISTRY.pop("wake", None)


def _scene():
    area = create_initial_area()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 1,2')
    session = Session(area, active_agent_id=area.get_agent().id)
    return session, area, area.get_agent(), area.get_agent_by_name("Pip")


def _turn(**fields) -> AgentCompoundTurn:
    return AgentCompoundTurn(**{"reasoning": "r", "action": "none", **fields})


def _round(session, *agents):
    for agent in agents:
        if not agent.inactive:
            session.run_compound_turn(_turn(), agent_id=agent.id)


def test_sleep_for_rounds_then_wake_by_yourself():
    session, area, explorer, pip = _scene()
    assert "wake" not in registry.list_registered_turn_verbs()
    _round(session, explorer, pip)
    assert put_to_sleep(session, pip, rounds=2) is None
    assert pip.inactive and pip.asleep == {"until_round": session.world_clock.round + 2}
    assert "wake" in registry.list_registered_turn_verbs()
    from campaign_rpg_engine.llm.prompt_context import build_prompt_context

    assert "  - wake (asleep)" in build_prompt_context(explorer, area).passive_vision
    # Only Explorer acts: each of his turns after the first ends a round.
    for _ in range(3):
        _round(session, explorer, pip)
    assert not pip.inactive and pip.asleep is None


def test_wake_verb_wakes_a_sleeper():
    session, area, explorer, pip = _scene()
    put_to_sleep(session, pip, rounds=50)
    result = session.run_compound_turn(
        _turn(action="verb", verb="wake", target="Pip"), agent_id=explorer.id
    )
    assert "You wake Pip." in result.message
    assert not pip.inactive and pip.asleep is None
    again = session.run_compound_turn(
        _turn(action="verb", verb="wake", target=pip.id), agent_id=explorer.id
    )
    assert "Pip isn't asleep." in again.message


def test_sleep_until_a_clock_time():
    session, area, explorer, pip = _scene()
    assert "clock is off" in put_to_sleep(session, pip, until_seconds=10)
    session.set_world_clock(enabled=True, day=1, hour=22)
    assert put_to_sleep(session, pip, until_seconds=session.world_clock.seconds + 9 * 3600) is None
    session.skip_world_clock(8 * 3600)
    assert pip.inactive
    session.skip_world_clock(3600)
    assert not pip.inactive


def test_sleep_is_saved_and_stops_a_busy_action():
    from campaign_rpg_engine.session_persistence import (
        build_save_snapshot,
        load_session_from_snapshot,
    )

    session, area, explorer, pip = _scene()
    pip.busy = {"object_id": "obj_ball_01", "action": "kick", "rounds": 3, "done": 1}
    put_to_sleep(session, pip, rounds=4)
    assert pip.busy is None
    registry._REGISTRY.pop("wake", None)
    again = load_session_from_snapshot(build_save_snapshot(session))
    assert again.get_agent(pip.id).asleep == pip.asleep
    assert "wake" in registry.list_registered_turn_verbs()
