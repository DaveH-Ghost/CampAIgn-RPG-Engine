"""Tests for the Affinity 2.0 memory module (affinity_2) — mock LLM, no network."""

from __future__ import annotations

import threading
import time

import pytest
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.affinity_update import (
    build_affinity_update_prompt,
    parse_and_validate_affinity_updates,
)
from campaign_rpg_engine.llm.client import concurrent_llm_calls_enabled, set_concurrent_llm_calls
from campaign_rpg_engine.llm.memory_summary import build_rolling_summary_prompt
from campaign_rpg_engine.memory import Memory
from campaign_rpg_engine.memory_modules.affinity import AffinityModule
from campaign_rpg_engine.memory_modules.affinity_2 import (
    AFFINITY2_DEFAULT_CHAR_BUDGET,
    Affinity2Module,
)
from campaign_rpg_engine.memory_modules.affinity_ladder import format_affinity_tag
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    MemoryRenderContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.registry import (
    create_module,
    create_module_from_state,
    format_memory_module_label,
    loaded_module_ids,
)
from campaign_rpg_engine.memory_modules.salient_turns import OMISSION_LINE
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep

OWNER_ID = "hero"
OWNER = "Hero"


def _turn(
    n: int,
    *,
    kind: str = "speak",
    content: str = "Hi.",
    target: str | None = None,
    result: str | None = None,
) -> TurnRecord:
    res = result if result is not None else f'You said: "{content}"'
    return TurnRecord(
        turn_number=n,
        steps=[
            TurnStep(
                kind=kind,
                reasoning=f"reason-{n}",
                target=target,
                content=content,
                result=res,
            )
        ],
        result=res,
        reasoning=f"reason-{n}",
    )


def _ctx(n: int, nearby: tuple[tuple[str, str], ...] = (("npc", "Mira"),)) -> MemoryRecordContext:
    return MemoryRecordContext(
        agent_id=OWNER_ID, turn_number=n, agent_name=OWNER, nearby_agents=nearby
    )


def _obs(actor_id: str, actor_name: str, text: str, turn: int = 1) -> WitnessedEvent:
    return WitnessedEvent(
        session_turn=turn,
        actor_id=actor_id,
        actor_name=actor_name,
        text=text,
        actor_position=(1, 1),
    )


class _Calls:
    def __init__(self) -> None:
        self.summary: list[dict] = []
        self.affinity: list[dict] = []
        self.threads: list[tuple[str, int]] = []

    def summary_gen(self, **kwargs) -> str:
        self.summary.append(kwargs)
        self.threads.append(("A", threading.get_ident()))
        return f"Chronicle v{len(self.summary)}"

    def affinity_gen(self, **kwargs) -> list[dict]:
        self.affinity.append(kwargs)
        self.threads.append(("B", threading.get_ident()))
        return [
            {
                "agent_id": c["agent_id"],
                "name": c["name"],
                "delta": 1,
                "summary": f"Talked with {c['name']} (call {len(self.affinity)}).",
            }
            for c in kwargs["candidates"]
        ]


def _module(calls: _Calls, **kwargs) -> Affinity2Module:
    kwargs.setdefault("summary_interval", 2)
    kwargs.setdefault("summary_tail", 0)
    kwargs.setdefault("background_consolidation", False)
    return Affinity2Module(
        _summary_generator=calls.summary_gen,
        _affinity_generator=calls.affinity_gen,
        **kwargs,
    )


def _area_with(*others: tuple[str, str]):
    area = create_initial_area()
    for index, (agent_id, name) in enumerate(others):
        area.agents.append(
            Agent(
                id=agent_id,
                name=name,
                position=(index + 1, 0),
                personality="x",
                memory=Memory(module_id="recent_turns"),
            )
        )
    hero = area.get_agent()
    return area, hero


def _observe(mod: Affinity2Module, event: WitnessedEvent) -> None:
    mod.record_observation(event, MemoryObserveContext(observer_id=OWNER_ID))


# --- registry / flags -------------------------------------------------------


