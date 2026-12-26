"""Affinity 2.0 memory — interaction-gated relationships with a budgeted detail buffer.

Builds on :class:``AffinityModule`` (same -10…+10 ladder, Call A summary + Call B
affinity deltas) with these changes:

1. Relationship lines are rendered only for agents with a non-zero score or a
   non-empty relationship summary (present in the area or mentioned in memory).
   Strangers get no "don't really have much of an opinion" filler; a score-0
   agent with a summary renders as "Neutral toward NAME (0): summary".
2. The verbatim detail buffer is capped by ``char_budget`` using the salient_turns
   block helpers (older turns step-trimmed). It trims in batches: once the shown
   detail passes ``char_budget`` the oldest turns are cut until it fits in about
   two thirds of it, and the cut point then stays put until the budget is hit
   again, so the start of memory (and the prompt cache) is stable between trims.
3. Call B candidates are every agent who acted in the window (any witnessed
   event, structured ``actor_id``), every agent the owner targeted (structured
   step ``target``), and every known agent named in the window. The model decides
   who actually interacted with the owner. Mere co-presence of agents who did
   nothing still does not count.
4. Relationship summaries are merged (prior facts kept, new ones added) instead
   of fully replaced, within ``relationship_summary_max_chars``.
5. When no candidate interacted in the window, Call B is skipped entirely; the
   rolling summary (Call A) still runs.
6. Rendered order is Summary, turn detail, then Relationships. Relationship lines
   depend on who is present or mentioned, so they go last where a change only
   affects the end of memory (cache-friendly).
7. ``render()`` is read-only. Directory updates happen in record/observe paths and
   all state access is serialized with a re-entrant lock so background
   consolidation cannot race the prompt render.
"""

from __future__ import annotations

import copy
import re
import threading
from dataclasses import dataclass, field
from typing import Any, ClassVar

from campaign_rpg_engine.memory_modules.affinity import (
    AffinityModule,
    _is_trackable_affinity_actor,
)
from campaign_rpg_engine.memory_modules.affinity_ladder import (
    clamp_affinity,
    format_affinity_tag,
)
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    MemoryRenderContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.consolidation_runner import ConsolidationSnapshot
from campaign_rpg_engine.memory_modules.formatting import (
    corpus_for_name_matching,
    join_lines,
)
from campaign_rpg_engine.memory_modules.salient_turns import (
    DEFAULT_RECENCY_FLOOR,
    blocks_text_cost,
    build_render_blocks,
    render_selected_blocks,
    validate_char_budget,
)
from campaign_rpg_engine.turn_record import TurnRecord

AFFINITY2_MODULE_ID = "affinity_2"
AFFINITY2_DISPLAY_NAME = "Affinity 2.0"
AFFINITY2_DEFAULT_CHAR_BUDGET = 3000
# Prompt asks for ~800-1200 chars; real summaries run ~1,500. Hard cap with
# headroom, since anything past it (the "Recently:" part) is cut off.
AFFINITY2_DEFAULT_MAX_SUMMARY_CHARS = 2000
AFFINITY2_DEFAULT_SUMMARY_TAIL = 2
AFFINITY2_DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS = 400
MIN_RELATIONSHIP_SUMMARY_MAX_CHARS = 80


def _strip_name(text: str, name: str) -> str:
    """Remove an actor's own name so self-references don't count as mentions."""
    cleaned = (name or "").strip()
    if not cleaned:
        return text
    return re.sub(rf"\b{re.escape(cleaned)}\b", " ", text, flags=re.IGNORECASE)


