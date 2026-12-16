"""Affinity 2.0 memory — interaction-gated relationships with a budgeted detail buffer.

Builds on :class:``AffinityModule`` (same -10…+10 ladder, Call A summary + Call B
affinity deltas) with these changes:

1. Relationship lines are rendered only for agents with a non-zero score or a
   non-empty relationship summary (present in the area or mentioned in memory).
   Strangers get no "don't really have much of an opinion" filler; a score-0
   agent with a summary renders as "Neutral toward NAME (0): summary".
2. The verbatim detail buffer is capped by ``char_budget`` (newest blocks first,
   older turns step-trimmed) using the salient_turns block helpers.
3. Call B candidates are only agents who interacted with the owner in the window:
   they spoke in the owner's presence, acted toward the owner (witness text says
   "you" or names the owner), were targeted by the owner, or were mentioned.
   Mere co-presence does not count.
4. Relationship summaries are merged (prior facts kept, new ones added) instead
   of fully replaced, within ``relationship_summary_max_chars``.
5. When no candidate interacted in the window, Call B is skipped entirely; the
   rolling summary (Call A) still runs.
6. ``render()`` is read-only. Directory updates happen in record/observe paths and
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
    build_render_blocks,
    render_selected_blocks,
    select_blocks_for_budget,
    validate_char_budget,
)
from campaign_rpg_engine.turn_record import TurnRecord

AFFINITY2_MODULE_ID = "affinity_2"
AFFINITY2_DISPLAY_NAME = "Affinity 2.0"
AFFINITY2_DEFAULT_CHAR_BUDGET = 3000
AFFINITY2_DEFAULT_MAX_SUMMARY_CHARS = 4000
AFFINITY2_DEFAULT_SUMMARY_TAIL = 2
AFFINITY2_DEFAULT_RELATIONSHIP_SUMMARY_MAX_CHARS = 400
MIN_RELATIONSHIP_SUMMARY_MAX_CHARS = 80

_SECOND_PERSON_RE = re.compile(r"\b(you|your|yours|yourself)\b", re.IGNORECASE)


def _strip_name(text: str, name: str) -> str:
    """Remove an actor's own name so self-references don't count as mentions."""
    cleaned = (name or "").strip()
    if not cleaned:
        return text
    return re.sub(rf"\b{re.escape(cleaned)}\b", " ", text, flags=re.IGNORECASE)


def witnessed_event_is_interaction(event: WitnessedEvent, owner_name: str = "") -> bool:
    """
    True when a witnessed event involves the observer (the memory owner).

    Speech counts (said in the owner's presence). Other actions count only when
    directed at the owner: per-observer witness text uses "you" for the owner
    (e.g. emote targets), or the text names the owner. Moves, looks and object
    interactions that don't involve the owner are mere co-presence.
    """
    if not _is_trackable_affinity_actor(event.actor_id):
        return False
    text = event.text or ""
    if text.startswith(f'{event.actor_name} says: "'):
        return True
    body = _strip_name(text, event.actor_name)
    if _SECOND_PERSON_RE.search(body):
        return True
    return bool(owner_name) and AffinityModule._name_mentioned(owner_name, body)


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

    def _apply_affinity_consolidation(self, result: Any, snapshot: ConsolidationSnapshot) -> None:
        with self._state_lock:
            super()._apply_affinity_consolidation(result, snapshot)

    def _affinity_generator_options(self) -> dict[str, Any]:
        return {"merge_summaries": True, "second_person": True}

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
        """Agent ids that interacted with the owner in the given window."""
        ids: set[str] = set()
        mention_parts: list[str] = [corpus_for_name_matching(turns, [])]
        for events in witnessed_lists:
            for event in events:
                if _is_trackable_affinity_actor(event.actor_id):
                    self._directory[event.actor_id] = event.actor_name
                    if witnessed_event_is_interaction(event, self._owner_name):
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

        lines: list[str] = []
        if relationship_lines:
            lines.append("Relationships:")
            lines.extend(relationship_lines)
            if summary or detail_text:
                lines.append("")
        if summary:
            lines.append("Summary:")
            lines.append(summary)
            if detail_text:
                lines.append("")
        if detail_text:
            lines.append(detail_text)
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
        selected = select_blocks_for_budget(blocks, self.char_budget, newest_first=True)
        return render_selected_blocks(blocks, selected)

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
