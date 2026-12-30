"""Affinity 3 episodes: the writer files one place at a time and summaries never
mix places (Dec 29 2026). Live tests found the writer blending two rooms into one
memory ("Wren held the plate" filed under the crate room)."""

from __future__ import annotations

import json

import pytest
from campaign_rpg_engine.llm.client import set_concurrent_llm_calls
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3.graph import Graph
from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry
from campaign_rpg_engine.memory_modules.affinity_3.writer import (
    WriterBatch,
    apply_writer_reply,
    coverable_piles,
    parse_writer_reply,
    split_entries,
)
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.registry import create_module
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep

OWNER = "agent_me"
CRATES, PLATES = ("area:crate_room",), ("area:plate_hall",)


@pytest.fixture(autouse=True)
def _one_call_at_a_time():
    set_concurrent_llm_calls(False)
    yield
    set_concurrent_llm_calls(True)


def _seen(i: int, turn: int, text: str, zones=(), actor_zones=(), kind="speak", fact=False):
    event = WitnessedEvent(turn, "agent_wren", "Wren", text, (0, 0), kind=kind, fact=fact)
    return NotebookEntry(i, turn, "witnessed", event=event, zones=zones, actor_zones=actor_zones)


def _cost(text: str) -> int:
    return len(text.split())


# -- The writer files one place at a time ---------------------------------------------


def test_writer_calls_split_at_every_change_of_area():
    entries = [
        _seen(0, 1, "Wren says: push the crate.", CRATES),
        _seen(1, 2, "Wren says: again.", CRATES),
        _seen(2, 3, "Wren says: the plates!", PLATES),
        _seen(3, 4, "Wren says: hold it.", ()),  # no area saved (old save): stays put
        _seen(4, 5, "Wren says: back here.", CRATES),
    ]
    chunks = split_entries(entries, 10_000, _cost)
    assert [[e.index for e in c] for c in chunks] == [[0, 1], [2, 3], [4]]
    # Old saves with no areas at all: one call, as before.
    plain = [_seen(i, i, "Wren says: hi.") for i in range(5)]
    assert len(split_entries(plain, 10_000, _cost)) == 1
    # The size limit still applies inside one place.
    assert len(split_entries(entries[:2], 8, _cost)) == 2


def test_a_writer_run_never_shows_two_places_in_one_call():
    prompts: list[str] = []
    module = create_module("affinity_3", writer_interval=50)
    assert isinstance(module, Affinity3Module)
    module.writer = lambda prompt, *, turn_number=0: prompts.append(prompt) or "{}"
    for turn, zones, text in (
        (1, CRATES, "Wren says: the crates are stuck."),
        (2, CRATES, "Wren pulls the reset lever."),
        (3, PLATES, "Wren says: stand on the west plate."),
        (4, PLATES, "Wren steps onto West Plate A."),
    ):
        event = WitnessedEvent(turn, "agent_wren", "Wren", text, (0, 0), kind="speak")
        module.record_observation(
            event, MemoryObserveContext(observer_id=OWNER, zones=zones, actor_zones=zones)
        )
    step = TurnStep(kind="speak", reasoning="", target=None, content="OK.", result="You say: OK.")
    record = TurnRecord(turn_number=1, steps=[step], result="You say: OK.", reasoning="")
    module.record_turn(record, MemoryRecordContext(OWNER, 1, session_turn=4, zones=PLATES))
    module.writer_interval = 1
    module.ensure_ready_for_turn()
    assert len(prompts) == 2
    crates, plates = prompts
    assert "crates are stuck" in crates and "west plate" not in crates
    assert "west plate" in plates and "crates are stuck" not in plates


# -- Summaries never mix places ------------------------------------------------------------


def _graph_with_piles() -> tuple[Graph, list, list]:
    graph = Graph()
    graph.add_dot("character", "Wren", dot_id="agent_wren")
    room1 = [
        graph.add_memory(
            f"Wren pushed crate {i}.",
            "saw",
            about=["agent_wren"],
            turns=[i],
            importance=3,
            zones=CRATES,
        )
        for i in range(1, 6)
    ]
    room2 = [
        graph.add_memory(
            f"Wren held plate {i}.",
            "saw",
            about=["agent_wren"],
            turns=[10 + i],
            importance=3,
            zones=PLATES,
        )
        for i in range(1, 6)
    ]
    return graph, room1, room2


def test_piles_are_per_place():
    graph, room1, room2 = _graph_with_piles()
    piles = coverable_piles(graph)
    assert sorted(len(ms) for _d, ms in piles) == [5, 5]
    for _dot, memories in piles:
        assert len({m.zones for m in memories}) == 1


def test_a_summary_of_two_places_is_refused():
    graph, room1, room2 = _graph_with_piles()
    entry = _seen(0, 20, "Wren says: done.", PLATES)
    batch = WriterBatch([entry], OWNER, {"agent_wren": "Wren"})
    mixed = {
        "text": "Wren pushed crates and held plates.",
        "kind": "saw",
        "about": ["agent_wren"],
        "covers": [m.id for m in room1[:2] + room2[:2]],
        "importance": 4,
    }
    report = apply_writer_reply(graph, parse_writer_reply(json.dumps({"memories": [mixed]})), batch)
    assert report.summaries == 0 and any("different places" in d for d in report.dropped)
    # Summing up the crate room while citing a plate-hall turn: refused too.
    other = {
        "text": "Wren pushed the crates; done.",
        "kind": "saw",
        "about": ["agent_wren"],
        "covers": [m.id for m in room1],
        "turns": [20],
        "importance": 4,
    }
    report = apply_writer_reply(graph, parse_writer_reply(json.dumps({"memories": [other]})), batch)
    assert report.summaries == 0 and any("another place" in d for d in report.dropped)
    # One place: fine.
    ok = {
        "text": "Wren pushed the crates one by one.",
        "kind": "saw",
        "about": ["agent_wren"],
        "covers": [m.id for m in room1],
        "importance": 4,
    }
    report = apply_writer_reply(graph, parse_writer_reply(json.dumps({"memories": [ok]})), batch)
    assert report.summaries == 1