@dataclass
class Affinity2Module(AffinityModule):
    """Affinity 2.0 (registry id ``affinity_2``). See module docstring."""

    display_name: ClassVar[str] = AFFINITY2_DISPLAY_NAME

    module_id: str = AFFINITY2_MODULE_ID
    max_summary_chars: int = AFFINITY2_DEFAULT_MAX_SUMMARY_CHARS
    summary_tail: int = AFFINITY2_DEFAULT_SUMMARY_TAIL
    relationship_summary_max_chars: int = AFFINITY2_DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS
    char_budget: int = AFFINITY2_DEFAULT_CHAR_BUDGET
    recency_floor: int = DEFAULT_RECENCY_FLOOR
    _owner_name: str = field(default="", repr=False)
    # Oldest own turn number shown in the detail buffer (batch trim cut point).
    _detail_start_turn: int = field(default=0, repr=False)
    _state_lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        validate_char_budget(self.char_budget)
        if self.recency_floor < 1:
            raise ValueError("recency_floor must be at least 1")
        if self.relationship_summary_max_chars < MIN_RELATIONSHIP_SUMMARY_MAX_CHARS:
            raise ValueError(
                "relationship_summary_max_chars must be at least "
                f"{MIN_RELATIONSHIP_SUMMARY_MAX_CHARS} (got {self.relationship_summary_max_chars})."
            )

    # ------------------------------------------------------------------
    # Record / observe (the only paths that mutate state outside consolidation)
    # ------------------------------------------------------------------

    def record_turn(self, record: TurnRecord, ctx: MemoryRecordContext) -> None:
        snapshot: ConsolidationSnapshot | None = None
        with self._state_lock:
            if ctx.agent_name:
                self._owner_name = ctx.agent_name
            self._remember_agents(ctx.nearby_agents)
            self._ingest_own_turn(record)
            self._refresh_detail_start()
            if self._should_summarize():
                snapshot = self._build_consolidation_snapshot(
                    ctx.agent_name or ctx.agent_id,
                    record.turn_number,
                    personality=ctx.personality,
                    appearance=ctx.appearance,
                    other_agents=ctx.other_agents,
                )
        # Start outside the lock: a background worker applies its result under
        # the runner lock and then takes our state lock.
        if snapshot is not None:
            self._start_consolidation(snapshot)

    def record_observation(self, event: WitnessedEvent, ctx: MemoryObserveContext) -> None:
        with self._state_lock:
            super().record_observation(event, ctx)
            self._refresh_detail_start()

    def _apply_affinity_consolidation(self, result: Any, snapshot: ConsolidationSnapshot) -> None:
        with self._state_lock:
            super()._apply_affinity_consolidation(result, snapshot)

    def _affinity_generator_options(self) -> dict[str, Any]:
        return {"merge_summaries": True, "second_person": True, "stakes_aware": True}

    def _summary_generator_options(self) -> dict[str, Any]:
        return {"fact_focused": True}

    # ------------------------------------------------------------------
    # Candidates (interaction-gated)
    # ------------------------------------------------------------------

    def _build_candidates(
        self,
        batch_turns: list[TurnRecord],
        batch_witnessed: list[list[WitnessedEvent]],
        batch_text: str,
    ) -> list[dict[str, Any]]:
        del batch_text
        return self._candidates_from_ids(self.interaction_ids(batch_turns, batch_witnessed))

    def interaction_ids(
        self,
        turns: list[TurnRecord],
        witnessed_lists: list[list[WitnessedEvent]],
    ) -> set[str]:
        """
        Candidate agent ids for Call B in the given window.

        Includes every agent who acted (witnessed BTactor_idBT), every agent the
        owner targeted (own step BTtargetBT, an id or a name), and every known
        agent named in the window text. Whether they really interacted with the
        owner is left to the model (delta 0 when nothing relevant happened).
        """.replace("BT", chr(96) * 2)
        ids: set[str] = set()
        mention_parts: list[str] = [corpus_for_name_matching(turns, [])]
        for events in witnessed_lists:
            for event in events:
                if _is_trackable_affinity_actor(event.actor_id):
                    self._directory[event.actor_id] = event.actor_name
                    ids.add(event.actor_id)
                    mention_parts.append(_strip_name(event.text or "", event.actor_name))
                else:
                    mention_parts.append(event.text or "")
        self._add_mentioned_agent_ids(ids, "\n".join(mention_parts))
        known = self._known_names()
        for turn in turns:
            for step in turn.steps:
                target = (step.target or "").strip()
                if not target:
                    continue
                for agent_id, name in known.items():
                    if target == agent_id or target.lower() == name.lower():
                        ids.add(agent_id)
        return {agent_id for agent_id in ids if _is_trackable_affinity_actor(agent_id)}

    def _known_names(self) -> dict[str, str]:
        names = {
            agent_id: str(entry.get("name") or agent_id)
            for agent_id, entry in self._affinities.items()
        }
        names.update(self._directory)
        return {k: v for k, v in names.items() if _is_trackable_affinity_actor(k) and v}

    # ------------------------------------------------------------------
    # Render (read-only)
    # ------------------------------------------------------------------

    def render(self, ctx: MemoryRenderContext) -> str:
        with self._state_lock:
            detail_text = self._render_detail()
            relationship_lines = self._relationship_lines(ctx)
            summary = self._summary

        sections: list[list[str]] = []
        if summary:
            sections.append(["Summary:", summary])
        if detail_text:
            sections.append([detail_text])
        if relationship_lines:
            sections.append(["Relationships:", *relationship_lines])
        lines: list[str] = []
        for section in sections:
            if lines:
                lines.append("")
            lines.extend(section)
        if not lines:
            return ""
        return join_lines(lines)

    def _render_detail(self) -> str:
        blocks = build_render_blocks(
            self._turns,
            self._witnessed_before,
            self._pending,
            recency_floor=self.recency_floor,
        )
        if not blocks:
            return ""
        return render_selected_blocks(blocks, self._shown_blocks(blocks, self._detail_start_turn))

    @staticmethod
    def _shown_blocks(blocks: list, start_turn: int) -> list:
        shown = [block for block in blocks if block.turn_number >= start_turn]
        return shown or blocks[-1:]

    def _refresh_detail_start(self) -> None:
        """Move the detail cut point forward only when the budget is exceeded.

        Called from the record paths (under the state lock), never from render.
        """
        blocks = build_render_blocks(
            self._turns,
            self._witnessed_before,
            self._pending,
            recency_floor=self.recency_floor,
        )
        start = self._detail_start_turn
        if blocks_text_cost(self._shown_blocks(blocks, start)) <= self.char_budget:
            return
        target = max(1, self.char_budget * 2 // 3)
        for turn in self._turns:
            if turn.turn_number <= start:
                continue
            start = turn.turn_number
            if blocks_text_cost(self._shown_blocks(blocks, start)) <= target:
                break
        self._detail_start_turn = start

    def _relationship_lines(self, ctx: MemoryRenderContext) -> list[str]:
        area_names = {other.id: other.name for other in ctx.area.agents if other.id != ctx.agent.id}
        ids: set[str] = set(area_names)
        mention_text = corpus_for_name_matching(
            self._turns,
            self._witnessed_before,
            pending=self._pending,
        )
        self._add_mentioned_agent_ids(ids, mention_text)  # reads only

        rows: list[tuple[str, str]] = []
        for agent_id in ids:
            entry = self._affinities.get(agent_id)
            if not entry:
                continue
            score = clamp_affinity(int(entry.get("score", 0)))
            summary = str(entry.get("summary") or "").strip()
            if score == 0 and not summary:
                continue
            name = str(
                entry.get("name")
                or area_names.get(agent_id)
                or self._directory.get(agent_id)
                or agent_id
            )
            # Score-0 rows only appear with a summary; avoid the ladder's
            # "don't really have much of an opinion" filler wording.
            tag = f"Neutral toward {name} (0)" if score == 0 else format_affinity_tag(score, name)
            rows.append((name.lower(), f"{tag}: {summary}" if summary else tag))
        rows.sort(key=lambda row: row[0])
        return [line for _, line in rows]

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    def export_state(self) -> dict:
        with self._state_lock:
            data = super().export_state()
            data["char_budget"] = self.char_budget
            data["recency_floor"] = self.recency_floor
            data["owner_name"] = self._owner_name
            data["detail_start_turn"] = self._detail_start_turn
            return copy.deepcopy(data)

    def restore_state(self, data: dict) -> None:
        with self._state_lock:
            super().restore_state(data)
            if "char_budget" in data:
                budget = int(data["char_budget"])
                validate_char_budget(budget)
                self.char_budget = budget
            if "recency_floor" in data:
                self.recency_floor = max(1, int(data["recency_floor"]))
            self._owner_name = str(data.get("owner_name") or "")
            self._detail_start_turn = int(data.get("detail_start_turn") or 0)
            self._refresh_detail_start()
