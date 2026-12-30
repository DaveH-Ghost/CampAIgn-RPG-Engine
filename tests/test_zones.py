"""Zones: which tagged places people were in, saved in the Affinity 3 notebook
and copied onto filed memories (for memory lookups)."""

from __future__ import annotations

import json

import pytest
from campaign_rpg_engine.llm.client import set_concurrent_llm_calls
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3.notebook import Notebook
from campaign_rpg_engine.memory_modules.affinity_3.writer import (
    WriterBatch,
    apply_writer_reply,
    parse_writer_reply,
)
from campaign_rpg_engine.memory_modules.registry import create_module_from_state
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.zones import zones_at


@pytest.fixture(autouse=True)
def _one_call_at_a_time():
    set_concurrent_llm_calls(False)
    yield
    set_concurrent_llm_calls(True)


def _cafe():
    s = Session.from_default()
    for aid in [a.id for a in s.area.agents]:
        s.delete_agent(aid)
    s.create_area(area_id="cafe", width=6, height=4)
    for area_id in list(s.areas):
        if area_id != "cafe":
            s.delete_area(area_id)
    # Table 1's zone covers its two chairs (1,1) and (2,1); a plain rug has no tags.
    table = s.create_object(
        name="Table 1",
        position=(1, 1),
        area_id="cafe",
        width=2,
        height=1,
        blocks_movement=False,
        tags=["table"],
    ).object
    s.create_object(name="Rug", position=(4, 2), area_id="cafe", blocks_movement=False)
    mika = s.create_agent(
        name="Mika", position=(0, 3), area_id="cafe", memory_module="affinity_3"
    ).agent
    anne = s.create_agent(
        name="Anne", position=(5, 3), area_id="cafe", memory_module="recent_turns"
    ).agent
    return s, table, mika, anne


def test_zones_at_area_and_tagged_objects_only():
    s, table, _mika, _anne = _cafe()
    area = s.areas["cafe"]
    assert zones_at(area, (2, 1), "cafe") == ("area:cafe", f"object:{table.id}")
    assert zones_at(area, (4, 2), "cafe") == ("area:cafe",)  # rug: no tags
    assert zones_at(area, (2, 1)) == (f"object:{table.id}",)  # area id unknown


def test_notebook_saves_who_was_where():
    s, table, mika, anne = _cafe()
    at_table = f"object:{table.id}"
    # Anne sits at Table 1 and orders; Mika watches from the counter.
    turn = AgentCompoundTurn(reasoning="x", move="2,1", action="none", say="An espresso, please.")
    assert s.run_compound_turn(turn, agent_id=anne.id).ok
    module = mika.memory._module
    assert isinstance(module, Affinity3Module)
    seen = [e for e in module.notebook.entries if e.source == "witnessed"]
    assert seen and all(e.zones == ("area:cafe",) for e in seen)
    assert seen[-1].actor_zones == ("area:cafe", at_table)

    # Mika walks over to the table herself.
    turn = AgentCompoundTurn(reasoning="x", move="1,1", action="none", say="Coming up!")
    assert s.run_compound_turn(turn, agent_id=mika.id).ok
    own = module.notebook.entries[-1]
    assert own.source == "own_turn" and own.zones == ("area:cafe", at_table)

    # GM narration: Mika's zones at that moment, no actor zones.
    assert s.emit_area_event("The espresso machine hisses.").ok
    event = module.notebook.entries[-1]
    assert event.source == "area_event"
    assert event.zones == ("area:cafe", at_table) and event.actor_zones == ()

    # Saved and loaded with the notebook.
    loaded = Notebook.from_state(module.notebook.export_state())
    assert [(e.zones, e.actor_zones) for e in loaded.entries] == [
        (e.zones, e.actor_zones) for e in module.notebook.entries
    ]
    assert (
        Notebook.from_state(
            [
                {
                    "session_turn": 1,
                    "source": "area_event",
                    "event": module.notebook.export_state()[-1]["event"],
                }
            ]
        )
        .entries[0]
        .zones
        == ()
    )  # old saves: no zones


def test_filed_memories_get_the_zones_of_their_turns():
    s, table, mika, anne = _cafe()
    turn = AgentCompoundTurn(reasoning="x", move="2,1", action="none", say="An espresso, please.")
    assert s.run_compound_turn(turn, agent_id=anne.id).ok
    order_turn = s.session_turn
    assert s.emit_area_event("Rain starts outside.").ok
    module = mika.memory._module
    rain_turn = module.notebook.entries[-1].session_turn
    data = parse_writer_reply(
        json.dumps(
            {
                "memories": [
                    {
                        "text": "Anne ordered an espresso.",
                        "kind": "saw",
                        "about": [anne.id],
                        "turns": [order_turn],
                        "importance": 5,
                    },
                ]
            }
        )
    )
    entries = [e for e in module.notebook.entries if e.session_turn == order_turn]
    assert entries, (order_turn, rain_turn)
    apply_writer_reply(module.graph, data, WriterBatch(entries, mika.id, {anne.id: "Anne"}))
    memory = module.graph.memories[-1]
    assert memory.zones == ("area:cafe", f"object:{table.id}")

    # Saved and loaded with the module.
    restored = create_module_from_state("affinity_3", module.export_state())
    assert restored.graph.memories[-1].zones == memory.zones