def test_affinity_2_registered_with_defaults_and_flags():
    assert "affinity_2" in loaded_module_ids()
    mod = create_module("affinity_2")
    assert isinstance(mod, Affinity2Module)
    assert mod.module_id == "affinity_2"
    assert mod.display_name == "Affinity 2.0"
    assert mod.char_budget == AFFINITY2_DEFAULT_CHAR_BUDGET
    configured = create_module("affinity_2", char_budget=1500, summary_interval=5, summary_tail=1)
    assert format_memory_module_label(configured) == (
        "memory=affinity_2 interval=5 max=2000 tail=1 budget=1500"
    )
    with pytest.raises(ValueError, match="memory-budget"):
        create_module("affinity", char_budget=1500)
    with pytest.raises(ValueError, match="memory-budget"):
        create_module("affinity_2", char_budget=50)
    # Original module is untouched.
    assert type(create_module("affinity")) is AffinityModule


def test_create_agent_affinity_2_flags():
    area = create_initial_area()
    agent, msg = create_agent_from_args(
        area,
        'name "Scout" personality "x" memory affinity_2 memory-budget 1800 '
        "memory-summary-interval 4 memory-summary-tail 1 at 0,0",
    )
    assert agent is not None, msg
    assert agent.memory.module_id == "affinity_2"
    assert agent.memory.module.char_budget == 1800
    assert agent.memory.module.summary_interval == 4
    assert "budget=1800" in msg


# --- 1. relationship lines only for known agents -----------------------------


def test_render_skips_strangers_and_shows_known_agents():
    calls = _Calls()
    mod = _module(calls)
    mod._affinities = {
        "npc": {"name": "Mira", "score": 2, "summary": ""},
        "pal": {"name": "Pal", "score": 0, "summary": "Shared a campfire."},
        "zed": {"name": "Zed", "score": 0, "summary": ""},
        "far": {"name": "Faraway", "score": 3, "summary": "Owes you a coin."},
        "ref": {"name": "Rook", "score": -2, "summary": "Stole your map."},
    }
    mod.record_turn(_turn(1, content="Where is Rook?"), _ctx(1))
    area, hero = _area_with(("npc", "Mira"), ("pal", "Pal"), ("zed", "Zed"), ("new", "Newbie"))
    text = mod.render(MemoryRenderContext(agent=hero, area=area))
    assert "Relationships:" in text
    assert format_affinity_tag(2, "Mira") in text
    assert "Neutral toward Pal (0): Shared a campfire." in text  # score 0 but has a summary
    assert format_affinity_tag(-2, "Rook") in text  # absent but mentioned
    assert "Zed" not in text  # score 0, empty summary
    assert "Newbie" not in text  # stranger, no entry
    assert "Faraway" not in text  # absent and not mentioned
    assert "much of an opinion" not in text


def test_render_omits_relationships_header_when_nobody_known():
    calls = _Calls()
    mod = _module(calls)
    mod.record_turn(_turn(1), _ctx(1))
    area, hero = _area_with(("npc", "Mira"))
    text = mod.render(MemoryRenderContext(agent=hero, area=area))
    assert "Relationships:" not in text
    assert "Turn 1" in text


# --- 2. budgeted detail buffer -------------------------------------------------


def test_detail_buffer_respects_char_budget_newest_first():
    calls = _Calls()
    mod = _module(calls, summary_interval=50, char_budget=600)
    for n in range(1, 21):
        mod.record_turn(_turn(n, content=f"Line {n} " + "x" * 80), _ctx(n, nearby=()))
    area, hero = _area_with()
    text = mod.render(MemoryRenderContext(agent=hero, area=area))
    assert len(text) <= 600 + len(OMISSION_LINE) + 2
    assert "Line 20 " in text  # newest kept
    assert "Line 1 " not in text  # oldest dropped
    assert text.startswith(OMISSION_LINE)
    # Kept turns are contiguous (newest-first, stop at first that does not fit).
    kept = [n for n in range(1, 21) if f"Line {n} " in text]
    assert kept == list(range(kept[0], 21))


def test_detail_buffer_large_budget_keeps_everything():
    calls = _Calls()
    mod = _module(calls, summary_interval=50, char_budget=8000)
    for n in range(1, 6):
        mod.record_turn(_turn(n, content=f"Line {n}"), _ctx(n, nearby=()))
    area, hero = _area_with()
    text = mod.render(MemoryRenderContext(agent=hero, area=area))
    assert OMISSION_LINE not in text
    assert all(f"Line {n}" in text for n in range(1, 6))


