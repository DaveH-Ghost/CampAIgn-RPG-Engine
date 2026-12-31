"""Tests for pluggable memory modules (recent_turns default)."""

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.prompt import build_compound_prompt
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory import Memory, TurnRecord, TurnStep
from campaign_rpg_engine.memory_modules.base import WitnessedEvent
from campaign_rpg_engine.memory_modules.formatting import detail_window_start
from campaign_rpg_engine.memory_modules.recent_turns import RecentTurnsModule, trim_target
from campaign_rpg_engine.simulation import next_turn_number_for_agent, run_compound_turn


def _turn(turn_number: int, *, reasoning: str = "thoughts") -> TurnRecord:
    return TurnRecord(
        turn_number=turn_number,
        steps=[
            TurnStep(
                kind="speak",
                reasoning=reasoning,
                target=None,
                content="Hi.",
                result='You said: "Hi."',
            )
        ],
        result='You said: "Hi."',
        reasoning=reasoning,
    )


def test_recent_turns_renders_empty_as_blank():
    module = RecentTurnsModule()
    assert module.render(_render_ctx()) == ""


def test_memory_facade_empty_prompt_block():
    area = create_initial_area()
    agent = area.get_agent()
    assert agent.memory.render_prompt_block(agent, area) == "No memories yet."


def test_recent_turns_records_and_renders_own_turn():
    module = RecentTurnsModule()
    module.record_turn(_turn(1), _record_ctx("agent_01", 1))
    text = module.render(_render_ctx())
    assert "Turn 1:" in text
    assert "Reasoning: thoughts" in text
    assert "Result:" in text
    assert 'You said: "Hi."' in text
    assert "  - speak" not in text


def test_reasoning_drops_after_third_newest_turn():
    module = RecentTurnsModule()
    for i in range(1, 7):
        module.record_turn(_turn(i, reasoning=f"reason-{i}"), _record_ctx("agent_01", i))

    text = module.render(_render_ctx())
    assert "Reasoning: reason-4" in text
    assert "Reasoning: reason-6" in text
    for old_turn in (1, 2, 3):
        assert f"Reasoning: reason-{old_turn}" not in text


@pytest.mark.parametrize(
    ("total", "start"), [(0, 0), (3, 0), (5, 0), (6, 3), (7, 3), (8, 3), (9, 6)]
)
def test_detail_window_start_moves_in_steps(total, start):
    assert detail_window_start(total, 3) == start


def test_reasoning_cutoff_moves_in_batches_so_old_text_is_stable():
    """Older turns keep their Reasoning line for a few turns, then lose it together."""
    module = RecentTurnsModule()
    changes = 0
    previous = None
    for i in range(1, 10):
        module.record_turn(_turn(i, reasoning=f"reason-{i}"), _record_ctx("agent_01", i))
        text = module.render(_render_ctx())
        if previous is not None and not text.startswith(previous):
            changes += 1
        previous = text
    # Turns 1-9 (window 10, no trims): the cutoff moves only at turns 6 and 9.
    assert changes == 2


def test_recent_turns_window_caps_at_ten():
    module = RecentTurnsModule(window=10)
    for i in range(1, 11):
        module.record_turn(_turn(i, reasoning=f"t{i}"), _record_ctx("agent_01", i))
    assert len(module.stored_turns) == 10
    assert module.stored_turns[0].turn_number == 1
    # Turn 11 overflows the window: trim back to 7 in one go (turns 5-11).
    module.record_turn(_turn(11, reasoning="t11"), _record_ctx("agent_01", 11))
    module.record_turn(_turn(12, reasoning="t12"), _record_ctx("agent_01", 12))
    assert module.total_turns == 12
    assert len(module.stored_turns) == 8
    assert module.stored_turns[0].turn_number == 5
    rendered = module.render(_render_ctx())
    assert "Turn 5:" in rendered
    assert "Turn 4:" not in rendered


@pytest.mark.parametrize(("window", "kept"), [(1, 1), (2, 2), (3, 2), (10, 7), (15, 10)])
def test_trim_target(window, kept):
    assert trim_target(window) == kept


def test_recent_turns_trims_in_batches_so_memory_start_is_stable():
    """The start of memory only changes on trim turns (every 4th with window 10)."""
    module = RecentTurnsModule(window=10)
    starts = []
    for i in range(1, 31):
        module.record_turn(_turn(i, reasoning=f"t{i}"), _record_ctx("agent_01", i))
        assert len(module.stored_turns) <= 10
        starts.append(module.stored_turns[0].turn_number)
    changes = sum(1 for a, b in zip(starts, starts[1:]) if a != b)
    assert changes == 5  # trims at turns 11, 15, 19, 23, 27


