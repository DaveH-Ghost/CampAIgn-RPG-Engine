"""Affinity 3, Step 1: module registered, append-only notebook, save/load/undo."""

from __future__ import annotations

import dataclasses
import json

import pytest
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.registry import (
    builtin_module_ids,
    create_module,
    create_module_from_state,
    format_memory_module_label,
)
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import (
    build_save_snapshot,
    load_session_from_snapshot,
)
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep


def _session() -> tuple[Session, object, object]:
    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Bran", position=(2, 0), memory_module="affinity_3")
    mira = session.get_agent("Mira")
    bran = session.get_agent("Bran")
    assert mira is not None and bran is not None
    return session, mira, bran


def _wave(verb: str = "waves") -> AgentCompoundTurn:
    return AgentCompoundTurn(reasoning="Say hello.", action="emote", target=None, verb=verb)


def _speak(n: int, text: str = "Hello.") -> TurnRecord:
    step = TurnStep(
        kind="speak", reasoning="", target=None, content=text, result=f"You say: {text}"
    )
    return TurnRecord(turn_number=n, steps=[step], result=f"You say: {text}", reasoning="Talk.")


def _module(agent) -> Affinity3Module:
    module = agent.memory.module
    assert isinstance(module, Affinity3Module)
    return module


# ----------------------------------------------------------------------
# Registration
# ----------------------------------------------------------------------


def test_affinity_3_is_registered():
    assert "affinity_3" in builtin_module_ids()
    module = create_module("affinity_3")
    assert isinstance(module, Affinity3Module)
    assert module.desk_budget == 2500
    assert create_module("affinity_3", desk_budget=2500).desk_budget == 2500
    assert format_memory_module_label(module) == "memory=affinity_3 desk=2500 writer_every=10"


def test_desk_budget_is_checked():
    with pytest.raises(ValueError, match="desk_budget"):
        create_module("affinity_3", desk_budget=10)
    with pytest.raises(ValueError, match="only valid with memory affinity_3"):
        create_module("recent_turns", desk_budget=4000)
    with pytest.raises(ValueError, match="memory-budget"):
        create_module("affinity_3", char_budget=3000)


# ----------------------------------------------------------------------
# Notebook: own turns, witnessed actions, area events
# ----------------------------------------------------------------------


def test_notebook_logs_turns_actions_and_area_events_with_session_turns():
    session, mira, bran = _session()
    session.emit_area_event("The cave is dark.")  # session turn 0
    assert session.run_compound_turn(_wave(), agent_id=mira.id).ok  # session turn 1
    session.emit_area_event("Goblin 3 downed Bran.", fact=True, about=[bran.id])

    entries = _module(mira).notebook.entries
    assert [e.source for e in entries] == ["area_event", "own_turn", "area_event"]
    assert [e.session_turn for e in entries] == [0, 1, 1]
    assert entries[1].record is not None and entries[1].record.turn_number == 1
    assert not entries[0].fact and entries[0].about == ()
    assert entries[2].fact and entries[2].about == (bran.id,)
    assert entries[2].text == "Goblin 3 downed Bran."

    # Bran saw Mira wave (witnessed action) between the two area events.
    bran_entries = _module(bran).notebook.entries
    assert [e.source for e in bran_entries] == ["area_event", "witnessed", "area_event"]
    witnessed = bran_entries[1]
    assert witnessed.session_turn == 1
    assert witnessed.event is not None and witnessed.event.actor_id == mira.id


def test_own_turn_without_session_turn_uses_last_stamp():
    module = Affinity3Module()
    event = WitnessedEvent(7, "a1", "Kai", "Kai waves.", (0, 0))
    module.record_observation(event, MemoryObserveContext(observer_id="me"))
    module.record_turn(_speak(1), MemoryRecordContext(agent_id="me", turn_number=1))
    assert [e.session_turn for e in module.notebook.entries] == [7, 7]
    assert module.total_turns == 1


def test_notebook_is_append_only():
    module = Affinity3Module()
    record = _speak(1, "First.")
    module.record_turn(record, MemoryRecordContext(agent_id="me", turn_number=1, session_turn=1))
    before = module.notebook.export_state()

    # The caller changing its own record afterwards doesn't touch the notebook.
    record.result = "Changed!"
    record.steps[0].result = "Changed!"
    assert module.notebook.export_state() == before

    # Entries can't be edited, and the list handed out is a copy.
    entry = module.notebook.entries[0]
    with pytest.raises(dataclasses.FrozenInstanceError):
        entry.session_turn = 99  # type: ignore[misc]
    assert isinstance(module.notebook.entries, tuple)
    assert not hasattr(module.notebook, "remove")

    # More entries only add to the end: the old ones are byte-identical.
    for n in range(2, 40):
        module.record_turn(_speak(n), MemoryRecordContext("me", n, session_turn=n))
    after = module.notebook.export_state()
    assert after[: len(before)] == before
    assert len(after) == 39


# ----------------------------------------------------------------------
# Save, load and undo
# ----------------------------------------------------------------------


def test_export_restore_round_trip():
    session, mira, _bran = _session()
    session.emit_area_event("A bell rings.", fact=True, about=[mira.id])
    for _ in range(3):
        assert session.run_compound_turn(_wave(), agent_id=mira.id).ok

    module = _module(mira)
    state = module.export_state()
    json.dumps(state)  # save files are JSON

    copy = create_module_from_state("affinity_3", state)
    assert copy.export_state() == state
    assert copy.render_recent() == module.render_recent()
    assert copy.total_turns == module.total_turns == 3
    assert copy.notebook.entries[0].fact


