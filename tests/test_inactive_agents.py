"""Inactive (asleep) agents: no turns, no memory, catch-up on waking."""

from campaign_rpg_engine.events.registry import (
    clear_event_listeners_for_tests,
    register_event_listener,
)
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import AGENT_INACTIVE_ERROR_CODE, Session
from campaign_rpg_engine.session_persistence import build_save_snapshot
from campaign_rpg_engine.templates.entity_templates import (
    export_agent_template,
    spawn_agent_from_template,
)


def _two_agent_session() -> tuple[Session, object, object]:
    session = Session.from_default()
    session.create_agent(name="Goblin", position=(0, 0), personality="Grumpy.")
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None
    return session, explorer, goblin


def _pending(agent) -> list:
    return list(agent.memory.module._pending)


def _emote_turn() -> AgentCompoundTurn:
    return AgentCompoundTurn(reasoning="Wave.", action="emote", target=None, verb="waves")


def test_inactive_agent_cannot_take_a_turn():
    session, explorer, _goblin = _two_agent_session()
    assert session.set_agent_inactive("Explorer").ok

    gate = session.gate_agent_turn(explorer.id)
    assert not gate.ok
    assert gate.error_code == AGENT_INACTIVE_ERROR_CODE

    result = session.run_compound_turn(_emote_turn(), agent_id=explorer.id)
    assert not result.ok
    assert result.error_code == AGENT_INACTIVE_ERROR_CODE
    assert explorer.memory.turn_count == 0
    assert session.session_turn == 0


def test_inactive_agent_records_nothing():
    session, explorer, goblin = _two_agent_session()
    session.set_agent_inactive(explorer.id)

    assert session.run_compound_turn(_emote_turn(), agent_id=goblin.id).ok
    session.emit_area_event("Thunder rolls.")
    session.emit_area_event("A whisper.", agent_ids=[explorer.id, goblin.id])

    assert _pending(explorer) == []
    assert explorer.memory.render_prompt_block(explorer, session.area) == "No memories yet."
    # Active agents are unaffected.
    assert [e.text for e in _pending(goblin)] == ["Thunder rolls.", "A whisper."]


def test_inactive_agent_is_still_seen_by_others():
    session, explorer, goblin = _two_agent_session()
    session.set_agent_inactive(explorer.id)
    assert "Explorer" in session.build_prompt(goblin.id)


def test_waking_catches_up_on_recent_events():
    session, explorer, goblin = _two_agent_session()
    session.emit_area_event("Before the nap.")
    session.set_agent_inactive(explorer.id)
    session.emit_area_event("Same turn as the nap.")  # turn 0: counted as seen
    assert session.run_compound_turn(_emote_turn(), agent_id=goblin.id).ok
    session.emit_area_event("Goblin took the key.", fact=True, about=[goblin.id])

    result = session.set_agent_inactive(explorer.id, False)
    assert result.ok
    assert "Caught up on 1 recent event." in result.message, result.message
    assert not explorer.inactive

    pending = _pending(explorer)
    assert [e.text for e in pending] == ["Before the nap.", "Goblin took the key."]
    caught_up = pending[-1]
    assert caught_up.fact is True
    assert caught_up.about == (goblin.id,)
    assert caught_up.session_turn == 1
    # The goblin's wave happened while asleep; it is not an area event, so it stays missed.
    assert not any("waves" in e.text for e in pending)

    assert session.run_compound_turn(_emote_turn(), agent_id=explorer.id).ok


def test_agent_that_started_inactive_catches_up_on_all_recent_events():
    session, explorer, _goblin = _two_agent_session()
    explorer.inactive = True  # e.g. created inactive from a template
    session.emit_area_event("One.")
    session.emit_area_event("Two.")

    session.set_agent_inactive(explorer.id, False)
    assert [e.text for e in _pending(explorer)] == ["One.", "Two."]


def test_set_agent_inactive_reports_no_change_and_unknown_agents():
    session, explorer, _goblin = _two_agent_session()
    assert "already active" in session.set_agent_inactive(explorer.id, False).message
    session.set_agent_inactive(explorer.id)
    assert "already inactive" in session.set_agent_inactive(explorer.id).message
    assert not session.set_agent_inactive("nobody").ok


def test_set_agent_inactive_emits_listener_event():
    seen: list[dict] = []
    register_event_listener(
        "agent_inactive_changed",
        lambda _session, **payload: seen.append(payload),
    )
    try:
        session, explorer, _goblin = _two_agent_session()
        session.set_agent_inactive(explorer.id)
        session.session_turn = 1
        session.emit_area_event("Missed.")
        session.set_agent_inactive(explorer.id, False)
    finally:
        clear_event_listeners_for_tests()
    assert [(p["inactive"], p["caught_up"]) for p in seen] == [(True, 0), (False, 1)]


def test_inactive_survives_save_load_snapshot_and_templates():
    session, explorer, _goblin = _two_agent_session()
    session.emit_area_event("Early.")
    session.set_agent_inactive(explorer.id)

    snap_agent = next(a for a in session.snapshot()["agents"] if a["id"] == explorer.id)
    assert snap_agent["inactive"] is True

    restored = Session.from_snapshot(build_save_snapshot(session))
    restored_explorer = restored.get_agent(explorer.id)
    assert restored_explorer.inactive is True
    assert restored_explorer.inactive_since_turn == 0
    restored.session_turn = 3
    restored.emit_area_event("Later.")
    restored.set_agent_inactive(explorer.id, False)
    # "Early." was seen while awake (same turn it fell asleep): not repeated.
    assert [e.text for e in _pending(restored_explorer)] == ["Early.", "Later."]

    template = export_agent_template(explorer)
    assert template["inactive"] is True
    created = spawn_agent_from_template(session, template, position=(2, 2))
    assert created.ok, created.message
    assert created.agent is not None and created.agent.inactive is True
