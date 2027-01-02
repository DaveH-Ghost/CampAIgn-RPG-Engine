"""Chronicle memory module, version 1: recall (docs/chronicle/).

One round = one memory (M1): everything the character noticed in a round, stamped
once with game time, place and who they were with (M6). The desk shows the recent
rounds, and when they outgrow their share of the budget the oldest drop out in a
batch (M5, oldest first for v1). Dropped rounds can come back by search: one
vector per round (S1, S2b), keyword overlap when the provider has no embedding
model (S3), each hit bringing its nearest neighbour before and after in a
different spot (M7). Everything is shown in time order with a relative day word
worked out fresh (T1, T2). No AI writer for memories (C2).

Version 2 adds cards (R1-R6, A1-A3): every person the character dealt with and every
place they were in gets a score from -10 to +10 and one paragraph, written by one AI
call every 8 rounds. A person's paragraph holds feelings *and* facts (R4, Jan 1), a
second net for what the memory slots miss. A pending update also runs when the
character goes inactive or leaves the area (R6). Cards sit after the memories:
places always (the 5 most recent), people when present or named in the latest round.
``cards=False`` is version 1.
"""

from __future__ import annotations

import base64
import logging
import math
import re
import struct
import threading
import tomllib
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID
from campaign_rpg_engine.memory_modules.affinity_ladder import clamp_affinity, format_affinity_tag
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    MemoryRenderContext,
    MemoryStamp,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.consolidation_runner import (
    ConsolidationRunner,
    ConsolidationSnapshot,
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
VECTOR_SIZE = 128
"""Vectors are cut to 128 numbers (qwen3 embeddings keep their meaning when cut; S1).
Was 256 until Jan 1 2027: halved for RAM and save size (Dave)."""
LEFT_OUT_KINDS = frozenset({"move", "talking", "listen"})
"""Witnessed kinds that make no memory (M3): moving about, "A is talking to B",
"A listens to B"."""
LEFT_OUT_OWN_KINDS = frozenset({"move"})
"""The character's own steps that make no memory line. Steps that failed or found nothing
(``nothing_happened``: "That object does not exist.") are left out too (Jan 2 2027)."""
CARD_EVERY = 8
"""Rounds between card updates (R2)."""
CARD_MAX_CHARS = 500
"""Longest card paragraph."""
SETTINGS_FILE = Path(__file__).with_name("chronicle.toml")
"""Chronicle's tunable numbers (the crop for now); a missing file or line uses the defaults here."""


def _load_settings(path: Path = SETTINGS_FILE) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError) as exc:
        logger.warning("Chronicle settings file unreadable, using defaults: %s", exc)
        return {}


