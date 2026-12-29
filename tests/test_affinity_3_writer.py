"""Affinity 3, Step 3: the memory writer, with a fake writer (no AI calls)."""

from __future__ import annotations

import json
from collections.abc import Callable

import pytest
from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME
from campaign_rpg_engine.llm.client import set_concurrent_llm_calls
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3.writer import (
    WriterBatch,
    apply_writer_reply,
    build_writer_prompt,
    parse_writer_reply,
    split_entries,
)
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.registry import create_module, create_module_from_state
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep

OWNER = "agent_me"


class FakeWriter:
    """Records every prompt; answers with scripted replies (a string or a function)."""

    def __init__(self, *replies: str | Callable[[str], str]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    def __call__(self, prompt: str, *, turn_number: int = 0) -> str:
        self.prompts.append(prompt)
        reply = self.replies.pop(0) if self.replies else "{}"
        return reply(prompt) if callable(reply) else reply

    @property
    def calls(self) -> int:
        return len(self.prompts)


@pytest.fixture(autouse=True)
def _one_call_at_a_time():
    set_concurrent_llm_calls(False)  # writer runs inline: no threads in these tests
    yield
    set_concurrent_llm_calls(True)


def _module(writer: FakeWriter, **cfg) -> Affinity3Module:
    module = create_module("affinity_3", **cfg)
    assert isinstance(module, Affinity3Module)
    module.writer = writer
    return module


def _ctx(n: int, turn: int, nearby=(("agent_kai", "Kai"),)) -> MemoryRecordContext:
    return MemoryRecordContext(
        agent_id=OWNER,
        turn_number=n,
        agent_name="Mira",
        nearby_agents=tuple(nearby),
        personality="A careful baker.",
        appearance="A woman in a flour-dusted apron.",
        session_turn=turn,
    )


def _say(module: Affinity3Module, n: int, turn: int, text: str, **kw) -> None:
    step = TurnStep(
        kind="speak", reasoning="", target=None, content=text, result=f"You say: {text}"
    )
    record = TurnRecord(turn_number=n, steps=[step], result=f"You say: {text}", reasoning="")
    module.record_turn(record, _ctx(n, turn, **kw))


def _see(module: Affinity3Module, turn: int, text: str, actor=("agent_kai", "Kai"), **kw) -> None:
    event = WitnessedEvent(turn, actor[0], actor[1], text, (1, 1), **kw)
    module.record_observation(event, MemoryObserveContext(observer_id=OWNER))


def _area(module: Affinity3Module, turn: int, text: str, **kw) -> None:
    event = WitnessedEvent(turn, AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME, text, (-1, -1), **kw)
    module.record_observation(event, MemoryObserveContext(observer_id=OWNER))


def _reply(**parts) -> str:
    return json.dumps(parts)


# ----------------------------------------------------------------------
# When it runs
# ----------------------------------------------------------------------


def test_writer_runs_every_ten_own_turns():
    writer = FakeWriter()
    module = _module(writer)
    for n in range(1, 10):
        _say(module, n, n, f"Line {n}.")
    assert writer.calls == 0
    _say(module, 10, 10, "Line 10.")
    assert writer.calls == 1
    assert module.filed_upto == len(module.notebook)
    assert "[turn 1] You did: You say: Line 1." in writer.prompts[0]
    assert "[turn 10] You did: You say: Line 10." in writer.prompts[0]


def test_interval_is_adjustable():
    writer = FakeWriter()
    module = _module(writer, writer_interval=3)
    for n in range(1, 7):
        _say(module, n, n, "Hi.")
    assert writer.calls == 2


def test_idle_character_makes_no_writer_calls():
    writer = FakeWriter()
    module = _module(writer, writer_interval=1)
    _say(module, 1, 1, "Hi.")
    assert writer.calls == 1
    # Nothing new since: no call, however often we ask.
    for _ in range(5):
        module.ensure_ready_for_turn()
    module._turns_since_attempt = 50
    module.ensure_ready_for_turn()
    assert writer.calls == 1


def test_unfiled_pile_triggers_the_writer_before_the_next_turn():
    writer = FakeWriter()
    module = _module(writer, writer_trigger_tokens=200)
    _say(module, 1, 1, "Here they come.")
    for turn in range(2, 40):
        _see(module, turn, f"Goblin {turn} swings an axe at Bran and misses by a hair.")
    # Watching others doesn't block their turns (concurrent calls are off) ...
    assert writer.calls == 0
    # ... but the pile is filed before this character acts again.
    module.ensure_ready_for_turn()
    assert writer.calls >= 1
    assert module.filed_upto == len(module.notebook)


def test_unfiled_pile_runs_in_the_background_when_allowed():
    set_concurrent_llm_calls(True)
    writer = FakeWriter()
    module = _module(writer, writer_trigger_tokens=200)
    for turn in range(1, 40):
        _see(module, turn, f"Goblin {turn} swings an axe at Bran and misses by a hair.")
    module.flush_for_save()
    assert writer.calls >= 1
    # Notes that came in after the run started wait for the next run.
    assert 0 < module.filed_upto <= len(module.notebook)
    assert module.unfiled_tokens() < module.writer_trigger_tokens


def test_huge_pile_is_split_into_calls_run_in_order():
    writer = FakeWriter()
    module = _module(writer, writer_trigger_tokens=200)
    module.writer_max_input_tokens = 300
    for turn in range(1, 60):
        _see(module, turn, f"Soldier {turn} falls in the battle at the ford.")
    module.ensure_ready_for_turn()
    assert writer.calls > 2
    # Each call files the turns after the previous one, oldest first.
    firsts = [int(p.split("Notes to file (turns ")[1].split("-")[0]) for p in writer.prompts]
    assert firsts == sorted(firsts)
    assert module.filed_upto == len(module.notebook)


def test_split_keeps_a_turn_together():
    module = _module(FakeWriter())
    for i in range(6):
        _see(module, 5, f"Event {i} on turn five with quite a few words in it.")
    _see(module, 6, "Then turn six.")
    chunks = split_entries(list(module.notebook.entries), 20, lambda t: len(t) // 4)
    assert [len(c) for c in chunks] == [6, 1]


# ----------------------------------------------------------------------
# Broken replies
# ----------------------------------------------------------------------


def test_broken_reply_keeps_notes_unfiled_and_play_goes_on():
    good = _reply(memories=[{"text": "Kai said hello.", "kind": "saw", "turns": [1]}])
    writer = FakeWriter("I'm sorry, I can't do JSON today.", good)
    module = _module(writer, writer_interval=2, writer_trigger_tokens=200)
    _say(module, 1, 1, "Hello Kai.")
    _say(module, 2, 2, "Nice day.")
    assert writer.calls == 1
    assert module.filed_upto == 0  # nothing filed
    assert module.graph.memories == ()
    module.ensure_ready_for_turn()  # doesn't raise: play goes on

    # A failed run isn't retried on every turn by the size trigger ...
    for turn in range(3, 30):
        _see(module, turn, f"Kai juggles flour sacks, number {turn}, while humming loudly.")
    module.ensure_ready_for_turn()
    assert writer.calls == 1
    # ... only at the next interval, which then files everything.
    _say(module, 3, 30, "Bye.")
    _say(module, 4, 31, "Really, bye.")
    assert writer.calls == 2
    assert "[turn 1]" in writer.prompts[1]
    assert module.filed_upto == len(module.notebook)
    assert [m.text for m in module.graph.memories] == ["Kai said hello."]


def test_failing_ai_call_keeps_notes_unfiled():
    def boom(prompt: str) -> str:
        raise RuntimeError("provider down")

    module = _module(FakeWriter(boom), writer_interval=1)
    _say(module, 1, 1, "Hi.")
    assert module.filed_upto == 0
    assert module._writer_failed


def test_parse_writer_reply():
    assert parse_writer_reply('```json\n{"memories": []}\n```')["memories"] == []
    assert parse_writer_reply('Sure! {"new_dots": []} Hope that helps.')["merges"] == []
    one = parse_writer_reply('{"memories": {"text": "Hi.", "kind": "did", "turns": [1]}}')
    assert one["memories"] == [{"text": "Hi.", "kind": "did", "turns": [1]}]
    for bad in ("", "[1, 2]", "{not json", '{"memories": "lots"}'):
        with pytest.raises(ValueError):
            parse_writer_reply(bad)


# ----------------------------------------------------------------------
# Checks before saving
# ----------------------------------------------------------------------


def _batch(module: Affinity3Module) -> WriterBatch:
    return WriterBatch(list(module.notebook.entries), OWNER, dict(module._directory))


def test_checks_drop_made_up_memories_and_unknown_links():
    module = _module(FakeWriter())
    _say(module, 1, 4, "Kai, where is the cellar key?")
    _see(module, 5, "Kai hands Mira a rusty key.")
    data = parse_writer_reply(
        _reply(
            new_dots=[{"id": "new_1", "kind": "thing", "name": "Rusty key"}],
            memories=[
                {
                    "text": "Kai gave you a rusty key.",
                    "kind": "saw",
                    "about": ["agent_kai", "new_1", "ghost_99", OWNER],
                    "turns": [5],
                    "importance": 15,
                },
                {"text": "Kai stole your horse.", "kind": "saw", "turns": [77]},
                {"text": "A dragon burned the mill.", "kind": "saw", "turns": [4]},
                {"text": "Ok.", "kind": "pondered", "turns": [4]},
            ],
        )
    )
    report = apply_writer_reply(module.graph, data, _batch(module))
    memories = module.graph.memories
    assert [m.text for m in memories] == ["Kai gave you a rusty key."]
    key = memories[0]
    assert key.importance == 10  # clamped
    assert key.turns == (5,)
    key_dot = module.graph.get_dot(key.about[1])
    assert key.about[0] == "agent_kai" and key_dot is not None and key_dot.name == "Rusty key"
    assert not module.graph.has_dot(OWNER)  # you are never a dot
    assert module.graph.get_dot("agent_kai").kind == "character"  # engine id kept
    assert len(report.dropped) == 5  # 2 bad links + 3 bad memories


def test_people_you_never_met_get_no_dot():
    module = _module(FakeWriter())
    _say(module, 1, 1, "Hello.")
    data = parse_writer_reply(
        _reply(
            new_dots=[{"id": "agent_zed", "kind": "character", "name": "Zed"}],
            relationships=[
                {"id": "agent_zed", "change": 2, "reason": "Zed was kind.", "turns": [1]}
            ],
        )
    )
    apply_writer_reply(module.graph, data, _batch(module))
    assert not module.graph.has_dot("agent_zed")


def test_relationships_become_feels_memories_and_stances():
    module = _module(FakeWriter())
    _say(module, 1, 3, "Thanks for waiting, Kai.")
    _see(module, 3, "Kai waits patiently.")
    data = parse_writer_reply(
        _reply(
            relationships=[
                {
                    "id": "agent_kai",
                    "change": 5,
                    "reason": "Kai waited while you found your words.",
                    "stance": "patient teacher.",
                    "importance": 6,
                }
            ]
        )
    )
    apply_writer_reply(module.graph, data, _batch(module))
    rel = module.graph.relationship("agent_kai")
    assert rel is not None
    assert rel.score == 2  # change clamped to +2
    assert rel.stance == "patient teacher."
    assert rel.reasons[0].turns == (3,)  # turns filled in from where Kai appears
    desk = module.render_desk(present=["agent_kai"])
    assert "patient teacher: Kai waited while you found your words (+2)." in desk


def test_impressions_event_notes_and_merges():
    module = _module(FakeWriter())
    module.graph.add_dot("character", "Kai", dot_id="agent_kai")
    old = module.graph.add_memory(
        "Kai knew only greetings.", "knows", about=["agent_kai"], turns=[0], importance=4
    )
    war = module.graph.add_dot("event", "The war")
    _see(module, 8, "Kai asks the price of bread in halting words.")
    _area(module, 8, "News: the northern war took Ashford.", fact=True)
    data = parse_writer_reply(
        _reply(
            new_dots=[{"id": "new_1", "kind": "event", "name": "The northern war"}],
            memories=[
                {
                    "text": "Kai handled greetings but struggled with prices.",
                    "kind": "knows",
                    "about": ["agent_kai"],
                    "turns": [8],
                    "replaces": old.id,
                }
            ],
            merges=[{"from": "new_1", "into": war.id}],
            event_notes=[{"id": war.id, "note": "The war reached Ashford."}],
        )
    )
    apply_writer_reply(module.graph, data, _batch(module))
    active = [m.text for m in module.graph.active_memories()]
    assert active == ["Kai handled greetings but struggled with prices."]
    dots = module.graph.dots()
    assert dots[war.id].note == "The war reached Ashford."
    assert "The northern war" in dots[war.id].aliases
    assert sum(1 for d in dots.values() if d.kind == "event") == 1


def test_merges_never_join_people():
    module = _module(FakeWriter())
    _see(module, 1, "Kai waves.")
    _see(module, 1, "Lina waves.", actor=("agent_lina", "Lina"))
    data = parse_writer_reply(_reply(merges=[{"from": "agent_kai", "into": "agent_lina"}]))
    report = apply_writer_reply(module.graph, data, _batch(module))
    assert report.merges == 0


# ----------------------------------------------------------------------
# Prompt
# ----------------------------------------------------------------------


def test_prompt_has_identity_people_dots_and_notes_in_order():
    module = _module(FakeWriter())
    module.graph.add_dot("place", "The bakery", note="Where you work.")
    module.graph.add_dot("character", "Kai", dot_id="agent_kai")
    module.graph.set_stance("agent_kai", "friendly rival", turn=0)
    _say(module, 1, 2, "Morning! Off to the bakery.")
    _area(module, 2, "The bells ring.")
    _see(module, 3, "Kai unlocks the door.", fact=True)
    prompt = build_writer_prompt(
        module.graph,
        _batch(module),
        agent_name="Mira",
        personality="A careful baker.",
        appearance="Flour-dusted apron.",
        present=["agent_kai"],
    )
    assert prompt.startswith("You file memories for Mira")
    assert prompt.index("A careful baker.") < prompt.index("People (use these exact ids):")
    assert "- Kai (id agent_kai): you feel +0 toward them, stance: friendly rival" in prompt
    assert "- The bakery (id place_1, place): Where you work." in prompt
    assert prompt.rstrip().endswith("[turn 3] You noticed: Kai unlocks the door. [certain]")
    assert "Notes to file (turns 2-3):" in prompt
    assert "[turn 2] Around you: The bells ring." in prompt
    assert "Environment" not in prompt and AREA_EVENT_ACTOR_ID not in prompt


def test_writer_never_learns_who_the_player_is():
    writer = FakeWriter()
    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Hero", position=(2, 0), memory_module="affinity_3", is_player=True)
    mira = session.get_agent("Mira")
    hero = session.get_agent("Hero")
    assert mira is not None and hero is not None
    for agent in (mira, hero):
        agent.memory.module.writer = writer
        agent.memory.module.writer_interval = 1
    turn = AgentCompoundTurn(reasoning="Greet.", action="emote", target=None, verb="waves")
    assert session.run_compound_turn(turn, agent_id=hero.id).ok
    assert session.run_compound_turn(turn, agent_id=mira.id).ok
    assert writer.calls == 2
    for prompt in writer.prompts:
        assert "player" not in prompt.lower()


# ----------------------------------------------------------------------
# Save, load, undo, inactive, whole session
# ----------------------------------------------------------------------


def test_writer_state_saves_and_loads():
    writer = FakeWriter(
        _reply(memories=[{"text": "You greeted Kai.", "kind": "did", "turns": [1]}])
    )
    module = _module(writer, writer_interval=2)
    _say(module, 1, 1, "Hi Kai.")
    _say(module, 2, 2, "Bye Kai.")
    _say(module, 3, 3, "Back again.")
    state = module.export_state()
    json.dumps(state)
    loaded = create_module_from_state("affinity_3", state)
    assert loaded.export_state() == state
    assert loaded.filed_upto == module.filed_upto == 2
    assert loaded.writer_interval == 2
    assert loaded._directory == {"agent_kai": "Kai"}


def test_undo_drops_a_writer_result_for_the_old_state():
    module = _module(FakeWriter(), writer_interval=1)
    before = module.export_state()

    def undo_midway(prompt: str) -> str:
        module.restore_state(before)  # GM hits undo while the writer is busy
        return _reply(memories=[{"text": "You said hi.", "kind": "did", "turns": [1]}])

    module.writer = FakeWriter(undo_midway)
    _say(module, 1, 1, "Hi.")
    assert module.export_state() == before
    assert module.graph.memories == ()


def test_inactive_character_makes_no_writer_calls():
    writer = FakeWriter()
    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Bran", position=(2, 0), memory_module="affinity_3")
    mira = session.get_agent("Mira")
    bran = session.get_agent("Bran")
    assert mira is not None and bran is not None
    mira.memory.module.writer = writer
    mira.memory.module.writer_trigger_tokens = 200
    session.set_agent_inactive(mira.id)
    turn = AgentCompoundTurn(reasoning="Talk.", action="emote", target=None, verb="waves")
    for _ in range(30):
        assert session.run_compound_turn(turn, agent_id=bran.id).ok
        session.emit_area_event("The battle rages on, with shouting and clashing steel everywhere.")
    assert writer.calls == 0


def test_whole_session_files_memories_onto_the_desk():
    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Kai", position=(2, 0), memory_module="affinity_3")
    mira = session.get_agent("Mira")
    kai = session.get_agent("Kai")
    assert mira is not None and kai is not None

    def file_it(prompt: str) -> str:
        return _reply(
            memories=[
                {
                    "text": "Kai won the cookie contest.",
                    "kind": "saw",
                    "about": [kai.id],
                    "turns": [2],
                    "importance": 8,
                }
            ]
        )

    module = mira.memory.module
    module.writer = FakeWriter(file_it)
    module.writer_interval = 2
    wave = AgentCompoundTurn(reasoning="Hi.", action="emote", target=None, verb="waves")
    assert session.run_compound_turn(wave, agent_id=mira.id).ok
    session.emit_area_event("Kai won the cookie contest.", fact=True, about=[kai.id])
    assert session.run_compound_turn(wave, agent_id=kai.id).ok
    assert session.run_compound_turn(wave, agent_id=mira.id).ok
    assert module.writer.calls == 1
    assert "- Kai won the cookie contest." in session.build_prompt(mira.id)


def test_prompt_shows_recent_memories_so_they_are_not_saved_again():
    module = _module(FakeWriter())
    module.graph.add_dot("character", "Grixa", dot_id="agent_grixa")
    mill = module.graph.add_dot("place", "The far mill").id
    for turn in range(1, 21):
        module.graph.add_memory(
            f"Grixa chanted the scoreboard ({turn}).",
            "saw",
            about=["agent_grixa"],
            turns=[turn],
            importance=2,
        )
    module.graph.add_memory(
        "You promised to bake for the fair.", "did", about=[], turns=[21], importance=7
    )
    module.graph.add_memory(
        "The far mill burned down.", "told", about=[mill], turns=[22], importance=5
    )
    _see(module, 30, "Grixa chants the scoreboard again.", actor=("agent_grixa", "Grixa"))
    prompt = build_writer_prompt(module.graph, _batch(module), agent_name="Barnaby")
    shown = prompt.split("Memories you already have (don't save these again):\n")[1]
    shown = shown.split("\n\n")[0].splitlines()
    assert len(shown) == 15  # only the newest
    assert shown[-1].endswith("[turn 21] You promised to bake for the fair.")
    assert shown[-1].startswith("- (id m_")  # ids, so a summary can cover them
    assert any(x.endswith("[turn 20] Grixa chanted the scoreboard (20).") for x in shown)
    assert not any("scoreboard (5)." in x for x in shown)  # too old for this list...
    pile = prompt.split("Piles to sum up (small")[1]
    assert "scoreboard (5)." in pile  # ...but shown in the pile to sum up
    assert "far mill burned" not in prompt  # not about anyone or anything here
    assert "Fold repeats into one memory" in prompt


def test_almost_right_replies_never_break_filing():
    """Odd shapes from a cheap model: each bad item is dropped, good ones still filed."""
    module = _module(FakeWriter())
    _say(module, 1, 4, "Kai, where is the key?")
    _see(module, 5, "Kai hands Mira a rusty key.")
    data = parse_writer_reply(
        _reply(
            new_dots=[
                {"id": "new_1", "kind": "thing", "name": "Rusty key", "aliases": "the key"},
                {"id": "new_2", "kind": "thing", "name": ["not", "a", "string"]},
                {"id": "new_3", "kind": "place", "name": "Cellar", "aliases": [1, None, "cellar"]},
                "just a string",
                {"id": "new_4", "kind": "character", "name": "Kai"},
            ],
            memories=[
                {
                    "text": "Kai gave you the rusty key.",
                    "kind": "saw",
                    "about": "Kai",
                    "turns": "5",
                },
                {
                    "text": "Kai handed you the key by the cellar.",
                    "kind": "SAW",
                    "about": ["new_3", 7],
                    "turns": [5.0],
                    "importance": "7.6",
                },
                {
                    "text": "You asked about the key.",
                    "kind": "did",
                    "turns": [4],
                    "importance": "very",
                },
                {"text": None, "kind": "did", "turns": [4]},
                {
                    "text": "Kai told you the key is old.",
                    "kind": "told",
                    "turns": [5],
                    "told_by": "Kai",
                    "about": ["new_4", "new_1"],
                },
                {
                    "text": "Kai handed over the key.",
                    "kind": "knows",
                    "turns": [5],
                    "replaces": ["m_1"],
                },
            ],
            relationships=[
                {"name": "Kai", "change": "1", "reason": "Kai helped you find the key."},
                {"id": None, "change": 2, "reason": "Nobody."},
                {"id": "agent_kai", "change": float("nan"), "stance": ["helpful"]},
            ],
            event_notes={"id": "new_3", "note": "not an event"},
            merges=[{"from": "new_1"}, ["new_1", "new_3"]],
        ).replace("NaN", "null")
    )
    report = apply_writer_reply(module.graph, data, _batch(module))
    graph = module.graph
    texts = [m.text for m in graph.memories]
    assert texts == [
        "Kai gave you the rusty key.",
        "Kai handed you the key by the cellar.",
        "You asked about the key.",
        "Kai told you the key is old.",
        "Kai handed over the key.",
        "Kai helped you find the key.",
    ]
    by_text = {m.text: m for m in graph.memories}
    assert by_text["Kai gave you the rusty key."].about == ("agent_kai",)  # name -> id
    assert by_text["Kai handed you the key by the cellar."].importance == 8
    assert by_text["Kai handed you the key by the cellar."].turns == (5,)
    assert by_text["You asked about the key."].importance == 4  # default
    assert by_text["Kai told you the key is old."].told_by == "agent_kai"
    assert by_text["Kai handed over the key."].replaces is None
    dots = {d.name: d for d in graph.dots().values()}
    assert dots["Rusty key"].aliases == ("the key",)  # not split into letters
    assert dots["Cellar"].aliases == ("cellar",)
    assert set(dots) == {"Rusty key", "Cellar", "Kai"}
    rel = graph.relationship("agent_kai")
    assert rel is not None and rel.score == 1
    assert report.dropped  # the bad items were reported, nothing raised


def test_impressions_are_capped_per_person_and_stances_replace():
    from campaign_rpg_engine.memory_modules.affinity_3.writer import MAX_IMPRESSIONS_PER_PERSON

    module = _module(FakeWriter())
    for turn in range(1, 6):
        _see(module, turn, f"Kai reads the market sign aloud ({turn}).")
    graph = module.graph
    texts = [f"Kai can read market signs ({t})." for t in range(1, MAX_IMPRESSIONS_PER_PERSON + 2)]
    for i, text in enumerate(texts, start=1):
        data = parse_writer_reply(
            _reply(
                memories=[{"text": text, "kind": "knows", "about": ["agent_kai"], "turns": [i]}],
                relationships=[{"id": "agent_kai", "stance": f"stance {i}"}],
            )
        )
        apply_writer_reply(graph, data, _batch(module))
    current = [m.text for m in graph.active_memories() if m.kind == "knows"]
    assert len(current) == MAX_IMPRESSIONS_PER_PERSON
    assert texts[0] not in current  # the oldest was replaced, not deleted
    assert texts[0] in [m.text for m in graph.memories]
    rel = graph.relationship("agent_kai")
    assert rel is not None and rel.stance == f"stance {len(texts)}"
    # Impressions now live in people notes: the prompt asks for skills there instead.
    prompt = build_writer_prompt(graph, _batch(module), agent_name="Mira")
    assert "current impression" not in prompt
    assert "what they're good or bad at" in prompt


# ----------------------------------------------------------------------
# Step 5: lorebook titles and claims
# ----------------------------------------------------------------------


def _lore_entry(uid: int, comment: str, keys: list[str], *, constant: bool = False) -> dict:
    return {
        "uid": uid,
        "key": keys,
        "keysecondary": [],
        "comment": comment,
        "content": f"All about {comment or keys[0]}.",
        "constant": constant,
        "disable": False,
        "selective": False,
        "selectiveLogic": 0,
        "order": uid,
    }


def test_writer_gets_the_lore_titles_the_character_sees():
    from campaign_rpg_engine.session import Session

    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    mira = session.get_agent("Mira")
    assert mira is not None
    module = mira.memory.module
    assert isinstance(module, Affinity3Module)
    session.load_lorebook_from_dict(
        {
            "entries": {
                "0": _lore_entry(0, "The world", ["world"], constant=True),
                "1": _lore_entry(1, "The portal", ["portal"]),
                "2": _lore_entry(2, "", ["dragon"]),  # no title: first key is used
            }
        },
        filename="world.lorebook.json",
    )
    session.build_prompt(mira.id)
    assert module.lore_titles == ("The world",)  # nobody mentioned the portal yet
    session.emit_area_event("A portal opens and a dragon flies out.")
    session.build_prompt(mira.id)
    assert module.lore_titles == ("The world", "The portal", "dragon")
    # Saved, and shown to the writer as "already known".
    copy = create_module_from_state("affinity_3", module.export_state())
    assert isinstance(copy, Affinity3Module) and copy.lore_titles == module.lore_titles
    writer = FakeWriter()
    module.writer = writer
    for _n in range(10):
        assert session.run_compound_turn(_wave_turn(), agent_id=mira.id).ok
    module.ensure_ready_for_turn()
    assert writer.prompts
    assert "Lore you already know" in writer.prompts[-1]
    assert "- The portal" in writer.prompts[-1]


def _wave_turn() -> AgentCompoundTurn:
    return AgentCompoundTurn(reasoning="Greet.", action="emote", target=None, verb="waves")


def test_a_saw_memory_of_something_only_heard_becomes_told():
    module = _module(FakeWriter())
    _see(module, 3, 'Grik says: "Mira escaped through the sewers!"', actor=("agent_grik", "Grik"))
    _see(module, 4, "Kai opens the gate.")
    data = parse_writer_reply(
        _reply(
            memories=[
                # Only heard: becomes told, by Grik.
                {"text": "Mira escaped through the sewers.", "kind": "saw", "turns": [3]},
                # Says it was seen: dropped instead of guessing new wording.
                {"text": "You saw Mira escape through the sewers.", "kind": "saw", "turns": [3]},
                # Really seen: unchanged.
                {
                    "text": "Kai opened the gate.",
                    "kind": "saw",
                    "about": ["agent_kai"],
                    "turns": [4],
                },
                # Seeing someone speak is seeing them.
                {
                    "text": "Grik shouted at you.",
                    "kind": "saw",
                    "about": ["agent_grik"],
                    "turns": [3],
                },
                # told without told_by: the only speaker is filled in.
                {"text": "Grik told you about the sewers.", "kind": "told", "turns": [3]},
            ]
        )
    )
    directory = {**module._directory, "agent_grik": "Grik"}
    batch = WriterBatch(list(module.notebook.entries), OWNER, directory)
    report = apply_writer_reply(module.graph, data, batch)
    by_text = {m.text: m for m in module.graph.memories}
    heard = by_text["Mira escaped through the sewers."]
    assert heard.kind == "told" and heard.told_by == "agent_grik"
    assert "You saw Mira escape through the sewers." not in by_text
    assert any("only heard from Grik" in d for d in report.dropped)
    assert by_text["Kai opened the gate."].kind == "saw"
    assert by_text["Grik shouted at you."].kind == "saw"
    assert by_text["Grik told you about the sewers."].told_by == "agent_grik"
    assert report.claims_fixed == 1


def test_facts_and_narration_count_as_seen():
    module = _module(FakeWriter())
    _see(
        module,
        3,
        'Grik says: "The goblin is down!"',
        actor=("agent_grik", "Grik"),
    )
    _area(module, 3, "Goblin 3 is downed by Bran.", fact=True)
    data = parse_writer_reply(
        _reply(memories=[{"text": "Goblin 3 went down.", "kind": "saw", "turns": [3]}])
    )
    directory = {**module._directory, "agent_grik": "Grik"}
    apply_writer_reply(
        module.graph, data, WriterBatch(list(module.notebook.entries), OWNER, directory)
    )
    assert [m.kind for m in module.graph.memories] == ["saw"]


# ----------------------------------------------------------------------
# Consolidation: a summary covers a pile of small memories
# ----------------------------------------------------------------------


def test_a_summary_covers_a_pile_and_keeps_the_old_ones():
    module = _module(FakeWriter())
    graph = module.graph
    graph.add_dot("character", "Kai", dot_id="agent_kai")
    pile = [
        graph.add_memory(
            f"Kai gloated about winning the cookie contest ({t}).",
            "saw",
            about=["agent_kai"],
            turns=[t],
            importance=3,
        )
        for t in range(1, 9)
    ]
    big = graph.add_memory(
        "Kai won the cookie contest.", "saw", about=["agent_kai"], turns=[1], importance=8
    )
    feel = graph.add_memory(
        "Kai's gloating annoyed you.",
        "feels",
        about=["agent_kai"],
        turns=[2],
        importance=3,
        change=-1,
    )
    _see(module, 20, "Kai hums.")
    prompt = build_writer_prompt(graph, _batch(module), agent_name="Mira")
    assert "Piles to sum up (small" in prompt and pile[0].id in prompt
    data = parse_writer_reply(
        _reply(
            memories=[
                {
                    "text": "Kai kept gloating about winning the cookie contest all afternoon.",
                    "kind": "saw",
                    "about": ["agent_kai"],
                    "covers": [m.id for m in pile] + [big.id, feel.id, "m_999"],
                    "importance": 4,
                },
                {"text": "One alone.", "kind": "saw", "covers": [pile[0].id]},
                {"text": "Kai is a gloater.", "kind": "knows", "covers": [pile[1].id, pile[2].id]},
            ]
        )
    )
    report = apply_writer_reply(graph, data, _batch(module))
    assert report.summaries == 1
    summary = graph.memories[-1]
    assert summary.covers == tuple(m.id for m in pile)  # big, feels and unknown left out
    assert summary.turns == tuple(range(1, 9))
    active = {m.id for m in graph.active_memories()}
    assert not active & {m.id for m in pile}  # hidden behind the summary...
    assert {big.id, feel.id, summary.id} <= active  # ...big events and feelings stay
    assert len(graph.memories) == 11  # nothing deleted
    rel = graph.relationship("agent_kai")
    assert rel is not None and rel.score == -1  # the ledger is untouched
    assert "One alone." not in [m.text for m in graph.memories]  # needs two to cover
    copy = create_module_from_state("affinity_3", module.export_state())
    assert isinstance(copy, Affinity3Module)
    assert copy.graph.memories[-1].covers == summary.covers
    assert "Piles to sum up (small" not in build_writer_prompt(
        graph, _batch(module), agent_name="Mira"
    )


# ----------------------------------------------------------------------
# Smaller desk: filed turns, strict filing, people notes
# ----------------------------------------------------------------------


def test_filed_turns_leave_the_recent_turns():
    from campaign_rpg_engine.memory_modules.affinity_3.module import FILED_OWN_TURNS_KEPT

    module = _module(FakeWriter())
    for n in range(1, 11):
        _say(module, n, n, f"Line {n}.")
    recent = module.render_recent()
    # Filed after turn 10: only the newest filed own turns stay word for word.
    assert "Line 10." in recent and f"Line {10 - FILED_OWN_TURNS_KEPT + 1}." in recent
    assert f"Line {10 - FILED_OWN_TURNS_KEPT}." not in recent
    _say(module, 11, 11, "Line 11.")  # unfiled notes always show
    assert "Line 11." in module.render_recent()
    # Without filing (a failing writer), nothing is dropped early.
    stuck = _module(FakeWriter("not json"))
    for n in range(1, 11):
        _say(stuck, n, n, f"Line {n}.")
    assert "Line 1." in stuck.render_recent()


def test_strict_filing_keeps_only_the_most_important_few():
    from campaign_rpg_engine.memory_modules.affinity_3.writer import (
        MAX_NEW_MEMORIES,
        MIN_IMPORTANCE,
    )

    module = _module(FakeWriter())
    for turn in range(1, 9):
        _see(module, turn, f'Kai says: "Line {turn} about the key."')
    memories = [
        {"text": f"Kai talked about the key ({t}).", "kind": "told", "turns": [t], "importance": t}
        for t in range(1, 9)
    ]
    report = apply_writer_reply(
        module.graph, parse_writer_reply(_reply(memories=memories)), _batch(module)
    )
    kept = sorted(m.importance for m in module.graph.memories)
    assert kept == list(range(8 - MAX_NEW_MEMORIES + 1, 9))  # the most important ones
    assert all(i >= MIN_IMPORTANCE for i in kept)
    assert any("too small" in d for d in report.dropped)
    assert any("over the limit" in d for d in report.dropped)
    prompt = build_writer_prompt(module.graph, _batch(module), agent_name="Mira")
    assert "Talk is not a moment by itself" in prompt
    assert "A plan, promise or guess" in prompt


def test_people_notes_give_one_line_per_person():
    module = _module(FakeWriter())
    _see(module, 3, 'Kai says: "I teach at the market school."')
    data = parse_writer_reply(
        _reply(
            people_notes=[
                {"id": "agent_kai", "note": "Your teacher from the market school."},
                {"id": "agent_nobody", "note": "Never met."},
                {"name": "Kai", "note": "x" * 400},
            ],
            relationships=[{"id": "agent_kai", "change": 1, "reason": "Kai offered to teach you."}],
        )
    )
    report = apply_writer_reply(module.graph, data, _batch(module))
    assert report.people_notes == 1
    dot = module.graph.get_dot("agent_kai")
    assert dot is not None and dot.note == "Your teacher from the market school."
    assert any("too long" in d for d in report.dropped)
    # The writer sees the note next time (to update it), and the desk shows one line.
    prompt = build_writer_prompt(module.graph, _batch(module), agent_name="Mira")
    assert "your note: Your teacher from the market school." in prompt
    desk = module.render_desk(present=["agent_kai"])
    line = next(x for x in desk.splitlines() if x.startswith("- Kai: "))
    assert line.startswith("- Kai: Your teacher from the market school. ")
    assert "Kai (1)" in line and "Kai offered to teach you (+1)" in line


def test_writer_sees_the_big_old_memory_about_something_named():
    module = _module(FakeWriter())
    graph = module.graph
    contest = graph.add_dot("event", "Cookie contest").id
    graph.add_dot("character", "Kai", dot_id="agent_kai")
    graph.add_memory("You won the cookie contest.", "did", about=[contest], turns=[5], importance=9)
    for t in range(100, 130):  # lots of newer memories about Kai
        graph.add_memory(
            f"Kai picked up his kid ({t}).", "saw", about=["agent_kai"], turns=[t], importance=3
        )
    _see(module, 500, 'Kai says: "Someone won the cookie contest against a great baker."')
    prompt = build_writer_prompt(graph, _batch(module), agent_name="Grixa")
    shown = prompt.split("Memories you already have (don't save these again):\n")[1]
    assert "You won the cookie contest." in shown.split("\n\n")[0]


def test_feelings_name_the_person_and_show_once():
    module = _module(FakeWriter())
    _see(module, 3, 'Kai says: "Your bread is the best in town!"')
    data = parse_writer_reply(
        _reply(
            relationships=[
                {
                    "id": "agent_kai",
                    "change": 1,
                    "reason": "He praised your bread as the best in town.",
                }
            ]
        )
    )
    apply_writer_reply(module.graph, data, _batch(module))
    reason = module.graph.memories[-1]
    assert reason.text == "Kai praised your bread as the best in town."
    assert "what they're good or bad at" in build_writer_prompt(
        module.graph, _batch(module), agent_name="Mira"
    )
    desk = module.render_desk(present=["agent_kai"])
    # Shown once, as a reason on Kai's line, not again as its own line.
    assert desk.count("Kai praised your bread as the best in town") == 1
    assert "- Kai praised your bread" not in desk


def test_ordinary_did_and_saw_need_importance_4():
    module = _module(FakeWriter())
    for turn in range(1, 5):
        _see(module, turn, f'Kai says: "Line {turn}."')
    memories = [
        {
            "text": "You tapped the floor and heard nothing.",
            "kind": "did",
            "turns": [1],
            "importance": 3,
        },
        {"text": "Kai paced by the door.", "kind": "saw", "turns": [2], "importance": 3},
        {
            "text": "Kai said the key is under the mat.",
            "kind": "told",
            "turns": [3],
            "importance": 3,
        },
        {"text": "You lent Kai your knife.", "kind": "did", "turns": [4], "importance": 4},
    ]
    report = apply_writer_reply(
        module.graph, parse_writer_reply(_reply(memories=memories)), _batch(module)
    )
    kept = {m.text for m in module.graph.memories}
    assert kept == {"Kai said the key is under the mat.", "You lent Kai your knife."}
    assert sum("too small" in d for d in report.dropped) == 2


def test_a_pile_of_five_is_shown_for_summing_up():
    from campaign_rpg_engine.memory_modules.affinity_3.writer import PILE_AT

    module = _module(FakeWriter())
    graph = module.graph
    graph.add_dot("character", "Kai", dot_id="agent_kai", turn=0)
    for t in range(1, PILE_AT + 1):
        graph.add_memory(
            f"Kai searched the wall ({t}).",
            "saw",
            about=["agent_kai"],
            turns=[t],
            importance=4,
            created_turn=t,
        )
    _see(module, 6, 'Kai says: "Again."')
    prompt = build_writer_prompt(graph, _batch(module), agent_name="Mira")
    assert PILE_AT == 5 and "Piles to sum up (small" in prompt