def test_detail_buffer_trims_in_batches_so_memory_start_is_stable():
    """The cut point only moves when the budget is exceeded, then cuts to ~2/3."""
    calls = _Calls()
    mod = _module(calls, summary_interval=50, char_budget=1200)
    area, hero = _area_with()
    starts: list[str] = []
    for n in range(1, 41):
        mod.record_turn(_turn(n, content=f"Line {n} " + "x" * 80), _ctx(n, nearby=()))
        text = mod.render(MemoryRenderContext(agent=hero, area=area))
        assert len(text) <= 1200 + len(OMISSION_LINE) + 2
        assert f"Line {n} " in text  # newest always kept
        starts.append(text[:60])
    changes = sum(1 for a, b in zip(starts, starts[1:]) if a != b)
    # Old behavior changed the start every turn once full (~30 changes here).
    assert 1 <= changes <= 12


def test_detail_cut_point_survives_export_restore():
    calls = _Calls()
    mod = _module(calls, summary_interval=50, char_budget=800)
    for n in range(1, 16):
        mod.record_turn(_turn(n, content=f"Line {n} " + "x" * 80), _ctx(n, nearby=()))
    area, hero = _area_with()
    before = mod.render(MemoryRenderContext(agent=hero, area=area))
    restored = _module(_Calls(), summary_interval=50, char_budget=800)
    restored.restore_state(mod.export_state())
    assert restored.render(MemoryRenderContext(agent=hero, area=area)) == before


def test_relationships_render_after_turn_detail():
    """Relationships depend on who is present, so they go last (cache-friendly)."""
    calls = _Calls()
    mod = _module(calls, summary_interval=50)
    mod._summary = "Old news."
    mod._affinities = {"npc": {"name": "Mira", "score": 2, "summary": ""}}
    mod.record_turn(_turn(1, content="Hello."), _ctx(1))
    area, hero = _area_with(("npc", "Mira"))
    with_mira = mod.render(MemoryRenderContext(agent=hero, area=area))
    assert (
        with_mira.index("Summary:") < with_mira.index("Turn 1") < with_mira.index("Relationships:")
    )
    area_alone, hero_alone = _area_with()
    alone = mod.render(MemoryRenderContext(agent=hero_alone, area=area_alone))
    assert "Relationships:" not in alone
    # Mira leaving only changes the end of memory.
    assert with_mira.startswith(alone)


# --- 3. interaction-gated candidates / 5. skip Call B ------------------------


def test_co_presence_alone_is_not_a_candidate_and_call_b_is_skipped():
    calls = _Calls()
    mod = _module(calls)
    # Mira is nearby on both turns but never acts and is never named.
    mod.record_turn(_turn(1, content="Nice weather."), _ctx(1))
    mod.record_turn(_turn(2, content="Still nice."), _ctx(2))
    assert calls.summary, "Call A (rolling summary) must still run"
    assert mod.summary == "Chronicle v1"
    assert calls.affinity == []  # Call B skipped
    assert mod.affinities == {}


def test_every_agent_who_acted_in_window_is_a_candidate():
    calls = _Calls()
    mod = _module(calls)
    _observe(mod, _obs("npc", "Mira", 'Mira says: "Lovely day."'))
    _observe(mod, _obs("bob", "Bob", "Bob moves to (3, 3)."))  # acted, not toward owner
    _observe(mod, _obs("dan", "Dan", "Dan eats the cookie."))  # acted, not toward owner
    nearby = (("npc", "Mira"), ("bob", "Bob"), ("dan", "Dan"), ("zed", "Zed"))
    mod.record_turn(_turn(1), _ctx(1, nearby))
    mod.record_turn(_turn(2), _ctx(2, nearby))
    assert len(calls.affinity) == 1
    ids = sorted(c["agent_id"] for c in calls.affinity[0]["candidates"])
    assert ids == ["bob", "dan", "npc"]  # Zed only stood there


def test_owner_targets_and_named_agents_are_candidates():
    calls = _Calls()
    mod = _module(calls)
    nearby = (("npc", "Mira"), ("bob", "Bob"), ("cat", "Cass"), ("dan", "Dan"))
    _observe(mod, _obs("bob", "Bob", "[emote] Bob waves at you."))
    _observe(mod, _obs("__area__", "Environment", "Cass drops a shiny coin."))  # names Cass
    mod.record_turn(
        _turn(1, kind="emote", content="bow", target="dan", result="You bow."),
        _ctx(1, nearby),
    )
    mod.record_turn(_turn(2, content="Mira, catch!"), _ctx(2, nearby))
    ids = sorted(c["agent_id"] for c in calls.affinity[0]["candidates"])
    assert ids == ["bob", "cat", "dan", "npc"]


