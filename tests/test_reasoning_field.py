"""Reasoning field toggle: off leaves "reasoning" out of the reply template and schema."""

from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import build_save_snapshot, load_session_from_snapshot


def test_reasoning_field_on_by_default():
    session = Session.from_default()
    assert session.reasoning_field is True
    assert '"reasoning": "private thoughts' in session.build_prompt()
    schema = session.build_turn_response_schema()
    assert all("reasoning" in v["required"] for v in schema["anyOf"])


def test_reasoning_field_off_drops_it_from_template_and_schema():
    session = Session.from_default()
    session.reasoning_field = False
    prompt = session.build_prompt()
    assert '"reasoning"' not in prompt
    assert '"move":' in prompt and '"say":' in prompt
    schema = session.build_turn_response_schema()
    for variant in schema["anyOf"]:
        assert "reasoning" not in variant["properties"]
        assert "reasoning" not in variant["required"]
    # A reply without reasoning still parses, with blank reasoning (nothing in memory).
    turn = AgentCompoundTurn.model_validate({"say": "Hi.", "to": None, "action": "none"})
    assert turn.reasoning == ""


def test_reasoning_field_saved_with_the_game():
    session = Session.from_default()
    session.reasoning_field = False
    data = build_save_snapshot(session)
    assert data["reasoning_field"] is False
    assert load_session_from_snapshot(data).reasoning_field is False
    data.pop("reasoning_field")
    assert load_session_from_snapshot(data).reasoning_field is True  # older saves keep it on


def test_snapshot_shows_reasoning_field():
    from campaign_rpg_engine.snapshot import build_session_snapshot

    session = Session.from_default()
    session.reasoning_field = False
    assert build_session_snapshot(session)["reasoning_field"] is False
