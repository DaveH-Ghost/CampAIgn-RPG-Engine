"""Shared turn and witness render helpers for memory modules."""

from __future__ import annotations

from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID
from campaign_rpg_engine.memory_modules.base import WitnessedEvent
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep

REASONING_WINDOW = 3
# Full-detail cutoffs (Reasoning lines, all steps of recent turns) advance in
# steps of this many turns instead of one per turn, so older memory text stays
# byte-identical for a few turns and providers can reuse their prompt cache.
DETAIL_WINDOW_STEP = 3


def detail_window_start(total_turns: int, window: int, step: int = DETAIL_WINDOW_STEP) -> int:
    """Index of the first stored turn shown in full detail.

    At least the newest *window* turns are covered; the start only moves every
    *step* turns, so up to ``window + step - 1`` turns can be in full detail.
    """
    start = max(0, total_turns - window)
    if step > 1:
        start -= start % step
    return start


def should_include_reasoning(turn_index: int, total_turns: int) -> bool:
    """True when this stored turn is in the (batched) newest REASONING_WINDOW turns."""
    if total_turns <= 0:
        return False
    return turn_index >= detail_window_start(total_turns, REASONING_WINDOW)


def join_step_results(steps: list[TurnStep]) -> str:
    """Join step result lines in execution order."""
    parts = [step.result for step in steps if step.result.strip()]
    return "\n".join(parts)


def format_own_turn(
    turn: TurnRecord,
    *,
    include_reasoning: bool = True,
    result_text: str | None = None,
) -> list[str]:
    lines = [f"Turn {turn.turn_number}:"]
    if include_reasoning and turn.reasoning:
        lines.append(f"Reasoning: {turn.reasoning}")
    result = turn.result if result_text is None else result_text
    if result.strip():
        lines.append(f"Result: {result}")
    return lines


def witness_heading(previous_turn_number: int | None) -> str:
    """Heading for events witnessed after the agent's own turn ``previous_turn_number``.

    The heading names the turn the events came *after*, so it is identical while
    the events are pending and once the agent's next turn is stored. (The old
    "Since turn N" -> "Before turn N+1" relabel changed the memory text every
    turn and broke prompt prefix caching mid-memory.) Events from before the
    agent's first turn use a plain "You observed:".
    """
    if previous_turn_number is None or previous_turn_number < 1:
        return "You observed:"
    return f"After turn {previous_turn_number}, you observed:"


def previous_turn_number(turns: list[TurnRecord], index: int) -> int:
    """Own turn number just before ``turns[index]`` (per-agent numbers are sequential)."""
    if index > 0:
        return turns[index - 1].turn_number
    return turns[index].turn_number - 1


def format_witnessed_events(events: list[WitnessedEvent], heading: str) -> list[str]:
    if not events:
        return []
    lines = [heading]
    for event in events:
        if event.actor_id == AREA_EVENT_ACTOR_ID or not event.show_position:
            lines.append(f"  - {event.text}")
        else:
            position = str(event.actor_position)
            if position in (event.text or ""):
                # e.g. "Grixa moves to (4, 0)." already says where they ended up.
                lines.append(f"  - {event.text}")
            else:
                lines.append(f"  - {event.text} ({event.actor_name} at {position})")
    return lines


def format_stored_turns_block(
    turns: list[TurnRecord],
    witnessed_before: list[list[WitnessedEvent]],
    pending: list[WitnessedEvent],
) -> list[str]:
    """Render own turns plus witness gaps (recent_turns / rolling_summary detail section)."""
    if not turns and not pending:
        return []

    lines: list[str] = []
    total = len(turns)
    for index, turn in enumerate(turns):
        witnessed = witnessed_before[index] if index < len(witnessed_before) else []
        if witnessed:
            lines.extend(
                format_witnessed_events(
                    witnessed,
                    witness_heading(previous_turn_number(turns, index)),
                )
            )
            lines.append("")
        lines.extend(
            format_own_turn(
                turn,
                include_reasoning=should_include_reasoning(index, total),
            )
        )
        lines.append("")

    if pending:
        heading = witness_heading(turns[-1].turn_number if turns else None)
        lines.extend(format_witnessed_events(pending, heading))

    return lines


def join_lines(lines: list[str]) -> str:
    return "\n".join(lines).rstrip()


# Display names that collide with memory batch headings / second-person results
# ("Turn 3:", "Reasoning:", "You said:…"). Skip these for mention matching.
RESERVED_MENTION_NAMES = frozenset(
    {"you", "turn", "before", "after", "reasoning", "result", "observed", "since"}
)


def is_reserved_mention_name(name: str) -> bool:
    """True when ``name`` should never count as an in-window name mention."""
    return name.strip().lower() in RESERVED_MENTION_NAMES


def corpus_for_name_matching(
    turns: list[TurnRecord],
    witnessed_before: list[list[WitnessedEvent]],
    *,
    pending: list[WitnessedEvent] | None = None,
) -> str:
    """
    Text where agent name mentions are searched.

    Uses turn bodies and witness event text only — not render headings like
    ``Turn N:`` / ``Reasoning:`` / ``After turn…`` that would false-match.
    """
    parts: list[str] = []
    for index, turn in enumerate(turns):
        witnessed = witnessed_before[index] if index < len(witnessed_before) else []
        for event in witnessed:
            if event.text.strip():
                parts.append(event.text)
        if turn.reasoning.strip():
            parts.append(turn.reasoning)
        if turn.result.strip():
            parts.append(turn.result)
        for step in turn.steps:
            for value in (step.target, step.content, step.result, step.passive_result):
                if value and str(value).strip():
                    parts.append(str(value))
    for event in pending or ():
        if event.text.strip():
            parts.append(event.text)
    return "\n".join(parts)
