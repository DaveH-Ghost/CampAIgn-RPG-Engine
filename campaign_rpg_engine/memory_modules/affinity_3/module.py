"""Affinity 3 memory module (registry id ``affinity_3``).

For important characters in long games. Design: ``affinity_3/spec.md`` in the
planning folder. Each character has

- a **notebook**: everything it did, saw and was told, word for word, stamped
  with the session turn, only ever added to (:mod:`.notebook`);
- a **graph** of filed memories: dots, memories and the relationship ledger
  (:mod:`.graph`), filled by the **memory writer** (:mod:`.writer`): one
  background AI call every ``writer_interval`` own turns, or sooner when
  unfiled notes pass ``writer_trigger_tokens``;
- a **desk**: what goes into the prompt, within ``desk_budget`` tokens: key
  memories, the here and now, and recent turns word for word (:mod:`.desk`).

The module never sees who the player is: nothing in its inputs says so, and
every character is treated the same.

Inactive characters record nothing because the engine never calls their
memory module (see ``Session.set_agent_inactive``).
"""

from __future__ import annotations

import copy
import threading
from collections.abc import Iterable
from concurrent.futures import Future
from dataclasses import dataclass, field
from typing import Any, ClassVar

from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens
from campaign_rpg_engine.memory_modules.affinity_3 import vectors as vectors_mod
from campaign_rpg_engine.memory_modules.affinity_3 import writer as writer_mod
from campaign_rpg_engine.memory_modules.affinity_3.desk import (
    HERE_SHARE,
    KEY_SHARE,
    NAMED_TURNS,
    RECENT_HEADING,
    DeskPick,
    memory_score,
    named_dot_ids,
    pick_desk,
    render_pick_sections,
)
from campaign_rpg_engine.memory_modules.affinity_3.graph import Graph
from campaign_rpg_engine.memory_modules.affinity_3.line_reader import (
    READ_WAIT_SECONDS,
    SHARED_READER,
    LineReaderFn,
    LineReading,
    offered_tags,
)
from campaign_rpg_engine.memory_modules.affinity_3.lookup import (
    LOOKUP_SEARCH_LIMIT,
    LOOKUP_SEARCH_MIN,
    LOOKUP_SEARCH_WITHIN,
    LOOKUP_SHARE,
    active_readings,
    build_lookup_lines,
)
from campaign_rpg_engine.memory_modules.affinity_3.notebook import Notebook, NotebookEntry
from campaign_rpg_engine.memory_modules.affinity_3.vectors import Embedder, MemoryIndex, pack
from campaign_rpg_engine.memory_modules.affinity_3.visits import (
    Visit,
    ZoneInfo,
    build_visits,
    people_in_visit,
)
from campaign_rpg_engine.memory_modules.affinity_3.writer import (
    ApplyReport,
    MemoryWriter,
    WriterBatch,
    apply_writer_reply,
    build_writer_prompt,
    format_entries,
    parse_writer_reply,
    split_entries,
)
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

DEFAULT_DESK_BUDGET = 2500
"""Desk size in (estimated) tokens for a close character."""
MIN_DESK_BUDGET = 500
MAX_DESK_BUDGET = 32000

RECENT_TURNS_SHARE = 0.40
FILED_OWN_TURNS_KEPT = 3
"""Filed notes leave the recent turns once this many newer filed own turns exist:
their memories carry what mattered, so the desk doesn't repeat them word for word."""
"""Share of the desk budget for recent turns word for word (spec section 7)."""

DEFAULT_WRITER_INTERVAL = 10
"""The memory writer runs every this many of the character's own turns..."""
MIN_WRITER_INTERVAL = 1
MAX_WRITER_INTERVAL = 100
DEFAULT_WRITER_TRIGGER_TOKENS = 1500
"""...or as soon as this much unfiled material piles up (busy scenes)."""
MIN_WRITER_TRIGGER_TOKENS = 200
MAX_WRITER_TRIGGER_TOKENS = 20000
WRITER_MAX_INPUT_TOKENS = 3000
"""Notes per writer call; a bigger pile is split into calls run one after another."""


def validate_writer_interval(value: int) -> None:
    if value < MIN_WRITER_INTERVAL or value > MAX_WRITER_INTERVAL:
        raise ValueError(
            f"writer_interval must be between {MIN_WRITER_INTERVAL} and "
            f"{MAX_WRITER_INTERVAL} (got {value})."
        )


def validate_writer_trigger_tokens(value: int) -> None:
    if value < MIN_WRITER_TRIGGER_TOKENS or value > MAX_WRITER_TRIGGER_TOKENS:
        raise ValueError(
            f"writer_trigger_tokens must be between {MIN_WRITER_TRIGGER_TOKENS} and "
            f"{MAX_WRITER_TRIGGER_TOKENS} (got {value})."
        )


MAX_LORE_TITLES = 40
"""Lore titles kept for the writer (the rest are left out)."""

# Memory search (Step 7). Similarity alone doesn't separate right from wrong
# well (tested Dec 2026: right answers 0.54-0.77, the 10th-best wrong one
# 0.41-0.66), so hits are taken by rank, with a floor and a gap from the best.
WRITER_SEARCH_LIMIT = 6
"""Memories found by meaning added to what the writer sees (it costs the writer
a few lines; it stops repeats)."""
WRITER_SEARCH_MIN = 0.5
WRITER_SEARCH_WITHIN = 0.12
DESK_RECALL_LIMIT = 2
"""Memories recalled by meaning onto the desk at a re-pick (desk room is dear)."""
DESK_RECALL_MIN = 0.6
DESK_RECALL_WITHIN = 0.05
MAX_QUERY_PIECES = 16
"""The notes are searched in up to this many pieces (one per turn or group of
turns), all in one embedding call, so one long blob doesn't blur the meaning."""
DESK_QUERY_ENTRIES = 8
"""Newest notebook entries used to recall memories for the desk."""
EMBED_PAUSE_TURNS = 10
"""After a failed embedding call, memory search pauses this many session turns."""
MAX_EMBED_BATCH = 64


