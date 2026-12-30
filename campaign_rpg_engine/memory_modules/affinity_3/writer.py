"""Affinity 3 memory writer: turns notebook entries into graph entries (spec section 6).

Three parts, kept apart so they can be tested without an AI:

- :func:`build_writer_prompt`: what the writer is told (stable parts first).
- :func:`parse_writer_reply`: the JSON object it answers with.
- :func:`apply_writer_reply`: checks in code, then adds what passed to the graph.

:func:`call_memory_writer` is the real AI call (one text completion).
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID
from campaign_rpg_engine.memory_modules.affinity_3.desk import named_dot_ids
from campaign_rpg_engine.memory_modules.affinity_3.graph import (
    BIG_REASON_IMPORTANCE,
    COVER_KINDS,
    DOT_KINDS,
    MEMORY_KINDS,
    Dot,
    Graph,
    GraphMemory,
    clamp_change,
)
from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry

MemoryWriter = Callable[..., str]
"""``writer(prompt, *, turn_number) -> raw reply text``."""

DEFAULT_IMPORTANCE = 4
PILE_AT = 5
"""A dot with this many small active memories gets its pile shown for summing up
(was 8: in long chatter piles rarely got that big before new turns came in)."""
MAX_PILES_SHOWN = 3
"""Piles shown per writer call (keeps the prompt small)."""
MAX_PILE_SHOWN = 12
"""Memories shown per pile."""
MAX_TOP_PER_DOT = 2
"""Most important memories shown per person or thing in the notes, however old."""
MAX_PERSON_NOTE_CHARS = 320
"""A person's note is one short line (about 35 words); longer ones are dropped.
It also holds what they're good or bad at (impressions live here, not as
separate ``knows`` memories)."""
MAX_NEW_MEMORIES = 5
"""New memories kept from one writer call (most important first); summaries that
cover a pile don't count."""
MIN_IMPORTANCE = 3
"""Memories rated under this (small talk, moving around) aren't filed."""
MIN_IMPORTANCE_BY_KIND = {"did": 4, "saw": 4}
"""Higher floors for some kinds: an ordinary thing you did or saw ("you knelt and
tapped the floor") stays in the notebook and recent turns but isn't filed. Who
claimed what (told) and small feelings keep the general floor."""


def _min_importance(item: dict[str, Any]) -> int:
    return MIN_IMPORTANCE_BY_KIND.get(str(item.get("kind") or "").strip().lower(), MIN_IMPORTANCE)


MAX_IMPRESSIONS_PER_PERSON = 3
"""Current impressions kept per person; a new one past this replaces the oldest."""
MAX_RECENT_MEMORIES_SHOWN = 15
"""Newest filed memories shown to the writer so it doesn't save them again."""

IMPORTANCE_GUIDE = """Importance (1-10), judged from YOUR point of view, not the world's:
- 9-10 life-changing: the death of someone close to you, a big win or loss, a betrayal, a serious promise
- 6-8 notable: a fight, a gift, an argument, a secret, a new goal
- 3-5 ordinary but useful: plans, helpful talk, where things are
- 1-2 small talk, moving around
A stranger's death far away may be a 3; your brother's death is a 10."""


# ----------------------------------------------------------------------
# The batch: notebook entries to file
# ----------------------------------------------------------------------


def format_entry(entry: NotebookEntry) -> list[str]:
    """Notebook entry as writer input lines, each starting with its session turn."""
    stamp = f"[turn {entry.session_turn}]"
    certain = " [certain]" if entry.fact else ""
    if entry.record is not None:
        lines: list[str] = []
        if entry.record.reasoning.strip():
            lines.append(f"{stamp} You thought: {_one_line(entry.record.reasoning)}")
        result = entry.record.result.strip()
        if result:
            lines.append(f"{stamp} You did: {_one_line(result)}{certain}")
        return lines
    if entry.event is None:
        return []
    where = "Around you" if entry.source == "area_event" else "You noticed"
    return [f"{stamp} {where}: {_one_line(entry.event.text)}{certain}"]


def _one_line(text: str) -> str:
    return " / ".join(part.strip() for part in text.strip().splitlines() if part.strip())


def format_entries(entries: Iterable[NotebookEntry]) -> str:
    lines: list[str] = []
    for entry in entries:
        lines.extend(format_entry(entry))
    return "\n".join(lines)


