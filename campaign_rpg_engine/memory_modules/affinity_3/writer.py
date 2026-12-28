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
    DOT_KINDS,
    MEMORY_KINDS,
    Dot,
    Graph,
    clamp_change,
)
from campaign_rpg_engine.memory_modules.affinity_3.notebook import NotebookEntry

MemoryWriter = Callable[..., str]
"""``writer(prompt, *, turn_number) -> raw reply text``."""

DEFAULT_IMPORTANCE = 4
MAX_IMPRESSIONS_SHOWN = 2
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


def split_entries(
    entries: Sequence[NotebookEntry], max_tokens: int, cost: Callable[[str], int]
) -> list[list[NotebookEntry]]:
    """Cut a big pile into chunks of at most *max_tokens* writer input each.

    Cuts only between session turns when it can, so one turn isn't split
    across two calls; a single turn bigger than the limit becomes its own chunk.
    """
    chunks: list[list[NotebookEntry]] = []
    current: list[NotebookEntry] = []
    group: list[NotebookEntry] = []

    def flush_group() -> None:
        nonlocal current
        if not group:
            return
        if current and cost(format_entries(current + group)) > max_tokens:
            chunks.append(current)
            current = []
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
) -> str:
    """Prompt for one writer call. Instructions and identity first (cache-friendly)."""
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
        rel = graph.relationship(agent_id)
        if rel is not None:
            line += f": you feel {rel.score:+d} toward them"
            if rel.stance:
                line += f", stance: {rel.stance}"
        people_lines.append(line)
        impressions = [
            m for m in graph.active_memories() if m.kind == "knows" and agent_id in m.about
        ][-MAX_IMPRESSIONS_SHOWN:]
        for memory in impressions:
            people_lines.append(f"    current impression (id {memory.id}): {memory.text}")

    # Newest memories about who and what matters here (or about nothing in particular).
    matter_ids = {dot.id for dot in matter} | set(people_ids)
    related = [m for m in graph.active_memories() if not m.about or matter_ids & set(m.about)]
    related.sort(key=lambda m: (m.created_turn, m.id))
    recent_lines = [
        f"- [turn {m.turns[-1]}] {m.text}" for m in related[-MAX_RECENT_MEMORIES_SHOWN:]
    ]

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
- kind is one of:
  did: you did it.
  saw: you saw or heard it happen.
  told: someone told you. Set told_by. What someone says is a claim: "Mara told you the bridge was out", never "The bridge was out".
  knows: your impression of what someone knows or can do ("Tomas handled greetings but struggled with prices"). If it updates a current impression, set replaces to that impression's id.
- about: the ids of the people, places, things and events the memory involves. Use the ids listed below. For a new place, thing or event, add it to new_dots with a short made-up id like "new_1" and use that id.
- You are "you": never make a dot for yourself and never put yourself in about.
- Lines marked [certain] certainly happened. That says nothing about how much they matter to you.
- Save only moments that matter to you: something new happened, something changed, or you learned something. Most turns need no memory of their own. Skip small talk and moving around.
- Fold repeats into one memory: when someone does the same kind of thing over several turns, write ONE memory that lists all those turns ("Grixa kept gloating about her win", turns [14, 16, 18, 20]).
- If something only repeats a memory you already have (listed under "Memories you already have"), skip it.
- For a quiet stretch of 10 turns, 1 to 3 memories is typical; a fight or a big conversation can need more. Filing nothing is fine.
- At most one relationships entry per person.

{IMPORTANCE_GUIDE}

Relationships: only for people you actually dealt with in these notes and who matter to you. change is -2 to +2 (big events only for 2), reason is one past-tense sentence about what they did ("Kai waited while you found your words"), turns are where it happened, stance is optional: a short phrase with your new view of them ("rival, but respects her skill"), replacing the old one.

event_notes: when several memories belong to one event (a battle, a war, a festival), give that event one line that sums all of it up ("The war killed most of the Ashford guard, including your brother Tam.").

merges: when two places, things or events listed below are really the same one: {{"from": id, "into": id}}. Never people.

Answer with ONLY one JSON object, no markdown:
{{"new_dots": [{{"id": "new_1", "kind": "place|thing|event", "name": "...", "aliases": [], "note": "one short line"}}],
 "memories": [{{"text": "...", "kind": "did|saw|told|knows", "about": ["id"], "turns": [12], "importance": 5, "told_by": "id or null", "replaces": "id or null"}}],
 "relationships": [{{"id": "person id", "change": 1, "reason": "...", "turns": [12], "importance": 5, "stance": "short or null"}}],
 "event_notes": [{{"id": "event id", "note": "..."}}],
 "merges": []}}

People (use these exact ids):
{chr(10).join(people_lines) or "(none)"}

Places, things and events you already know:
{chr(10).join(other_lines) or "(none)"}

