"""Affinity 3: the GM's memory window (overview) and hand edits."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3.graph import Graph
from campaign_rpg_engine.memory_modules.registry import create_module, create_module_from_state


def _module() -> Affinity3Module:
    module = create_module("affinity_3")
    assert isinstance(module, Affinity3Module)
    return module


def test_graph_remove_and_edit_stay_append_only():
    graph = Graph()
    graph.add_dot("character", "Kai", dot_id="agent_kai", turn=1)
    old = graph.add_memory(
        "Kai stole your bread.", "saw", about=["agent_kai"], turns=[3], importance=5
    )
    version = graph.version

    new = graph.edit_memory(old.id, turn=9, text="Kai borrowed your bread.", importance=4)
    assert graph.version > version
    active = {m.id: m for m in graph.active_memories()}
    assert old.id not in active and new.id in active
    assert active[new.id].text == "Kai borrowed your bread."
    assert active[new.id].about == ("agent_kai",) and active[new.id].turns == (3,)
    assert len(graph.memories) == 2  # the old one is still in the save

    graph.remove_memory(new.id, turn=10)
    assert graph.active_memories() == []
    with pytest.raises(ValueError):
        graph.remove_memory(new.id, turn=11)
    with pytest.raises(ValueError):
        graph.edit_memory(new.id, turn=11, text="x")

    again = Graph.from_state(graph.export_state())
    assert again.active_memories() == [] and again.removed_ids() == {old.id, new.id}


def test_removing_a_summary_brings_back_what_it_covered():
    graph = Graph()
    graph.add_dot("character", "Kai", dot_id="agent_kai", turn=1)
    a = graph.add_memory("Kai waved.", "saw", about=["agent_kai"], turns=[1], importance=3)
    b = graph.add_memory("Kai waved again.", "saw", about=["agent_kai"], turns=[2], importance=3)
    s = graph.add_memory(
        "Kai kept waving.", "saw", about=["agent_kai"], turns=[2], importance=3, covers=[a.id, b.id]
    )
    assert {m.id for m in graph.active_memories()} == {s.id}
    graph.remove_memory(s.id, turn=3)
    assert {m.id for m in graph.active_memories()} == {a.id, b.id}


def test_gm_adds_edits_and_removes_through_the_module():
    module = _module()
    # Starting memory, about someone not met yet (name given by the host).
    mid = module.gm_add_memory(
        "Kai is your older brother.",
        "did",
        importance=7,
        about=["agent_kai"],
        names={"agent_kai": "Kai"},
    )
    feel = module.gm_add_memory(
        "Kai saved you from the river.", "feels", importance=7, about=["agent_kai"], change=2
    )
    rel = module.graph.relationship("agent_kai", 0)
    assert rel is not None and rel.score == 2
    module.gm_set_person_note("agent_kai", "Your older brother, a fisherman.")
    assert module.graph.get_dot("agent_kai").note == "Your older brother, a fisherman."

    desk = module.render_desk(present=["agent_kai"])
    assert "older brother" in desk

    new_id = module.gm_edit_memory(mid, text="Kai is your younger brother.")
    module.gm_remove_memory(feel)
    texts = [m.text for m in module.graph.active_memories()]
    assert texts == ["Kai is your younger brother."]
    assert new_id != mid
    desk = module.render_desk(present=["agent_kai"])
    assert "younger brother" in desk and "saved you" not in desk

    with pytest.raises(ValueError):
        module.gm_add_memory("x", "saw", importance=3, about=["agent_nobody"])
    with pytest.raises(ValueError):
        module.gm_add_memory("x", "gossip", importance=3)

    loaded = create_module_from_state("affinity_3", module.export_state())
    assert [m.text for m in loaded.graph.active_memories()] == ["Kai is your younger brother."]


def test_overview_reads_without_changing_anything():
    module = _module()
    mid = module.gm_add_memory(
        "Kai gave you a key.", "did", importance=6, about=["agent_kai"], names={"agent_kai": "Kai"}
    )
    module.render_desk(present=["agent_kai"])
    before = module.export_state()
    view = module.memory_overview()
    assert module.export_state() == before
    assert view["module"] == "affinity_3"
    assert view["settings"]["desk_budget"] == 2500
    row = next(m for m in view["memories"] if m["id"] == mid)
    assert row["status"] == "active" and row["about"] == ["Kai"] and row["on_desk"] is True
    assert view["people"][0]["name"] == "Kai"
    assert "Kai gave you a key." in view["desk"]["text"]
    assert view["search"] == {"model": "", "vectors": 0}

    module.gm_remove_memory(mid)
    row = next(m for m in module.memory_overview()["memories"] if m["id"] == mid)
    assert row["status"] == "removed"


def test_starting_memory_mid_game_is_dated_now():
    module = _module()
    # Importance 9: a defining backstory memory (always on, however old).
    mid = module.gm_add_memory("You grew up by the sea.", "did", importance=9, turn=50)
    memory = module.graph.get_memory(mid)
    assert memory.turns == (50,) and memory.created_turn == 50
    # Still on the desk at turn 50 (not faded as if from turn 0).
    assert "grew up by the sea" in module.render_desk()


def test_renamed_character_gets_the_new_name_in_memories():
    from campaign_rpg_engine import Session, load_profile

    session = Session.from_profile(load_profile("default_compound"))
    sage = session.create_agent(
        name="Sage", position=(0, 0), personality=".", memory_module="affinity_3"
    ).agent
    kai = session.create_agent(name="Kai", position=(1, 1), personality=".").agent
    module = sage.memory.module
    module.gm_add_memory(
        "Kai fixed your roof.", "did", importance=6, about=[kai.id], names={kai.id: "Kai"}
    )
    module._directory[kai.id] = "Kai"

    result = session.edit_agent(kai.id, name="Kaito")
    assert result.ok, result.message
    dot = module.graph.get_dot(kai.id)
    assert dot.name == "Kaito" and "Kai" in dot.aliases
    assert module._directory[kai.id] == "Kaito"
    view = module.memory_overview()
    assert view["memories"][0]["about"] == ["Kaito"]
    assert view["people"][0]["name"] == "Kaito"

    again = create_module_from_state("affinity_3", module.export_state())
    assert again.graph.get_dot(kai.id).name == "Kaito"


def test_rename_through_the_cli_path_too():
    from campaign_rpg_engine import Session, load_profile
    from campaign_rpg_engine.edit.area_edit import edit_agent_for_session

    session = Session.from_profile(load_profile("default_compound"))
    sage = session.create_agent(
        name="Sage", position=(0, 0), personality=".", memory_module="affinity_3"
    ).agent
    kai = session.create_agent(name="Kai", position=(1, 1), personality=".").agent
    sage.memory.module.gm_set_person_note(kai.id, "A roofer.", name="Kai")
    result = edit_agent_for_session(session, f'{kai.id} name "Kaito"')
    assert result.ok, result.message
    session._rename_agent_in_index(result.old_name_lower, result.agent)
    assert sage.memory.module.graph.get_dot(kai.id).name == "Kaito"


def test_prompt_preview_does_not_count_as_use():
    from campaign_rpg_engine.memory_modules.base import MemoryRecordContext
    from campaign_rpg_engine.turn_record import TurnRecord

    module = _module()
    mid = module.gm_add_memory(
        "Kai waved at you.", "saw", importance=4, about=["agent_kai"], names={"agent_kai": "Kai"}
    )
    module.render_desk(present=["agent_kai"])  # e.g. a GM preview
    module.render_desk(present=["agent_kai"])
    assert module.graph.usage(mid).times_used == 0
    saved = module.export_state()

    module.record_turn(
        TurnRecord(turn_number=1, steps=[], result="You wait.", reasoning=""),
        MemoryRecordContext(agent_id="agent_me", turn_number=1, agent_name="Sage", session_turn=1),
    )
    assert module.graph.usage(mid).times_used == 1
    module.record_turn(
        TurnRecord(turn_number=2, steps=[], result="You wait.", reasoning=""),
        MemoryRecordContext(agent_id="agent_me", turn_number=2, agent_name="Sage", session_turn=2),
    )
    assert module.graph.usage(mid).times_used == 1  # same pick: counted once

    loaded = create_module_from_state("affinity_3", saved)
    assert loaded.graph.usage(mid).times_used == 0