@dataclass
class WriterBatch:
    """The notebook entries one writer call files, plus what the checks need."""

    entries: list[NotebookEntry]
    owner_id: str = ""
    directory: dict[str, str] = field(default_factory=dict)
    """Engine agent ids the owner has met -> name (the owner left out)."""

    @property
    def turns(self) -> set[int]:
        return {entry.session_turn for entry in self.entries}

    @property
    def last_turn(self) -> int:
        return max((entry.session_turn for entry in self.entries), default=0)

    def text_for_turns(self, turns: Iterable[int]) -> str:
        wanted = set(turns)
        return format_entries(e for e in self.entries if e.session_turn in wanted)

    def agent_ids_for_turns(self, turns: Iterable[int]) -> set[str]:
        """Agents acting in, or marked as the subject of, entries on those turns."""
        wanted = set(turns)
        ids: set[str] = set()
        for entry in self.entries:
            if entry.session_turn not in wanted:
                continue
            ids.update(entry.about)
            if entry.event is not None:
                ids.add(entry.event.actor_id)
            if entry.record is not None:
                ids.update(step.target or "" for step in entry.record.steps)
        ids.discard("")
        ids.discard(AREA_EVENT_ACTOR_ID)
        return ids

    def agent_ids(self) -> set[str]:
        return self.agent_ids_for_turns(self.turns)

    def zones_for_turns(self, turns: Iterable[int]) -> tuple[str, ...]:
        """Zones (owner's, then actors') of the entries on those turns, in order."""
        wanted = set(turns)
        zones: dict[str, None] = {}
        for entry in self.entries:
            if entry.session_turn in wanted:
                zones.update(dict.fromkeys(entry.zones))
                zones.update(dict.fromkeys(entry.actor_zones))
        return tuple(zones)


def area_of(zones: Iterable[str]) -> str | None:
    """The area zone (``area:<id>``) among *zones*, or None when it isn't known."""
    return next((z for z in zones if z.startswith("area:")), None)


def split_entries(
    entries: Sequence[NotebookEntry], max_tokens: int, cost: Callable[[str], int]
) -> list[list[NotebookEntry]]:
    """Cut a pile into writer calls: one per stretch in one area (an episode),
    each at most *max_tokens* of writer input.

    **Episodes:** a new call starts whenever the owner is in a different area,
    so the writer never sees two places at once and can't blend them into one
    memory (live tests: "Wren held the plate" filed under the crate room).
    Entries with no area saved (old saves) stay with the current episode.

    Cuts only between session turns when it can, so one turn isn't split
    across two calls; a single turn bigger than the limit becomes its own chunk.
    """
    chunks: list[list[NotebookEntry]] = []
    current: list[NotebookEntry] = []
    group: list[NotebookEntry] = []
    current_area: str | None = None

    def flush_group() -> None:
        nonlocal current, current_area
        if not group:
            return
        area = next((a for e in group if (a := area_of(e.zones))), None)
        new_place = area is not None and current_area is not None and area != current_area
        if current and (new_place or cost(format_entries(current + group)) > max_tokens):
            chunks.append(current)
            current = []
        if area is not None:
            current_area = area
        current = current + group
        group.clear()

    for entry in entries:
        if group and entry.session_turn != group[-1].session_turn:
            flush_group()
        group.append(entry)
    flush_group()
    if current:
        chunks.append(current)
    return chunks


# ----------------------------------------------------------------------
# Prompt
# ----------------------------------------------------------------------


def _dots_that_matter(graph: Graph, batch: WriterBatch, present: Iterable[str]) -> list[Dot]:
    dots = graph.dots()
    ids = {graph.resolve(i) for i in batch.agent_ids() | set(present)}
    ids |= named_dot_ids(dots, format_entries(batch.entries))
    return [dots[i] for i in sorted(ids) if i in dots]


