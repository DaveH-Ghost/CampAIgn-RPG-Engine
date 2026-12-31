"""Group actions (Dave, Jan 1 2027)."""

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.interaction_handlers import registry as handlers
from campaign_rpg_engine.llm.prompt_context import build_prompt_context
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.object_action import ObjectAction
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.situation import build_current_situation


@pytest.fixture(autouse=True)
def _no_stop_verb_after():
    from campaign_rpg_engine.turn_verbs import registry as verbs

    yield
    verbs._REGISTRY.pop("stop", None)


def _scene(people=2, rounds=3, max_people=0, handler_id=None):
    area = create_initial_area()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3')
    create_agent_from_args(area, 'name "Ivy" pdesc "A girl." desc "A girl." personality "x" at 1,3')
    ball = area.get_object_by_id("obj_ball_01")
    ball.actions["lift"] = ObjectAction(
        name="lift",
        range=1,
        result="{actor} lift the ball together.",
        passive_result="{actor} lift the ball together.",
        people=people,
        rounds=rounds,
        max_people=max_people,
        handler_id=handler_id,
    )
    session = Session(area, active_agent_id=area.get_agent().id)
    names = ("Explorer", "Pip", "Ivy")
    return session, area, [area.get_agent_by_name(n) for n in names]


def _turn(**fields) -> AgentCompoundTurn:
    return AgentCompoundTurn(**{"reasoning": "r", "action": "none", **fields})


def _lift():
    return _turn(action="interact", target="obj_ball_01", verb="lift")


def _run(session, agent, turn):
    result = session.run_compound_turn(turn, agent_id=agent.id)
    assert result.ok, result.message
    return result.message


def test_waits_for_people_then_counts_down_together():
    session, area, (explorer, pip, ivy) = _scene()
    first = _run(session, explorer, _lift())
    assert "You get ready to lift (Ceramic Ball); waiting for 1 more." in first
    lines = build_current_situation(explorer, area, session)
    assert any("You're waiting to lift (Ceramic Ball): 1 more needed." in ln for ln in lines)
    second = _run(session, pip, _lift())
    assert "You join Explorer to lift (Ceramic Ball); everyone's here. It takes 3 rounds." in second
    _run(session, ivy, _turn())
    # Round 2: both keep at it while talking.
    kept = _run(session, explorer, _turn(say="Heave!", to=[pip.id]))
    assert "You keep at it: lift (Ceramic Ball) with Pip (2 of 3 rounds)." in kept
    _run(session, pip, _turn(action="emote", verb="grunts"))
    _run(session, ivy, _turn())
    # Round 3: the first member to act finishes it for everyone.
    done = _run(session, explorer, _turn())
    assert "Explorer and Pip lift the ball together." in done
    assert explorer.busy is None and pip.busy is None


def test_one_round_group_happens_when_the_last_person_joins():
    session, area, (explorer, pip, _) = _scene(rounds=1)
    _run(session, explorer, _lift())
    done = _run(session, pip, _lift())
    assert "Explorer and Pip lift the ball together." in done
    assert explorer.busy is None and pip.busy is None


def test_giving_up_stops_the_countdown_and_full_groups_refuse():
    session, area, (explorer, pip, ivy) = _scene(max_people=2)
    _run(session, explorer, _lift())
    _run(session, pip, _lift())
    full = _run(session, ivy, _lift())
    assert "There's no room to lift (Ceramic Ball): Explorer and Pip already are." in full
    assert ivy.busy is None
    gave_up = _run(session, explorer, _turn(action="verb", verb="stop"))
    assert "You stop: lift (Ceramic Ball)." in gave_up
    assert explorer.busy is None and pip.busy["start_round"] is None
    waiting = _run(session, pip, _turn())
    assert "You're still waiting to lift (Ceramic Ball)." in waiting


def test_vision_says_who_is_waiting():
    session, area, (explorer, pip, ivy) = _scene()
    assert "needs 2 people" in build_prompt_context(ivy, area).passive_vision
    _run(session, explorer, _lift())
    assert "Explorer waiting for 1 more, join" in build_prompt_context(ivy, area).passive_vision
    assert "you're in" in build_prompt_context(explorer, area).passive_vision


def test_handlers_are_told_who_took_part():
    from campaign_rpg_engine.group import group_members

    seen = []

    def record(session, area, agent, obj, action):
        seen.append([m.name for m in group_members(agent)])

    handlers.register_interaction_handler("test_record_group", record)
    try:
        session, area, (explorer, pip, _) = _scene(rounds=1, handler_id="test_record_group")
        _run(session, explorer, _lift())
        _run(session, pip, _lift())
    finally:
        handlers._REGISTRY.pop("test_record_group", None)
    assert seen == [["Explorer", "Pip"]]


def test_group_state_is_saved():
    from campaign_rpg_engine.session_persistence import (
        build_save_snapshot,
        load_session_from_snapshot,
    )

    session, area, (explorer, pip, _) = _scene()
    _run(session, explorer, _lift())
    loaded = load_session_from_snapshot(build_save_snapshot(session))
    lift = loaded.areas[next(iter(loaded.areas))].get_object_by_id("obj_ball_01").actions["lift"]
    assert lift.people == 2
    assert loaded.get_agent(explorer.id).busy["group"] is True
