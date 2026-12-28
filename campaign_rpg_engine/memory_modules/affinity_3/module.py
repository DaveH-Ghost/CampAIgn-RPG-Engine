"""Affinity 3 memory module (registry id ``affinity_3``).

For important characters in long games. Design: ``affinity_3/spec.md`` in the
planning folder. Each character has

- a **notebook**: everything it did, saw and was told, word for word, stamped
  with the session turn, only ever added to (:mod:`.notebook`);
- a **graph** of filed memories (Step 2; filled by the memory writer in Step 3);
- a **desk**: what goes into the prompt, within a token budget.

The module never sees who the player is: nothing in its inputs says so, and
every character is treated the same.

Inactive characters record nothing because the engine never calls their
memory module (see ``Session.set_agent_inactive``).
"""

from __future__ import annotations

import copy
import threading
from dataclasses import dataclass, field
from typing import Any, ClassVar

from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens
from campaign_rpg_engine.memory_modules.affinity_3.graph import Graph
from campaign_rpg_engine.memory_modules.affinity_3.notebook import Notebook, NotebookEntry
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    MemoryRenderContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.formatting import format_stored_turns_block, join_lines
from campaign_rpg_engine.turn_record import TurnRecord

AFFINITY3_MODULE_ID = "affinity_3"
AFFINITY3_DISPLAY_NAME = "Affinity 3"
AFFINITY3_STATE_VERSION = 1

DEFAULT_DESK_BUDGET = 4000
"""Desk size in (estimated) tokens for a close character."""
MIN_DESK_BUDGET = 500
MAX_DESK_BUDGET = 32000

RECENT_TURNS_SHARE = 0.40
"""Share of the desk budget for recent turns word for word (spec section 7)."""


def validate_desk_budget(value: int) -> None:
    if value < MIN_DESK_BUDGET or value > MAX_DESK_BUDGET:
        raise ValueError(
            f"desk_budget must be between {MIN_DESK_BUDGET} and {MAX_DESK_BUDGET} (got {value})."
        )


def fit_lines_from_end(lines: list[str], budget_tokens: int) -> list[str]:
    """Drop lines from the front until the joined text fits *budget_tokens*."""
    kept = list(lines)
    while kept and estimate_prompt_tokens("\n".join(kept)) > budget_tokens:
        kept.pop(0)
    while kept and not kept[0].strip():
        kept.pop(0)
    return kept