def test_area_events_alone_do_not_create_candidates():
    calls = _Calls()
    mod = _module(calls)
    _observe(mod, _obs("__area__", "Environment", "A tray of cookies is set out."))
    mod.record_turn(_turn(1, content="Hmm."), _ctx(1))
    mod.record_turn(_turn(2, content="Hmm."), _ctx(2))
    assert calls.affinity == []


def test_original_affinity_still_counts_co_presence():
    """Regression guard: affinity (v1) behavior is unchanged."""
    calls = _Calls()
    mod = AffinityModule(
        summary_interval=2,
        summary_tail=0,
        background_consolidation=False,
        _summary_generator=calls.summary_gen,
        _affinity_generator=calls.affinity_gen,
    )
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert [c["agent_id"] for c in calls.affinity[0]["candidates"]] == ["npc"]
    assert "merge_summaries" not in calls.affinity[0]


# --- 4. merged relationship summaries ------------------------------------------


def test_call_b_requests_merge_with_prior_summary():
    calls = _Calls()
    mod = _module(calls)
    mod._affinities = {"npc": {"name": "Mira", "score": 1, "summary": "Saved you from wolves."}}
    _observe(mod, _obs("npc", "Mira", 'Mira says: "Hello again."'))
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    kwargs = calls.affinity[0]
    assert kwargs["merge_summaries"] is True
    assert kwargs["candidates"][0]["summary"] == "Saved you from wolves."
    assert kwargs["max_summary_chars"] == mod.relationship_summary_max_chars
    prompt = build_affinity_update_prompt(
        agent_name=OWNER,
        batch_text="Turn 1: hi",
        candidates=kwargs["candidates"],
        max_summary_chars=kwargs["max_summary_chars"],
        merge_summaries=True,
    )
    assert "Saved you from wolves." in prompt
    assert "MERGE the prior summary" in prompt
    assert "(full replacement)" not in prompt
    default_prompt = build_affinity_update_prompt(
        agent_name=OWNER, batch_text="Turn 1: hi", candidates=kwargs["candidates"]
    )
    assert "(full replacement)" in default_prompt
    assert "point of view" not in prompt  # merge alone adds no POV instruction


def test_call_b_requests_second_person_relationship_summaries():
    calls = _Calls()
    mod = _module(calls)
    mod._affinities = {"npc": {"name": "Mira", "score": 1, "summary": "Hero ate a plain cookie."}}
    _observe(mod, _obs("npc", "Mira", 'Mira says: "Hello again."'))
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    kwargs = calls.affinity[0]
    assert kwargs["second_person"] is True
    assert kwargs["merge_summaries"] is True
    prompt = build_affinity_update_prompt(
        agent_name=OWNER,
        batch_text="Turn 1: hi",
        candidates=kwargs["candidates"],
        merge_summaries=True,
        second_person=kwargs["second_person"],
    )
    assert "write it in second person, addressing" in prompt
    assert "Hero as “you” / “your”" in prompt
    assert "rewrite those facts" in prompt
    assert "Hero ate a plain cookie." in prompt  # prior third-person summary is shown for rewriting
    merged_only = build_affinity_update_prompt(
        agent_name=OWNER,
        batch_text="Turn 1: hi",
        candidates=kwargs["candidates"],
        merge_summaries=True,
    )
    assert "second person" not in merged_only


def test_original_affinity_does_not_request_second_person():
    calls = _Calls()
    mod = AffinityModule(
        summary_interval=2,
        summary_tail=0,
        background_consolidation=False,
        _summary_generator=calls.summary_gen,
        _affinity_generator=calls.affinity_gen,
    )
    _observe(mod, _obs("npc", "Mira", 'Mira says: "Hi."'))
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert calls.affinity
    assert "second_person" not in calls.affinity[0]


# --- 6. render is read-only + thread safety ------------------------------------


def test_render_does_not_mutate_state():
    calls = _Calls()
    mod = _module(calls, summary_interval=10)
    mod.record_turn(_turn(1, content="hi"), _ctx(1, nearby=()))
    before = mod.export_state()
    area, hero = _area_with(("npc", "Mira"), ("new", "Stranger"))
    first = mod.render(MemoryRenderContext(agent=hero, area=area))
    second = mod.render(MemoryRenderContext(agent=hero, area=area))
    assert mod.export_state() == before
    assert first == second
    assert "new" not in mod.export_state()["directory"]


