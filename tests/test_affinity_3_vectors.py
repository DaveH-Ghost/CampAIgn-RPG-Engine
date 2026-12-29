"""Affinity 3 memory search: packed vectors, the writer's search, desk recall."""

from __future__ import annotations

import re
import zlib

import pytest
from campaign_rpg_engine.llm.client import set_concurrent_llm_calls
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3 import module as module_mod
from campaign_rpg_engine.memory_modules.affinity_3.vectors import (
    VECTOR_DIMS,
    MemoryIndex,
    pack,
    similarity,
)
from campaign_rpg_engine.memory_modules.base import MemoryRecordContext
from campaign_rpg_engine.memory_modules.registry import create_module, create_module_from_state
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep

OWNER = "agent_me"
COOKIE = "You won the cookie contest against Barnaby by eating four cookies."


class FakeEmbedder:
    """Bag of words: texts sharing words get close vectors. Counts calls."""

    def __init__(self, model: str = "fake-embed", fail: bool = False) -> None:
        self.model = model
        self.fail = fail
        self.calls: list[list[str]] = []

    def __call__(self, texts: list[str]):
        self.calls.append(list(texts))
        if self.fail:
            raise RuntimeError("embedding provider down")
        vectors = []
        for text in texts:
            vec = [0.0] * 512
            for word in re.findall(r"[a-z]{3,}", text.lower()):
                vec[zlib.crc32(word.encode()) % VECTOR_DIMS] += 1.0
            vectors.append(vec)
        return self.model, vectors


class FakeWriter:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def __call__(self, prompt: str, *, turn_number: int = 0) -> str:
        self.prompts.append(prompt)
        return "{}"


@pytest.fixture(autouse=True)
def _one_call_at_a_time():
    set_concurrent_llm_calls(False)
    yield
    set_concurrent_llm_calls(True)


def _module(embedder=None) -> tuple[Affinity3Module, FakeWriter]:
    module = create_module("affinity_3")
    assert isinstance(module, Affinity3Module)
    writer = FakeWriter()
    module.writer = writer
    module.embedder = embedder
    graph = module.graph
    graph.add_dot("character", "Kai", dot_id="agent_kai", turn=1)
    graph.add_dot("character", "Barnaby", dot_id="agent_barnaby", turn=1)
    # An old memory about someone who isn't here or named in the new notes...
    graph.add_memory(
        COOKIE, "did", about=["agent_barnaby"], turns=[1], importance=5, created_turn=1
    )
    # ...buried under many newer ones about Kai.
    for i in range(20):
        graph.add_memory(
            f"Kai showed you how to fold dough number {i}.",
            "saw",
            about=["agent_kai"],
            turns=[10 + i],
            importance=3,
            created_turn=10 + i,
        )
    return module, writer


def _say(module: Affinity3Module, n: int, turn: int, text: str) -> None:
    step = TurnStep(
        kind="speak", reasoning="", target=None, content=text, result=f"You say: {text}"
    )
    record = TurnRecord(turn_number=n, steps=[step], result=f"You say: {text}", reasoning="")
    module.record_turn(
        record,
        MemoryRecordContext(
            agent_id=OWNER,
            turn_number=n,
            agent_name="Grixa",
            nearby_agents=(("agent_kai", "Kai"),),
            session_turn=turn,
        ),
    )


def _ten_turns(module: Affinity3Module, start: int = 100) -> None:
    for i in range(10):
        text = "Kai, remember when I won the cookie contest against everyone?" if i == 9 else "Hi."
        _say(module, i + 1, start + i, text)


# ----------------------------------------------------------------------


def test_pack_keeps_256_small_numbers():
    packed = pack([0.5, -1.0, 0.25] + [0.0] * 4000)
    assert len(packed) == VECTOR_DIMS
    assert similarity(packed, packed) == pytest.approx(1.0)
    assert similarity(pack([1.0, 0.0]), pack([0.0, 1.0])) == pytest.approx(0.0)