def build_writer_prompt(
    graph: Graph,
    batch: WriterBatch,
    *,
    agent_name: str,
    personality: str = "",
    appearance: str = "",
    present: Iterable[str] = (),
    lore_titles: Sequence[str] = (),
    searched: Sequence[str] = (),
) -> str:
    """Prompt for one writer call. Instructions and identity first (cache-friendly).

    *searched* is memory ids found by meaning (memory search) for these notes;
    they join the memories already shown, so the writer sees related memories
    from any time, in any wording or language, and doesn't file them again.
    """
    name = agent_name or "this character"
    present_ids = [p for p in present if p != batch.owner_id]
    matter = _dots_that_matter(graph, batch, present_ids)

    # People: everyone in the batch or present, with what you already think of them.
    people_ids = [
        i for i in dict.fromkeys([*present_ids, *sorted(batch.agent_ids())]) if i in batch.directory
    ]
    people_lines: list[str] = []
    for agent_id in people_ids:
        line = f"- {batch.directory[agent_id]} (id {agent_id})"
        person = graph.get_dot(agent_id)
        if person is not None and person.note:
            line += f", your note: {person.note}"
        rel = graph.relationship(agent_id, batch.last_turn)
        if rel is not None:
            line += f": you feel {rel.score:+d} toward them"
            if rel.stance:
                line += f", stance: {rel.stance}"
        people_lines.append(line)

    # Newest memories about who and what matters here (or about nothing in particular).
    matter_ids = {dot.id for dot in matter} | set(people_ids)
    related = [m for m in graph.active_memories() if not m.about or matter_ids & set(m.about)]
    related.sort(key=lambda m: (m.created_turn, m.id))
    shown = related[-MAX_RECENT_MEMORIES_SHOWN:]
    # Plus the most important memories about each person or thing in these notes,
    # however old, so a big moment from long ago is never filed again as new.
    shown_ids = {m.id for m in shown}
    for dot in matter:
        top = sorted(
            (m for m in related if dot.id in m.about),
            key=lambda m: (-m.importance, -m.created_turn, m.id),
        )[:MAX_TOP_PER_DOT]
        for memory in top:
            if memory.id not in shown_ids:
                shown.append(memory)
                shown_ids.add(memory.id)
    active = {m.id: m for m in graph.active_memories()}
    for memory_id in searched:
        memory = active.get(memory_id)
        if memory is not None and memory.id not in shown_ids:
            shown.append(memory)
            shown_ids.add(memory.id)
    shown.sort(key=lambda m: (m.created_turn, m.id))
    recent_lines = [f"- (id {m.id}) [turn {m.turns[-1]}] {m.text}" for m in shown]
    pile_block = _pile_block(graph)

    other_lines: list[str] = []
    for dot in matter:
        if dot.kind == "character":
            continue
        line = f"- {dot.name} (id {dot.id}, {dot.kind})"
        if dot.aliases:
            line += f", also called: {', '.join(dot.aliases)}"
        if dot.note:
            line += f": {dot.note}"
        other_lines.append(line)

    lore_block = ""
    if lore_titles:
        lore_block = (
            "\nLore you already know (don't re-explain it; just say who told you or where):\n"
            + "\n".join(f"- {t}" for t in lore_titles)
            + "\n"
        )

    turns = sorted(batch.turns)
    span = f"turn {turns[0]}" if len(turns) == 1 else f"turns {turns[0]}-{turns[-1]}"
    return f"""You file memories for {name}, a character in a role-playing game. You read {name}'s raw notes and write the few short memories worth keeping.

Your personality:
{personality.strip() or "(none)"}
Your appearance:
{appearance.strip() or "(none)"}

How to write memories:
- One sentence each, in second person ("you"), past tense, from your point of view: "Kai gave you the key to the cellar."
- Write in the language of the notes' narration. Words in another language only as short exact quotes, when the moment matters.
- File only what the notes show. Never invent events. Every memory lists the turn numbers it came from.
- A plan, promise or guess (said or thought, yours or anyone's) is not something that happened: "You planned to push the crate east", never "You pushed the crate east", unless the notes show it done.
- kind is one of:
  did: you did it.
  saw: you saw or heard it happen.
  told: someone told you. Set told_by. What someone says is a claim: "Mara told you the bridge was out", never "The bridge was out".
- about: the ids of the people, places, things and events the memory involves. Use the ids listed below. For a new place, thing or event, add it to new_dots with a short made-up id like "new_1" and use that id.
- You are "you": never make a dot for yourself and never put yourself in about.
- Lines marked [certain] certainly happened. That says nothing about how much they matter to you.
- Save only moments that matter to you: something new happened, something changed, or you learned something. Most turns need no memory of their own. Skip small talk and moving around.
- Talk is not a moment by itself. Banter, teasing, boasting, insults and arguing back and forth get no memory unless something changes because of it: a promise, a secret, a decision, a challenge accepted, a fight, a gift, or something new you learned. How people feel about it goes in relationships, not in memories.
- Fold repeats into one memory: when someone does the same kind of thing over several turns, write ONE memory that lists all those turns ("Grixa kept gloating about her win", turns [14, 16, 18, 20]).
- If something only repeats a memory you already have (listed under "Memories you already have"), skip it.
- For 10 turns of talk, 0 to 2 memories is typical; a fight or a big event can need up to 5. Filing nothing is fine. Only your most important memories are kept if you write more.
- At most one relationships entry per person.
- Sum up piles: for EACH pile under "Piles to sum up", write ONE memory that sums it up and put the ids it sums up in covers (leave out any that don't fit) ("Through the afternoon Grixa kept gloating about her cookie win, and Barnaby kept doubting it"). Keep any detail that still matters. The old ones are kept, just hidden behind the summary. Only cover memories from that list or "Memories you already have"; a summary needs no new turns of its own.

{IMPORTANCE_GUIDE}

Relationships: only for people you actually dealt with in these notes and who matter to you. change is -2 to +2 (big events only for 2), reason is one past-tense sentence about what they did that starts with their name ("Kai waited while you found your words", never "He waited..."), turns are where it happened, stance is optional: a short phrase with your new view of them ("rival, but respects her skill"), replacing the old one.

event_notes: when several memories belong to one event (a battle, a war, a festival), give that event one line that sums all of it up ("The war killed most of the Ashford guard, including your brother Tam.").

people_notes: one short line per person (under 35 words) saying who they are to you, the most important things you know about them, and what they're good or bad at (a skill, a language, a habit, how they fight, how they treat people): "Rival baker who beat you at the cookie contest; a food snob with a good nose." / "A traveler learning Japanese; handles greetings and simple requests but struggles with grammar." Write one when it's new or when you learn something important about them, including how their skills change; it replaces the old one. Keep what still matters from the old note.

merges: when two places, things or events listed below are really the same one: {{"from": id, "into": id}}. Never people.

Answer with ONLY one JSON object, no markdown:
{{"new_dots": [{{"id": "new_1", "kind": "place|thing|event", "name": "...", "aliases": [], "note": "one short line"}}],
 "memories": [{{"text": "...", "kind": "did|saw|told", "about": ["id"], "turns": [12], "importance": 5, "told_by": "id or null", "covers": []}}],
 "relationships": [{{"id": "person id", "change": 1, "reason": "...", "turns": [12], "importance": 5, "stance": "short or null"}}],
 "event_notes": [{{"id": "event id", "note": "..."}}],
 "people_notes": [{{"id": "person id", "note": "..."}}],
 "merges": []}}

People (use these exact ids):
{chr(10).join(people_lines) or "(none)"}

Places, things and events you already know:
{chr(10).join(other_lines) or "(none)"}

Memories you already have (don't save these again):
{chr(10).join(recent_lines) or "(none)"}
{pile_block}{lore_block}
Notes to file ({span}):
{format_entries(batch.entries)}
""".strip()


