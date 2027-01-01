"""Chronicle memory module, version 1: recall (docs/chronicle/).

One round = one memory (M1): everything the character noticed in a round, stamped
once with game time, place and who they were with (M6). The desk shows the recent
rounds, and when they outgrow their share of the budget the oldest drop out in a
batch (M5, oldest first for v1). Dropped rounds can come back by search: one
vector per round (S1, S2b), keyword overlap when the provider has no embedding
model (S3), each hit bringing its nearest neighbour before and after in a
different spot (M7). Everything is shown in time order with a relative day word
worked out fresh (T1, T2). No AI writer (C2). Relationships and areas come in v2.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from typing import Any

from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    MemoryRenderContext,
    MemoryStamp,
    WitnessedEvent,
)
from campaign_rpg_engine.turn_record import TurnRecord
from campaign_rpg_engine.world_clock import SECONDS_PER_DAY

logger = logging.getLogger(__name__)

CHRONICLE_DISPLAY_NAME = "Chronicle"
DEFAULT_BUDGET = 4000
"""Desk budget in tokens (requirement 19): start at 4,000, test 2k/4k/6k."""
MIN_BUDGET = 500
KEEP_LAST = 3
"""The newest rounds are never dropped (M5)."""
LOOKUP_SHARE = 4
"""Lookups get up to a quarter of the budget; recent rounds the rest (M5)."""
WITH_ROUNDS = 3
"""Someone is "with" the character after dealing with them in the last 3 rounds (M6)."""
VECTOR_SIZE = 256
"""Vectors are cut to 256 numbers (qwen3 embeddings keep their meaning when cut; S1)."""
LEFT_OUT_KINDS = frozenset({"move", "talking", "listen"})
"""Witnessed kinds that make no memory (M3): moving about, "A is talking to B",
"A listens to B"."""
LEFT_OUT_OWN_KINDS = frozenset({"move"})
_YOU = re.compile(r"\byou\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)


def estimate_tokens(text: str) -> int:
    from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens

    return estimate_prompt_tokens(text)


def validate_budget(value: int) -> None:
    if value < MIN_BUDGET:
        raise ValueError(f"Chronicle budget must be at least {MIN_BUDGET} tokens (got {value}).")


@dataclass
class ChronicleRound:
    """One memory: a round in one area (M1)."""

    round: int | None
    clock: int | None
    area: str
    zone: str = ""
    with_names: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    dropped: bool = False
    vector: list[float] | None = None

    @property
    def place(self) -> str:
        """The spot used by the neighbour rule (M7): area and zone."""
        return f"{self.area}|{self.zone}"

    def body(self) -> str:
        return "\n".join(self.lines)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"round": self.round, "clock": self.clock, "area": self.area}
        if self.zone:
            data["zone"] = self.zone
        if self.with_names:
            data["with"] = list(self.with_names)
        data["lines"] = list(self.lines)
        if self.dropped:
            data["dropped"] = True
        if self.vector is not None:
            data["vector"] = [round(x, 5) for x in self.vector]
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ChronicleRound:
        return cls(
            round=data.get("round"),
            clock=data.get("clock"),
            area=str(data.get("area") or ""),
            zone=str(data.get("zone") or ""),
            with_names=list(data.get("with") or []),
            lines=list(data.get("lines") or []),
            dropped=bool(data.get("dropped")),
            vector=list(data["vector"]) if data.get("vector") else None,
        )


def area_label(area_id: str) -> str:
    """ "bell_and_bow" -> "Bell and bow"; ids are what the engine has for a name."""
    text = area_id.replace("_", " ").strip()
    return text[:1].upper() + text[1:] if text else "Somewhere"


def time_label(clock: int | None, now: int | None, round_number: int | None) -> str:
    """ "Day 3 (yesterday), 7:40 PM"; without the clock, "Round 12" (T1, T2)."""
    if clock is None:
        return f"Round {round_number}" if round_number is not None else "Earlier"
    day = clock // SECONDS_PER_DAY + 1
    in_day = clock % SECONDS_PER_DAY
    hour, minute = in_day // 3600, (in_day % 3600) // 60
    text = f"{hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"
    label = f"Day {day}"
    if now is not None:
        ago = now // SECONDS_PER_DAY + 1 - day
        word = {0: "today", 1: "yesterday"}.get(ago, f"{ago} days ago" if ago > 1 else "")
        if word:
            label += f" ({word})"
    return f"{label}, {text}"


def _zone(zones: tuple[str, ...]) -> str:
    """The zone for the place stamp (A4): a named zone, not the whole-area one."""
    named = [z for z in zones if not z.startswith("area:")]
    if not named:
        return ""
    return _object_label(named[0].removeprefix("object:"))


def _object_label(object_id: str) -> str:
    """ "obj_table_3_01" -> "table 3": object zones are named by their object's id
    (memory isn't told object names)."""
    text = re.sub(r"_\d+$", "", object_id.removeprefix("obj_"))
    return text.replace("_", " ")


def _unit(vector: list[float]) -> list[float]:
    cut = [float(x) for x in vector[:VECTOR_SIZE]]
    norm = math.sqrt(sum(x * x for x in cut)) or 1.0
    return [x / norm for x in cut]


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def _words(text: str) -> set[str]:
    return {w.casefold() for w in _WORD.findall(text)}


def _keyword_scores(query: str, corpus: list[str], rounds: list[ChronicleRound]) -> list[float]:
    """Keyword fit (S3): shared words, each weighted by how rare it is across all
    memories, so words found everywhere ("the", a name said every round) count
    for nothing and a rare one ("4417", "vault") counts a lot."""
    seen = [_words(text) for text in corpus]
    total = len(seen) or 1

    def weight(word: str) -> float:
        found = sum(1 for words in seen if word in words)
        return math.log(total / found) if found else 0.0

    want = _words(query)
    return [sum(weight(w) for w in want & _words(r.body())) for r in rounds]


RANK_MIX_K = 60
"""The usual constant for reciprocal rank fusion: keeps the top few ranks from
swamping the rest."""


def _rank_mix(*score_lists: list[float]) -> list[float]:
    """Reciprocal rank fusion: each list ranks the rounds, and a round scores
    1/(K + rank) in every list that found it (a keyword score of 0 found nothing).
    Ranks, not raw scores, so vector and keyword scales need no weight between them."""
    mixed = [0.0] * len(score_lists[0])
    for scores in score_lists:
        order = sorted((i for i, s in enumerate(scores) if s > 0), key=lambda i: -scores[i])
        for rank, i in enumerate(order, 1):
            mixed[i] += 1.0 / (RANK_MIX_K + rank)
    return mixed


SEARCH_MODES = ("vector", "keyword", "mix")


@dataclass
class ChronicleModule:
    """Chronicle v1 (see the module docstring)."""

    module_id: str = "chronicle"
    budget: int = DEFAULT_BUDGET
    search: str = "mix"
    """ "mix" (default: vectors and keywords by rank; Jan 1 replay: Midway 84% vs 79% for
    vectors alone), "vector" (S1) or "keyword" (S3)."""

    _rounds: list[ChronicleRound] = field(default_factory=list, repr=False)
    _total_turns: int = field(default=0, repr=False)
    _now_clock: int | None = field(default=None, repr=False)
    _dealt: list[tuple[int | None, str, str]] = field(default_factory=list, repr=False)
    """(round, area, agent id) for each time the character dealt with someone (M6)."""
    _names: dict[str, str] = field(default_factory=dict, repr=False)
    _present: set[str] = field(default_factory=set, repr=False)
    _query_cache: tuple[str, list[float] | None] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        validate_budget(self.budget)
        if self.search not in SEARCH_MODES:
            raise ValueError(f"Chronicle search must be one of {', '.join(SEARCH_MODES)}.")

    # -- recording -------------------------------------------------------------

    def _round_for(self, stamp: MemoryStamp | None, area_id: str | None, zones: tuple[str, ...]):
        last = self._rounds[-1] if self._rounds else None
        round_number = stamp.round if stamp is not None else (last.round if last else None)
        clock = stamp.clock_seconds if stamp is not None else (last.clock if last else None)
        area = area_label(area_id) if area_id else (last.area if last else "Somewhere")
        if clock is not None:
            self._now_clock = clock
        if last is not None and last.round == round_number and last.area == area:
            if not last.zone and _zone(zones):
                last.zone = _zone(zones)
            return last
        if last is not None:
            self._close(last)
        current = ChronicleRound(round=round_number, clock=clock, area=area, zone=_zone(zones))
        self._rounds.append(current)
        return current

    def _close(self, done: ChronicleRound) -> None:
        """A round is finished: fill in who it was with, drop it if empty, and
        drop old rounds if the recent list outgrew its share."""
        if not done.lines:
            self._rounds.remove(done)
            return
        done.with_names = self._with_names(done)
        self._drop_old()

    def _with_names(self, current: ChronicleRound, *, prune: bool = True) -> list[str]:
        """People dealt with in the last 3 rounds here, still present (M6).
        *prune* (when a round closes) forgets dealings too old to matter again."""
        if current.round is None:
            return []
        ids: list[str] = []
        for round_number, area, agent_id in self._dealt:
            if (
                round_number is not None
                and area == current.area
                and current.round - WITH_ROUNDS < round_number <= current.round
                and agent_id in self._present
                and agent_id not in ids
            ):
                ids.append(agent_id)
        if prune:
            cutoff = current.round - WITH_ROUNDS
            self._dealt = [d for d in self._dealt if d[0] is None or d[0] > cutoff]
        return [self._names.get(i, i) for i in ids]

    def _deal(self, current: ChronicleRound, agent_id: str | None) -> None:
        if agent_id and agent_id != AREA_EVENT_ACTOR_ID:
            self._dealt.append((current.round, current.area, agent_id))

    def record_turn(self, record: TurnRecord, ctx: MemoryRecordContext) -> None:
        self._total_turns += 1
        self._names.update(dict(ctx.nearby_agents))
        self._present = {agent_id for agent_id, _name in ctx.nearby_agents}
        current = self._round_for(ctx.stamp, ctx.area_id, ctx.zones)
        for step in record.steps:
            if step.kind in LEFT_OUT_OWN_KINDS or not step.result.strip():
                continue
            current.lines.append(step.result.strip())
            if step.speech is not None and not step.speech.shout:
                for agent_id in step.speech.to_ids:
                    self._deal(current, agent_id)
            elif step.target and step.target in self._names:
                self._deal(current, step.target)

    def record_observation(self, event: WitnessedEvent, ctx: MemoryObserveContext) -> None:
        if event.kind in LEFT_OUT_KINDS or not event.text.strip():
            return
        if event.actor_id != AREA_EVENT_ACTOR_ID:
            self._names[event.actor_id] = event.actor_name
            self._present.add(event.actor_id)
        current = self._round_for(ctx.stamp, ctx.area_id, ctx.zones)
        current.lines.append(event.text.strip())
        # Aimed at the character ("says to you", "waved at you", "gives you")?
        words_part = event.text.split('"', 1)[0]
        if event.kind in ("speak", "emote", "verb", "interact") and _YOU.search(words_part):
            self._deal(current, event.actor_id)

    def _drop_old(self) -> None:
        """Oldest rounds out, in one batch, when the recent list passes its share
        (M5, v1: oldest first). Dropping to two thirds keeps the desk's start the
        same for a while, so the prompt cache holds."""
        share = self.budget - self.budget // LOOKUP_SHARE
        kept = [r for r in self._rounds if not r.dropped]
        sizes = [self._round_tokens(r) for r in kept]
        if sum(sizes) <= share:
            return
        target = share * 2 // 3
        total = sum(sizes)
        for room, size in zip(kept[:-KEEP_LAST], sizes[:-KEEP_LAST], strict=False):
            if total <= target:
                break
            room.dropped = True
            total -= size

    # -- the desk --------------------------------------------------------------

    def _round_tokens(self, memory: ChronicleRound) -> int:
        return estimate_tokens(self._format_round(memory))

    def _header(self, memory: ChronicleRound) -> str:
        place = memory.area + (f" at {memory.zone}" if memory.zone else "")
        head = f"{time_label(memory.clock, self._now_clock, memory.round)}, {place}"
        names = memory.with_names
        if not names and self._rounds and memory is self._rounds[-1]:
            names = self._with_names(memory, prune=False)  # the round still going on
        if names:
            head += f" (with {', '.join(names)})"
        return head + ":"

    def _format_round(self, memory: ChronicleRound) -> str:
        return "\n".join([self._header(memory), *(f"- {line}" for line in memory.lines)])

    def render(self, ctx: MemoryRenderContext) -> str:
        del ctx
        if not self._rounds:
            return ""
        shown = {id(r) for r in self._rounds if not r.dropped and r.lines}
        shown |= {id(r) for r in self._lookups()}
        blocks = [self._format_round(r) for r in self._rounds if id(r) in shown]
        return "\n\n".join(blocks)

    def _query_text(self) -> str:
        """ "Now" for search (S2): the latest round, the place and who's there."""
        latest = next((r for r in reversed(self._rounds) if r.lines), None)
        if latest is None:
            return ""
        names = sorted(self._names.get(i, i) for i in self._present)
        place = latest.area + (f" {latest.zone}" if latest.zone else "")
        return "\n".join([place, *names, *latest.lines])

    def _lookups(self) -> list[ChronicleRound]:
        """Old rounds brought back by fit with now, each with its neighbours (M7),
        up to a quarter of the budget."""
        dropped = [r for r in self._rounds if r.dropped]
        if not dropped:
            return []
        scores = self._scores(dropped)
        room = self.budget // LOOKUP_SHARE
        picked: list[ChronicleRound] = []
        for _score, hit in sorted(zip(scores, dropped, strict=True), key=lambda p: -p[0]):
            if _score <= 0:
                break
            group = [hit, *self._neighbours(hit)]
            new = [r for r in group if r.dropped and r not in picked]
            cost = sum(self._round_tokens(r) for r in new)
            if not new or cost > room:
                continue
            picked.extend(new)
            room -= cost
        return picked

    def _neighbours(self, hit: ChronicleRound) -> list[ChronicleRound]:
        """The nearest round before and after *hit* in a different spot (M7)."""
        index = self._rounds.index(hit)
        out: list[ChronicleRound] = []
        for step in (-1, 1):
            i = index + step
            while 0 <= i < len(self._rounds):
                if self._rounds[i].place != hit.place:
                    out.append(self._rounds[i])
                    break
                i += step
        return out

    def _scores(self, rounds: list[ChronicleRound]) -> list[float]:
        query = self._query_text()
        try:
            vectors = self._vectors(rounds, query)
        except Exception as exc:  # noqa: BLE001 - a failed memory call never breaks the game (21)
            logger.warning("Chronicle search fell back to keywords: %s", exc)
            vectors = None
        keyword = _keyword_scores(query, [r.body() for r in self._rounds if r.lines], rounds)
        if vectors is None or self.search == "keyword":
            return keyword
        vector = [_cosine(vectors, r.vector) if r.vector else 0.0 for r in rounds]
        if self.search == "mix":
            return _rank_mix(vector, keyword)
        return vector

    def _vectors(self, rounds: list[ChronicleRound], query: str) -> list[float] | None:
        """Embed rounds that have no vector yet and the query, in one call. Returns
        the query vector, or None when the provider has no embedding model (S3)."""
        from campaign_rpg_engine.llm.client import get_embeddings

        missing = [r for r in rounds if r.vector is None]
        cached = (
            self._query_cache[1] if self._query_cache and self._query_cache[0] == query else None
        )
        texts = [self._format_round(r) for r in missing] + ([] if cached else [query])
        if not texts:
            return cached
        got = get_embeddings(texts)
        if got is None:
            return None
        for memory, vector in zip(missing, got, strict=False):
            memory.vector = _unit(vector)
        if cached is None:
            cached = _unit(got[-1])
            self._query_cache = (query, cached)
        return cached

    # -- engine hooks ----------------------------------------------------------

    @property
    def total_turns(self) -> int:
        return self._total_turns

    @property
    def stored_turns(self) -> list[TurnRecord]:
        """Chronicle keeps rounds, not turn records."""
        return []

    def rounds(self) -> list[ChronicleRound]:
        """Every memory, oldest first (for tests and a memory window)."""
        return [r for r in self._rounds if r.lines]

    def export_state(self) -> dict[str, Any]:
        return {
            "budget": self.budget,
            "search": self.search,
            "total_turns": self._total_turns,
            "now_clock": self._now_clock,
            "rounds": [r.to_dict() for r in self._rounds],
            "dealt": [list(d) for d in self._dealt],
            "names": dict(self._names),
            "present": sorted(self._present),
        }

    def restore_state(self, data: dict[str, Any]) -> None:
        self.budget = int(data.get("budget", DEFAULT_BUDGET))
        validate_budget(self.budget)
        self.search = str(data.get("search", "mix"))
        self._total_turns = int(data.get("total_turns", 0))
        self._now_clock = data.get("now_clock")
        self._rounds = [ChronicleRound.from_dict(r) for r in data.get("rounds", [])]
        self._dealt = [(d[0], d[1], d[2]) for d in data.get("dealt", [])]
        self._names = dict(data.get("names", {}))
        self._present = set(data.get("present", []))
        self._query_cache = None
