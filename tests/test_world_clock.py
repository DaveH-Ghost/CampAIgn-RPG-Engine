"""World clock: game time, rounds by the repeat rule, GM controls, saves."""

import pytest
from campaign_rpg_engine.events.registry import (
    clear_event_listeners_for_tests,
    register_event_listener,
)
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import build_save_snapshot, load_session_from_snapshot
from campaign_rpg_engine.snapshot import build_session_snapshot
from campaign_rpg_engine.world_clock import (
    DEFAULT_SECONDS_PER_ROUND,
    WorldClock,
    clock_seconds,
    format_clock,
)


def _session() -> tuple[Session, object, object]:
    session = Session.from_default()
    session.create_agent(name="Goblin", position=(0, 0), personality="Grumpy.")
    explorer = session.get_agent("Explorer")
    goblin = session.get_agent("Goblin")
    assert explorer is not None and goblin is not None
    return session, explorer, goblin


def _wave(session: Session, agent) -> None:
    turn = AgentCompoundTurn(reasoning="Wave.", action="emote", target=None, verb="waves")
    assert session.run_compound_turn(turn, agent_id=agent.id).ok


def test_format_clock_reads_like_a_person_would_say_it():
    assert format_clock(clock_seconds(1, 8, 0)) == "Day 1, 8:00 AM (morning)"
    assert format_clock(clock_seconds(2, 0, 5)) == "Day 2, 12:05 AM (night)"
    assert format_clock(clock_seconds(2, 12, 0)) == "Day 2, 12:00 PM (afternoon)"
    assert format_clock(clock_seconds(3, 19, 40)) == "Day 3, 7:40 PM (evening)"
    assert format_clock(clock_seconds(3, 22, 0)) == "Day 3, 10:00 PM (night)"


def test_clock_is_off_by_default_and_prompts_have_no_time():
    session, explorer, _goblin = _session()
    assert not session.world_clock.enabled
    assert "It is Day" not in session.build_prompt(explorer.id)


def test_a_round_ends_when_someone_acts_again():
    session, explorer, goblin = _session()
    session.set_world_clock(enabled=True, day=1, hour=8, minute=0, seconds_per_round=300)
    ended: list[int] = []
    clear_event_listeners_for_tests()
    register_event_listener("round_ended", lambda _s, round, clock_seconds: ended.append(round))
    try:
        _wave(session, explorer)
        _wave(session, goblin)
        assert session.world_clock.round == 1
        assert session.world_clock.text() == "Day 1, 8:00 AM (morning)"
        _wave(session, explorer)  # Explorer again: round 2 starts
        assert ended == [1]
        assert session.world_clock.round == 2
        assert session.world_clock.text() == "Day 1, 8:05 AM (morning)"
    finally:
        clear_event_listeners_for_tests()


def test_the_gm_running_one_agent_still_moves_the_clock():
    session, explorer, _goblin = _session()
    session.set_world_clock(enabled=True, seconds_per_round=60)
    start = session.world_clock.seconds
    for _ in range(3):
        _wave(session, explorer)
    assert session.world_clock.seconds == start + 2 * 60


def test_inactive_agents_do_not_hold_a_round_open():
    session, explorer, goblin = _session()
    session.set_world_clock(enabled=True, seconds_per_round=60)
    session.set_agent_inactive(goblin.id)
    start = session.world_clock.seconds
    _wave(session, explorer)
    _wave(session, explorer)
    assert session.world_clock.seconds == start + 60


def test_rounds_are_counted_while_the_clock_is_off_but_time_stands_still():
    session, explorer, _goblin = _session()
    start = session.world_clock.seconds
    _wave(session, explorer)
    _wave(session, explorer)
    assert session.world_clock.round == 2
    assert session.world_clock.seconds == start


def test_the_prompt_shows_the_time_of_the_agents_own_turn():
    session, explorer, goblin = _session()
    session.set_world_clock(enabled=True, day=2, hour=9, minute=40, seconds_per_round=300)
    assert "It is Day 2, 9:40 AM (morning)." in session.build_prompt(explorer.id)
    _wave(session, explorer)
    # Goblin hasn't acted this round; Explorer's next turn starts round 2.
    assert "It is Day 2, 9:40 AM (morning)." in session.build_prompt(goblin.id)
    assert "It is Day 2, 9:45 AM (morning)." in session.build_prompt(explorer.id)


def test_gm_can_set_and_skip_the_time():
    session, _explorer, _goblin = _session()
    assert session.set_world_clock(enabled=True, day=1, hour=22, minute=30).ok
    assert session.skip_world_clock(9 * 3600).ok
    assert session.world_clock.text() == "Day 2, 7:30 AM (morning)"
    assert session.set_world_clock(hour=13).ok  # day and minute kept
    assert session.world_clock.text() == "Day 2, 1:30 PM (afternoon)"


@pytest.mark.parametrize(
    "kwargs",
    [{"hour": 24}, {"minute": 60}, {"day": 0}, {"seconds_per_round": 0}],
)
def test_bad_gm_values_change_nothing(kwargs):
    session, _explorer, _goblin = _session()
    before = session.world_clock.to_dict()
    result = session.set_world_clock(enabled=True, **kwargs)
    assert not result.ok
    assert result.error_code == "world-clock"
    assert session.world_clock.to_dict() == before


def test_skip_only_goes_forward():
    session, _explorer, _goblin = _session()
    assert not session.skip_world_clock(-60).ok


def test_clock_is_saved_and_loaded():
    session, explorer, goblin = _session()
    session.set_world_clock(enabled=True, day=3, hour=19, minute=40, seconds_per_round=120)
    _wave(session, explorer)
    loaded = load_session_from_snapshot(build_save_snapshot(session))
    assert loaded.world_clock.to_dict() == session.world_clock.to_dict()
    # The half-finished round carries over: Goblin then Explorer ends it.
    _wave(loaded, loaded.get_agent(goblin.id))
    _wave(loaded, loaded.get_agent(explorer.id))
    assert loaded.world_clock.text() == "Day 3, 7:42 PM (evening)"


def test_saves_from_before_the_clock_load_with_it_off():
    session, _explorer, _goblin = _session()
    data = build_save_snapshot(session)
    data.pop("world_clock")
    loaded = load_session_from_snapshot(data)
    assert loaded.world_clock.to_dict() == WorldClock().to_dict()
    assert loaded.world_clock.seconds_per_round == DEFAULT_SECONDS_PER_ROUND


def test_gm_snapshot_shows_the_clock():
    session, _explorer, _goblin = _session()
    session.set_world_clock(enabled=True, day=1, hour=8, minute=0)
    snap = build_session_snapshot(session)
    assert snap["world_clock"]["enabled"] is True
    assert snap["world_clock"]["text"] == "Day 1, 8:00 AM (morning)"


def test_deleted_agent_is_forgotten_by_the_round():
    session, explorer, goblin = _session()
    session.set_world_clock(enabled=True, seconds_per_round=60)
    _wave(session, goblin)
    assert session.delete_agent(goblin.id).ok
    start = session.world_clock.seconds
    _wave(session, explorer)
    assert session.world_clock.seconds == start