def test_witnessed_events_show_before_next_own_turn():
    module = RecentTurnsModule()
    module.record_turn(_turn(1), _record_ctx("agent_01", 1))
    module.record_observation(_witness_event("Goblin says hi."), _observe_ctx("agent_01"))
    module.record_turn(_turn(2), _record_ctx("agent_01", 2))

    text = module.render(_render_ctx())
    assert "After turn 1, you observed:" in text
    assert "Goblin says hi." in text
    assert text.index("After turn 1") < text.index("Turn 2:")


def test_pending_witnesses_show_since_last_turn():
    module = RecentTurnsModule()
    module.record_turn(_turn(1), _record_ctx("agent_01", 1))
    module.record_observation(_witness_event("Goblin waves."), _observe_ctx("agent_01"))

    text = module.render(_render_ctx())
    assert "After turn 1, you observed:" in text
    assert "Goblin waves." in text


def test_memory_text_is_stable_prefix_across_own_turns():
    """Pending witness heading must not be relabeled once the next turn is stored
    (keeps prompt prefix caching working through the memory section)."""
    module = RecentTurnsModule()
    module.record_observation(_witness_event("Goblin enters."), _observe_ctx("agent_01"))
    before_first = module.render(_render_ctx())
    module.record_turn(_turn(1), _record_ctx("agent_01", 1))
    module.record_observation(_witness_event("Goblin waves."), _observe_ctx("agent_01"))
    before_second = module.render(_render_ctx())
    module.record_turn(_turn(2), _record_ctx("agent_01", 2))
    after_second = module.render(_render_ctx())

    assert before_first.startswith("You observed:")
    assert before_second.startswith(before_first)
    assert after_second.startswith(before_second)
    assert "Since turn" not in after_second
    assert "Before turn" not in after_second


def test_prompt_uses_memory_section():
    area = create_initial_area()
    agent = area.get_agent()
    run_compound_turn(
        agent,
        area,
        AgentCompoundTurn(reasoning="x", action="none", shout="Hello."),
        turn_number=1,
    )
    prompt = build_compound_prompt(agent, area)
    assert "Memory:" in prompt
    assert "Recent history:" not in prompt
    assert "Turn 1:" in prompt


def test_multi_agent_witness_ingested_into_observer_memory():
    area = create_initial_area()
    explorer = area.get_agent()
    create_agent_from_args(
        area,
        'name "Goblin" pdesc "A goblin." desc "x" personality "x" at 0,3',
    )
    goblin = area.get_agent_by_name("Goblin")

    run_compound_turn(
        explorer,
        area,
        AgentCompoundTurn(reasoning="intro", action="none", shout="Hello."),
        turn_number=1,
        session_turn=1,
    )
    run_compound_turn(
        goblin,
        area,
        AgentCompoundTurn(reasoning="reply", action="none", shout="Hi back."),
        turn_number=1,
        session_turn=2,
    )

    memory_text = explorer.memory.render_prompt_block(explorer, area)
    assert 'Goblin says to everyone: "Hi back."' in memory_text
    assert "After turn 1, you observed:" in memory_text


def test_actor_does_not_witness_own_action():
    area = create_initial_area()
    agent = area.get_agent()
    run_compound_turn(
        agent,
        area,
        AgentCompoundTurn(reasoning="solo", action="none", shout="Alone."),
        turn_number=1,
    )
    memory_text = agent.memory.render_prompt_block(agent, area)
    assert "After turn" not in memory_text
    assert 'Explorer says to everyone: "Alone."' not in memory_text.split("Turn 1:")[0]


def test_turn_count_uses_total_not_window_size():
    area = create_initial_area()
    agent = area.get_agent()
    for i in range(1, 12):
        run_compound_turn(
            agent,
            area,
            AgentCompoundTurn(reasoning="x", action="none"),
            turn_number=i,
        )
    assert agent.memory.turn_count == 11
    assert len(agent.memory.turns) == 7  # window 10 overflowed at turn 11 -> trimmed to 7
    assert next_turn_number_for_agent(agent) == 12


def _record_ctx(agent_id: str, turn_number: int):
    from campaign_rpg_engine.memory_modules.base import MemoryRecordContext

    return MemoryRecordContext(agent_id=agent_id, turn_number=turn_number)


def _observe_ctx(observer_id: str):
    from campaign_rpg_engine.memory_modules.base import MemoryObserveContext

    return MemoryObserveContext(observer_id=observer_id)


