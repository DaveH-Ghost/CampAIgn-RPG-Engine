"""Affinity 3, Step 2: graph data (dots, memories, relationship ledger)."""

from __future__ import annotations

import dataclasses
import json

import pytest
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module, Graph
from campaign_rpg_engine.memory_modules.affinity_3.graph import (
    LEDGER_FRESH_TURNS,
    LEDGER_HALF_LIFE,
    reason_weight,
)
from campaign_rpg_engine.memory_modules.registry import create_module_from_state


def _graph() -> Graph:
    graph = Graph()
    graph.add_dot("character", "Kai", dot_id="agent_kai", note="Your teacher.")
    graph.add_dot("thing", "Visa papers", dot_id="obj_visa")
    graph.add_dot("event", "The war", note="A long war in the north.", turn=3)
    return graph


def test_dots_use_engine_ids_or_made_ids():
    graph = _graph()
    dots = graph.dots()
    assert set(dots) == {"agent_kai", "obj_visa", "event_1"}
    assert dots["event_1"].kind == "event"
    assert dots["event_1"].created_turn == 3
    with pytest.raises(ValueError, match="already exists"):
        graph.add_dot("character", "Kai again", dot_id="agent_kai")
    with pytest.raises(ValueError, match="Unknown dot kind"):
        graph.add_dot("word", "パン")


def test_memory_fields_and_checks():
    graph = _graph()
    memory = graph.add_memory(
        "Kai told you the border closes at dawn.",
        "told",
        about=["agent_kai"],
        turns=[4, 5],
        importance=14,
        told_by="agent_kai",
    )
    assert memory.importance == 10  # clamped
    assert memory.created_turn == 5
    assert memory.told_by == "agent_kai"
    assert memory.change is None

    feels = graph.add_memory(
        "Kai hid the visa papers from you.",
        "feels",
        about=["agent_kai", "obj_visa"],
        turns=[6],
        importance=7,
        change=-5,
    )
    assert feels.change == -2  # clamped

    with pytest.raises(ValueError, match="session turn"):
        graph.add_memory("No source.", "saw", about=[], turns=[], importance=3)
    with pytest.raises(ValueError, match="Unknown dot"):
        graph.add_memory("Ghost.", "saw", about=["nobody"], turns=[1], importance=3)
    with pytest.raises(ValueError, match="Unknown memory kind"):
        graph.add_memory("Hm.", "thinks", about=[], turns=[1], importance=3)


def test_impressions_are_replaced_not_overwritten():
    graph = _graph()
    old = graph.add_memory(
        "Kai seemed to know only greetings.", "knows", about=["agent_kai"], turns=[2], importance=4
    )
    new = graph.add_memory(
        "Kai handled greetings but struggled with prices.",
        "knows",
        about=["agent_kai"],
        turns=[9],
        importance=4,
        replaces=old.id,
    )
    # The old impression is kept, only marked as replaced.
    assert graph.get_memory(old.id) == old
    assert [m.id for m in graph.memories] == [old.id, new.id]
    assert [m.id for m in graph.active_memories()] == [new.id]
    with pytest.raises(dataclasses.FrozenInstanceError):
        old.text = "edited"  # type: ignore[misc]


def test_dot_updates_are_new_entries():
    graph = _graph()
    before = graph.export_state()
    graph.update_dot(
        "event_1", turn=20, note="The war killed most of the Ashford guard.", add_aliases=["it"]
    )
    dot = graph.get_dot("event_1")
    assert dot is not None
    assert dot.note == "The war killed most of the Ashford guard."
    assert dot.aliases == ("it",)
    after = graph.export_state()
    # The original dot entry is untouched; the change is a new entry.
    assert after["dots"] == before["dots"]
    assert len(after["dot_updates"]) == 1


def test_relationship_ledger():
    graph = _graph()
    assert graph.relationship("agent_kai") is None
    graph.add_memory(
        "Kai waited while you found your words.",
        "feels",
        about=["agent_kai"],
        turns=[3],
        importance=5,
        change=2,
    )
    graph.add_memory(
        "Kai hid the visa papers from you.",
        "feels",
        about=["agent_kai", "obj_visa"],
        turns=[8],
        importance=7,
        change=-1,
    )
    graph.set_stance("agent_kai", "patient teacher", turn=3)
    graph.set_stance("agent_kai", "patient teacher, but hiding something", turn=8)

    rel = graph.relationship("agent_kai")
    assert rel is not None
    assert rel.score == 1
    assert rel.stance == "patient teacher, but hiding something"
    assert len(rel.reasons) == 2
    assert graph.relationship_ids() == ["agent_kai"]  # things never get a ledger
    assert len(graph.export_state()["stances"]) == 2  # old stance kept


def test_ledger_score_is_clamped():
    graph = _graph()
    for turn in range(1, 10):
        graph.add_memory(
            f"Kai helped you again ({turn}).",
            "feels",
            about=["agent_kai"],
            turns=[turn],
            importance=5,
            change=2,
        )
    rel = graph.relationship("agent_kai")
    assert rel is not None and rel.score == 10