Memories you already have (don't save these again):
{chr(10).join(recent_lines) or "(none)"}
{lore_block}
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
    for key in ("new_dots", "memories", "relationships", "event_notes", "merges"):
        value = data.get(key)
        if value is None:
            data[key] = []
        elif not isinstance(value, list):
            raise ValueError(f"Memory writer reply: {key!r} must be a list.")
    return data


# ----------------------------------------------------------------------
# Checks and apply
# ----------------------------------------------------------------------

_STOPWORDS = frozenset(
    [
        "that",
        "this",
        "with",
        "from",
        "have",
        "your",
        "they",
        "them",
        "their",
        "there",
        "were",
        "what",
        "when",
        "then",
        "into",
        "about",
        "after",
        "before",
        "while",
        "just",
        "very",
        "some",
        "more",
        "said",
        "says",
        "told",
        "saw",
        "again",
        "still",
        "also",
        "only",
    ]
)


def _content_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z][a-z']{3,}", text.lower()) if w not in _STOPWORDS}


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


def _importance(value: Any, default: int = DEFAULT_IMPORTANCE) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


@dataclass
class ApplyReport:
    """What one writer reply added and what the checks threw out."""

    dots_added: int = 0
    memories_added: int = 0
    relationships_added: int = 0
    stances_set: int = 0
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

    def resolve(raw_id: Any) -> str | None:
        """Real dot id for a writer id, creating a person's dot on first use."""
        key = _clean_str(raw_id)
        if not key or key == batch.owner_id:
            return None
        if key in id_map:
            return id_map[key]
        if graph.has_dot(key):
            return graph.resolve(key)
        if key in batch.directory:
            graph.add_dot("character", batch.directory[key], dot_id=key, turn=turn)
            report.dots_added += 1
            id_map[key] = key
            return key
        return None

    # -- new dots -------------------------------------------------------------
    existing_by_name: dict[tuple[str, str], str] = {}
    for dot in graph.dots().values():
        for name in (dot.name, *dot.aliases):
            existing_by_name.setdefault((dot.kind, name.lower()), dot.id)
    for item in data["new_dots"]:
        if not isinstance(item, dict):
            continue
        temp = _clean_str(item.get("id"))
        kind = _clean_str(item.get("kind")).lower()
        name = _clean_str(item.get("name"))
        if not temp or not name or kind not in DOT_KINDS:
            report.dropped.append(f"new dot {item!r}: needs id, name and a known kind")
            continue
        if kind == "character":
            # People are engine agents; only ones you've met get dots.
            if resolve(temp) is None:
                report.dropped.append(f"new person {name!r}: not someone you've met")
            continue
        if graph.has_dot(temp):
            id_map[temp] = graph.resolve(temp)
            continue
        same = existing_by_name.get((kind, name.lower()))
        if same is not None:
            id_map[temp] = same
            continue
        aliases = [a for a in item.get("aliases") or [] if isinstance(a, str)]
        dot = graph.add_dot(
            kind, name, aliases=aliases, note=_clean_str(item.get("note")), turn=turn
        )
        id_map[temp] = dot.id
        existing_by_name[(kind, name.lower())] = dot.id
        report.dots_added += 1

    # -- merges ---------------------------------------------------------------
    for item in data["merges"]:
        if not isinstance(item, dict):
            continue
        source, target = resolve(item.get("from")), resolve(item.get("into"))
        if source is None or target is None:
            report.dropped.append(f"merge {item!r}: unknown dot")
            continue
        try:
            graph.merge_dots(source, target, turn=turn)
            report.merges += 1
        except ValueError as exc:
            report.dropped.append(f"merge {item!r}: {exc}")

    dots = graph.dots()

    def checked_turns(raw_turns: Any) -> list[int]:
        return [t for t in _int_list(raw_turns) if t in batch_turns]

    # -- memories -------------------------------------------------------------
    replaced = graph.replaced_ids()
    for item in data["memories"]:
        if not isinstance(item, dict):
            continue
        text = _clean_str(item.get("text"))
        kind = _clean_str(item.get("kind")).lower()
        if not text or kind not in MEMORY_KINDS:
            report.dropped.append(f"memory {text!r}: needs text and a known kind")
            continue
        turns = checked_turns(item.get("turns"))
        if not turns:
            report.dropped.append(f"memory {text!r}: cites no turn from these notes")
            continue
        about: list[str] = []
        for raw_id in item.get("about") or []:
            real = resolve(raw_id)
            if real is None:
                report.dropped.append(f"link {raw_id!r} on {text!r}: unknown id")
            elif real not in about:
                about.append(real)
        dots = graph.dots()
        if not _matches_turns(text, about, turns, batch, dots):
            report.dropped.append(f"memory {text!r}: nothing in turns {turns} matches")
            continue
        told_by = resolve(item.get("told_by")) if kind == "told" else None
        replaces = _clean_str(item.get("replaces")) or None
        if replaces is not None:
            old = graph.get_memory(replaces)
            if old is None or old.kind != "knows" or kind != "knows" or replaces in replaced:
                replaces = None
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
        )
        if replaces is not None:
            replaced.add(replaces)
        report.memories_added += 1

    # -- relationships (feels memories + stances) -------------------------------
    for item in data["relationships"]:
        if not isinstance(item, dict):
            continue
        person = resolve(item.get("id"))
        if person is None or graph.dots()[person].kind != "character":
            report.dropped.append(f"relationship {item!r}: not someone you've met")
            continue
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
            continue
        change = clamp_change(_importance(item.get("change"), 0))
        reason = _clean_str(item.get("reason"))
        if change != 0 and reason:
            graph.add_memory(
                reason,
                "feels",
                about=[person],
                turns=turns,
                importance=_importance(item.get("importance")),
                created_turn=turn,
                change=change,
            )
            report.relationships_added += 1
        stance = _clean_str(item.get("stance"))
        if stance and stance != graph.stance_for(person):
            graph.set_stance(person, stance, turn=turn)
            report.stances_set += 1

    # -- event notes ------------------------------------------------------------
    dots = graph.dots()
    for item in data["event_notes"]:
        if not isinstance(item, dict):
            continue
        event = resolve(item.get("id"))
        note = _clean_str(item.get("note"))
        if event is None or dots.get(event) is None or dots[event].kind != "event" or not note:
            report.dropped.append(f"event note {item!r}: needs a known event and a note")
            continue
        if note != dots[event].note:
            graph.update_dot(event, turn=turn, note=note)
            report.event_notes += 1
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