@dataclass(frozen=True)
class _WriterJob:
    generation: int
    start: int
    end: int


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
    writer_interval: int = DEFAULT_WRITER_INTERVAL
    writer_trigger_tokens: int = DEFAULT_WRITER_TRIGGER_TOKENS
    writer_max_input_tokens: int = WRITER_MAX_INPUT_TOKENS
    background_writer: bool = True
    """Run the writer on a background thread when concurrent LLM calls are on."""
    writer: MemoryWriter | None = field(default=None, repr=False, compare=False)
    """``writer(prompt, *, turn_number) -> reply``; None means the real AI call."""
    reader: LineReaderFn | None = field(default=None, repr=False, compare=False)
    """``reader(prompt, *, turn_number) -> reply`` for the line reader; None means
    the real AI call."""
    embedder: Embedder | None = field(default=None, repr=False, compare=False)
    """``embedder(texts) -> (model, vectors) | None``; None means the provider's
    embedding model (``*_EMBED_MODEL``)."""

    _notebook: Notebook = field(default_factory=Notebook, repr=False)
    _graph: Graph = field(default_factory=Graph, repr=False)
    _total_turns: int = field(default=0, repr=False)
    # Notebook index where the recent-turns part of the desk starts. Moves only
    # forward, in batches, so the prompt text (and its cache) stays the same
    # for several turns in a row.
    _recent_start: int = field(default=0, repr=False)
    # Desk parts 1 and 2 as last picked (saved, so a loaded game shows the same desk).
    _pick: DeskPick | None = field(default=None, repr=False)
    _pick_marked: bool = field(default=False, repr=False)
    """Whether the current pick's memories were counted as used (saved)."""
    # Memory writer state.
    _filed_upto: int = field(default=0, repr=False)
    """Notebook entries before this index have been filed into the graph."""
    _turns_since_attempt: int = field(default=0, repr=False)
    _writer_failed: bool = field(default=False, repr=False)
    _owner_id: str = field(default="", repr=False)
    _owner_name: str = field(default="", repr=False)
    _personality: str = field(default="", repr=False)
    _appearance: str = field(default="", repr=False)
    _present: tuple[str, ...] = field(default=(), repr=False)
    _directory: dict[str, str] = field(default_factory=dict, repr=False)
    _readings: dict[int, LineReading] = field(default_factory=dict, repr=False)
    """Notebook index -> what the line reader found (only lines that ask to recall; saved)."""
    _lookup_hits: dict[int, tuple[str, ...]] = field(default_factory=dict, repr=False)
    """Notebook index of an asked line -> memory ids found by searching with it (saved,
    so a loaded game shows the same lookup stack)."""
    _lookup_shown: tuple[str, ...] = field(default=(), repr=False)
    _lookup_turn: int = field(default=0, repr=False)
    """Memories the last rendered lookup stack showed, and its session turn: they get
    the recall boost when the character takes its turn with that desk (saved)."""
    _pending_reads: list[Future] = field(default_factory=list, repr=False, compare=False)
    _deferred_reads: list[tuple[int, WitnessedEvent, tuple[str, ...]]] = field(
        default_factory=list, repr=False, compare=False
    )
    """Lines heard while background calls are off: read before this character's turn."""
    _zones: dict[str, ZoneInfo] = field(default_factory=dict, repr=False)
    """Zones seen (own or an actor's): zone id -> latest name and tags (saved)."""
    _lore_titles: tuple[str, ...] = field(default=(), repr=False)
    _index: MemoryIndex = field(default_factory=MemoryIndex, repr=False)
    """Memory search vectors (saved)."""
    _embed_paused_until: int = field(default=-1, repr=False, compare=False)
    """People met: engine agent id -> name (never the owner)."""
    _generation: int = field(default=0, repr=False, compare=False)
    _writer_running: bool = field(default=False, repr=False, compare=False)
    _writer_thread: threading.Thread | None = field(default=None, repr=False, compare=False)
    last_writer_report: ApplyReport | None = field(default=None, repr=False, compare=False)
    _state_lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self) -> None:
        validate_desk_budget(self.desk_budget)
        validate_writer_interval(self.writer_interval)
        validate_writer_trigger_tokens(self.writer_trigger_tokens)

    # ------------------------------------------------------------------
    # Recording (append-only)
    # ------------------------------------------------------------------

    def record_turn(self, record: TurnRecord, ctx: MemoryRecordContext) -> None:
        with self._state_lock:
            # The desk this turn was played with counts as used now.
            self._mark_pick_used()
            self._mark_lookups_used()
            session_turn = ctx.session_turn
            if session_turn is None:
                session_turn = self._notebook.last_session_turn
            self._notebook.append_turn(record, session_turn, zones=ctx.zones)
            self._note_zones(ctx.zones)
            self._total_turns += 1
            self._turns_since_attempt += 1
            self._refresh_recent_start()
            self._owner_id = ctx.agent_id or self._owner_id
            self._owner_name = ctx.agent_name or self._owner_name
            self._personality = ctx.personality
            self._appearance = ctx.appearance
            self._present = tuple(agent_id for agent_id, _name in ctx.nearby_agents)
            for agent_id, name in ctx.nearby_agents:
                self._meet(agent_id, name)
        self._maybe_run_writer(sync_allowed=True)

    def record_observation(self, event: WitnessedEvent, ctx: MemoryObserveContext) -> None:
        from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID

        with self._state_lock:
            self._owner_id = self._owner_id or ctx.observer_id
            entry = self._notebook.append_event(event, zones=ctx.zones, actor_zones=ctx.actor_zones)
            self._note_zones(ctx.zones + ctx.actor_zones)
            # No tags close by: no visit list is possible, and memory search
            # already covers the line's meaning, so there's nothing to read for.
            if ctx.nearby_tags and _wants_reading(event):
                self._request_reading(entry.index, event, ctx.nearby_tags)
            self._refresh_recent_start()
            if event.actor_id != AREA_EVENT_ACTOR_ID:
                self._meet(event.actor_id, event.actor_name)
        # With concurrent calls off, a pile from watching others waits for this
        # character's own turn (ensure_ready_for_turn) instead of blocking theirs.
        self._maybe_run_writer(sync_allowed=False)

    def _request_reading(self, index: int, event: WitnessedEvent, tags: tuple[str, ...]) -> None:
        """Ask the shared line reader about this line; the label lands in
        ``_readings`` when it's done. In the background when allowed; otherwise
        it waits for this character's own turn, so nobody else's turn is held up."""
        from campaign_rpg_engine.llm.client import concurrent_llm_calls_enabled

        background = concurrent_llm_calls_enabled()
        if not background:
            self._deferred_reads.append((index, event, tags))
            return
        self._start_reading(index, event, tags, background=True)

    def _start_reading(
        self, index: int, event: WitnessedEvent, tags: tuple[str, ...], *, background: bool
    ) -> None:
        generation = self._generation
        future = SHARED_READER.read(
            event.text,
            offered_tags(tags),
            reader=self.reader,
            turn=event.session_turn,
            background=background,
        )

        def land(done: Future) -> None:
            reading = done.result() if not done.cancelled() else None
            with self._state_lock:
                if reading is not None and self._generation == generation:
                    self._readings[index] = reading

        future.add_done_callback(land)
        if not future.done():
            self._pending_reads.append(future)

    def reading_for(self, index: int) -> LineReading | None:
        """What the line reader found in notebook entry *index* (None: not a recall line)."""
        with self._state_lock:
            return self._readings.get(index)

    def _wait_for_reads(self) -> None:
        """Wait (up to ``READ_WAIT_SECONDS``) for line readings still running."""
        import time

        with self._state_lock:
            deferred, self._deferred_reads = self._deferred_reads, []
        for index, event, tags in deferred:
            self._start_reading(index, event, tags, background=False)
        with self._state_lock:
            pending, self._pending_reads = self._pending_reads, []
        deadline = time.monotonic() + READ_WAIT_SECONDS
        for future in pending:
            try:
                future.result(timeout=max(0.0, deadline - time.monotonic()))
            except Exception:  # noqa: BLE001 - a slow or failed read just means no label
                pass

    def _note_zones(self, zones: tuple[str, ...]) -> None:
        """Remember each zone's latest name and tags (zones carry them when given
        as ``campaign_rpg_engine.zones.Zone``)."""
        for zone in zones:
            name = getattr(zone, "name", None)
            if name is None:
                continue
            self._zones[str(zone)] = ZoneInfo(str(name), tuple(getattr(zone, "tags", ())))

    @property
    def zone_directory(self) -> dict[str, ZoneInfo]:
        with self._state_lock:
            return dict(self._zones)

    def visits(self, tag: str) -> list[Visit]:
        """This character's visits to zones tagged *tag*, oldest first."""
        with self._state_lock:
            return build_visits(self._notebook.entries, tag, self._zones)

    def _meet(self, agent_id: str, name: str) -> None:
        if agent_id and name and agent_id != self._owner_id:
            self._directory[agent_id] = name

    # ------------------------------------------------------------------
    # Memory writer
    # ------------------------------------------------------------------

    @property
    def filed_upto(self) -> int:
        return self._filed_upto

    def unfiled_entries(self) -> tuple[NotebookEntry, ...]:
        return self._notebook.entries[self._filed_upto :]

    def unfiled_tokens(self) -> int:
        text = format_entries(self.unfiled_entries())
        return estimate_prompt_tokens(text) if text else 0

    def _writer_due(self) -> bool:
        if not self.unfiled_entries():
            return False  # nothing new: no call
        if self._turns_since_attempt >= self.writer_interval:
            return True
        # After a failed run only the turn count retries, so a broken
        # provider isn't called again on every turn of a busy scene.
        return not self._writer_failed and self.unfiled_tokens() >= self.writer_trigger_tokens

    def _maybe_run_writer(self, *, sync_allowed: bool, force_sync: bool = False) -> None:
        from campaign_rpg_engine.llm.client import concurrent_llm_calls_enabled

        with self._state_lock:
            if self._writer_running or not self._writer_due():
                return
            background = (
                not force_sync and self.background_writer and concurrent_llm_calls_enabled()
            )
            if not background and not sync_allowed:
                return
            job = _WriterJob(self._generation, self._filed_upto, len(self._notebook))
            self._turns_since_attempt = 0
            self._writer_running = True
            if background:
                thread = threading.Thread(
                    target=self._run_writer_job,
                    args=(job,),
                    daemon=True,
                    name=f"affinity3-writer-{self._owner_name or self._owner_id}",
                )
                self._writer_thread = thread
                # Started under the lock so a waiter never sees an unstarted thread;
                # the thread itself waits for the lock before touching state.
                thread.start()
                return
        self._run_writer_job(job)

    def _job_still_valid(self, job: _WriterJob, start: int) -> bool:
        return self._generation == job.generation and self._filed_upto == start

    def _run_writer_job(self, job: _WriterJob) -> None:
        """File entries ``job.start:job.end``, one call per chunk, in order."""
        raw: str | None = None
        prompt: str | None = None
        turn = 0
        try:
            with self._state_lock:
                if self._generation != job.generation:
                    return
                entries = list(self._notebook.entries[job.start : job.end])
            chunks = split_entries(entries, self.writer_max_input_tokens, estimate_prompt_tokens)
            for chunk in chunks:
                searched = self._search_for_writer(chunk)
                with self._state_lock:
                    if not self._job_still_valid(job, chunk[0].index):
                        return
                    batch = WriterBatch(chunk, self._owner_id, dict(self._directory))
                    turn = batch.last_turn
                    prompt = build_writer_prompt(
                        self._graph,
                        batch,
                        agent_name=self._owner_name,
                        personality=self._personality,
                        appearance=self._appearance,
                        present=self._present,
                        lore_titles=self._lore_titles,
                        searched=searched,
                    )
                write = self.writer or writer_mod.call_memory_writer
                raw = write(prompt, turn_number=turn)
                data = parse_writer_reply(raw)
                with self._state_lock:
                    if not self._job_still_valid(job, chunk[0].index):
                        return
                    self.last_writer_report = apply_writer_reply(self._graph, data, batch)
                    self._filed_upto = chunk[-1].index + 1
                    self._drop_filed_turns()
            with self._state_lock:
                if self._generation == job.generation:
                    self._writer_failed = False
        except Exception as exc:
            # Broken reply or failed call: the entries stay unfiled and play goes on.
            from campaign_rpg_engine.llm.memory_summary import log_consolidation_error

            try:
                log_consolidation_error(
                    "Affinity 3 memory writer failed; notes stay unfiled for the next run",
                    exc,
                    turn_number=turn,
                    phase="memory_writer",
                    prompt=prompt,
                    raw_output=raw,
                )
            except Exception:  # noqa: BLE001 - logging must never break the game
                pass
            with self._state_lock:
                if self._generation == job.generation:
                    self._writer_failed = True
        finally:
            with self._state_lock:
                self._writer_running = False
                in_background = self._writer_thread is threading.current_thread()
                self._writer_thread = None
                if in_background:
                    # Notes that piled up during this run may already be due. Still
                    # under the lock, so a waiter sees either this run or the next.
                    self._maybe_run_writer(sync_allowed=False)

    # ------------------------------------------------------------------
    # Memory search (vectors)
    # ------------------------------------------------------------------

    @property
    def memory_index(self) -> MemoryIndex:
        return self._index

    def _embed(self, texts: list[str]) -> tuple[str, list[list[float]]] | None:
        """One embedding call, or None (no model, paused after a failure, or failed).

        Never raises and never holds the state lock (it's a network call).
        """
        if not texts:
            return None
        with self._state_lock:
            if self._notebook.last_session_turn < self._embed_paused_until:
                return None
        try:
            result = (self.embedder or vectors_mod.call_embedder)(texts)
        except Exception as exc:  # noqa: BLE001 - search is optional; play goes on
            from campaign_rpg_engine.llm.memory_summary import log_consolidation_error

            with self._state_lock:
                self._embed_paused_until = self._notebook.last_session_turn + EMBED_PAUSE_TURNS
            try:
                log_consolidation_error(
                    "Affinity 3 memory search failed; keyword matching until it retries",
                    exc,
                    turn_number=self._notebook.last_session_turn,
                    phase="memory_search",
                )
            except Exception:  # noqa: BLE001
                pass
            return None
        if result is None or len(result[1]) != len(texts):
            return None
        return result

    @staticmethod
    def _query_pieces(entries: list[NotebookEntry]) -> list[str]:
        """Notes as up to :data:`MAX_QUERY_PIECES` pieces, one per turn (or group)."""
        groups: list[list[str]] = []
        last_turn: int | None = None
        for entry in entries:
            text = entry.text.strip()
            if not text:
                continue
            if not groups or entry.session_turn != last_turn:
                groups.append([])
                last_turn = entry.session_turn
            groups[-1].append(text)
        size = max(1, -(-len(groups) // MAX_QUERY_PIECES))
        return [
            "\n".join(line for group in groups[i : i + size] for line in group)
            for i in range(0, len(groups), size)
        ]

    def _search_for_writer(
        self, chunk: list[NotebookEntry], *, retry: bool = True
    ) -> tuple[str, ...]:
        """Index memories that have no vector yet and search them with the notes,
        in one embedding call. Returns the ids found (empty when search is off).
        When the embedding model changed, old vectors are dropped and it runs once
        more to rebuild them."""
        pieces = self._query_pieces(chunk)
        with self._state_lock:
            active = self._graph.active_memories()
            missing = [m for m in active if not self._index.has(m.id)][:MAX_EMBED_BATCH]
            if len(self._index) == 0 and not missing:
                return ()
        result = self._embed(pieces + [m.text for m in missing])
        if result is None:
            return ()
        model, vecs = result
        with self._state_lock:
            changed = bool(self._index.model) and self._index.model != model
            self._index.use_model(model)
        if changed:
            return self._search_for_writer(chunk, retry=False) if retry else ()
        with self._state_lock:
            for memory, vec in zip(missing, vecs[len(pieces) :]):
                self._index.add(memory.id, vec)
            hits = self._index.search(
                [pack(v) for v in vecs[: len(pieces)]],
                (m.id for m in self._graph.active_memories()),
                limit=WRITER_SEARCH_LIMIT,
                min_similarity=WRITER_SEARCH_MIN,
                within_best=WRITER_SEARCH_WITHIN,
            )
        return tuple(memory_id for memory_id, _sim in hits)

    def _recall_for_desk(self, present: list[str]) -> tuple[str, ...]:
        """At a desk re-pick: memories close in meaning to the last few turns.

        Only runs when the desk will be picked again anyway (graph changed,
        someone came or left, something named), so the prompt stays stable
        between re-picks and the call is rare.
        """
        with self._state_lock:
            if len(self._index) == 0 or not self._pick_needed(present):
                return ()
            model = self._index.model
            pieces = [
                e.text.strip()
                for e in self._notebook.entries[-DESK_QUERY_ENTRIES:]
                if e.text.strip()
            ]
        result = self._embed(pieces)
        if result is None or result[0] != model:
            return ()
        with self._state_lock:
            hits = self._index.search(
                [pack(v) for v in result[1]],
                (m.id for m in self._graph.active_memories()),
                limit=DESK_RECALL_LIMIT,
                min_similarity=DESK_RECALL_MIN,
                within_best=DESK_RECALL_WITHIN,
            )
        return tuple(memory_id for memory_id, _sim in hits)

    def _search_lookups(self, *, retry: bool = True) -> None:
        """Search memories with each asked line still on the desk, once per line.

        Memories filed since the last writer run have no vector yet, so they're
        indexed in the same embedding call (one call for all of it). Never
        raises; a failed search is tried again at the next render (search
        pauses after a failure).
        """
        with self._state_lock:
            todo = [
                i
                for i in active_readings(self._notebook.entries, self._readings)
                if i not in self._lookup_hits
            ]
            if not todo:
                return
            missing = [m for m in self._graph.active_memories() if not self._index.has(m.id)]
            missing = missing[:MAX_EMBED_BATCH]
            if len(self._index) == 0 and not missing:
                for i in todo:
                    self._lookup_hits[i] = ()
                return
            generation = self._generation
            texts = [self._notebook.entries[i].text.strip() or "-" for i in todo]
        result = self._embed(texts + [m.text for m in missing])
        if result is None:
            return
        model, vecs = result
        with self._state_lock:
            if self._generation != generation:
                return
            changed = bool(self._index.model) and self._index.model != model
            self._index.use_model(model)
        if changed:  # old vectors were dropped: index everything again, once
            if retry:
                self._search_lookups(retry=False)
            return
        with self._state_lock:
            for memory, vec in zip(missing, vecs[len(texts) :]):
                self._index.add(memory.id, vec)
            active_ids = [m.id for m in self._graph.active_memories()]
            for i, vec in zip(todo, vecs[: len(texts)]):
                hits = self._index.search(
                    [pack(vec)],
                    active_ids,
                    limit=LOOKUP_SEARCH_LIMIT,
                    min_similarity=LOOKUP_SEARCH_MIN,
                    within_best=LOOKUP_SEARCH_WITHIN,
                )
                self._lookup_hits[i] = tuple(memory_id for memory_id, _sim in hits)

    @property
    def lookup_budget(self) -> int:
        return int(self.desk_budget * LOOKUP_SHARE)

    def _lookup_lines(self) -> tuple[list[str], tuple[str, ...]]:
        """The lookup stack (desk part 2b) and the memory ids it shows."""
        active = active_readings(self._notebook.entries, self._readings)
        if not active:
            return [], ()
        entries = self._notebook.entries
        return build_lookup_lines(
            [(self._readings[i], self._lookup_hits.get(i, ())) for i in active],
            memories=self._graph.active_memories(),
            visits_for=self.visits,
            people_for=lambda visit: people_in_visit(entries, visit),
            budget=self.lookup_budget,
        )

    def _mark_lookups_used(self) -> None:
        """The recall boost: memories the lookup stack showed this turn."""
        for memory_id in self._lookup_shown:
            self._graph.mark_looked_up(memory_id, self._lookup_turn)
        self._lookup_shown = ()

    def _wait_for_writer(self) -> None:
        """Wait for background writer runs, including one a finished run started."""
        while True:
            with self._state_lock:
                thread = self._writer_thread
            if thread is None or thread is threading.current_thread():
                return
            thread.join()

    def ensure_ready_for_turn(self) -> None:
        """Before this character's turn: wait for filing, and file a big pile now.

        Never raises: if the writer fails, the notes stay unfiled and the turn goes on.
        """
        self._wait_for_reads()
        self._wait_for_writer()
        self._maybe_run_writer(sync_allowed=True, force_sync=True)

    def flush_for_save(self) -> None:
        """Wait for an in-flight writer run (no new run, no retry) and line readings."""
        self._wait_for_reads()
        self._wait_for_writer()

    @property
    def notebook(self) -> Notebook:
        return self._notebook

    @property
    def graph(self) -> Graph:
        """Filed memories, filled by the memory writer (or by hand in tests)."""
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

    def _drop_filed_turns(self) -> None:
        """Move the recent-turns start past filed notes, keeping the newest
        ``FILED_OWN_TURNS_KEPT`` filed own turns for context (own-turn boundary).

        Only ever moves forward, and only when the writer has filed something, so
        the recent part changes in steps (prompt cache), not every turn.
        """
        own_ends = [
            entry.index + 1
            for entry in self._notebook.entries[self._recent_start : self._filed_upto]
            if entry.source == "own_turn"
        ]
        if len(own_ends) > FILED_OWN_TURNS_KEPT:
            self._recent_start = max(self._recent_start, own_ends[-FILED_OWN_TURNS_KEPT - 1])

    def render_recent(self) -> str:
        """Recent turns word for word, within the recent-turns budget."""
        with self._state_lock:
            lines = self._recent_lines(self._recent_start)
        return join_lines(fit_lines_from_end(lines, self.recent_budget))

    # ------------------------------------------------------------------
    # Render
    # ------------------------------------------------------------------

    @property
    def key_budget(self) -> int:
        return int(self.desk_budget * KEY_SHARE)

    @property
    def here_budget(self) -> int:
        return int(self.desk_budget * HERE_SHARE)

    @property
    def desk_pick(self) -> DeskPick | None:
        return self._pick

    def note_lore_titles(self, titles: Iterable[str]) -> None:
        """Titles of the lorebook entries this character currently sees.

        The session calls this whenever it builds the character's prompt. The
        writer is shown them so it records who told you about something instead
        of restating the lore. Saved, so load and undo give the same writer prompt.
        """
        clean = tuple(dict.fromkeys(t.strip() for t in titles if t and t.strip()))
        with self._state_lock:
            self._lore_titles = clean[:MAX_LORE_TITLES]

    @property
    def lore_titles(self) -> tuple[str, ...]:
        return self._lore_titles

    def render(self, ctx: MemoryRenderContext) -> str:
        return self.render_desk(present=self._present_ids(ctx))

    @staticmethod
    def _present_ids(ctx: MemoryRenderContext) -> list[str]:
        """Ids of the people the owner can see right now."""
        from campaign_rpg_engine.observations import can_observe_agent

        return [
            other.id
            for other in ctx.area.agents
            if other.id != ctx.agent.id and can_observe_agent(ctx.agent, other, ctx.area)
        ]

    def _named_with_memories(self, dots: dict) -> tuple[str, ...]:
        """Dots named in the recent turns that have active memories (worth a re-pick)."""
        named = named_dot_ids(dots, self._named_text())
        if not named:
            return ()
        linked = {d for m in self._graph.active_memories() for d in m.about}
        return tuple(sorted(d for d in named if d in linked))

    def _named_text(self) -> str:
        """Notebook text of the last :data:`NAMED_TURNS` own turns and what came after."""
        entries = self._notebook.entries
        start = 0
        seen = 0
        for entry in reversed(entries):
            if entry.source == "own_turn":
                seen += 1
                if seen == NAMED_TURNS:
                    start = entry.index
                    break
        return "\n".join(entry.text for entry in entries[start:])

    def _pick_needed(self, present: list[str]) -> bool:
        dots = self._graph.dots()
        present_key = tuple(sorted({p for p in present if p in dots}))
        pick = self._pick
        return pick is None or not pick.matches(
            self._graph.version, present_key, self._named_with_memories(dots)
        )

    def _ensure_pick(self, present: list[str], recalled: tuple[str, ...] = ()) -> DeskPick:
        """Re-pick parts 1 and 2 only when the graph changed, someone came or left,
        or something with memories behind it was just named (old memories come
        back the moment they matter). *recalled*: memories found by meaning."""
        dots = self._graph.dots()
        present_key = tuple(sorted({p for p in present if p in dots}))
        named = self._named_with_memories(dots)
        pick = self._pick
        if pick is not None and pick.matches(self._graph.version, present_key, named):
            return pick
        now = self._notebook.last_session_turn
        pick = pick_desk(
            self._graph,
            now=now,
            present=present_key,
            named=named,
            recalled=recalled,
            key_budget=self.key_budget,
            here_budget=self.here_budget,
        )
        self._pick = pick
        self._pick_marked = False
        return pick

    def _mark_pick_used(self) -> None:
        """Count the desk's memories as used, once per pick, when the character
        actually takes a turn with it (a GM prompt preview doesn't count)."""
        pick = self._pick
        if pick is None or self._pick_marked:
            return
        for line in pick.key_lines:
            if line.kind == "memory":
                self._graph.mark_used(line.ref, pick.picked_turn, relevant=False)
        for line in pick.here_lines:
            if line.kind == "memory":
                self._graph.mark_used(line.ref, pick.picked_turn, relevant=True)
        self._pick_marked = True

    def render_desk(self, *, present: list[str] | tuple[str, ...] = ()) -> str:
        """The whole desk: key memories, here and now, recent turns, within ``desk_budget``.

        *present* is the ids of the people the owner can see. With an empty
        graph this is just the recent turns.
        """
        recalled = self._recall_for_desk(list(present))
        self._search_lookups()
        with self._state_lock:
            pick = self._ensure_pick(list(present), recalled)
            sections = render_pick_sections(self._graph, pick)
            # The lookup stack goes after the stable parts (prompt cache).
            lookup, shown = self._lookup_lines()
            self._lookup_shown = shown
            self._lookup_turn = self._notebook.last_session_turn
            recent = self._recent_lines(self._recent_start)
        lines: list[str] = []
        for section in [*sections, lookup] if lookup else sections:
            lines.extend(section)
            lines.append("")
        if not lines:
            return join_lines(fit_lines_from_end(recent, self.recent_budget))
        if recent:
            lines.append(RECENT_HEADING)
        head_cost = estimate_prompt_tokens("\n".join(lines)) + 1
        room = min(self.recent_budget, self.desk_budget - head_cost)
        return join_lines(lines + fit_lines_from_end(recent, max(0, room)))

    # ------------------------------------------------------------------
    # GM view and edits (Studio's memory window)
    # ------------------------------------------------------------------

    def memory_overview(self, *, notebook_tail: int = 40) -> dict[str, Any]:
        """Everything the GM's memory window shows. Reads only: never re-picks the
        desk, marks usage or calls a model."""
        with self._state_lock:
            graph = self._graph
            dots = graph.dots()
            now = self._notebook.last_session_turn
            removed = graph.removed_ids()
            replaced = graph.replaced_ids()
            covered = graph.covered_ids()
            pick = self._pick
            on_desk = set()
            if pick is not None:
                on_desk = {
                    line.ref
                    for line in (*pick.key_lines, *pick.here_lines)
                    if line.kind == "memory"
                }

            def name_of(dot_id: str | None) -> str:
                if not dot_id:
                    return ""
                dot = dots.get(graph.resolve(dot_id))
                return dot.name if dot is not None else dot_id

            memories = []
            for memory in graph.memories:
                if memory.id in removed:
                    status = "removed"
                elif memory.id in replaced:
                    status = "replaced"
                elif memory.id in covered:
                    status = "covered"
                else:
                    status = "active"
                memories.append(
                    {
                        "id": memory.id,
                        "kind": memory.kind,
                        "text": memory.text,
                        "importance": memory.importance,
                        "turns": list(memory.turns),
                        "about": [name_of(d) for d in memory.about],
                        "told_by": name_of(memory.told_by),
                        "change": memory.change,
                        "status": status,
                        "score": round(memory_score(graph, memory, now), 2),
                        "on_desk": memory.id in on_desk,
                        "searchable": self._index.has(memory.id),
                    }
                )
            people = []
            for dot in sorted(dots.values(), key=lambda d: d.name.lower()):
                if dot.kind != "character":
                    continue
                rel = graph.relationship(dot.id, now)
                people.append(
                    {
                        "id": dot.id,
                        "name": dot.name,
                        "note": dot.note,
                        "score": rel.score if rel is not None else None,
                        "stance": rel.stance if rel is not None else "",
                    }
                )
            sections = render_pick_sections(graph, pick)
            recent = self._recent_lines(self._recent_start)
            desk_lines: list[str] = []
            for section in sections:
                desk_lines.extend(section)
                desk_lines.append("")
            if recent:
                if desk_lines:
                    desk_lines.append(RECENT_HEADING)
                desk_lines.extend(fit_lines_from_end(recent, self.recent_budget))
            desk_text = join_lines(desk_lines)
            entries = self._notebook.entries
            report = self.last_writer_report
            return {
                "module": self.module_id,
                "settings": {
                    "desk_budget": self.desk_budget,
                    "writer_interval": self.writer_interval,
                    "writer_trigger_tokens": self.writer_trigger_tokens,
                },
                "session_turn": now,
                "notebook": {
                    "entries": len(entries),
                    "filed_upto": self._filed_upto,
                    "unfiled_tokens": self.unfiled_tokens(),
                    "writer_failed": self._writer_failed,
                    "tail": [
                        {
                            "index": e.index,
                            "turn": e.session_turn,
                            "source": e.source,
                            "text": e.text,
                            "filed": e.index < self._filed_upto,
                        }
                        for e in entries[-max(0, notebook_tail) :]
                    ],
                },
                "memories": memories,
                "people": people,
                "desk": {
                    "text": desk_text,
                    "tokens": estimate_prompt_tokens(desk_text) if desk_text else 0,
                    "picked_turn": pick.picked_turn if pick is not None else None,
                },
                "search": {"model": self._index.model, "vectors": len(self._index)},
                "last_writer": None
                if report is None
                else {
                    "memories_added": report.memories_added,
                    "summaries": report.summaries,
                    "people_notes": report.people_notes,
                    "dropped": list(report.dropped),
                },
            }

    def note_agent_renamed(self, agent_id: str, new_name: str) -> None:
        """The host renamed a character: use the new name everywhere (the old one
        stays an alias, so notes that mention it still match)."""
        with self._state_lock:
            if agent_id == self._owner_id:
                self._owner_name = new_name
                return
            if agent_id in self._directory:
                self._directory[agent_id] = new_name
            dot_id = self._graph.resolve(agent_id)
            dot = self._graph.get_dot(dot_id)
            if dot is not None and dot.name != new_name:
                self._graph.rename_dot(dot_id, new_name, turn=self._gm_turn())

    def _gm_turn(self, turn: int | None = None) -> int:
        """The session turn a GM edit happens at: the host's turn when given (a
        character created mid-game has an empty notebook), never before the notebook."""
        now = self._notebook.last_session_turn
        return now if turn is None else max(now, int(turn))

    def _ensure_person_dot(
        self, agent_id: str, names: dict[str, str], turn: int | None = None
    ) -> str:
        """A character dot for *agent_id* (made from the directory or *names*)."""
        resolved = self._graph.resolve(agent_id)
        if self._graph.has_dot(resolved):
            return resolved
        name = names.get(agent_id) or self._directory.get(agent_id)
        if not name:
            raise ValueError(f"Unknown person {agent_id!r}.")
        if agent_id == self._owner_id:
            raise ValueError("A memory can't be about its own owner.")
        self._graph.add_dot("character", name, dot_id=agent_id, turn=self._gm_turn(turn))
        return agent_id

    def gm_add_memory(
        self,
        text: str,
        kind: str,
        *,
        importance: int,
        about: Iterable[str] = (),
        names: dict[str, str] | None = None,
        told_by: str | None = None,
        change: int | None = None,
        turn: int | None = None,
    ) -> str:
        """GM: file a memory by hand (also used for starting memories).

        *about* and *told_by* are agent (or dot) ids; *names* gives names for
        people this character hasn't met yet; *turn* is the session turn (so a
        starting memory isn't dated to turn 0 mid-game). Returns the new memory id.
        """
        names = dict(names or {})
        with self._state_lock:
            turn = self._gm_turn(turn)
            about_ids = [self._ensure_person_dot(a, names, turn) for a in about if a]
            teller = self._ensure_person_dot(told_by, names, turn) if told_by else None
            memory = self._graph.add_memory(
                text,
                kind,
                about=about_ids,
                turns=[turn],
                importance=importance,
                created_turn=turn,
                told_by=teller,
                change=change,
            )
            return memory.id

    def gm_edit_memory(
        self,
        memory_id: str,
        *,
        text: str | None = None,
        importance: int | None = None,
        change: int | None = None,
        turn: int | None = None,
    ) -> str:
        """GM: correct a memory (a corrected copy replaces it). Returns the new id."""
        with self._state_lock:
            memory = self._graph.edit_memory(
                memory_id,
                turn=self._gm_turn(turn),
                text=text,
                importance=importance,
                change=change,
            )
            return memory.id

    def gm_remove_memory(self, memory_id: str, *, turn: int | None = None) -> None:
        """GM: take a memory out (kept in the save, hidden everywhere)."""
        with self._state_lock:
            self._graph.remove_memory(memory_id, turn=self._gm_turn(turn))

    def gm_set_person_note(
        self, agent_id: str, note: str, *, name: str = "", turn: int | None = None
    ) -> None:
        """GM: set what this character knows about someone (their person note)."""
        with self._state_lock:
            turn = self._gm_turn(turn)
            dot_id = self._ensure_person_dot(agent_id, {agent_id: name} if name else {}, turn)
            self._graph.update_dot(dot_id, turn=turn, note=note.strip())

    # ------------------------------------------------------------------
    # Save / load / undo
    # ------------------------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        with self._state_lock:
            return copy.deepcopy(
                {
                    "version": AFFINITY3_STATE_VERSION,
                    "desk_budget": self.desk_budget,
                    "writer_interval": self.writer_interval,
                    "writer_trigger_tokens": self.writer_trigger_tokens,
                    "filed_upto": self._filed_upto,
                    "turns_since_attempt": self._turns_since_attempt,
                    "writer_failed": self._writer_failed,
                    "owner": {
                        "id": self._owner_id,
                        "name": self._owner_name,
                        "personality": self._personality,
                        "appearance": self._appearance,
                        "present": list(self._present),
                    },
                    "directory": dict(sorted(self._directory.items())),
                    "zones": {z: info.export_state() for z, info in sorted(self._zones.items())},
                    "readings": {
                        str(i): r.export_state() for i, r in sorted(self._readings.items())
                    },
                    "lookup_hits": {
                        str(i): list(ids) for i, ids in sorted(self._lookup_hits.items())
                    },
                    "lookup_shown": {"turn": self._lookup_turn, "ids": list(self._lookup_shown)},
                    "lore_titles": list(self._lore_titles),
                    "total_turns": self._total_turns,
                    "recent_start": self._recent_start,
                    "notebook": self._notebook.export_state(),
                    "graph": self._graph.export_state(),
                    "desk_pick": self._pick.export_state() if self._pick else None,
                    "desk_pick_marked": self._pick_marked,
                    "memory_index": self._index.export_state(),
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
            self._pick = DeskPick.from_state(data.get("desk_pick"))
            self._pick_marked = bool(data.get("desk_pick_marked", True))
            self._index = MemoryIndex.from_state(data.get("memory_index"))
            self._total_turns = int(data.get("total_turns") or 0)
            self._recent_start = min(int(data.get("recent_start") or 0), len(notebook))
            interval = int(data.get("writer_interval", DEFAULT_WRITER_INTERVAL))
            validate_writer_interval(interval)
            trigger = int(data.get("writer_trigger_tokens", DEFAULT_WRITER_TRIGGER_TOKENS))
            validate_writer_trigger_tokens(trigger)
            self.writer_interval = interval
            self.writer_trigger_tokens = trigger
            self._filed_upto = min(int(data.get("filed_upto") or 0), len(notebook))
            self._turns_since_attempt = int(data.get("turns_since_attempt") or 0)
            self._writer_failed = bool(data.get("writer_failed", False))
            owner = data.get("owner") or {}
            self._owner_id = str(owner.get("id") or "")
            self._owner_name = str(owner.get("name") or "")
            self._personality = str(owner.get("personality") or "")
            self._appearance = str(owner.get("appearance") or "")
            self._present = tuple(str(x) for x in owner.get("present") or ())
            self._directory = {str(k): str(v) for k, v in (data.get("directory") or {}).items()}
            self._readings = {
                int(i): LineReading.from_state(r)
                for i, r in (data.get("readings") or {}).items()
                if int(i) < len(notebook)
            }
            self._lookup_hits = {
                int(i): tuple(str(x) for x in ids)
                for i, ids in (data.get("lookup_hits") or {}).items()
                if int(i) < len(notebook)
            }
            shown = data.get("lookup_shown") or {}
            self._lookup_shown = tuple(str(x) for x in shown.get("ids") or ())
            self._lookup_turn = int(shown.get("turn") or 0)
            self._pending_reads = []
            self._deferred_reads = []
            self._zones = {
                str(z): ZoneInfo.from_state(info) for z, info in (data.get("zones") or {}).items()
            }
            self._lore_titles = tuple(str(t) for t in data.get("lore_titles") or ())
            # A writer run still going belongs to the old state: its result is dropped.
            self._generation += 1


def _wants_reading(event: WitnessedEvent) -> bool:
    """Spoken lines and GM narration get read; engine facts and other actions don't."""
    from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID

    if not event.text.strip():
        return False
    if event.actor_id == AREA_EVENT_ACTOR_ID:
        return not event.fact
    return event.kind == "speak"


__all__ = [
    "AFFINITY3_DISPLAY_NAME",
    "AFFINITY3_MODULE_ID",
    "DEFAULT_DESK_BUDGET",
    "Affinity3Module",
    "NotebookEntry",
    "validate_desk_budget",
    "validate_writer_interval",
    "validate_writer_trigger_tokens",
]