def test_undo_restores_the_state_from_before_the_turn():
    session, mira, bran = _session()
    assert session.run_compound_turn(_wave(), agent_id=mira.id).ok
    before = _module(mira).export_state()
    before_render = session.build_prompt(mira.id)

    assert session.run_compound_turn(_wave("nods"), agent_id=bran.id).ok
    assert session.run_compound_turn(_wave("bows"), agent_id=mira.id).ok
    session.emit_area_event("Thunder.")
    assert _module(mira).export_state() != before

    _module(mira).restore_state(before)
    assert _module(mira).export_state() == before
    assert _module(mira).total_turns == 1
    assert "bows" not in _module(mira).render_recent()
    # The memory part of the prompt is back to what it was.
    assert _module(mira).render_recent() in before_render


def test_session_save_and_load_keep_the_notebook():
    session, mira, _bran = _session()
    session.emit_area_event("The gate opens.", fact=True)
    assert session.run_compound_turn(_wave(), agent_id=mira.id).ok

    snapshot = build_save_snapshot(session)
    loaded = load_session_from_snapshot(json.loads(json.dumps(snapshot)))
    loaded_mira = loaded.get_agent("Mira")
    assert loaded_mira is not None
    assert _module(loaded_mira).export_state() == _module(mira).export_state()
    assert loaded.build_prompt(loaded_mira.id) == session.build_prompt(mira.id)


def test_restore_accepts_minimal_state():
    module = Affinity3Module()
    module.restore_state({})
    assert module.total_turns == 0
    assert module.render_recent() == ""


# ----------------------------------------------------------------------
# Inactive characters
# ----------------------------------------------------------------------


def test_inactive_character_records_nothing():
    session, mira, bran = _session()
    assert session.set_agent_inactive(mira.id).ok
    assert session.run_compound_turn(_wave(), agent_id=bran.id).ok
    session.emit_area_event("Thunder.")
    session.emit_area_event("A whisper.", agent_ids=[mira.id])
    assert not session.run_compound_turn(_wave(), agent_id=mira.id).ok

    assert len(_module(mira).notebook) == 0
    assert _module(mira).total_turns == 0
    assert len(_module(bran).notebook) == 2  # own turn + thunder


# ----------------------------------------------------------------------
# Recent turns on the desk
# ----------------------------------------------------------------------


def test_recent_turns_stay_within_budget_and_trim_in_batches():
    module = Affinity3Module(desk_budget=500)  # recent part: 200 tokens
    starts: list[int] = []
    for n in range(1, 80):
        module.record_turn(
            _speak(n, "A fairly long line of talk about the weather and the road. " * 2),
            MemoryRecordContext("me", n, session_turn=n),
        )
        starts.append(module._recent_start)
        assert estimate_prompt_tokens(module.render_recent()) <= module.recent_budget

    # The cut point only moves forward, and stays put for several turns in a row.
    assert starts == sorted(starts)
    moves = sum(1 for a, b in zip(starts, starts[1:]) if a != b)
    assert 0 < moves < len(starts) // 2
    # Old turns leave the desk but stay in the notebook.
    assert len(module.notebook) == 79
    assert "Turn 79:" in module.render_recent()
    assert "Turn 1:" not in module.render_recent()


def test_a_single_huge_turn_is_cut_to_fit():
    module = Affinity3Module(desk_budget=500)
    module.record_turn(_speak(1, "word " * 2000), MemoryRecordContext("me", 1, session_turn=1))
    assert estimate_prompt_tokens(module.render_recent()) <= module.recent_budget


# ----------------------------------------------------------------------
# The player secret
# ----------------------------------------------------------------------


def test_memory_never_learns_who_the_player_is():
    assert "is_player" not in {f.name for f in dataclasses.fields(MemoryRecordContext)}
    assert "is_player" not in {f.name for f in dataclasses.fields(MemoryObserveContext)}

    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Hero", position=(2, 0), memory_module="affinity_3", is_player=True)
    mira = session.get_agent("Mira")
    hero = session.get_agent("Hero")
    assert mira is not None and hero is not None and hero.is_player
    assert session.run_compound_turn(_wave(), agent_id=hero.id).ok
    assert session.run_compound_turn(_wave(), agent_id=mira.id).ok
    session.emit_area_event("Hero opened the gate.", fact=True, about=[hero.id])

    for agent in (mira, hero):
        state = json.dumps(_module(agent).export_state()).lower()
        assert "player" not in state
        assert "player" not in _module(agent).render_recent().lower()


def test_create_agent_affinity_3_flags():
    from campaign_rpg_engine.area import create_initial_area
    from campaign_rpg_engine.area_edit import create_agent_from_args

    area = create_initial_area()
    agent, msg = create_agent_from_args(
        area,
        'name "Sage" personality "x" memory affinity_3 memory-desk-budget 4000 '
        "memory-writer-interval 6 memory-writer-trigger 2000 at 0,0",
    )
    assert agent is not None, msg
    module = agent.memory.module
    assert module.module_id == "affinity_3"
    assert (module.desk_budget, module.writer_interval, module.writer_trigger_tokens) == (
        4000,
        6,
        2000,
    )
    assert "desk=4000" in msg

    bad, msg = create_agent_from_args(
        area, 'name "X" personality "x" memory affinity_2 memory-desk-budget 4000 at 1,1'
    )
    assert bad is None and "only valid with memory affinity_3" in msg
    low, msg = create_agent_from_args(
        area, 'name "Y" personality "x" memory affinity_3 memory-desk-budget 10 at 1,1'
    )
    assert low is None and "desk_budget" in msg
