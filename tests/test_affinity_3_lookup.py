"""Affinity 3 lookup stack: what an asked line puts on the listener's desk, and the recall boost."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.llm.client import set_concurrent_llm_calls
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory_modules.affinity_3.desk import desk_score, pick_desk
from campaign_rpg_engine.memory_modules.affinity_3.graph import Graph
from campaign_rpg_engine.memory_modules.affinity_3.line_reader import SHARED_READER
from campaign_rpg_engine.memory_modules.affinity_3.lookup import (
    LOOKUP_HEADING,
    MAX_VISITS_SHOWN,
    shown_visits,
)
from campaign_rpg_engine.memory_modules.affinity_3.visits import Visit
from campaign_rpg_engine.memory_modules.registry import create_module_from_state
from campaign_rpg_engine.session import Session


@pytest.fixture(autouse=True)
def _one_call_at_a_time():
    SHARED_READER.clear()
    set_concurrent_llm_calls(False)
    yield
    set_concurrent_llm_calls(True)
    SHARED_READER.clear()


def _reader(prompt: str, *, turn_number: int = 0) -> str:
    """'The first table' for questions, 'no' for anything else."""
    return "table 1" if "?" in prompt.rsplit("LINE: ", 1)[-1] else "no"


def _embedder(texts: list[str]):
    """Two made-up meanings: about espresso, or not."""
    return "fake", [[1.0, 0.0] if "espresso" in t.lower() else [0.0, 1.0] for t in texts]


def _cafe():
    s = Session.from_default()
    for aid in [a.id for a in s.area.agents]:
        s.delete_agent(aid)
    s.create_area(area_id="cafe", width=7, height=4)
    for area_id in list(s.areas):
        if area_id != "cafe":
            s.delete_area(area_id)
    tables = [
        s.create_object(
            name=f"Table {n}",
            position=(x, 1),
            area_id="cafe",
            blocks_movement=False,
            tags=["table"],
        ).object
        for n, x in ((1, 1), (2, 4))
    ]
    mika = s.create_agent(
        name="Mika", position=(0, 3), area_id="cafe", memory_module="affinity_3"
    ).agent
    anne = s.create_agent(
        name="Anne", position=(6, 3), area_id="cafe", memory_module="recent_turns"
    ).agent
    module = mika.memory._module
    module.reader = _reader
    module.embedder = _embedder
    return s, tables, mika, anne, module


def _act(s, agent, *, move: str | None = None, say: str = "Hm.") -> None:
    turn = AgentCompoundTurn(reasoning="x", move=move, action="none", say=say)
    assert s.run_compound_turn(turn, agent_id=agent.id).ok


def test_recall_boost_is_importance_plus_one_from_the_lookup():
    graph = Graph()
    small = graph.add_memory("You swept.", "did", about=[], turns=[1], importance=3, created_turn=0)
    faded = desk_score(small, 600)
    assert faded < 2.5  # too faded for the here and now
    assert desk_score(small, 600, looked_up_turn=600) == pytest.approx(4.0)
    # Never more than +1, however often it's looked up; it fades again from the lookup.
    assert desk_score(small, 800, looked_up_turn=600) < 4.0
    assert desk_score(small, 800, looked_up_turn=600) > faded
    # A fresh memory keeps its own (higher) score if that's bigger.
    fresh = graph.add_memory("You won.", "did", about=[], turns=[1], importance=8, created_turn=0)
    assert desk_score(fresh, 0, looked_up_turn=0) == pytest.approx(9.0)

    # Rules about importance use the saved number: a looked-up 5 is no key memory.
    five = graph.add_memory("You cooked.", "did", about=[], turns=[2], importance=5, created_turn=0)
    graph.mark_looked_up(five.id, 10)
    pick = pick_desk(graph, now=10, present=(), key_budget=500, here_budget=500)
    assert all(line.ref != five.id for line in pick.key_lines)
    assert graph.get_memory(five.id).importance == 5
    restored = Graph.from_state(graph.export_state())
    assert restored.usage(five.id).looked_up_turn == 10
    assert Graph.from_state(Graph().export_state()).usage("m1").looked_up_turn is None


def test_shown_visits_pick_the_asked_part_of_a_long_list():
    visits = [Visit(f"object:t{n}", f"Table {n}", n, n, 1) for n in range(1, 13)]
    assert shown_visits(visits[:4], 1) == (0, visits[:4])
    assert shown_visits(visits, 1) == (0, visits[:MAX_VISITS_SHOWN])
    assert shown_visits(visits, -1) == (6, visits[6:])
    assert shown_visits(visits, 0) == (6, visits[6:])
    start, part = shown_visits(visits, 9)
    assert visits[8] in part and len(part) == MAX_VISITS_SHOWN


def test_an_asked_line_puts_visits_and_found_memories_on_the_desk():
    s, (t1, t2), mika, anne, module = _cafe()
    _act(s, mika, move="1,1")  # Table 1
    _act(s, mika, move="0,3")  # counter
    _act(s, mika, move="4,1")  # Table 2
    first, second = module.visits("table")
    graph = module.graph
    graph.add_dot("character", "Anne", dot_id=anne.id)
    served = graph.add_memory(
        "You served Anne a latte at Table 1.",
        "did",
        about=[anne.id],
        turns=[first.first_turn],
        importance=4,
        zones=[f"object:{t1.id}"],
    )
    talk = graph.add_memory(
        "You talked with Anne about espresso.",
        "did",
        about=[],
        turns=[first.first_turn + 1],  # at the counter, between the two tables
        importance=3,
    )
    module.memory_index.use_model("fake")
    module.memory_index.add(served.id, [0.0, 1.0])
    module.memory_index.add(talk.id, [1.0, 0.0])
    before = module.render_desk()
    assert LOOKUP_HEADING not in before

    # A line that isn't a question: no lookup.
    _act(s, anne, say="Lovely espresso.")
    assert LOOKUP_HEADING not in module.render_desk()

    _act(s, anne, say="What did the first table order after our espresso talk?")
    module.ensure_ready_for_turn()
    desk = module.render_desk()
    assert LOOKUP_HEADING in desk
    stack = desk.split(LOOKUP_HEADING, 1)[1].split("Recent turns:", 1)[0]
    # One time line: Table 1 (with what happened there), the espresso talk
    # (found by meaning), then Table 2. No turn numbers.
    assert stack.strip().splitlines() == [
        "1. You were at Table 1. [visit 1 of 2]",
        "   - You served Anne a latte at Table 1.",
        "2. You talked with Anne about espresso.",
        "3. You were at Table 2. [visit 2 of 2]",
    ]
    assert len(desk) <= len(before) + 1000

    # Save and load: the same desk, with no new search.
    restored = create_module_from_state("affinity_3", module.export_state())
    restored.embedder = lambda texts: pytest.fail("searched again after load")
    assert restored.render_desk() == desk

    # Taking the turn with that desk gives the shown memories the recall boost.
    lookup_turn = module.notebook.last_session_turn
    _act(s, mika, say="The first table had a latte.")
    assert graph.usage(served.id).looked_up_turn == lookup_turn
    assert graph.usage(talk.id).looked_up_turn == lookup_turn
    assert graph.get_memory(talk.id).importance == 3

    # It stays one more turn, then leaves.
    assert LOOKUP_HEADING in module.render_desk()
    _act(s, mika, say="Anything else?")
    assert LOOKUP_HEADING not in module.render_desk()


def test_no_tags_and_no_search_means_no_stack():
    s, _tables, mika, anne, module = _cafe()
    module.embedder = lambda texts: pytest.fail("nothing to search")
    _act(s, anne, say="What did the first table order?")
    module.ensure_ready_for_turn()
    # Read (tag "table"), but Mika has no visits and no memories: nothing to show.
    assert module._readings
    assert LOOKUP_HEADING not in module.render_desk()


def test_a_visit_names_who_was_there():
    from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID
    from campaign_rpg_engine.memory_modules.affinity_3.line_reader import LineReading
    from campaign_rpg_engine.memory_modules.affinity_3.lookup import build_lookup_lines
    from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry
    from campaign_rpg_engine.memory_modules.affinity_3.visits import people_in_visit
    from campaign_rpg_engine.memory_modules.base import WitnessedEvent

    def seen(i, turn, actor_id, name, zones):
        event = WitnessedEvent(turn, actor_id, name, f"{name} says hi.", (0, 0), kind="speak")
        return NotebookEntry(i, turn, "witnessed", event=event, actor_zones=zones)

    t1 = ("area:cafe", "object:t1")
    entries = [
        seen(0, 4, "a1", "Cleo", t1),  # before the visit
        seen(1, 5, "a1", "Cleo", t1),
        seen(2, 6, "a2", "Dan", t1),
        seen(3, 6, "a3", "Anne", ("area:cafe",)),  # at the counter, not the table
        seen(4, 7, AREA_EVENT_ACTOR_ID, "GAME MASTER", t1),
        seen(5, 7, "a1", "Cleo", t1),
        seen(6, 12, "a4", "Eve", t1),  # after the visit
    ]
    visit = Visit("object:t1", "Table 1", 5, 9, 1)
    assert people_in_visit(entries, visit) == ["Cleo", "Dan"]
    lines, _shown = build_lookup_lines(
        [(LineReading(order=1, tag="table"), ())],
        memories=[],
        visits_for=lambda tag: [visit],
        people_for=lambda v: people_in_visit(entries, v),
        budget=300,
    )
    assert lines[1] == "1. You were at Table 1, with Cleo and Dan. [visit 1 of 1]"


def test_each_visit_says_which_visit_it_is_even_in_part_of_a_long_list():
    """The list numbers memories too, so "the second table" needs the visit's
    own count; in part of a long day the count is still the real one."""
    from campaign_rpg_engine.memory_modules.affinity_3.line_reader import LineReading
    from campaign_rpg_engine.memory_modules.affinity_3.lookup import build_lookup_lines

    visits = [Visit(f"object:t{i}", f"Table {i}", 10 * i, 10 * i + 5, 1) for i in range(1, 13)]
    lines, _ = build_lookup_lines(
        [(LineReading(order=-1, tag="table"), ())],
        memories=[],
        visits_for=lambda tag: visits,
        budget=1000,
    )
    counts = [line.split("[")[1] for line in lines if "You were at" in line]
    first_shown = len(visits) - MAX_VISITS_SHOWN + 1
    assert counts == [f"visit {n} of 12]" for n in range(first_shown, 13)]


def test_notes_under_a_visit_are_the_most_important_shown_in_time_order():
    from campaign_rpg_engine.memory_modules.affinity_3.line_reader import LineReading
    from campaign_rpg_engine.memory_modules.affinity_3.lookup import (
        MEMORIES_PER_VISIT,
        build_lookup_lines,
    )

    graph = Graph()
    graph.add_dot("character", "Oskar", dot_id="agent_oskar")
    hall = ("area:plate_hall",)
    texts = ["West door first.", "A small aside.", "East door second.", "Through the exit."]
    importance = [6, 1, 8, 5]  # top two: the east door (later) outranks the west (earlier)
    for turn, (text, imp) in enumerate(zip(texts, importance), 11):
        graph.add_memory(
            text, "saw", about=["agent_oskar"], turns=[turn], importance=imp, zones=hall
        )
    visit = Visit("area:plate_hall", "plate_hall", 10, 20, 1)
    lines, _ = build_lookup_lines(
        [(LineReading(order=1, tag="room"), ())],
        memories=graph.active_memories(),
        visits_for=lambda tag: [visit],
        budget=1000,
    )
    notes = [line.strip()[2:] for line in lines if line.startswith("   - ")]
    by_importance = sorted(zip(importance, texts), reverse=True)[:MEMORIES_PER_VISIT]
    assert notes == [t for t in texts if t in {t for _i, t in by_importance}]
    assert notes == ["West door first.", "East door second."]