def _render_ctx():
    from campaign_rpg_engine.memory_modules.base import MemoryRenderContext

    area = create_initial_area()
    return MemoryRenderContext(agent=area.get_agent(), area=area)


def _witness_event(text: str) -> WitnessedEvent:
    return WitnessedEvent(
        session_turn=1,
        actor_id="agent_goblin_01",
        actor_name="Goblin",
        text=text,
        actor_position=(0, 3),
    )


def test_create_agent_with_explicit_memory_module():
    area = create_initial_area()
    agent, msg = create_agent_from_args(
        area,
        'name "Scribe" personality "Quiet." memory recent_turns at 2,2',
    )
    assert agent is not None
    assert agent.memory.module_id == "recent_turns"
    assert "memory=recent_turns" in msg


def test_create_agent_recent_turns_with_memory_window():
    area = create_initial_area()
    agent, msg = create_agent_from_args(
        area,
        'name "Short" personality "Quiet." memory recent_turns memory-window 5 at 2,2',
    )
    assert agent is not None
    assert agent.memory.module_id == "recent_turns"
    assert agent.memory.module.window == 5
    assert "memory=recent_turns" in msg

    agent2, _ = create_agent_from_args(
        area,
        'name "DefaultWin" personality "Quiet." memory-window 15 at 3,3',
    )
    assert agent2 is not None
    assert agent2.memory.module.window == 15


def test_create_agent_memory_window_rejected_for_salient():
    area = create_initial_area()
    agent, msg = create_agent_from_args(
        area,
        'name "Bad" personality "Quiet." memory salient_turns memory-window 5 at 2,2',
    )
    assert agent is None
    assert "memory-window is only valid with memory recent_turns" in msg


def test_create_agent_unknown_memory_module_rejected():
    area = create_initial_area()
    agent, msg = create_agent_from_args(
        area,
        'name "Scribe" personality "Quiet." memory summarizing at 2,2',
    )
    assert agent is None
    assert "unsupported" in msg.lower() or "unknown" in msg.lower()
    assert "summarizing" in msg


def test_known_module_ids_lists_recent_turns():
    from campaign_rpg_engine.memory_modules.registry import known_module_ids

    ids = known_module_ids()
    assert "recent_turns" in ids
    assert "salient_turns" in ids
    assert "rolling_summary" in ids


def test_format_memory_modules_list():
    from campaign_rpg_engine.memory_modules.registry import format_memory_modules_list

    text = format_memory_modules_list()
    assert "recent_turns" in text
    assert "salient_turns" in text
    assert "rolling_summary" in text
    assert "create-agent flags: memory-window N" in text
    assert "memory-summary-interval N" in text


def test_get_detail_turns_matches_stored_turns():
    memory = Memory(module_id="recent_turns")
    turn = TurnRecord(turn_number=1, steps=[], result="ok", reasoning="r")
    memory.record_turn(turn, agent_id="agent_01")
    assert memory.get_detail_turns() == memory.get_recent_turns() == memory.turns


def test_recent_turns_is_not_turn_gated():
    from campaign_rpg_engine.memory_modules.base import TurnGatedMemoryModule

    memory = Memory(module_id="recent_turns")
    assert not isinstance(memory.module, TurnGatedMemoryModule)
    memory.ensure_ready_for_turn()


def test_rolling_summary_is_turn_gated():
    from campaign_rpg_engine.memory_modules.base import TurnGatedMemoryModule

    memory = Memory(module_id="rolling_summary")
    assert isinstance(memory.module, TurnGatedMemoryModule)


def test_agents_list_shows_memory_module():
    area = create_initial_area()
    create_agent_from_args(
        area,
        'name "Scribe" personality "x" memory recent_turns at 0,0',
    )
    from campaign_rpg_engine.area_edit import format_agents_list

    text = format_agents_list(area, area.get_agent())
    assert "memory=recent_turns" in text


def test_default_memory_module_is_recent_turns():
    memory = Memory()
    assert memory.module_id == "recent_turns"


def test_witness_line_skips_position_already_in_text():
    from campaign_rpg_engine.memory_modules.formatting import format_witnessed_events

    def ev(text):
        return WitnessedEvent(
            session_turn=1,
            actor_id="agent_g",
            actor_name="Grixa",
            text=text,
            actor_position=(4, 0),
        )

    lines = format_witnessed_events(
        [ev("Grixa moves to (4, 0)."), ev('Grixa says: "Hi"')], "You observed:"
    )
    assert lines[1] == "  - Grixa moves to (4, 0)."
    assert lines[2] == '  - Grixa says: "Hi" (Grixa at (4, 0))'
