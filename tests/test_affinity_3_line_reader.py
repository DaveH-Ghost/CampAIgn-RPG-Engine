"""Affinity 3 line reader: one small read per heard line, shared and saved."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.llm.client import set_concurrent_llm_calls
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory_modules.affinity_3.line_reader import (
    READER_INSTRUCTIONS,
    SHARED_READER,
    LineReading,
    build_reader_prompt,
    parse_reader_reply,
)
from campaign_rpg_engine.memory_modules.registry import create_module_from_state
from campaign_rpg_engine.session import Session

TAGS = ("kitchen", "room", "table")


class FakeReader:
    """Says "recall" for lines with a question mark; counts calls."""

    def __init__(self, fail: bool = False) -> None:
        self.prompts: list[str] = []
        self.fail = fail

    def __call__(self, prompt: str, *, turn_number: int = 0) -> str:
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("provider down")
        line = prompt.rsplit("LINE: ", 1)[-1]
        if "?" not in line:
            return "no"
        return "table 1"


@pytest.fixture(autouse=True)
def _fresh_reader():
    SHARED_READER.clear()
    yield
    SHARED_READER.clear()
    set_concurrent_llm_calls(True)


def test_parse_reader_reply():
    assert parse_reader_reply("table 1", TAGS) == LineReading(order=1, tag="table")
    assert parse_reader_reply("Room -1.", TAGS) == LineReading(order=-1, tag="room")
    assert parse_reader_reply("- 2", TAGS) == LineReading(order=2)
    assert parse_reader_reply("kitchen", TAGS) == LineReading(tag="kitchen")
    assert parse_reader_reply("small room 3", ("small room",)) == LineReading(3, "small room")
    # A tag that wasn't offered is dropped; with no tag and no position, nothing is kept.
    assert parse_reader_reply("テーブル 1", TAGS) == LineReading(order=1)
    assert parse_reader_reply("- 0", TAGS) is None
    assert parse_reader_reply("no", TAGS) is None
    assert parse_reader_reply("", TAGS) is None
    # Old saves with "type" and "words" still load.
    old = {"type": "order", "order": 2, "words": ["Anne"]}
    assert LineReading.from_state(old) == LineReading(order=2)


def test_prompt_puts_the_fixed_instructions_first():
    prompt = build_reader_prompt("Mika さん、最初のテーブルは何を頼んだ？", TAGS)
    assert prompt.startswith(READER_INSTRUCTIONS)
    assert prompt.endswith(
        "TAGS: kitchen, room, table\nLINE: Mika さん、最初のテーブルは何を頼んだ？"
    )
    assert build_reader_prompt("Hi", ()).endswith("TAGS: (none)\nLINE: Hi")


def _cafe(reader: FakeReader):
    s = Session.from_default()
    for aid in [a.id for a in s.area.agents]:
        s.delete_agent(aid)
    s.create_area(area_id="cafe", width=6, height=4, tags=["room"])
    for area_id in list(s.areas):
        if area_id != "cafe":
            s.delete_area(area_id)
    s.create_object(
        name="Table 1", position=(1, 1), area_id="cafe", blocks_movement=False, tags=["table"]
    )
    people = {}
    for name, pos, module in (
        ("Mika", (0, 3), "affinity_3"),
        ("Bob", (5, 0), "affinity_3"),
        ("Anne", (5, 3), "recent_turns"),
    ):
        agent = s.create_agent(name=name, position=pos, area_id="cafe", memory_module=module).agent
        if module == "affinity_3":
            agent.memory._module.reader = reader
        people[name] = agent
    return s, people


def _readings(agent) -> dict[int, LineReading]:
    module = agent.memory._module
    module.ensure_ready_for_turn()
    return dict(module._readings)


@pytest.mark.parametrize("background", [False, True])
def test_one_read_per_line_shared_by_every_listener(background):
    set_concurrent_llm_calls(background)
    reader = FakeReader()
    s, p = _cafe(reader)
    say = AgentCompoundTurn(reasoning="x", action="none", say="What did the first table order?")
    assert s.run_compound_turn(say, agent_id=p["Anne"].id).ok
    mika, bob = _readings(p["Mika"]), _readings(p["Bob"])
    assert len(reader.prompts) == 1  # one call for both listeners
    assert "TAGS: room, table" in reader.prompts[0]
    expected = LineReading(order=1, tag="table")
    assert list(mika.values()) == [expected] and list(bob.values()) == [expected]

    # Not a question: read, but nothing saved.
    hello = AgentCompoundTurn(reasoning="x", action="none", say="Lovely weather.")
    assert s.run_compound_turn(hello, agent_id=p["Anne"].id).ok
    assert len(_readings(p["Mika"])) == 1 and len(reader.prompts) == 2

    # A move isn't read; a character's own lines aren't read.
    walk = AgentCompoundTurn(reasoning="x", move="4,3", action="none")
    assert s.run_compound_turn(walk, agent_id=p["Anne"].id).ok
    own = AgentCompoundTurn(reasoning="x", action="none", say="Who ordered tea?")
    assert s.run_compound_turn(own, agent_id=p["Mika"].id).ok
    _readings(p["Bob"])  # Bob heard it; read before his turn at the latest
    assert len(reader.prompts) == 3  # only Bob hearing Mika's question

    # GM narration is read; engine facts aren't.
    assert s.emit_area_event("The traveler asks: where was the first room?").ok
    assert s.emit_area_event("Anne collapses.", fact=True).ok
    _readings(p["Mika"])
    assert len(reader.prompts) == 4


def test_no_tags_close_by_means_no_read():
    reader = FakeReader()
    s, p = _cafe(reader)
    s.edit_area("cafe", tags=[])
    s.edit_object([o for o in s.area.objects if o.name == "Table 1"][0].id, tags=[])
    say = AgentCompoundTurn(reasoning="x", action="none", say="What did the first table order?")
    assert s.run_compound_turn(say, agent_id=p["Anne"].id).ok
    assert _readings(p["Mika"]) == {} and reader.prompts == []


def test_readings_are_saved_and_a_failed_read_changes_nothing():
    set_concurrent_llm_calls(False)
    s, p = _cafe(FakeReader())
    say = AgentCompoundTurn(reasoning="x", action="none", say="Who sat at table one?")
    assert s.run_compound_turn(say, agent_id=p["Anne"].id).ok
    module = p["Mika"].memory._module
    module.flush_for_save()
    restored = create_module_from_state("affinity_3", module.export_state())
    assert restored._readings == module._readings and restored._readings

    broken = FakeReader(fail=True)
    s2, p2 = _cafe(broken)
    assert s2.run_compound_turn(say, agent_id=p2["Anne"].id).ok
    assert _readings(p2["Mika"]) == {} and broken.prompts  # tried, no label, no error
