"""AI replies with a broken action keep the rest of the turn (Dave, Jan 1)."""

import json

import pytest
from campaign_rpg_engine.llm.client import LLMParseError, _parse_structured_json
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session


def _reply(**fields) -> str:
    return json.dumps({"reasoning": "r", "action": "none", **fields})


def test_a_broken_action_keeps_the_say_and_says_why():
    session = Session.from_default()
    agent = session.get_active_agent()
    content = _reply(say="Aye.", to=["everyone"], action="interact", target="obj_ball_01")
    turn, _ = _parse_structured_json(AgentCompoundTurn, content, salvage=True)
    assert turn.say == "Aye." and turn.action == "none"
    assert turn.dropped_action == "Your interact didn't happen: interact requires verb"
    result = session.run_compound_turn(turn, agent_id=agent.id)
    assert 'You said to everyone: "Aye."' in result.message
    assert "(Your interact didn't happen: interact requires verb.)" in result.message


def test_other_problems_still_fail_the_reply():
    with pytest.raises(LLMParseError):
        _parse_structured_json(
            AgentCompoundTurn, _reply(move="not a place", action="nope"), salvage=True
        )


def test_only_the_last_try_salvages():
    # The first try is asked again (test_llm_reply_cap), so the model can fix it.
    with pytest.raises(LLMParseError):
        _parse_structured_json(AgentCompoundTurn, _reply(action="interact", target="obj_x"))


def test_manual_turns_still_get_the_error():
    with pytest.raises(ValueError, match="interact requires verb"):
        AgentCompoundTurn(reasoning="r", action="interact", target="obj_ball_01")