def test_graph_save_and_load_through_the_module():
    module = Affinity3Module()
    graph = module.graph
    graph.add_dot("character", "Kai", dot_id="agent_kai")
    graph.add_dot("event", "The cookie contest")
    graph.add_memory(
        "Kai won the cookie contest.",
        "saw",
        about=["agent_kai", "event_1"],
        turns=[12],
        importance=8,
    )
    graph.set_stance("agent_kai", "friendly rival", turn=12)
    graph.mark_used("m_2", 13, relevant=True)

    state = module.export_state()
    json.dumps(state)
    copy = create_module_from_state("affinity_3", state)
    assert copy.export_state() == state
    assert copy.graph.relationship("agent_kai") == graph.relationship("agent_kai")
    # New ids keep counting after load (no clash with old ones).
    new_dot = copy.graph.add_dot("place", "The bakery")
    assert new_dot.id not in {"agent_kai", "event_1"}


def test_old_state_without_graph_loads_empty():
    module = Affinity3Module()
    module.restore_state({"notebook": []})
    assert module.graph.version == 0
    assert module.graph.memories == ()


def test_merges_join_two_dots_without_editing_them():
    graph = _graph()
    north = graph.add_dot("event", "The northern war", note="Fighting up north.").id
    memory = graph.add_memory(
        "The northern war reached Ashford.", "told", about=[north], turns=[9], importance=6
    )
    before = graph.export_state()["dots"]
    graph.merge_dots(north, "event_1", turn=10)

    dots = graph.dots()
    assert north not in dots
    assert "The northern war" in dots["event_1"].aliases
    assert graph.resolve(north) == "event_1"
    assert graph.active_memories()[-1].about == ("event_1",)
    assert graph.get_memory(memory.id).about == (north,)  # stored entry untouched
    assert graph.export_state()["dots"] == before
    # New links to the old id land on the merged dot.
    later = graph.add_memory("It ended.", "saw", about=[north], turns=[11], importance=5)
    assert later.about == ("event_1",)
    assert Graph.from_state(graph.export_state()).dots() == dots
    with pytest.raises(ValueError, match="Characters"):
        graph.add_dot("character", "Lina", dot_id="agent_lina")
        graph.merge_dots("agent_lina", "agent_kai", turn=12)


# -- Step 4: ledger fading ------------------------------------------------------


def _reason(graph: Graph, text: str, turn: int, change: int, importance: int = 4):
    return graph.add_memory(
        text,
        "feels",
        about=["agent_kai"],
        turns=[turn],
        importance=importance,
        created_turn=turn,
        change=change,
    )


def test_reason_weights_small_old_reasons_fade():
    graph = _graph()
    small = _reason(graph, "Kai shared his bread.", 10, 1)
    big_change = _reason(graph, "Kai saved your life.", 10, 2)
    big_importance = _reason(graph, "Kai lied about the war.", 10, -1, importance=8)
    assert reason_weight(small, None) == 1.0
    assert reason_weight(small, 10 + LEDGER_FRESH_TURNS) == 1.0  # still recent
    half = reason_weight(small, 10 + LEDGER_FRESH_TURNS + LEDGER_HALF_LIFE)
    assert abs(half - 0.5) < 1e-9
    assert reason_weight(small, 10_000) == 0.0  # faded away
    for big in (big_change, big_importance):
        assert reason_weight(big, 10_000) == 1.0  # big reasons never fade


def test_old_feelings_fade_unless_renewed():
    graph = _graph()
    for turn in (1, 2, 3, 4):
        _reason(graph, f"Kai teased you ({turn}).", turn, -1)
    rel = graph.relationship("agent_kai", now=5)
    assert rel is not None and rel.score == -4
    # Long after, the small grudges have faded...
    later = 5 + LEDGER_FRESH_TURNS + 2 * LEDGER_HALF_LIFE
    rel = graph.relationship("agent_kai", now=later)
    assert rel is not None and rel.score == -1  # 4 x 0.25
    # ...unless renewed: a fresh reason counts fully.
    _reason(graph, "Kai teased you again.", later, -1)
    rel = graph.relationship("agent_kai", now=later)
    assert rel is not None and rel.score == -2
    # Without a "now", nothing fades (old behaviour).
    rel = graph.relationship("agent_kai")
    assert rel is not None and rel.score == -5


def test_ledger_rounding_is_the_same_both_ways():
    graph = _graph()
    at = 1 + LEDGER_FRESH_TURNS + LEDGER_HALF_LIFE  # weight 0.5
    for turn in range(1, 6):
        _reason(graph, f"Kai was kind ({turn}).", 1, 1)
    rel = graph.relationship("agent_kai", now=at)
    assert rel is not None and rel.score == 3  # 2.5 -> 3
    graph2 = _graph()
    for turn in range(1, 6):
        _reason(graph2, f"Kai was rude ({turn}).", 1, -1)
    rel = graph2.relationship("agent_kai", now=at)
    assert rel is not None and rel.score == -3  # -2.5 -> -3