# ----------------------------------------------------------------------
# Reply parsing
# ----------------------------------------------------------------------


def parse_writer_reply(raw: str) -> dict[str, Any]:
    """The writer's JSON object. Raises ``ValueError`` when it can't be read."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("Memory writer reply has no JSON object.") from None
        try:
            data = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise ValueError(f"Memory writer reply is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("Memory writer reply must be a JSON object.")
    for key in ("new_dots", "memories", "relationships", "event_notes", "people_notes", "merges"):
        value = data.get(key)
        if value is None:
            data[key] = []
        elif isinstance(value, dict):
            data[key] = [value]  # one item without the list around it
        elif not isinstance(value, list):
            raise ValueError(f"Memory writer reply: {key!r} must be a list.")
    return data


# ----------------------------------------------------------------------
# Checks and apply
# ----------------------------------------------------------------------

_STOPWORDS = frozenset(
    [
        "the",
        "and",
        "you",
        "your",
        "yours",
        "for",
        "but",
        "not",
        "all",
        "any",
        "are",
        "was",
        "were",
        "has",
        "had",
        "have",
        "him",
        "his",
        "her",
        "hers",
        "she",
        "they",
        "them",
        "their",
        "there",
        "then",
        "than",
        "that",
        "this",
        "with",
        "from",
        "into",
        "onto",
        "about",
        "after",
        "before",
        "while",
        "just",
        "very",
        "some",
        "more",
        "most",
        "said",
        "says",
        "say",
        "told",
        "tell",
        "saw",
        "see",
        "seen",
        "again",
        "still",
        "also",
        "only",
        "one",
        "two",
        "its",
        "it's",
        "our",
        "out",
        "off",
        "over",
        "too",
        "can",
        "could",
        "would",
        "will",
        "did",
        "does",
        "done",
        "get",
        "got",
        "who",
        "whom",
        "what",
        "when",
        "where",
        "why",
        "how",
        "let",
        "lets",
        "yes",
        "now",
        "here",
        "been",
        "being",
    ]
)
_SUFFIXES = ("ing", "ed", "es", "s")


def _stem(word: str) -> str:
    for suffix in _SUFFIXES:
        if len(word) > len(suffix) + 2 and word.endswith(suffix):
            return word[: -len(suffix)]
    return word


def _content_words(text: str) -> set[str]:
    """Meaningful words (3+ letters, common words left out), cut to a rough stem."""
    words = re.findall(r"[a-z][a-z']{2,}", text.lower())
    return {_stem(w) for w in words if w not in _STOPWORDS}


def _matches_turns(
    text: str, about: Sequence[str], turns: Sequence[int], batch: WriterBatch, dots: dict[str, Dot]
) -> bool:
    """True when the cited turns contain something that matches the memory.

    A link to someone acting in (or marked in) those turns counts, as does a
    dot name or a shared content word. Memories with no checkable words
    (e.g. not in English) pass.
    """
    if set(about) & batch.agent_ids_for_turns(turns):
        return True
    cited = batch.text_for_turns(turns)
    cited_lower = cited.lower()
    for dot_id in about:
        dot = dots.get(dot_id)
        if dot is None:
            continue
        if any(n and n.lower() in cited_lower for n in (dot.name, *dot.aliases)):
            return True
    words = _content_words(text)
    if not words:
        return True
    return bool(words & _content_words(cited))


# Quoted speech: "...", “...”, «...», 「...」.
_QUOTED = re.compile(r'"[^"]*"|“[^”]*”|«[^»]*»|「[^」]*」')
_SAW_WORDING = re.compile(r"^\s*you\s+(saw|watched|witnessed|noticed|spotted)\b", re.IGNORECASE)


def _split_speech(text: str) -> tuple[str, str]:
    """(what is inside quotes, everything else)."""
    quoted = " ".join(_QUOTED.findall(text))
    return quoted, _QUOTED.sub(" ", text)


def _speakers(batch: WriterBatch, turns: Sequence[int]) -> dict[str, str]:
    """Other characters who said something (in quotes) on those turns: id -> name."""
    wanted = set(turns)
    out: dict[str, str] = {}
    for entry in batch.entries:
        event = entry.event
        if entry.session_turn not in wanted or event is None or entry.source != "witnessed":
            continue
        if _split_speech(event.text)[0].strip():
            out.setdefault(event.actor_id, event.actor_name)
    return out


def _heard_not_seen(
    text: str, about: Sequence[str], turns: Sequence[int], batch: WriterBatch, dots: dict[str, Dot]
) -> str | None:
    """Speaker id when a ``saw`` memory is backed only by what someone *said*.

    What someone says is a claim: "Goblin says: 'Mira escaped!'" is not seeing
    Mira escape. Only checked when someone spoke on the cited turns and the
    memory has checkable words. Narration, engine facts, and the non-quoted
    part of witnessed lines count as seeing; your own thoughts and your own
    words don't count either way.
    """
    words = _content_words(text)
    if not words:
        return None
    wanted = set(turns)
    spoken: dict[str, set[str]] = {}
    speaker_words: set[str] = set()
    seen_parts: list[str] = []
    for entry in batch.entries:
        if entry.session_turn not in wanted:
            continue
        if entry.record is not None:
            seen_parts.append(_split_speech(entry.record.result)[1])
            continue
        event = entry.event
        if event is None:
            continue
        if entry.source != "witnessed" or entry.fact:
            seen_parts.append(event.text)
            continue
        quoted, rest = _split_speech(event.text)
        seen_parts.append(rest)
        if quoted.strip():
            spoken.setdefault(event.actor_id, set()).update(_content_words(quoted))
            speaker_words |= _content_words(event.actor_name)
    if not spoken:
        return None
    seen_text = " ".join(seen_parts)
    if words & (_content_words(seen_text) - speaker_words):
        return None
    seen_lower = seen_text.lower()
    for dot_id in about:
        dot = dots.get(dot_id)
        if dot is None or dot_id in spoken:
            continue
        if any(n and n.lower() in seen_lower for n in (dot.name, *dot.aliases)):
            return None
    best = max(spoken, key=lambda sid: len(words & spoken[sid]))
    return best if words & spoken[best] else None


def _checked_covers(graph: Graph, raw: Any, kind: str, text: str, report: Any) -> list[GraphMemory]:
    """The memories a summary may really cover (bad ids are dropped one by one).

    Needs at least two, each active, small (importance under 7) and of a kind
    that can be summed up; the summary must share a word or a link with them.
    """
    ids = _str_list(raw)
    if not ids:
        return []
    if kind not in COVER_KINDS:
        report.dropped.append(f"covers on {text!r}: a {kind} memory can't sum others up")
        return []
    hidden = graph.replaced_ids() | graph.covered_ids()
    out: list[GraphMemory] = []
    for mid in dict.fromkeys(ids):
        old = graph.get_memory(mid)
        if (
            old is None
            or mid in hidden
            or old.kind not in COVER_KINDS
            or old.importance >= BIG_REASON_IMPORTANCE
        ):
            report.dropped.append(f"covers {mid!r} on {text!r}: not a small memory you have")
            continue
        out.append(old)
    if len(out) < 2:
        if out:
            report.dropped.append(f"covers on {text!r}: a summary needs at least two memories")
        return []
    if len({a for m in out if (a := area_of(m.zones))}) > 1:
        report.dropped.append(f"covers on {text!r}: those memories are from different places")
        return []
    words = _content_words(text)
    old_words = set().union(*(_content_words(m.text) for m in out))
    if words and not (words & old_words):
        report.dropped.append(f"covers on {text!r}: doesn't match what it covers")
        return []
    return out


def _pile_block(graph: Graph) -> str:
    """Prompt part listing the biggest piles of small memories about one dot."""
    piles = coverable_piles(graph)[:MAX_PILES_SHOWN]
    if not piles:
        return ""
    dots = graph.dots()
    parts = [
        "",
        "Piles to sum up (small memories about the same one; write one summary per pile, see the rules):",
    ]
    for dot_id, memories in piles:
        dot = dots.get(dot_id)
        area = area_of(memories[0].zones)
        where = f", at {area.split(':', 1)[1].replace('_', ' ')}" if area else ""
        parts.append(f"About {dot.name if dot else dot_id} (id {dot_id}){where}:")
        parts.extend(
            f"- (id {m.id}) [turn {m.turns[-1]}] {m.text}" for m in memories[:MAX_PILE_SHOWN]
        )
    return "\n".join(parts) + "\n"


def coverable_piles(graph: Graph) -> list[tuple[str, list[GraphMemory]]]:
    """Dots with at least ``PILE_AT`` active small memories that a summary may cover,
    biggest pile first (oldest memories first in each)."""
    # One pile per dot *and place*: a summary never sums up two places together.
    by_dot: dict[tuple[str, str | None], list[GraphMemory]] = {}
    for memory in graph.active_memories():
        if memory.kind not in COVER_KINDS or memory.importance >= BIG_REASON_IMPORTANCE:
            continue
        for dot_id in memory.about:
            by_dot.setdefault((dot_id, area_of(memory.zones)), []).append(memory)
    piles = [(d, ms) for (d, _area), ms in by_dot.items() if len(ms) >= PILE_AT]
    piles.sort(key=lambda item: (-len(item[1]), item[0], area_of(item[1][0].zones) or ""))
    for _dot_id, memories in piles:
        memories.sort(key=lambda m: (m.created_turn, m.id))
    return piles


def _oldest_impression_over_cap(graph: Graph, about: list[str], replaced: set[str]) -> str | None:
    """Impressions are replaced, not stacked: once a person already has
    ``MAX_IMPRESSIONS_PER_PERSON`` current ones, a new one replaces the oldest."""
    for dot_id in about:
        dot = graph.get_dot(dot_id)
        if dot is None or dot.kind != "character":
            continue
        current = [
            m
            for m in graph.active_memories()
            if m.kind == "knows" and dot_id in m.about and m.id not in replaced
        ]
        if len(current) >= MAX_IMPRESSIONS_PER_PERSON:
            return min(current, key=lambda m: (m.created_turn, m.id)).id
    return None


_LEADING_PRONOUN = re.compile(r"^(he|she)\b", re.IGNORECASE)


def _named_reason(reason: str, name: str) -> str:
    """A reason that starts with "He" or "She" gets the person's name instead,
    so it still makes sense when shown on its own."""
    if not reason or not name:
        return reason
    return _LEADING_PRONOUN.sub(name, reason, count=1)


def _int_list(value: Any) -> list[int]:
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    out: list[int] = []
    for item in items:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


def _clean_str(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _str_list(value: Any) -> list[str]:
    """A list of non-empty strings; a lone string counts as a list of one."""
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [item.strip() for item in items if isinstance(item, str) and item.strip()]


def _importance(value: Any, default: int = DEFAULT_IMPORTANCE) -> int:
    try:
        return round(float(value))
    except (TypeError, ValueError, OverflowError):
        return default


@dataclass
class ApplyReport:
    """What one writer reply added and what the checks threw out."""

    dots_added: int = 0
    memories_added: int = 0
    relationships_added: int = 0
    stances_set: int = 0
    people_notes: int = 0
    summaries: int = 0
    """Memories that sum up (cover) older ones."""
    claims_fixed: int = 0
    """``saw`` memories turned into ``told`` ones (only heard, never seen)."""
    event_notes: int = 0
    merges: int = 0
    dropped: list[str] = field(default_factory=list)


def apply_writer_reply(graph: Graph, data: dict[str, Any], batch: WriterBatch) -> ApplyReport:
    """Check the writer's reply and add what passes to *graph* (append-only).

    Checks (spec section 6): memories must cite turns in this batch and those
    turns must contain something matching; unknown dot ids are created when the
    writer declared them in ``new_dots`` (or the id is a person you've met),
    otherwise the link is dropped; importance and changes are clamped.
    """
    report = ApplyReport()
    turn = batch.last_turn
    batch_turns = batch.turns
    id_map: dict[str, str] = {}

    def by_name(key: str) -> str | None:
        """A dot or person whose name or alias is *key*, when only one matches."""
        low = key.lower()
        hits = {
            dot.id
            for dot in graph.dots().values()
            if low in (n.lower() for n in (dot.name, *dot.aliases))
        }
        hits |= {i for i, n in batch.directory.items() if n.lower() == low and i not in hits}
        hits = {graph.resolve(i) if graph.has_dot(i) else i for i in hits}
        return next(iter(hits)) if len(hits) == 1 else None

    def resolve(raw_id: Any) -> str | None:
        """Real dot id for a writer id (or an exact name), creating a person's dot on first use."""
        key = _clean_str(raw_id)
        if not key or key == batch.owner_id:
            return None
        if key in id_map:
            return id_map[key]
        if graph.has_dot(key):
            return graph.resolve(key)
        if key not in batch.directory:
            named = by_name(key)
            if named is None or named == batch.owner_id:
                return None
            key = named
            if graph.has_dot(key):
                return key
        if key in batch.directory:
            graph.add_dot("character", batch.directory[key], dot_id=key, turn=turn)
            report.dots_added += 1
            id_map[key] = key
            return key
        return None

    def each(key: str, label: str, handle: Callable[[dict[str, Any]], None]) -> None:
        """Run *handle* per item; one bad item is dropped and never stops the rest."""
        for item in data.get(key) or []:
            if not isinstance(item, dict):
                report.dropped.append(f"{label} {item!r}: not an object")
                continue
            try:
                handle(item)
            except Exception as exc:  # noqa: BLE001 - keep filing the other items
                report.dropped.append(f"{label} {item!r}: {exc}")

    def checked_turns(raw_turns: Any) -> list[int]:
        return [t for t in _int_list(raw_turns) if t in batch_turns]

    # -- new dots -------------------------------------------------------------
    existing_by_name: dict[tuple[str, str], str] = {}
    for dot in graph.dots().values():
        for name in (dot.name, *dot.aliases):
            existing_by_name.setdefault((dot.kind, name.lower()), dot.id)

    def new_dot(item: dict[str, Any]) -> None:
        temp = _clean_str(item.get("id"))
        kind = _clean_str(item.get("kind")).lower()
        name = _clean_str(item.get("name"))
        if not temp or not name or kind not in DOT_KINDS:
            report.dropped.append(f"new dot {item!r}: needs id, name and a known kind")
            return
        if kind == "character":
            # People are engine agents; only ones you've met get dots.
            person = resolve(temp) or resolve(name)
            if person is None:
                report.dropped.append(f"new person {name!r}: not someone you've met")
            else:
                id_map[temp] = person
            return
        if graph.has_dot(temp):
            id_map[temp] = graph.resolve(temp)
            return
        same = existing_by_name.get((kind, name.lower()))
        if same is not None:
            id_map[temp] = same
            return
        dot = graph.add_dot(
            kind,
            name,
            aliases=_str_list(item.get("aliases")),
            note=_clean_str(item.get("note")),
            turn=turn,
        )
        id_map[temp] = dot.id
        existing_by_name[(kind, name.lower())] = dot.id
        report.dots_added += 1

    each("new_dots", "new dot", new_dot)

    # -- merges ---------------------------------------------------------------
    def merge(item: dict[str, Any]) -> None:
        source, target = resolve(item.get("from")), resolve(item.get("into"))
        if source is None or target is None:
            report.dropped.append(f"merge {item!r}: unknown dot")
            return
        graph.merge_dots(source, target, turn=turn)
        report.merges += 1

    each("merges", "merge", merge)

    # -- memories -------------------------------------------------------------
    replaced = graph.replaced_ids()

    def memory(item: dict[str, Any]) -> None:
        text = _clean_str(item.get("text"))
        kind = _clean_str(item.get("kind")).lower()
        if not text or kind not in MEMORY_KINDS:
            report.dropped.append(f"memory {text!r}: needs text and a known kind")
            return
        turns = checked_turns(item.get("turns"))
        covered = _checked_covers(graph, item.get("covers"), kind, text, report)
        if not turns and not covered:
            report.dropped.append(f"memory {text!r}: cites no turn from these notes")
            return
        about: list[str] = []
        for raw_id in _str_list(item.get("about")):
            real = resolve(raw_id)
            if real is None:
                report.dropped.append(f"link {raw_id!r} on {text!r}: unknown id")
            elif real not in about:
                about.append(real)
        if covered:
            # A summary: its turns are the covered memories' turns (plus any new ones),
            # and it must share words or links with what it covers.
            about.extend(d for m in covered for d in m.about if d not in about)
            new_turns = turns
            old_area = next((a for m in covered if (a := area_of(m.zones))), None)
            new_area = area_of(batch.zones_for_turns(new_turns)) if new_turns else None
            if old_area and new_area and old_area != new_area:
                report.dropped.append(f"memory {text!r}: sums up another place than these notes")
                return
            turns = sorted({t for m in covered for t in m.turns} | set(turns))
            if new_turns and not _matches_turns(text, about, new_turns, batch, graph.dots()):
                report.dropped.append(f"memory {text!r}: nothing in turns {new_turns} matches")
                return
        elif not _matches_turns(text, about, turns, batch, graph.dots()):
            report.dropped.append(f"memory {text!r}: nothing in turns {turns} matches")
            return
        if kind == "saw":
            speaker = _heard_not_seen(text, about, turns, batch, graph.dots())
            if speaker is not None:
                if _SAW_WORDING.match(text):
                    report.dropped.append(
                        f"memory {text!r}: only heard from {batch.directory.get(speaker, speaker)}"
                        ", never seen"
                    )
                    return
                kind = "told"
                item = {**item, "told_by": speaker}
                report.claims_fixed += 1
        told_by = resolve(item.get("told_by")) if kind == "told" else None
        if kind == "told":
            speakers = _speakers(batch, turns)
            if told_by not in speakers and len(speakers) == 1:
                told_by = resolve(next(iter(speakers)))
        replaces = _clean_str(item.get("replaces")) or None
        if replaces is not None:
            old = graph.get_memory(replaces)
            if old is None or old.kind != "knows" or kind != "knows" or replaces in replaced:
                replaces = None
        if kind == "knows" and replaces is None:
            replaces = _oldest_impression_over_cap(graph, about, replaced)
        change = None
        if kind == "feels" and item.get("change") is not None:
            change = clamp_change(_importance(item.get("change"), 0))
        graph.add_memory(
            text,
            kind,
            about=about,
            turns=turns,
            importance=_importance(item.get("importance")),
            created_turn=turn,
            told_by=told_by,
            change=change,
            replaces=replaces,
            covers=[m.id for m in covered],
            zones=batch.zones_for_turns(turns),
        )
        if replaces is not None:
            replaced.add(replaces)
        if covered:
            report.summaries += 1
        report.memories_added += 1

    # Strict filing: small ones out, then only the most important few (summaries
    # that cover a pile are kept apart from the limit).
    items = [i for i in data.get("memories") or [] if isinstance(i, dict)]
    # Items without text are dropped by the normal checks and take no place.
    plain = [i for i in items if not _str_list(i.get("covers")) and _clean_str(i.get("text"))]
    ranked = sorted(
        (i for i in plain if _importance(i.get("importance")) >= _min_importance(i)),
        key=lambda i: -_importance(i.get("importance")),
    )
    kept_plain = {id(i) for i in ranked[:MAX_NEW_MEMORIES]}
    for item in plain:
        if id(item) not in kept_plain:
            text = _clean_str(item.get("text"))
            why = (
                "too small to keep"
                if _importance(item.get("importance")) < _min_importance(item)
                else f"over the limit of {MAX_NEW_MEMORIES} new memories"
            )
            report.dropped.append(f"memory {text!r}: {why}")
    data = {
        **data,
        "memories": [
            i
            for i in items
            if _str_list(i.get("covers")) or not _clean_str(i.get("text")) or id(i) in kept_plain
        ],
    }
    each("memories", "memory", memory)

    # -- relationships (feels memories + stances) -------------------------------
    def relationship(item: dict[str, Any]) -> None:
        person = resolve(item.get("id")) or resolve(item.get("name"))
        dot = graph.get_dot(person) if person is not None else None
        if dot is None or dot.kind != "character":
            report.dropped.append(f"relationship {item!r}: not someone you've met")
            return
        turns = checked_turns(item.get("turns"))
        if not turns:
            # Fall back to the latest turn they were part of.
            theirs = [
                e.session_turn
                for e in batch.entries
                if person in batch.agent_ids_for_turns([e.session_turn])
            ]
            turns = [max(theirs)] if theirs else []
        if not turns:
            report.dropped.append(f"relationship with {person!r}: not in these notes")
            return
        change = clamp_change(_importance(item.get("change"), 0))
        reason = _named_reason(_clean_str(item.get("reason")), dot.name)
        if change != 0 and reason:
            graph.add_memory(
                reason,
                "feels",
                about=[person],
                turns=turns,
                importance=_importance(item.get("importance")),
                created_turn=turn,
                change=change,
                zones=batch.zones_for_turns(turns),
            )
            report.relationships_added += 1
        stance = _clean_str(item.get("stance"))
        if stance and stance != graph.stance_for(person):
            graph.set_stance(person, stance, turn=turn)
            report.stances_set += 1

    each("relationships", "relationship", relationship)

    # -- event notes ------------------------------------------------------------
    def event_note(item: dict[str, Any]) -> None:
        event = resolve(item.get("id"))
        note = _clean_str(item.get("note"))
        dot = graph.get_dot(event) if event is not None else None
        if dot is None or dot.kind != "event" or not note:
            report.dropped.append(f"event note {item!r}: needs a known event and a note")
            return
        if note != dot.note:
            graph.update_dot(event, turn=turn, note=note)
            report.event_notes += 1

    each("event_notes", "event note", event_note)

    # -- people notes (one line per person, replaced not stacked) -----------------
    def people_note(item: dict[str, Any]) -> None:
        person = resolve(item.get("id")) or resolve(item.get("name"))
        dot = graph.get_dot(person) if person is not None else None
        note = _one_line(_clean_str(item.get("note")))
        if dot is None or dot.kind != "character" or not note:
            report.dropped.append(f"people note {item!r}: needs someone you've met and a note")
            return
        if len(note) > MAX_PERSON_NOTE_CHARS:
            report.dropped.append(f"people note for {dot.name!r}: too long")
            return
        if note != dot.note:
            graph.update_dot(dot.id, turn=turn, note=note)
            report.people_notes += 1

    each("people_notes", "people note", people_note)
    return report


# ----------------------------------------------------------------------
# The real AI call
# ----------------------------------------------------------------------


def call_memory_writer(prompt: str, *, turn_number: int = 0) -> str:
    """One text completion with the model from the app's settings. Logs the call."""
    from campaign_rpg_engine.llm.client import get_text_completion
    from campaign_rpg_engine.llm.memory_summary import log_consolidation_error
    from campaign_rpg_engine.log_utils import log_turn

    try:
        response = get_text_completion(prompt, temperature=0.2)
    except Exception as exc:
        try:
            log_consolidation_error(
                "Affinity 3 memory writer call failed",
                exc,
                turn_number=turn_number,
                phase="memory_writer",
                prompt=prompt,
            )
        except Exception:  # noqa: BLE001 - logging must never hide the real error
            pass
        raise
    tokens = None
    if response.total_tokens is not None:
        tokens = {
            "prompt": response.prompt_tokens,
            "completion": response.completion_tokens,
            "total": response.total_tokens,
        }
    log_turn(
        turn_number,
        phase="memory_writer",
        prompt=prompt,
        raw_output=response.raw_response,
        result=str(response.parsed),
        tokens=tokens,
    )
    return str(response.parsed)
