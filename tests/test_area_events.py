"""Area-wide GM/narrator events (V0.3.2a)."""

from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_event import DEFAULT_MAX_RECENT_AREA_EVENTS
from campaign_rpg_engine.perception import build_passive_vision
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.snapshot import DEFAULT_AREA_ID


def test_emit_area_event_not_in_passive_vision():
    session = Session.from_default()
    agent = session.get_active_agent()

    result = session.emit_area_event("Thunder rumbles overhead.")
    assert result.ok

    vision = build_passive_vision(agent, session.area)
    assert "Thunder rumbles overhead." not in vision
    assert "Recent events:" not in vision


def test_emit_area_event_does_not_increment_session_turn():
    session = Session.from_default()
    assert session.session_turn == 0

    session.emit_area_event("A bell tolls.")
    assert session.session_turn == 0


def test_emit_area_event_ingests_memory_for_all_agents():
    session = Session.from_default()
    session.create_agent(
        name="Goblin",
        position=(0, 0),
        personality="Grumpy.",
    )
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None

    session.emit_area_event("The lights flicker.")

    for agent in (explorer, goblin):
        memory_text = agent.memory.render_prompt_block(agent, session.area)
        assert "The lights flicker." in memory_text


def test_emit_area_event_via_session_api():
    session = Session.from_default()
    result = session.emit_area_event("Wind howls through the room.")
    assert result.ok
    assert "Wind howls" in result.message

    snap = session.snapshot()
    assert snap["areas"][DEFAULT_AREA_ID]["recent_events"] == [
        {"session_turn": 0, "text": "Wind howls through the room."}
    ]


def test_emit_area_event_empty_text_fails():
    session = Session.from_default()
    result = session.emit_area_event("   ")
    assert not result.ok


def test_recent_events_ring_buffer():
    session = Session.from_default()
    for i in range(DEFAULT_MAX_RECENT_AREA_EVENTS + 2):
        session.emit_area_event(f"Event {i}.")

    texts = [event.text for event in session.area.recent_events]
    assert len(texts) == DEFAULT_MAX_RECENT_AREA_EVENTS
    assert texts[0] == "Event 2."
    assert texts[-1] == "Event 6."


def test_snapshot_includes_recent_events():
    session = Session.from_default()
    session.emit_area_event("A door slams shut.")

    snap = session.snapshot()
    assert snap["areas"][DEFAULT_AREA_ID]["recent_events"] == [
        {"session_turn": 0, "text": "A door slams shut."}
    ]


def test_multi_agent_passive_vision_omits_area_events():
    area = create_initial_area()
    session = Session(area)
    session.create_agent(
        name="Goblin",
        position=(0, 0),
        personality="Grumpy.",
    )
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None

    session.emit_area_event("Rain taps the roof.")

    assert "Rain taps the roof." not in build_passive_vision(explorer, area)
    assert "Rain taps the roof." not in build_passive_vision(goblin, area)


def test_emit_area_event_targeted_agent():
    session = Session.from_default()
    session.create_agent(
        name="Goblin",
        position=(0, 0),
        personality="Grumpy.",
    )
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None

    result = session.emit_area_event(
        "A whisper only you hear.",
        agent_ids=["Goblin"],
    )
    assert result.ok
    assert "Goblin" in result.message

    assert "A whisper only you hear." in goblin.memory.render_prompt_block(goblin, session.area)
    assert "A whisper only you hear." not in explorer.memory.render_prompt_block(
        explorer, session.area
    )
    assert session.area.recent_events == []


def test_emit_area_event_targeted_by_id():
    session = Session.from_default()
    session.create_agent(
        name="Goblin",
        position=(0, 0),
        personality="Grumpy.",
    )
    goblin = session.get_agent("Goblin")
    assert goblin is not None

    result = session.emit_area_event(
        "Private note.",
        agent_ids=[goblin.id],
    )
    assert result.ok
    assert "Private note." in goblin.memory.render_prompt_block(goblin, session.area)


def test_emit_area_event_unknown_agent_fails():
    session = Session.from_default()
    result = session.emit_area_event("Hello.", agent_ids=["agent_missing"])
    assert not result.ok
    assert "not found" in result.message


def test_emit_area_event_empty_agent_ids_broadcasts_all():
    session = Session.from_default()
    session.create_agent(
        name="Goblin",
        position=(0, 0),
        personality="Grumpy.",
    )
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None

    result = session.emit_area_event("Everyone hears this.", agent_ids=[])
    assert result.ok

    for agent in (explorer, goblin):
        assert "Everyone hears this." in agent.memory.render_prompt_block(agent, session.area)
    assert len(session.area.recent_events) == 1