def test_index_search_by_rank_with_floor_and_gap():
    index = MemoryIndex("m")
    index.add("a", [1.0, 0.0, 0.0])
    index.add("b", [0.9, 0.3, 0.0])
    index.add("c", [0.0, 1.0, 0.0])
    query = [pack([1.0, 0.0, 0.0])]
    hits = index.search(query, ["a", "b", "c"], limit=3, min_similarity=0.2, within_best=0.5)
    assert [h[0] for h in hits] == ["a", "b"]
    assert (
        index.search(query, ["a", "b"], limit=1, min_similarity=0.2, within_best=0.5)[0][0] == "a"
    )
    tight = index.search(query, ["a", "b", "c"], limit=3, min_similarity=0.2, within_best=0.01)
    assert [h[0] for h in tight] == ["a"]
    index.use_model("other")
    assert len(index) == 0


def test_index_save_round_trip_and_bad_data():
    index = MemoryIndex("m")
    index.add("x", [0.1, 0.2])
    again = MemoryIndex.from_state(index.export_state())
    assert again.model == "m" and again.vectors == index.vectors
    assert len(MemoryIndex.from_state({"dims": 128, "vectors": {"x": "AAAA"}})) == 0
    assert len(MemoryIndex.from_state({"dims": VECTOR_DIMS, "vectors": {"x": "!!"}})) == 0


def test_writer_sees_an_old_memory_found_by_meaning():
    without, writer_a = _module()
    _ten_turns(without)
    assert len(writer_a.prompts) == 1
    assert COOKIE not in writer_a.prompts[0]

    embedder = FakeEmbedder()
    module, writer = _module(embedder)
    _ten_turns(module)
    assert len(writer.prompts) == 1
    assert COOKIE in writer.prompts[0]
    # One embedding call per writer run: the notes and every memory without a vector.
    assert len(embedder.calls) == 1
    assert len(module.memory_index) == 21


def test_desk_recalls_a_memory_close_to_the_moment(monkeypatch):
    monkeypatch.setattr(module_mod, "DESK_RECALL_MIN", 0.3)
    embedder = FakeEmbedder()
    module, _writer = _module(embedder)
    _ten_turns(module)
    desk = module.render_desk(present=["agent_kai"])
    here = desk.split("Here and now:")[1].split("Recent turns:")[0]
    assert COOKIE in here

    plain, _w = _module()
    _ten_turns(plain)
    assert COOKIE not in plain.render_desk(present=["agent_kai"])


def test_desk_recall_waits_for_a_re_pick():
    embedder = FakeEmbedder()
    module, _writer = _module(embedder)
    _ten_turns(module)
    module.render_desk(present=["agent_kai"])
    calls = len(embedder.calls)
    module.render_desk(present=["agent_kai"])
    module.render_desk(present=["agent_kai"])
    assert len(embedder.calls) == calls  # same desk, no new search


def test_failed_search_pauses_and_play_goes_on():
    embedder = FakeEmbedder(fail=True)
    module, writer = _module(embedder)
    _ten_turns(module)
    assert len(writer.prompts) == 1  # the writer still ran
    assert len(embedder.calls) == 1
    module.render_desk(present=["agent_kai"])
    _ten_turns(module, start=105)  # within the pause: no new calls
    assert len(embedder.calls) == 1
    _ten_turns(module, start=200)  # after it: tries again
    assert len(embedder.calls) == 2


def test_vectors_are_saved_and_rebuilt_for_a_new_model():
    module, _writer = _module(FakeEmbedder())
    _ten_turns(module)
    state = module.export_state()
    loaded = create_module_from_state("affinity_3", state)
    assert isinstance(loaded, Affinity3Module)
    assert loaded.memory_index.vectors == module.memory_index.vectors

    other = FakeEmbedder(model="new-embed")
    loaded.writer = FakeWriter()
    loaded.embedder = other
    _ten_turns(loaded, start=200)
    assert loaded.memory_index.model == "new-embed"
    assert len(loaded.memory_index) == 21