_CROP_SETTINGS = _load_settings().get("crop", {})
CROP_AFTER = int(_CROP_SETTINGS.get("after", 3))
"""Crop (on by default): recent memories older than the newest CROP_AFTER are judged once.
Was 5 until Jan 1 2027; 3 measured the same on three games with 6-11% less memory per turn."""
CROP_STRONG = float(_CROP_SETTINGS.get("strong", 1.5))
CROP_FIT = float(_CROP_SETTINGS.get("fit", 1.0))
"""A judged memory stays if its fit with now is CROP_STRONG+ spreads above average, or
CROP_FIT+ with importance at or above the character's median; otherwise it's hidden (can
come back by search). CROP_FIT was 0.6 until Jan 1 2027. All three are set in chronicle.toml."""
_FORGET_SETTINGS = _load_settings().get("forget", {})
MAX_MEMORIES = int(_FORGET_SETTINGS.get("max_memories", 0))
"""Forgetting (Jan 2 2027, Dave): past this many memories a character forgets old ones,
lowest keep score first. 0 is no limit. Set in chronicle.toml; each character's
``max_memories`` can differ."""
RECALL_POINTS = float(_FORGET_SETTINGS.get("recall_points", 2))
RECALL_MAX = int(_FORGET_SETTINGS.get("recall_max", 3))
AGE_PER_POINT = float(_FORGET_SETTINGS.get("age_per_point", 100))
"""Keep score = importance + RECALL_POINTS per recall (counting up to RECALL_MAX)
- 1 per AGE_PER_POINT memories made since the memory was made or last recalled."""
UNRATED_IMPORTANCE = 5
"""Keep score importance for a memory never rated, when the character has no rated ones."""
TRAIL_LINE = "(only the time, place and who was there are shown for this memory)"
"""Under a neighbour's header on the desk (Jan 2 2027)."""
PLACES_SHOWN = 5
"""Most recent places with a card on the desk (A3)."""
PLACE_PREFIX = "place:"
QUERY_INSTRUCTION = (
    "Given the latest moment in a story, find past moments the character remembers "
    "that are relevant to it"
)
"""Qwen3 embedding models want a one-line task before the search text (not before
the memories); without it their search gets worse (model card)."""
_YOU = re.compile(r"\byou\b", re.IGNORECASE)
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)
_CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\uac00-\ud7af]+")
"""Japanese kana, Chinese characters and Korean hangul: written without spaces."""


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
    vector: array | None = None
    """Packed 4-byte numbers (array "f"): a Python list of floats takes ~8x the RAM."""
    people: list[str] = field(default_factory=list)
    """Ids of people who acted here or whom the character dealt with (card update)."""
    carded: bool = False
    """Already sent to a card update."""
    importance: int | None = None
    """1-10 from the card update (Jan 1 2027); None until rated."""
    judged: bool = False
    """Already judged by the crop (it judges each memory once, so the desk doesn't flicker)."""
    made: int = 0
    """When it was made, counted in the character's memories (the module's ``_made``)."""
    recalls: int = 0
    """Times a lookup found it (a neighbour never counts)."""
    last_recalled: int | None = None
    """When a lookup last found it, counted like ``made``."""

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
            data["vector"] = _pack(self.vector)
        if self.people:
            data["people"] = list(self.people)
        if self.carded:
            data["carded"] = True
        if self.importance is not None:
            data["importance"] = self.importance
        if self.judged:
            data["judged"] = True
        data["made"] = self.made
        if self.recalls:
            data["recalls"] = self.recalls
        if self.last_recalled is not None:
            data["last_recalled"] = self.last_recalled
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
            vector=_unpack(data.get("vector")),
            people=list(data.get("people") or []),
            carded=bool(data.get("carded")),
            importance=data.get("importance"),
            judged=bool(data.get("judged")),
            made=int(data.get("made") or 0),
            recalls=int(data.get("recalls") or 0),
            last_recalled=data.get("last_recalled"),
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


def _unit(vector) -> array:
    """Cut to VECTOR_SIZE and scale to length 1, packed as 4-byte numbers."""
    cut = [float(x) for x in vector[:VECTOR_SIZE]]
    norm = math.sqrt(sum(x * x for x in cut)) or 1.0
    return array("f", (x / norm for x in cut))


def _cosine(a, b) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


def _pack(vector: array) -> str:
    """Save form: the 4-byte numbers, little-endian, as base64 text."""
    return base64.b64encode(struct.pack(f"<{len(vector)}f", *vector)).decode("ascii")


def _unpack(saved: Any) -> array | None:
    """Load a saved vector: base64 text, or a list of numbers from older saves
    (those were 256 long: cut and scaled again so they match new queries)."""
    if not saved:
        return None
    if isinstance(saved, str):
        raw = base64.b64decode(saved)
        vector = array("f", struct.unpack(f"<{len(raw) // 4}f", raw))
        return vector if len(vector) <= VECTOR_SIZE else _unit(vector)
    return _unit(saved)


def _tokens(text: str) -> list[str]:
    """The words keyword search compares: words of 3+ letters, and for Japanese,
    Chinese and Korean (no spaces between words) every 2-character piece (Jan 2 2027:
    a whole Japanese sentence counted as one word, so Japanese never matched)."""
    out = [w.casefold() for w in _WORD.findall(_CJK.sub(" ", text))]
    for run in _CJK.findall(text):
        out += [run[i : i + 2] for i in range(len(run) - 1)] or [run]
    return out


MAX_OTHER_NAMES = 12
"""How many other names and spellings a person's card keeps (Jan 2 2027)."""


_KANA_SPELLINGS = (
    ("ー", ""),
    ("・", ""),
    ("ウィ", "イ"),
    ("ウェ", "エ"),
    ("ウォ", "オ"),
    ("ヴァ", "バ"),
    ("ヴィ", "ビ"),
    ("ヴェ", "ベ"),
    ("ヴォ", "ボ"),
    ("ヴ", "ブ"),
)
"""Katakana spellings of one foreign name that differ only by long-vowel marks or
these sound pairs (Jan 2 2027: the card listed オーエン, a question wrote オーウェン)."""