@dataclass
class Affinity3Module:
    """Affinity 3 memory (registry id ``affinity_3``). See the module docstring."""

    display_name: ClassVar[str] = AFFINITY3_DISPLAY_NAME

    module_id: str = AFFINITY3_MODULE_ID
    desk_budget: int = DEFAULT_DESK_BUDGET

    _notebook: Notebook = field(default_factory=Notebook, repr=False)
    _graph: Graph = field(default_factory=Graph, repr=False)
    _total_turns: int = field(default=0, repr=False)
    # Notebook index where the recent-turns part of the desk starts. Moves only
    # forward, in batches, so the prompt text (and its cache) stays the same
    # for several turns in a row.
    _recent_start: int = field(default=0, repr=False)
    _state_lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self) -> None:
        validate_desk_budget(self.desk_budget)

    # ------------------------------------------------------------------
    # Recording (append-only)
    # ------------------------------------------------------------------

    def record_turn(self, record: TurnRecord, ctx: MemoryRecordContext) -> None:
        with self._state_lock:
            session_turn = ctx.session_turn
            if session_turn is None:
                session_turn = self._notebook.last_session_turn
            self._notebook.append_turn(record, session_turn)
            self._total_turns += 1
            self._refresh_recent_start()

    def record_observation(self, event: WitnessedEvent, ctx: MemoryObserveContext) -> None:
        del ctx
        with self._state_lock:
            self._notebook.append_event(event)
            self._refresh_recent_start()

    @property
    def notebook(self) -> Notebook:
        return self._notebook

    @property
    def graph(self) -> Graph:
        """Filed memories. Filled by the memory writer (Step 3) or by hand in tests."""
        return self._graph

    @property
    def total_turns(self) -> int:
        return self._total_turns

    @property
    def stored_turns(self) -> list[TurnRecord]:
        """Own turns currently shown word for word on the desk."""
        with self._state_lock:
            turns, _before, _pending = self._recent_parts(self._recent_start)
            return turns

    # ------------------------------------------------------------------
    # Recent turns (desk part 3)
    # ------------------------------------------------------------------

    @property
    def recent_budget(self) -> int:
        return int(self.desk_budget * RECENT_TURNS_SHARE)

    def _recent_parts(
        self, start: int
    ) -> tuple[list[TurnRecord], list[list[WitnessedEvent]], list[WitnessedEvent]]:
        turns: list[TurnRecord] = []
        before: list[list[WitnessedEvent]] = []
        pending: list[WitnessedEvent] = []
        for entry in self._notebook.entries[start:]:
            if entry.record is not None:
                turns.append(entry.record)
                before.append(pending)
                pending = []
            elif entry.event is not None:
                pending.append(entry.event)
        return turns, before, pending

    def _recent_lines(self, start: int) -> list[str]:
        turns, before, pending = self._recent_parts(start)
        return format_stored_turns_block(turns, before, pending)

    def _recent_cost(self, start: int) -> int:
        text = join_lines(self._recent_lines(start))
        return estimate_prompt_tokens(text) if text else 0

    def _refresh_recent_start(self) -> None:
        """Cut old turns off the desk in one batch when the recent part is over budget.

        Cuts back to about two thirds of the budget, always at an own-turn
        boundary, and keeps at least the newest own turn. Called only from the
        record paths, never from render.
        """
        budget = self.recent_budget
        if self._recent_cost(self._recent_start) <= budget:
            return
        target = max(1, budget * 2 // 3)
        own_ends = [
            entry.index + 1
            for entry in self._notebook.entries[self._recent_start :]
            if entry.source == "own_turn"
        ]
        # Never cut past the newest own turn.
        for cut in own_ends[:-1]:
            self._recent_start = cut
            if self._recent_cost(cut) <= target:
                break

    def render_recent(self) -> str:
        """Recent turns word for word, within the recent-turns budget."""
        with self._state_lock:
            lines = self._recent_lines(self._recent_start)
        return join_lines(fit_lines_from_end(lines, self.recent_budget))

    # ------------------------------------------------------------------
    # Render
    # ------------------------------------------------------------------

    def render(self, ctx: MemoryRenderContext) -> str:
        del ctx
        return self.render_recent()

    # ------------------------------------------------------------------
    # Save / load / undo
    # ------------------------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        with self._state_lock:
            return copy.deepcopy(
                {
                    "version": AFFINITY3_STATE_VERSION,
                    "desk_budget": self.desk_budget,
                    "total_turns": self._total_turns,
                    "recent_start": self._recent_start,
                    "notebook": self._notebook.export_state(),
                    "graph": self._graph.export_state(),
                }
            )

    def restore_state(self, data: dict[str, Any]) -> None:
        with self._state_lock:
            budget = int(data.get("desk_budget", DEFAULT_DESK_BUDGET))
            validate_desk_budget(budget)
            notebook = Notebook.from_state(data.get("notebook") or [])
            graph = Graph.from_state(data.get("graph"))
            self.desk_budget = budget
            self._notebook = notebook
            self._graph = graph
            self._total_turns = int(data.get("total_turns") or 0)
            self._recent_start = min(int(data.get("recent_start") or 0), len(notebook))


__all__ = [
    "AFFINITY3_DISPLAY_NAME",
    "AFFINITY3_MODULE_ID",
    "DEFAULT_DESK_BUDGET",
    "Affinity3Module",
    "NotebookEntry",
    "validate_desk_budget",
]
