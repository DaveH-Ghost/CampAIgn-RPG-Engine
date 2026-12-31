"""Actions that take time (Dave, Jan 1 2027)."""

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.situation import build_current_situation


@pytest.fixture(autouse=True)
def _no_stop_verb_after():
    from campaign_rpg_engine.turn_verbs import registry as verbs

    yield
    verbs._REGISTRY.pop("stop", None)


def _scene(rounds: int = 3):
    area = create_initial_area()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3')
    ball = area.get_object_by_id("obj_ball_01")
    ball.actions["kick"].rounds = rounds
    session = Session(area, active_agent_id=area.get_agent().id)
    return session, area, area.get_agent(), area.get_agent_by_name("Pip")


def _turn(**fields) -> AgentCompoundTurn:
    return AgentCompoundTurn(**{"reasoning": "r", "action": "none", **fields})


def _kick():
    return _turn(action="interact", target="obj_ball_01", verb="kick")


def _memory(session, agent_id):
    agent = session.get_agent(agent_id)
    return agent.memory.render_prompt_block(agent, session.get_area_for_agent(agent))


def test_a_timed_action_lands_on_its_last_round():
    session, area, explorer, pip = _scene(rounds=3)
    first = session.run_compound_turn(_kick(), agent_id=explorer.id)
    assert "You start to kick (Ceramic Ball); it takes 3 rounds." in first.message
    assert explorer.busy == {"object_id": "obj_ball_01", "action": "kick", "rounds": 3, "done": 1}
    assert "Explorer starts to kick (Ceramic Ball)." in _memory(session, pip.id)
    lines = build_current_situation(explorer, area, session)
    assert any("You're busy: kick (Ceramic Ball), 2 more rounds" in line for line in lines)
    # Talking keeps it going.
    second = session.run_compound_turn(_turn(say="Almost.", to=[pip.id]), agent_id=explorer.id)
    assert "You keep at it: kick (Ceramic Ball) (2 of 3 rounds)." in second.message
    third = session.run_compound_turn(_turn(action="emote", verb="grinned"), agent_id=explorer.id)
    assert "kick" in third.message.lower() and "keep at it" not in third.message
    assert explorer.busy is None


def test_held_in_place_but_can_use_things_in_reach():
    from campaign_rpg_engine.object_action import ObjectAction

    session, area, explorer, pip = _scene(rounds=5)
    ball = area.get_object_by_id("obj_ball_01")
    ball.actions["spin"] = ObjectAction(name="spin", range=1, result="It spins.", passive_result="")
    ball.actions["polish"] = ObjectAction(
        name="polish", range=1, result="Shiny.", passive_result="", rounds=2
    )
    sign = area.get_object_by_id("obj_sign_01")
    sign.actions["read"] = ObjectAction(name="read", range=0, result="Words.", passive_result="")
    session.run_compound_turn(_kick(), agent_id=explorer.id)
    start = explorer.position
    # Walking away is refused; the action keeps going.
    moved = session.run_compound_turn(_turn(move="obj_sign_01"), agent_id=explorer.id)
    assert "so you stay put. To leave, stop it first." in moved.message
    assert explorer.position == start and explorer.busy["done"] == 2
    # Out of reach and a different timed action are refused too.
    session.run_compound_turn(_turn(), agent_id=pip.id)
    far = session.run_compound_turn(
        _turn(action="interact", target="obj_sign_01", verb="read"), agent_id=explorer.id
    )
    assert "Wooden Sign is out of reach" in far.message
    other = session.run_compound_turn(
        _turn(action="interact", target="obj_ball_01", verb="polish"), agent_id=explorer.id
    )
    assert "You're already busy: kick (Ceramic Ball). Stop it first" in other.message
    # Something within reach is fine, and it still finishes.
    spun = session.run_compound_turn(
        _turn(action="interact", target="obj_ball_01", verb="spin"), agent_id=explorer.id
    )
    # Round 5 of 5: the spin happens and the kick lands in the same turn.
    assert "It spins." in spun.message and "kick" in spun.message.lower()
    assert explorer.busy is None


def test_the_stop_verb_quits_early():
    session, area, explorer, pip = _scene(rounds=3)
    session.run_compound_turn(_kick(), agent_id=explorer.id)
    stopped = session.run_compound_turn(_turn(action="verb", verb="stop"), agent_id=explorer.id)
    assert "You stop: kick (Ceramic Ball); it isn't done." in stopped.message
    assert explorer.busy is None
    assert "Explorer stops kick before it's done." in _memory(session, pip.id)
    again = session.run_compound_turn(_turn(action="verb", verb="stop"), agent_id=explorer.id)
    assert "You aren't busy with anything." in again.message


def test_one_round_actions_are_unchanged_and_vision_shows_rounds():
    session, area, explorer, _ = _scene(rounds=1)
    result = session.run_compound_turn(_kick(), agent_id=explorer.id)
    assert "start to" not in result.message and explorer.busy is None
    area.get_object_by_id("obj_ball_01").actions["kick"].rounds = 4
    from campaign_rpg_engine.llm.prompt_context import build_prompt_context

    ctx = build_prompt_context(explorer, area)
    assert "kick (" in ctx.passive_vision and "4 rounds)" in ctx.passive_vision


def test_busy_and_rounds_are_saved():
    from campaign_rpg_engine.session_persistence import (
        build_save_snapshot,
        load_session_from_snapshot,
    )

    session, area, explorer, _ = _scene(rounds=3)
    session.run_compound_turn(_kick(), agent_id=explorer.id)
    again = load_session_from_snapshot(build_save_snapshot(session))
    agent = again.get_agent(explorer.id)
    assert agent.busy["done"] == 1
    assert again.find_object("obj_ball_01")[1].actions["kick"].rounds == 3


def test_repeating_the_action_carries_on_instead_of_restarting():
    # Live tavern, Jan 1: models re-send the action (and a move to the object)
    # to keep at it; that mustn't restart the clock.
    session, area, explorer, _ = _scene(rounds=3)
    session.run_compound_turn(_kick(), agent_id=explorer.id)
    again = _turn(move="obj_ball_01", action="interact", target="obj_ball_01", verb="kick")
    second = session.run_compound_turn(again, agent_id=explorer.id)
    assert "You keep at it: kick (Ceramic Ball) (2 of 3 rounds)." in second.message
    assert "start to" not in second.message
    session.run_compound_turn(_kick(), agent_id=explorer.id)
    assert explorer.busy is None


def test_with_the_clock_on_results_say_time_and_the_situation_keeps_rounds():
    # Dave, Jan 1: result lines go into memory, so they carry game time; the
    # Current Situation line is for the moment, so it keeps counting rounds.
    session, area, explorer, pip = _scene(rounds=3)
    session.set_world_clock(enabled=True, seconds_per_round=300)
    first = session.run_compound_turn(_kick(), agent_id=explorer.id)
    assert "You start to kick (Ceramic Ball); it takes about 15 minutes." in first.message
    lines = build_current_situation(explorer, area, session)
    assert any("You're busy: kick (Ceramic Ball), 2 more rounds" in line for line in lines)
    second = session.run_compound_turn(_turn(say="Almost.", to=[pip.id]), agent_id=explorer.id)
    assert "You keep at it: kick (Ceramic Ball) (about 5 minutes left)." in second.message