def test_emit_area_event_fires_session_event():
    from campaign_rpg_engine.events.registry import (
        clear_event_listeners_for_tests,
        register_event_listener,
    )

    clear_event_listeners_for_tests()
    seen: list[dict] = []

    def on_area_event(session, **payload):
        del session
        seen.append(payload)

    register_event_listener("area_event", on_area_event, plugin_id="test_area_event")
    try:
        session = Session.from_default()
        result = session.emit_area_event("A horn sounds.")
        assert result.ok
        assert len(seen) == 1
        assert seen[0]["text"] == "A horn sounds."
        assert seen[0]["broadcast"] is True
    finally:
        clear_event_listeners_for_tests()


def _two_agent_session() -> tuple[Session, object, object]:
    session = Session.from_default()
    session.create_agent(name="Goblin", position=(0, 0), personality="Grumpy.")
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None
    return session, explorer, goblin


def _pending_events(agent) -> list:
    return list(agent.memory.module._pending)


def test_area_event_fact_and_about_reach_witnessed_event():
    session, explorer, goblin = _two_agent_session()
    result = session.emit_area_event(
        "Goblin downed Explorer.", fact=True, about=["Goblin", explorer.id]
    )
    assert result.ok
    for agent in (explorer, goblin):
        (event,) = _pending_events(agent)
        assert event.fact is True
        assert event.about == (goblin.id, explorer.id)
    (record,) = session.area.recent_events
    assert record.fact is True
    assert record.about == (goblin.id, explorer.id)


def test_area_event_defaults_have_no_fact_or_about():
    session, explorer, _goblin = _two_agent_session()
    session.emit_area_event("Rain falls.")
    (event,) = _pending_events(explorer)
    assert event.fact is False
    assert event.about == ()
    snap = session.snapshot()
    assert snap["areas"][DEFAULT_AREA_ID]["recent_events"] == [
        {"session_turn": 0, "text": "Rain falls."}
    ]


def test_area_event_fact_on_targeted_event():
    session, explorer, goblin = _two_agent_session()
    result = session.emit_area_event("You took the key.", agent_ids=["Goblin"], fact=True)
    assert result.ok
    (event,) = _pending_events(goblin)
    assert event.fact is True
    assert _pending_events(explorer) == []


def test_area_event_unknown_about_agent_fails():
    session, explorer, _goblin = _two_agent_session()
    result = session.emit_area_event("Hello.", about=["agent_missing"])
    assert not result.ok
    assert _pending_events(explorer) == []
    assert session.area.recent_events == []


def test_area_event_fact_text_renders_like_any_area_event():
    """Old memory modules ignore the extras: the text shows up exactly as before."""
    session, explorer, _goblin = _two_agent_session()
    session.emit_area_event("The door opens.", fact=True, about=[explorer.id])
    assert "The door opens." in explorer.memory.render_prompt_block(explorer, session.area)


def test_area_event_fact_and_about_survive_save_and_load():
    from campaign_rpg_engine.session_persistence import build_save_snapshot

    session, explorer, goblin = _two_agent_session()
    session.emit_area_event("Goblin took the key.", fact=True, about=[goblin.id])
    restored = Session.from_snapshot(build_save_snapshot(session))

    (record,) = restored.area.recent_events
    assert record.fact is True
    assert record.about == (goblin.id,)
    restored_explorer = restored.get_agent(explorer.id)
    (event,) = _pending_events(restored_explorer)
    assert event.fact is True
    assert event.about == (goblin.id,)
    snap = restored.snapshot()
    assert snap["areas"][DEFAULT_AREA_ID]["recent_events"] == [
        {"session_turn": 0, "text": "Goblin took the key.", "fact": True, "about": [goblin.id]}
    ]


def test_area_event_listener_gets_fact_and_about():
    from campaign_rpg_engine import clear_event_listeners_for_tests, register_event_listener

    session, explorer, _goblin = _two_agent_session()
    seen = []
    register_event_listener(
        "area_event", lambda s, **payload: seen.append(payload), plugin_id="test_fact_about"
    )
    try:
        session.emit_area_event("Boom.", fact=True, about=[explorer.id])
    finally:
        clear_event_listeners_for_tests()
    assert seen[0]["fact"] is True
    assert seen[0]["about"] == [explorer.id]