def test_directory_is_updated_on_record_and_observe():
    calls = _Calls()
    mod = _module(calls, summary_interval=10)
    _observe(mod, _obs("bob", "Bob", "Bob moves to (1, 1)."))
    mod.record_turn(_turn(1), _ctx(1))
    directory = mod.export_state()["directory"]
    assert directory == {"bob": "Bob", "npc": "Mira"}


def test_background_consolidation_and_concurrent_render_are_safe():
    previous = concurrent_llm_calls_enabled()
    set_concurrent_llm_calls(True)
    try:
        release = threading.Event()

        class SlowCalls(_Calls):
            def summary_gen(self, **kwargs) -> str:
                release.wait(5)
                return super().summary_gen(**kwargs)

        calls = SlowCalls()
        mod = _module(calls, background_consolidation=True)
        _observe(mod, _obs("npc", "Mira", 'Mira says: "Hi."'))
        mod.record_turn(_turn(1), _ctx(1))
        mod.record_turn(_turn(2), _ctx(2))
        assert mod.consolidation_state == "running"
        area, hero = _area_with(("npc", "Mira"))
        errors: list[BaseException] = []

        def hammer() -> None:
            try:
                for _ in range(200):
                    mod.render(MemoryRenderContext(agent=hero, area=area))
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=hammer) for _ in range(3)]
        for thread in threads:
            thread.start()
        time.sleep(0.01)
        release.set()
        for thread in threads:
            thread.join(10)
        mod.ensure_ready_for_turn()
        assert not errors
        assert mod.consolidation_state == "idle"
        assert mod.summary == "Chronicle v1"
        assert mod.affinities["npc"]["score"] == 1
        text = mod.render(MemoryRenderContext(agent=hero, area=area))
        assert format_affinity_tag(1, "Mira") in text
    finally:
        set_concurrent_llm_calls(previous)


# --- 7. persistence + concurrent-calls setting ---------------------------------


def test_export_restore_round_trip():
    calls = _Calls()
    mod = _module(calls, char_budget=1200, summary_interval=2, summary_tail=1)
    _observe(mod, _obs("npc", "Mira", 'Mira says: "Hi."'))
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    _observe(mod, _obs("npc", "Mira", 'Mira says: "Pending."'))
    state = mod.export_state()
    assert state["char_budget"] == 1200
    restored = create_module_from_state("affinity_2", state)
    assert isinstance(restored, Affinity2Module)
    assert restored.export_state() == state
    assert restored.char_budget == 1200
    assert restored.summary_tail == 1
    area, hero = _area_with(("npc", "Mira"))
    ctx = MemoryRenderContext(agent=hero, area=area)
    assert restored.render(ctx) == mod.render(ctx)


@pytest.mark.parametrize("concurrent", [False, True])
def test_honors_concurrent_calls_setting(concurrent: bool):
    previous = concurrent_llm_calls_enabled()
    set_concurrent_llm_calls(concurrent)
    try:
        calls = _Calls()
        mod = _module(calls, background_consolidation=True)
        _observe(mod, _obs("npc", "Mira", 'Mira says: "Hi."'))
        mod.record_turn(_turn(1), _ctx(1))
        mod.record_turn(_turn(2), _ctx(2))
        mod.ensure_ready_for_turn()
        main = threading.get_ident()
        labels = [label for label, _ in calls.threads]
        assert sorted(labels) == ["A", "B"]
        thread_ids = {ident for _, ident in calls.threads}
        if concurrent:
            # Background consolidation + Call A/B on worker threads.
            assert main not in thread_ids
        else:
            # Sequential, synchronous, on the recording thread: A then B.
            assert labels == ["A", "B"]
            assert thread_ids == {main}
        assert mod.summary == "Chronicle v1"
    finally:
        set_concurrent_llm_calls(previous)


# --- fact-focused rolling summary ---------------------------------------------


def test_call_a_requests_fact_focused_summary():
    calls = _Calls()
    mod = _module(calls)
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert calls.summary[0]["fact_focused"] is True
    prompt = build_rolling_summary_prompt(
        agent_name=OWNER,
        previous_summary="",
        batch_text="Turn 1: x",
        max_chars=mod.max_summary_chars,
        fact_focused=True,
    )
    assert "Focus on LASTING facts" in prompt
    assert "Leave out grid coordinates" in prompt
    assert "Key facts:" in prompt
    assert "Recently:" in prompt
    assert "Aim for about 800-1200 characters" in prompt
    assert f"at most {mod.max_summary_chars} characters" in prompt