# ----------------------------------------------------------------------
# Visits
# ----------------------------------------------------------------------

from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry  # noqa: E402
from campaign_rpg_engine.memory_modules.affinity_3.visits import (  # noqa: E402
    ZoneInfo,
    build_visits,
    format_visits,
    memories_in_visit,
)

_DIR = {
    "object:t1": ZoneInfo("Table 1", ("table",)),
    "object:t2": ZoneInfo("Table 2", ("table",)),
    "object:k": ZoneInfo("Kitchen", ("kitchen",)),
    "area:cafe": ZoneInfo("cafe", ("room",)),
}


def _entries(*spots):
    """One own-turn entry per (turn, zone or None)."""
    return [
        NotebookEntry(
            index=i,
            session_turn=turn,
            source="area_event",
            zones=("area:cafe",) + ((zone,) if zone else ()),
        )
        for i, (turn, zone) in enumerate(spots)
    ]


def test_visits_end_only_at_another_zone_with_the_same_tag():
    entries = _entries(
        (5, "object:t1"),
        (6, "object:t1"),
        (7, "object:k"),  # kitchen: a different tag, the Table 1 visit goes on
        (8, None),
        (9, "object:t1"),
        (15, "object:t2"),
        (20, "object:t1"),  # back again: a second visit
    )
    visits = build_visits(entries, "Table", _DIR)
    assert [(v.name, v.first_turn, v.last_turn, v.number) for v in visits] == [
        ("Table 1", 5, 9, 1),
        ("Table 2", 15, 15, 1),
        ("Table 1", 20, 20, 2),
    ]
    assert format_visits(visits, "table") == (
        "Your visits (table), oldest first:\n"
        "- Table 1, turns 5-9\n"
        "- Table 2, turn 15\n"
        "- Table 1, turn 20 (2nd visit)"
    )
    kitchen = build_visits(entries, "kitchen", _DIR)
    assert [(v.name, v.first_turn) for v in kitchen] == [("Kitchen", 7)]
    assert build_visits(entries, "room", _DIR)[0].last_turn == 20  # one long stay
    assert build_visits(entries, "dragon", _DIR) == []
    assert format_visits([], "table") == ""


def test_memories_in_visit_use_zone_and_turns():
    s, table, mika, anne = _cafe()
    module = mika.memory._module
    graph = module.graph
    graph.add_dot("character", "Anne", dot_id=anne.id)
    t1 = "object:t1"
    during = graph.add_memory(
        "Anne ordered an espresso.", "saw", about=[anne.id], turns=[6], importance=5, zones=[t1]
    )
    graph.add_memory("Anne paid.", "saw", about=[anne.id], turns=[30], importance=5, zones=[t1])
    graph.add_memory(
        "Bob ordered tea.", "saw", about=[anne.id], turns=[6], importance=5, zones=["object:t2"]
    )
    visit = build_visits(_entries((5, t1), (9, t1), (15, "object:t2")), "table", _DIR)[0]
    assert memories_in_visit(graph.memories, visit) == [during]


def test_character_visits_from_real_play_and_save_load():
    s, table, mika, anne = _cafe()
    table2 = s.create_object(
        name="Table 2",
        position=(4, 1),
        area_id="cafe",
        width=2,
        height=1,
        blocks_movement=False,
        tags=["table"],
    ).object
    module = mika.memory._module

    def walk(pos):
        turn = AgentCompoundTurn(reasoning="x", move=pos, action="none", say="Hello!")
        assert s.run_compound_turn(turn, agent_id=mika.id).ok

    walk("1,1")  # Table 1
    walk("0,3")  # counter: no zone
    walk("4,1")  # Table 2
    walk("2,1")  # Table 1 again
    visits = module.visits("table")
    assert [(v.name, v.number) for v in visits] == [
        ("Table 1", 1),
        ("Table 2", 1),
        ("Table 1", 2),
    ]
    assert module.zone_directory[f"object:{table2.id}"] == ZoneInfo("Table 2", ("table",))

    restored = create_module_from_state("affinity_3", module.export_state())
    assert restored.visits("table") == visits


def test_an_area_zone_carries_what_the_room_looks_like():
    """Memory can keep what a place looked like: the room text is only in the
    prompt while you're there (Dec 29 2026)."""
    import copy
    import pickle

    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.zones import Zone, zones_at

    area = Area(area_description="A small room with four crates.")
    zone = zones_at(area, (0, 0), "crate_room")[0]
    assert zone == "area:crate_room" and zone.description == "A small room with four crates."
    for kept in (copy.deepcopy(zone), pickle.loads(pickle.dumps(zone))):
        assert kept.description == zone.description
    assert Zone("object:t1", "Table 1").description == ""
