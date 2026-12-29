"""Affinity 3 requirements that a break-it check (Dec 29) found had no test that
would fail if the rule broke. Each test names the rule it proves."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3.desk import (
    HERE_HEADING,
    KEY_HEADING,
    MAX_HERE_MEMORIES,
    MAX_KEY_MEMORIES,
    desk_score,
)
from campaign_rpg_engine.memory_modules.affinity_3.graph import Graph
from campaign_rpg_engine.memory_modules.affinity_3.line_reader import (
    MAX_TAGS,
    LineReading,
    offered_tags,
)
from campaign_rpg_engine.memory_modules.affinity_3.lookup import (
    LOOKUP_SHARE,
    MAX_LOOKUPS,
    MAX_PEOPLE_NAMED,
    active_readings,
    build_lookup_lines,
)
from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry
from campaign_rpg_engine.memory_modules.affinity_3.visits import Visit
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    WitnessedEvent,
)
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep


def _at_turn(module: Affinity3Module, turn: int) -> None:
    event = WitnessedEvent(
        turn, AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME, "Time passes.", (-1, -1)
    )
    module.record_observation(event, MemoryObserveContext(observer_id="me"))


def _say(module: Affinity3Module, n: int, turn: int, text: str) -> None:
    step = TurnStep(
        kind="speak", reasoning="", target=None, content=text, result=f"You say: {text}"
    )
    record = TurnRecord(turn_number=n, steps=[step], result=f"You say: {text}", reasoning="")
    module.record_turn(record, MemoryRecordContext("me", n, session_turn=turn))


def _section(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    if heading not in lines:
        return []
    out: list[str] = []
    for line in lines[lines.index(heading) + 1 :]:
        if not line.strip():
            break
        out.append(line)
    return out


def _kai() -> Affinity3Module:
    module = Affinity3Module()
    module.graph.add_dot("character", "Kai", dot_id="agent_kai")
    return module


LONG = " and then it went on for a long while" * 8


# -- Requirement 1 / 19: the prompt part of memory has a size limit -------------


def test_req1_whole_desk_with_many_long_turns_stays_in_budget():
    module = _kai()
    for i in range(3):
        module.graph.add_memory(
            f"Defining moment {i}{LONG}.", "did", about=[], turns=[i + 1], importance=10
        )
    for i in range(20):
        module.graph.add_memory(
            f"Kai moment {i}{LONG}.", "did", about=["agent_kai"], turns=[i + 5], importance=5
        )
    for n in range(1, 120):
        _say(module, n, 100 + n, "A long sentence about the weather and the road ahead. " * 3)
    desk = module.render_desk(present=["agent_kai"])
    assert estimate_prompt_tokens(desk) <= module.desk_budget
    assert estimate_prompt_tokens("\n".join(_section(desk, KEY_HEADING))) <= module.key_budget


def test_req1_recent_turns_alone_stay_in_their_budget():
    module = Affinity3Module()
    for n in range(1, 120):
        _say(module, n, n, "A long sentence about the weather and the road ahead. " * 3)
    assert estimate_prompt_tokens(module.render_desk()) <= module.recent_budget


def test_req1_here_and_now_holds_at_most_8_memories():
    module = _kai()
    for i in range(30):
        module.graph.add_memory(
            f"Kai did thing {i}.", "did", about=["agent_kai"], turns=[i + 1], importance=5
        )
    _at_turn(module, 40)
    here = _section(module.render_desk(present=["agent_kai"]), HERE_HEADING)
    assert len([line for line in here if "Kai did thing" in line]) == MAX_HERE_MEMORIES == 8


def test_req1_lookup_stack_stays_in_its_share():
    module = Affinity3Module()
    assert (
        module.lookup_budget == int(module.desk_budget * LOOKUP_SHARE) <= module.desk_budget * 0.15
    )
    graph = Graph()
    memories = [
        graph.add_memory(
            f"At the table, moment {i}{LONG}.", "did", about=[], turns=[5 + i], importance=5
        )
        for i in range(30)
    ]
    memories = [replace_zones(m, ("object:t1",)) for m in memories]
    visit = Visit("object:t1", "Table 1", 5, 40, 1)
    lines, _shown = build_lookup_lines(
        [(LineReading(order=1, tag="table"), [m.id for m in memories])],
        memories=memories,
        visits_for=lambda tag: [visit],
        budget=150,
    )
    assert lines and estimate_prompt_tokens("\n".join(lines)) <= 150


def replace_zones(memory, zones):
    from dataclasses import replace

    return replace(memory, zones=zones)


# -- Requirement 6: old memories come back when they're relevant -----------------


def test_req6_a_named_ordinary_memory_comes_back_however_old():
    """Importance 4 (not big): only the 'just named' rule can bring it back."""
    module = Affinity3Module()
    mill = module.graph.add_dot("place", "The old mill").id
    module.graph.add_memory(
        "You hid a key under the old mill.", "did", about=[mill], turns=[1], importance=4
    )
    _at_turn(module, 2000)
    assert "hid a key" not in module.render_desk()  # faded
    _say(module, 1, 2001, "I wonder about the old mill.")
    assert "- You hid a key under the old mill." in _section(module.render_desk(), HERE_HEADING)


def test_req6_a_big_old_memory_comes_back_when_its_person_is_here():
    """Importance 7, not a feeling (so not on Kai's line), never named: only the
    'big memory about someone here' rule brings it back."""
    module = _kai()
    module.graph.add_memory(
        "Kai pulled you out of the river.", "did", about=["agent_kai"], turns=[1], importance=7
    )
    module.graph.add_memory(
        "Kai lent you a spoon.", "did", about=["agent_kai"], turns=[1], importance=3
    )
    _at_turn(module, 3000)
    assert "river" not in module.render_desk()  # nobody here: faded
    here = _section(module.render_desk(present=["agent_kai"]), HERE_HEADING)
    assert "- Kai pulled you out of the river." in here
    assert "- Kai lent you a spoon." not in here  # old and small stays gone


def test_req6_a_big_memory_beats_a_crowd_of_slightly_newer_small_ones():
    """8 fresh importance-5 memories fill the here-and-now cap. A big (6) one from
    100 turns earlier still gets in, thanks to the big-memory bonus (without it,
    rank 8.8 vs 10)."""
    module = _kai()
    module.graph.add_memory(
        "Kai saved the shop.",
        "did",
        about=["agent_kai"],
        turns=[500],
        importance=6,
        created_turn=500,
    )
    for i in range(8):
        module.graph.add_memory(
            f"Kai chatted {i}.",
            "did",
            about=["agent_kai"],
            turns=[600],
            importance=5,
            created_turn=600,
        )
    _at_turn(module, 600)
    here = _section(module.render_desk(present=["agent_kai"]), HERE_HEADING)
    memories = [line for line in here if line.startswith("- Kai ")]
    assert len(memories) == 8
    assert memories[0] == "- Kai saved the shop."


# -- Requirement 8: big events stay remembered ---------------------------------------


def test_req8_at_most_3_key_memories():
    module = Affinity3Module()
    for i in range(6):
        module.graph.add_memory(
            f"Life-changing moment {i}.", "did", about=[], turns=[i + 1], importance=9
        )
    _at_turn(module, 10)
    key = _section(module.render_desk(), KEY_HEADING)
    assert len(key) == MAX_KEY_MEMORIES == 3


def test_req8_the_most_important_stays_key_however_old():
    module = Affinity3Module()
    module.graph.add_memory(
        "Your mother died in the fire.", "saw", about=[], turns=[1], importance=10, created_turn=1
    )
    for i in range(3):
        module.graph.add_memory(
            f"A big new thing {i}.", "did", about=[], turns=[990], importance=9, created_turn=990
        )
    _at_turn(module, 1000)
    key = _section(module.render_desk(), KEY_HEADING)
    assert key[0] == "- Your mother died in the fire."


def test_req8_personal_memories_fade_slower():
    graph = Graph()
    graph.add_dot("character", "Kai", dot_id="agent_kai")
    felt = graph.add_memory(
        "Kai stood by you.", "feels", about=["agent_kai"], turns=[0], importance=6, change=1
    )
    did = graph.add_memory("You fixed a cart.", "did", about=[], turns=[0], importance=6)
    assert desk_score(felt, 400) > desk_score(did, 400) + 1


# -- Requirement 9: a character knows only what it saw or was told -------------------


def test_req9_a_character_in_another_area_learns_nothing():
    s = Session.from_default()
    for aid in [a.id for a in s.area.agents]:
        s.delete_agent(aid)
    s.create_area(area_id="hall", width=4, height=4)
    s.create_area(area_id="yard", width=4, height=4)
    mira = s.create_agent(
        name="Mira", position=(0, 0), area_id="hall", memory_module="affinity_3"
    ).agent
    bo = s.create_agent(
        name="Bo", position=(1, 1), area_id="hall", memory_module="affinity_3"
    ).agent
    tam = s.create_agent(
        name="Tam", position=(0, 0), area_id="yard", memory_module="affinity_3"
    ).agent
    turn = AgentCompoundTurn(reasoning="x", action="none", say="The key is under the mat.")
    assert s.run_compound_turn(turn, agent_id=mira.id).ok
    texts = lambda a: [e.event.text for e in a.memory._module.notebook.entries if e.event]  # noqa: E731
    assert any("under the mat" in t for t in texts(bo))
    assert not any("under the mat" in t for t in texts(tam))


# -- Requirement 20: no made-up memories ------------------------------------------------


@pytest.mark.parametrize("kind,importance", [("did", 7), ("feels", 3)])
def test_req20_big_memories_and_feelings_are_never_covered(kind, importance):
    graph = Graph()
    graph.add_dot("character", "Kai", dot_id="agent_kai")
    old = graph.add_memory(
        "Kai and you shared something.",
        kind,
        about=["agent_kai"],
        turns=[1],
        importance=importance,
        change=1 if kind == "feels" else None,
    )
    with pytest.raises(ValueError):
        graph.add_memory(
            "A summary.", "did", about=["agent_kai"], turns=[2], importance=5, covers=[old.id]
        )


# -- Lookups ---------------------------------------------------------------------------------


def _heard(index: int, turn: int) -> NotebookEntry:
    event = WitnessedEvent(turn, "a1", "Anne", "Which table first?", (0, 0), kind="speak")
    return NotebookEntry(index, turn, "witnessed", event=event)


def test_lookup_at_most_2_lookups_at_once():
    entries = [_heard(0, 1), _heard(1, 1), _heard(2, 1)]
    readings = {i: LineReading(order=1, tag="table") for i in range(3)}
    assert active_readings(entries, readings) == [2, 1]
    assert MAX_LOOKUPS == 2


def test_lookup_names_at_most_3_people_per_visit():
    visit = Visit("object:t1", "Table 1", 5, 9, 1)
    lines, _ = build_lookup_lines(
        [(LineReading(order=1, tag="table"), ())],
        memories=[],
        visits_for=lambda tag: [visit],
        people_for=lambda v: ["Ann", "Ben", "Cleo", "Dan", "Eve"],
        budget=300,
    )
    assert MAX_PEOPLE_NAMED == 3
    assert "Ann" in lines[1] and "Cleo" in lines[1] and "Dan" not in lines[1]


def test_lookup_reader_gets_at_most_20_tags():
    tags = [f"tag{i}" for i in range(40)]
    assert offered_tags(tags) == tuple(tags[:MAX_TAGS])
    assert MAX_TAGS == 20


@pytest.mark.parametrize("with_memories", [False, True])
def test_req1_one_huge_turn_is_cut_to_fit_the_desk(with_memories):
    """Trimming keeps the newest own turn whole, so a single giant turn is cut
    when the desk is drawn (the backup limit)."""
    module = _kai()
    if with_memories:
        module.graph.add_memory(
            "Your mother died in the fire.", "saw", about=[], turns=[1], importance=10
        )
    _say(module, 1, 5, "On and on about the road ahead and the rain. " * 400)
    desk = module.render_desk()
    assert estimate_prompt_tokens(desk) <= module.desk_budget
    assert estimate_prompt_tokens(desk) <= module.recent_budget + (60 if with_memories else 0)


def test_req1_key_memories_stay_in_their_share():
    module = Affinity3Module()
    for i in range(3):
        module.graph.add_memory(
            f"Defining moment {i}{LONG}{LONG}.", "did", about=[], turns=[i + 1], importance=10
        )
    _at_turn(module, 10)
    key = _section(module.render_desk(), KEY_HEADING)
    assert 1 <= len(key) < 3  # not all three fit in 10% of the desk
    assert estimate_prompt_tokens("\n".join([KEY_HEADING, *key])) <= module.key_budget


def test_req6_the_biggest_old_memory_about_someone_here_has_a_reserved_slot():
    """500 turns old, it loses to 8 fresh small ones on rank alone (4.1 vs 10);
    the reserved slot keeps it on the desk and a small one waits."""
    module = _kai()
    module.graph.add_memory(
        "Kai carried you home through the snow.",
        "did",
        about=["agent_kai"],
        turns=[100],
        importance=8,
        created_turn=100,
    )
    module.graph.add_memory(
        "Kai fixed your roof.",
        "did",
        about=["agent_kai"],
        turns=[100],
        importance=6,
        created_turn=100,
    )
    for i in range(8):
        module.graph.add_memory(
            f"Kai chatted {i}.",
            "did",
            about=["agent_kai"],
            turns=[600],
            importance=5,
            created_turn=600,
        )
    _at_turn(module, 600)
    here = _section(module.render_desk(present=["agent_kai"]), HERE_HEADING)
    memories = [line for line in here if line.startswith("- Kai ")]
    assert len(memories) == 8
    assert "- Kai carried you home through the snow." in memories  # the reserved one
    assert "- Kai fixed your roof." not in memories  # only one slot is reserved
