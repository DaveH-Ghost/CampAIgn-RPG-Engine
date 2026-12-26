"""Memory module text formatting (common render, salient policy, summary batches)."""

from __future__ import annotations

from campaign_rpg_engine.memory_modules.formatting.common import (
    DETAIL_WINDOW_STEP,
    REASONING_WINDOW,
    RESERVED_MENTION_NAMES,
    corpus_for_name_matching,
    detail_window_start,
    format_own_turn,
    format_stored_turns_block,
    format_witnessed_events,
    is_reserved_mention_name,
    join_lines,
    join_step_results,
    previous_turn_number,
    should_include_reasoning,
    witness_heading,
)
from campaign_rpg_engine.memory_modules.formatting.salient import (
    STEP_SALIENCE,
    WITNESS_SALIENCE,
    select_salient_steps,
    step_salience,
)
from campaign_rpg_engine.memory_modules.formatting.summary import format_turns_batch_for_summary

__all__ = [
    "DETAIL_WINDOW_STEP",
    "REASONING_WINDOW",
    "RESERVED_MENTION_NAMES",
    "STEP_SALIENCE",
    "WITNESS_SALIENCE",
    "corpus_for_name_matching",
    "format_own_turn",
    "format_stored_turns_block",
    "format_turns_batch_for_summary",
    "format_witnessed_events",
    "is_reserved_mention_name",
    "join_lines",
    "join_step_results",
    "previous_turn_number",
    "select_salient_steps",
    "detail_window_start",
    "should_include_reasoning",
    "step_salience",
    "witness_heading",
]