def test_default_rolling_summary_prompt_has_no_fact_focused_rules():
    prompt = build_rolling_summary_prompt(
        agent_name=OWNER, previous_summary="", batch_text="Turn 1: x", max_chars=8000
    )
    assert "Key facts:" not in prompt
    assert "LASTING facts" not in prompt


def test_original_affinity_call_a_does_not_request_fact_focused_summary():
    calls = _Calls()
    mod = AffinityModule(
        summary_interval=2,
        summary_tail=0,
        background_consolidation=False,
        _summary_generator=calls.summary_gen,
        _affinity_generator=calls.affinity_gen,
    )
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert calls.summary
    assert "fact_focused" not in calls.summary[0]


# --- stakes-aware affinity scoring ---------------------------------------------


def test_call_b_requests_stakes_aware_scoring_with_double_deltas():
    calls = _Calls()
    mod = _module(calls)
    _observe(mod, _obs("npc", "Mira", 'Mira says: "I win!"'))
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert calls.affinity[0]["stakes_aware"] is True
    prompt = build_affinity_update_prompt(
        agent_name=OWNER,
        batch_text="Turn 1: hi",
        candidates=calls.affinity[0]["candidates"],
        personality="Proud and hates losing.",
        merge_summaries=True,
        second_person=True,
        stakes_aware=True,
    )
    assert "from Hero's point of view and personality" in prompt
    assert "wins and losses, goals" in prompt
    assert "Proud and hates losing." in prompt
    assert "a delta of -2, -1, 0, +1, or +2" in prompt
    assert "Be less forgiving" in prompt
    assert '"delta": -2|-1|0|1|2' in prompt


def test_original_affinity_call_b_is_not_stakes_aware():
    calls = _Calls()
    mod = AffinityModule(
        summary_interval=2,
        summary_tail=0,
        background_consolidation=False,
        _summary_generator=calls.summary_gen,
        _affinity_generator=calls.affinity_gen,
    )
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert calls.affinity
    assert "stakes_aware" not in calls.affinity[0]
    prompt = build_affinity_update_prompt(
        agent_name=OWNER, batch_text="Turn 1: hi", candidates=calls.affinity[0]["candidates"]
    )
    assert "a delta of -1, 0, or +1" in prompt
    assert "stakes" not in prompt.lower()


def test_double_deltas_parse_only_when_allowed_and_stay_clamped():
    cands = [
        {"agent_id": "npc", "name": "Mira", "score": 0, "summary": ""},
        {"agent_id": "hi", "name": "High", "score": 9, "summary": ""},
        {"agent_id": "top", "name": "Top", "score": 10, "summary": ""},
    ]
    raw = '[{"agent_id": "npc", "delta": -2, "summary": "Beat you."}]'
    rows = parse_and_validate_affinity_updates(raw, candidates=cands, allow_double_delta=True)
    assert rows[0]["delta"] == -2
    with pytest.raises(ValueError, match="-1, 0, or 1"):
        parse_and_validate_affinity_updates(raw, candidates=cands)
    with pytest.raises(ValueError, match="-2, -1, 0, 1, or 2"):
        parse_and_validate_affinity_updates(
            '[{"agent_id": "npc", "delta": 3}]', candidates=cands, allow_double_delta=True
        )
    # +2 at 9 becomes +1 (cannot jump past the ladder end).
    rows = parse_and_validate_affinity_updates(
        '[{"agent_id": "hi", "delta": 2}]', candidates=cands, allow_double_delta=True
    )
    assert next(r for r in rows if r["agent_id"] == "hi")["delta"] == 1
    with pytest.raises(ValueError, match="at MAX"):
        parse_and_validate_affinity_updates(
            '[{"agent_id": "top", "delta": 2}]', candidates=cands, allow_double_delta=True
        )


def test_double_delta_is_applied_and_clamped_in_module():
    calls = _Calls()

    def minus_two(**kwargs):
        calls.affinity.append(kwargs)
        return [
            {"agent_id": c["agent_id"], "name": c["name"], "delta": -2, "summary": "Beat you."}
            for c in kwargs["candidates"]
        ]

    mod = _module(calls)
    mod._affinity_generator = minus_two
    mod._affinities = {"npc": {"name": "Mira", "score": -9, "summary": ""}}
    _observe(mod, _obs("npc", "Mira", 'Mira says: "I win!"'))
    mod.record_turn(_turn(1), _ctx(1))
    mod.record_turn(_turn(2), _ctx(2))
    assert mod.affinities["npc"]["score"] == -10