def _plain_kana(text: str) -> str:
    for old, new in _KANA_SPELLINGS:
        text = text.replace(old, new)
    return text


def _names_in(name: str, text: str) -> bool:
    """*name* appears in *text*: as a whole word, or anywhere for Japanese, Chinese and
    Korean, which have no spaces ("オーウェンさん" names オーウェン), allowing the usual
    katakana spelling differences."""
    name = name.strip()
    if not name:
        return False
    if _CJK.search(name):
        return _plain_kana(name) in _plain_kana(text)
    return re.search(rf"\b{re.escape(name)}\b", text, re.IGNORECASE) is not None


def _words(text: str) -> set[str]:
    return set(_tokens(text))


BM25_K1 = 1.2
BM25_B = 0.75
"""The usual BM25 constants: K1 caps how much saying a word again adds, B how much a
long memory is marked down."""


def _keyword_scores(query: str, corpus: list[str], texts: list[str]) -> list[float]:
    """Keyword fit (S3), scored with BM25: shared words, each weighted by how rare it
    is across all memories (a word in more than half of them, like "the" or a name said
    every round, counts for nothing; a rare one like "4417" counts a lot), and a
    long memory marked down so it doesn't win just by holding more words (Jan 1 2027:
    long scene openings beat the facts)."""
    seen = [_words(text) for text in corpus]
    total = len(seen) or 1

    def weight(word: str) -> float:
        found = sum(1 for words in seen if word in words)
        # Classic BM25 weight, floored at 0: a word in more than half the memories
        # counts for nothing (it finds nothing; in mix any score above 0 is a find).
        return max(0.0, math.log((total - found + 0.5) / (found + 0.5))) if found else 0.0

    want = _words(query)
    weights = {w: weight(w) for w in want}
    bodies = [_tokens(text) for text in texts]
    average = sum(len(_tokens(text)) for text in corpus) / total or 1.0
    scores = []
    for words in bodies:
        length = len(words)
        score = 0.0
        for word in want:
            count = words.count(word)
            if count:
                shrink = 1 - BM25_B + BM25_B * length / average
                score += weights[word] * count * (BM25_K1 + 1) / (count + BM25_K1 * shrink)
        scores.append(score)
    return scores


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
    """Chronicle (see the module docstring)."""

    module_id: str = "chronicle"
    budget: int = DEFAULT_BUDGET
    search: str = "mix"
    """ "mix" (default: vectors and keywords by rank; Jan 1 replay: Midway 84% vs 79% for
    vectors alone), "vector" (S1) or "keyword" (S3)."""
    cards: bool = True
    """Version 2's people and place cards; False is version 1."""
    crop: bool = True
    """Hide recent memories older than CROP_AFTER that neither fit now nor matter (Jan 1 2027
    replays: prompts 9-17% smaller, memory questions unchanged on two games)."""
    max_memories: int = MAX_MEMORIES
    """Forget old memories past this many (0: no limit; default from chronicle.toml)."""

    _rounds: list[ChronicleRound] = field(default_factory=list, repr=False)
    _total_turns: int = field(default=0, repr=False)
    _made: int = field(default=0, repr=False)
    """Memories made so far (the clock forgetting counts age with)."""
    _now_clock: int | None = field(default=None, repr=False)
    _dealt: list[tuple[int | None, str, str]] = field(default_factory=list, repr=False)
    """(round, area, agent id) for each time the character dealt with someone (M6)."""
    _names: dict[str, str] = field(default_factory=dict, repr=False)
    _present: set[str] = field(default_factory=set, repr=False)
    _query_cache: tuple[str, list[float] | None] | None = field(default=None, repr=False)
    _cards: dict[str, dict[str, Any]] = field(default_factory=dict, repr=False)
    """Card key (person id, or "place:<area>") -> name, score, summary."""
    _owner: dict[str, Any] = field(default_factory=dict, repr=False)
    _runner: ConsolidationRunner = field(
        default_factory=ConsolidationRunner, repr=False, compare=False
    )
    _lock: Any = field(default_factory=threading.RLock, repr=False, compare=False)

    def __post_init__(self) -> None:
        validate_budget(self.budget)
        if self.search not in SEARCH_MODES:
            raise ValueError(f"Chronicle search must be one of {', '.join(SEARCH_MODES)}.")
        if self.max_memories < 0:
            raise ValueError("Chronicle max_memories must be 0 (no limit) or more.")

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
        self._made += 1
        current = ChronicleRound(
            round=round_number, clock=clock, area=area, zone=_zone(zones), made=self._made
        )
        self._rounds.append(current)
        self._forget()  # after the new round, so the count with it stays within the limit
        return current

    def _close(self, done: ChronicleRound) -> None:
        """A round is finished: fill in who it was with, drop it if empty, and
        drop old rounds if the recent list outgrew its share."""
        if not done.lines:
            self._rounds.remove(done)
            return
        done.with_names = self._with_names(done)
        self._drop_old()
        pending = self._pending_rounds()
        if self.cards and len(pending) >= CARD_EVERY and self._runner.state != "running":
            self._start_cards(pending)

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
            self._met(current, agent_id)

    @staticmethod
    def _met(current: ChronicleRound, agent_id: str) -> None:
        if agent_id != AREA_EVENT_ACTOR_ID and agent_id not in current.people:
            current.people.append(agent_id)

    def record_turn(self, record: TurnRecord, ctx: MemoryRecordContext) -> None:
        self._total_turns += 1
        self._owner = {
            "name": ctx.agent_name or ctx.agent_id,
            "personality": ctx.personality,
            "appearance": ctx.appearance,
            "others": list(ctx.other_agents),
        }
        self._names.update(dict(ctx.nearby_agents))
        self._present = {agent_id for agent_id, _name in ctx.nearby_agents}
        current = self._round_for(ctx.stamp, ctx.area_id, ctx.zones)
        for step in record.steps:
            if step.kind in LEFT_OUT_OWN_KINDS or step.nothing_happened or not step.result.strip():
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
        self._met(current, event.actor_id)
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

    def keep_score(self, memory: ChronicleRound, median: float | None = None) -> float:
        """How much a memory is worth keeping (Dave, Jan 2 2027): importance, plus
        RECALL_POINTS per time a lookup found it (up to RECALL_MAX), minus one per
        AGE_PER_POINT memories since it was made or last found."""
        if memory.importance is not None:
            importance = float(memory.importance)
        else:
            importance = median if median is not None else self._median_importance()
        recalled = min(memory.recalls, RECALL_MAX) * RECALL_POINTS
        last_used = max(memory.made, memory.last_recalled or 0)
        age = max(0, self._made - last_used) / AGE_PER_POINT
        return importance + recalled - age

    def _median_importance(self) -> float:
        rated = sorted(r.importance for r in self._rounds if r.importance is not None)
        if not rated:
            return float(UNRATED_IMPORTANCE)
        half = len(rated) // 2
        return float(rated[half] if len(rated) % 2 else (rated[half - 1] + rated[half]) / 2)

    def _forget(self) -> None:
        """Past ``max_memories``, forget the lowest keep scores first. Only memories
        that left recent and already went to a card update can go, so the newest
        memories always stay and a forgotten memory's gist lives on in the cards
        (version 1, without cards: any memory that left recent).
        If too few can go, the rest wait (the count may pass the limit for a while)."""
        if not self.max_memories:
            return
        current = self._rounds[-1] if self._rounds else None
        memories = [r for r in self._rounds if r.lines or r is current]  # the new one counts
        over = len(memories) - self.max_memories
        if over <= 0:
            return
        median = self._median_importance()
        can_go = [
            r for r in memories if r.dropped and (r.carded or not self.cards) and r is not current
        ]
        can_go.sort(key=lambda r: (self.keep_score(r, median), r.made))
        gone = {id(r) for r in can_go[:over]}
        if gone:
            self._rounds = [r for r in self._rounds if id(r) not in gone]

    def _note_recalls(self, hits: list[ChronicleRound]) -> None:
        """A lookup found these: count it once per memory made (showing the desk twice
        in one round counts once). Neighbours are never passed here."""
        for memory in hits:
            if memory.last_recalled != self._made:
                memory.recalls += 1
                memory.last_recalled = self._made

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
        """As the desk shows it."""
        return self._full_text(memory)

    def _format_trail(self, memory: ChronicleRound) -> str:
        """A neighbour on the desk: its header and one line saying only that much shows,
        so two headers never run together."""
        return f"{self._header(memory)}\n- {TRAIL_LINE}"

    def _trail_tokens(self, memory: ChronicleRound) -> int:
        return estimate_tokens(self._format_trail(memory))

    def _full_text(self, memory: ChronicleRound) -> str:
        """Header and every line: what gets embedded and sent to the card update."""
        return "\n".join([self._header(memory), *(f"- {line}" for line in memory.lines)])

    def _search_text(self, memory: ChronicleRound) -> str:
        """What keyword search reads."""
        return memory.body()

    def _crop_recent(self) -> None:
        """Judge each recent memory once, when it is older than the newest CROP_AFTER and
        has an importance: it stays if it fits now strongly, or fits somewhat and matters
        at least as much as the character's usual memory; otherwise it's hidden like an
        aged-out round (still stored, in the cards, and findable by search)."""
        if self.search == "keyword":
            return
        shown = [r for r in self._rounds if r.lines and not r.dropped]
        waiting = [r for r in shown[:-CROP_AFTER] if not r.judged and r.importance is not None]
        if not waiting:
            return
        rounds = [r for r in self._rounds if r.lines][:-1]  # the latest round is "now"
        try:
            query = self._vectors(rounds, self._embed_query())
        except Exception as exc:  # noqa: BLE001 - a failed memory call never breaks the game
            logger.warning("Chronicle crop skipped: %s", exc)
            return
        if query is None:
            return
        fits = {id(r): _cosine(query, r.vector) for r in rounds if r.vector is not None}
        if len(fits) < 3:
            return
        mean = sum(fits.values()) / len(fits)
        spread = math.sqrt(sum((f - mean) ** 2 for f in fits.values()) / len(fits)) or 1.0
        rated = sorted(r.importance for r in rounds if r.importance is not None)
        half = len(rated) // 2
        median = rated[half] if len(rated) % 2 else (rated[half - 1] + rated[half]) / 2
        for memory in waiting:
            memory.judged = True
            z = (fits.get(id(memory), mean) - mean) / spread
            if z >= CROP_STRONG or (z >= CROP_FIT and memory.importance >= median):
                continue
            memory.dropped = True

    def render(self, ctx: MemoryRenderContext) -> str:
        blocks: list[str] = []
        if self.crop and self._rounds:
            self._crop_recent()
        if self._rounds:
            shown = {id(r) for r in self._rounds if not r.dropped and r.lines}
            hits, trail = self._lookup_split()
            self._note_recalls(hits)
            shown |= {id(r) for r in hits}
            trail_ids = {id(r) for r in trail} - shown
            blocks = [
                self._format_trail(r) if id(r) in trail_ids else self._format_round(r)
                for r in self._rounds
                if id(r) in shown or id(r) in trail_ids
            ]
        if self.cards:
            area = getattr(ctx, "area", None)
            present = (
                {a.id for a in area.agents if a.id != ctx.agent.id} if area else set(self._present)
            )
            blocks.extend(self._card_blocks(present))
        return "\n\n".join(blocks)

    def _card_blocks(self, present: set[str]) -> list[str]:
        """Places (the 5 most recent, A3), then people present or named in the
        latest round (R1). After the memories, so the cache is disturbed less."""
        with self._lock:
            cards = dict(self._cards)
        if not cards:
            return []
        visits: dict[str, ChronicleRound] = {}
        for memory in self._rounds:
            if memory.lines:
                visits[memory.area] = memory
        here = self._rounds[-1].area if self._rounds else ""
        recent = sorted(visits.values(), key=lambda r: self._rounds.index(r), reverse=True)
        place_lines: list[str] = []
        for memory in recent:
            card = cards.get(PLACE_PREFIX + memory.area)
            if card is None:
                continue
            when = (
                "you are here now"
                if memory.area == here
                else "last visited " + time_label(memory.clock, self._now_clock, memory.round)
            )
            place_lines.append(f"- {self._card_line(card, memory.area)} ({when})")
            if len(place_lines) >= PLACES_SHOWN:
                break
        latest = next((r for r in reversed(self._rounds) if r.lines), None)
        said = latest.body() if latest else ""
        people: list[tuple[str, str]] = []
        for key, card in cards.items():
            if key.startswith(PLACE_PREFIX):
                continue
            name = str(card.get("name") or self._names.get(key, key))
            named = any(_names_in(n, said) for n in [name, *(card.get("names") or [])])
            if key in present or named:
                people.append((name.lower(), f"- {self._card_line(card, name)}"))
        blocks = []
        if place_lines:
            blocks.append("\n".join(["Places:", *place_lines]))
        if people:
            blocks.append("\n".join(["People:", *(line for _n, line in sorted(people))]))
        return blocks

    @staticmethod
    def _card_line(card: dict[str, Any], name: str) -> str:
        score = clamp_affinity(int(card.get("score", 0)))
        tag = f"Neutral toward {name} (0)" if score == 0 else format_affinity_tag(score, name)
        summary = str(card.get("summary") or "").strip()
        return f"{tag}: {summary}" if summary else tag

    # -- cards (v2) ------------------------------------------------------------

    def _pending_rounds(self) -> list[ChronicleRound]:
        return [r for r in self._rounds if r.lines and not r.carded]

    def settle(self) -> None:
        """The character went inactive or left the area: run any pending card
        update now instead of waiting for the round counter (R6)."""
        if not self.cards:
            return
        self._runner.wait_for_background()
        pending = self._pending_rounds()
        if pending:
            self._start_cards(pending)

    def _start_cards(self, pending: list[ChronicleRound]) -> None:
        with self._lock:
            keys: list[str] = []
            for memory in pending:
                for agent_id in memory.people:
                    if agent_id not in keys:
                        keys.append(agent_id)
            for memory in pending:
                if PLACE_PREFIX + memory.area not in keys:
                    keys.append(PLACE_PREFIX + memory.area)
            cards = []
            for key in keys:
                card = self._cards.get(key, {})
                name = key[len(PLACE_PREFIX) :] if key.startswith(PLACE_PREFIX) else None
                cards.append(
                    {
                        "agent_id": key,
                        "name": name or card.get("name") or self._names.get(key, key),
                        "score": int(card.get("score", 0)),
                        "summary": str(card.get("summary") or ""),
                        "names": list(card.get("names") or []),
                    }
                )
        memories = "\n\n".join(
            f"Memory {n}: {self._full_text(r)}" for n, r in enumerate(pending, 1)
        )
        for memory in pending:
            memory.carded = True
        snapshot = ConsolidationSnapshot(
            turns=[],
            witnessed_before=[],
            agent_name=str(self._owner.get("name") or ""),
            turn_number=self._total_turns,
            previous_summary="",
            extra={"cards": cards, "memories": memories, "rounds": pending},
        )
        from campaign_rpg_engine.llm.client import concurrent_llm_calls_enabled

        self._runner.start(
            snapshot,
            background=concurrent_llm_calls_enabled(),
            run=self._run_cards,
            on_success=self._apply_cards,
            thread_name="chronicle-cards",
        )

    def _run_cards(self, snapshot: ConsolidationSnapshot):
        try:
            from campaign_rpg_engine.llm.chronicle_update import generate_card_updates

            return generate_card_updates(
                agent_name=snapshot.agent_name,
                memories=snapshot.extra["memories"],
                cards=snapshot.extra["cards"],
                max_chars=CARD_MAX_CHARS,
                turn_number=snapshot.turn_number,
                personality=str(self._owner.get("personality") or ""),
                appearance=str(self._owner.get("appearance") or ""),
                other_agents=[tuple(o) for o in self._owner.get("others") or []],
                memory_count=len(snapshot.extra["rounds"]),
            )
        except Exception as exc:  # noqa: BLE001 - a failed memory call never breaks the game
            logger.warning("Chronicle card update failed; will retry later: %s", exc)
            return None

    def _apply_cards(self, result, snapshot) -> None:
        with self._lock:
            if result is None:  # failed: the rounds go to the next update
                for memory in snapshot.extra["rounds"]:
                    memory.carded = False
                return
            updates, importance = result
            for memory, value in zip(snapshot.extra["rounds"], importance or [], strict=False):
                memory.importance = value
            for row in updates:
                key = str(row["agent_id"])
                card = self._cards.setdefault(key, {"score": 0, "summary": ""})
                card["name"] = str(row.get("name") or card.get("name") or key)
                card["score"] = clamp_affinity(int(card.get("score", 0)) + int(row["delta"]))
                if str(row.get("summary") or "").strip():
                    card["summary"] = str(row["summary"]).strip()
                if row.get("names") and not key.startswith(PLACE_PREFIX):
                    known = list(card.get("names") or [])
                    known += [n for n in row["names"] if n not in known]
                    card["names"] = known[:MAX_OTHER_NAMES]

    def ensure_ready_for_turn(self) -> None:
        """Wait for a running card update (it never fails a turn)."""
        self._runner.wait_for_background()

    def flush_for_save(self) -> None:
        self._runner.flush_for_save()

    def cards_view(self) -> dict[str, dict[str, Any]]:
        """Every card (for tests and a memory window)."""
        with self._lock:
            return {k: dict(v) for k, v in self._cards.items()}

    def _query_text(self) -> str:
        """ "Now" for search (S2): the latest round, the place and who's there."""
        latest = next((r for r in reversed(self._rounds) if r.lines), None)
        if latest is None:
            return ""
        names = sorted(self._names.get(i, i) for i in self._present)
        place = latest.area + (f" {latest.zone}" if latest.zone else "")
        return "\n".join([place, *names, *latest.lines])

    def _embed_query(self) -> str:
        """The text embedded for "now": the query, with the search task in front for
        Qwen3 embedding models (Jan 1 2027)."""
        query = self._query_text()
        from campaign_rpg_engine.llm.client import resolve_embed_model

        if query and "qwen3-embedding" in (resolve_embed_model() or "").lower():
            return f"Instruct: {QUERY_INSTRUCTION}\nQuery: {query}"
        return query

    def _lookups(self) -> list[ChronicleRound]:
        """Every old round on the desk by lookup: real finds and their neighbours."""
        hits, trail = self._lookup_split()
        return hits + trail

    def _lookup_split(self) -> tuple[list[ChronicleRound], list[ChronicleRound]]:
        """Old rounds brought back by fit with now (the finds), each with its
        neighbours (M7, the trail), up to a quarter of the budget. A find goes in
        first; its neighbours only take room that's left, so context never pushes
        out a match (Jan 1 2027: the race number was lost when a hit's neighbours
        didn't fit). A neighbour shows only its time, place and who (Jan 2 2027,
        Dave: it's there to say where you were before and after); a neighbour that
        is a find too shows in full."""
        dropped = [r for r in self._rounds if r.dropped]
        if not dropped:
            return [], []
        scores = self._scores(dropped)
        room = self.budget // LOOKUP_SHARE
        hits: list[ChronicleRound] = []
        trail: list[ChronicleRound] = []
        for _score, hit in sorted(zip(scores, dropped, strict=True), key=lambda p: -p[0]):
            if _score <= 0:
                break
            if hit not in hits:
                cost = self._round_tokens(hit)
                if hit in trail:  # already here as a neighbour: pay for the rest
                    cost -= self._trail_tokens(hit)
                if cost > room:
                    continue
                if hit in trail:
                    trail.remove(hit)
                hits.append(hit)
                room -= cost
            for near in self._neighbours(hit):
                if near.dropped and near not in hits and near not in trail:
                    cost = self._trail_tokens(near)
                    if cost <= room:
                        trail.append(near)
                        room -= cost
        return hits, trail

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
            vectors = self._vectors(rounds, self._embed_query())
        except Exception as exc:  # noqa: BLE001 - a failed memory call never breaks the game (21)
            logger.warning("Chronicle search fell back to keywords: %s", exc)
            vectors = None
        keyword = _keyword_scores(
            query,
            [self._search_text(r) for r in self._rounds if r.lines],
            [self._search_text(r) for r in rounds],
        )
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
        texts = [self._full_text(r) for r in missing] + ([] if cached else [query])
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
            "cards": self.cards,
            "crop": self.crop,
            "max_memories": self.max_memories,
            "card_data": self.cards_view(),
            "total_turns": self._total_turns,
            "made": self._made,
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
        self.cards = bool(data.get("cards", True))
        self.crop = bool(data.get("crop", True))
        self.max_memories = int(data.get("max_memories", MAX_MEMORIES))
        with self._lock:
            self._cards = {k: dict(v) for k, v in (data.get("card_data") or {}).items()}
        self._total_turns = int(data.get("total_turns", 0))
        self._now_clock = data.get("now_clock")
        self._rounds = [ChronicleRound.from_dict(r) for r in data.get("rounds", [])]
        if "made" not in data:  # saved before forgetting (Jan 2 2027): number them in order
            for number, memory in enumerate(self._rounds, start=1):
                memory.made = number
        self._made = int(data.get("made", len(self._rounds)))
        self._dealt = [(d[0], d[1], d[2]) for d in data.get("dealt", [])]
        self._names = dict(data.get("names", {}))
        self._present = set(data.get("present", []))
        self._query_cache = None
