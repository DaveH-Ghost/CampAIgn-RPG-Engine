"""Affinity 3 desk: which filed memories go into the prompt (spec section 7).

Order, top to bottom (stable parts first, for the prompt cache):

1. **Key memories** (up to ~25% of the budget, at most 10): notable memories
   only (importance 6+), highest desk score, newer first on ties. At most :data:`MAX_PER_EVENT` memories per event dot; further ones
   show as the event's grouped note instead (once).
2. **Here and now** (up to ~35%, at most 8 memories): memories linked to dots
   present or named in the last few turns, with a desk score of 2.5+ (a dot
   just named brings back its memories of importance 3+ however faded), ranked by score + recency bonus + a bonus per focus dot,
   plus relationship lines for people present. Nothing already in part 1.
3. **Recent turns** (~40%): word for word (kept by the module).

Parts 1 and 2 are picked again only when the graph changes or someone
arrives or leaves (see :class:`DeskPick`), not every turn.

**Fading:** a memory's desk score is importance x a fade factor (from how long
ago it happened) + a small bonus for how often it was relevant. Personal
memories (``feels``, ``knows``) fade four times slower. A memory whose score
falls under :data:`DESK_MIN_SCORE` leaves the desk; it stays in the graph.
The budgets are ceilings, not targets: parts 1 and 2 hold only what clears
their bars, so a character with little that matters gets a short desk.
All numbers are starting guesses, to tune in live tests.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from typing import Any

from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens
from campaign_rpg_engine.memory_modules.affinity_3.graph import (
    Dot,
    Graph,
    GraphMemory,
    Relationship,
)
from campaign_rpg_engine.memory_modules.affinity_ladder import format_affinity_tag

KEY_SHARE = 0.10
"""The always-on core is small (Dec 29 redesign); other big memories earn their
place in the here and now."""
HERE_SHARE = 0.35

MAX_PER_EVENT = 2
"""Variety rule: at most this many key memories per event dot."""

FADE_HALF_LIFE = 200
"""Session turns until the fading part of a memory's score halves."""
PERSONAL_FADE_FACTOR = 4
"""``feels`` and ``knows`` memories fade this many times slower."""
FADE_FLOOR = 0.25
"""Share of the importance a memory keeps however old it is."""
DESK_MIN_SCORE = 1.5
"""Memories scoring under this leave the desk (old, small ones)."""
KEY_MIN_IMPORTANCE = 9
"""Key memories are the character's defining moments only (9-10 on the writer's
scale), always on however old. The budget is a ceiling, not a target, so most
characters get a short key part or none."""
MAX_KEY_MEMORIES = 3
BIG_MEMORY_IMPORTANCE = 6
"""Big memories (6+): never too faded to come back when their person or thing is
here, and ranked above small ones in the here and now."""
HERE_BIG_BONUS = 1.5
HERE_MIN_SCORE = 2.5
"""Here-and-now memories need at least this desk score (importance 3+ while fresh)."""
MAX_HERE_MEMORIES = 8
USAGE_BONUS_STEP = 0.1
USAGE_BONUS_CAP = 1.0

RECALL_MIN_IMPORTANCE = 4
"""Memories recalled by meaning (memory search) need at least this importance."""
HERE_RECALL_BONUS = 2.0
HERE_RECENCY_BONUS = 3.0
HERE_FOCUS_BONUS = 2.0
NAMED_TURNS = 3
"""Dots named in the last this-many own turns count as 'here and now'."""
MAX_REASONS = 3
"""Reasons shown on a relationship line."""
PERSON_NOTE_REASONS = 2
"""Reasons shown when the person also has a note (the note says the rest)."""

KEY_HEADING = "Key memories:"
HERE_HEADING = "Here and now:"
RECENT_HEADING = "Recent turns:"


def line_cost(line: str) -> int:
    """Token cost of one line plus its newline (sums never undercount the whole)."""
    return estimate_prompt_tokens(line) + 1


def is_personal(memory: GraphMemory) -> bool:
    return memory.kind in ("feels", "knows")


def fade_factor(memory: GraphMemory, now: int) -> float:
    """1.0 when new; falls toward 0 with age (slower for personal memories)."""
    age = max(0, int(now) - memory.created_turn)
    half_life = FADE_HALF_LIFE * (PERSONAL_FADE_FACTOR if is_personal(memory) else 1)
    return 0.5 ** (age / half_life)


def desk_score(
    memory: GraphMemory, now: int, times_used: int = 0, looked_up_turn: int | None = None
) -> float:
    """Importance, faded by age, plus a small bonus for how often it was relevant.

    **Recall boost:** a memory a lookup put on the desk also scores as its
    importance + 1, faded from the lookup turn instead of from when it was
    made; the higher of the two counts. A later lookup restarts the fade but
    never adds more than +1. Rules about importance itself (key memories 6+,
    which feelings never fade, what can be covered) keep using the saved
    importance, which a lookup never changes.
    """
    fade = FADE_FLOOR + (1.0 - FADE_FLOOR) * fade_factor(memory, now)
    bonus = min(USAGE_BONUS_CAP, USAGE_BONUS_STEP * max(0, times_used))
    score = memory.importance * fade
    if looked_up_turn is not None:
        since = max(0, int(now) - int(looked_up_turn))
        boosted = replace(memory, created_turn=int(now) - since)
        boost_fade = FADE_FLOOR + (1.0 - FADE_FLOOR) * fade_factor(boosted, now)
        score = max(score, (memory.importance + 1) * boost_fade)
    return score + bonus


def memory_score(graph: Graph, memory: GraphMemory, now: int) -> float:
    """:func:`desk_score` with the memory's usage record (bonus and recall boost)."""
    usage = graph.usage(memory.id)
    return desk_score(memory, now, usage.times_used, usage.looked_up_turn)


def memory_line(memory: GraphMemory) -> str:
    return f"- {memory.text}"


def event_note_line(dot: Dot) -> str:
    return f"- {dot.name}: {dot.note}"


def person_line(rel: Relationship | None, name: str, note: str = "") -> str:
    """One line per person present: their note, then how you feel about them.

    ``- Kai: your patient teacher from the market. You like Kai (4), patient
    teacher: Kai waited ... (+1).`` Without a note it's just the relationship line.
    """
    note = note.strip()
    if rel is None:
        return f"- {name}: {note.rstrip('.')}." if note else ""
    line = relationship_line(rel, name, max_reasons=PERSON_NOTE_REASONS if note else MAX_REASONS)
    if not note:
        return line
    return f"- {name}: {note.rstrip('.')}. {line[2:]}"


def relationship_line(rel: Relationship, name: str, *, max_reasons: int = 0) -> str:
    """``You like Kai (4), patient teacher: Kai waited ... (+1); Kai hid ... (-2).``"""
    max_reasons = max_reasons or MAX_REASONS
    tag = f"Neutral toward {name} (0)" if rel.score == 0 else format_affinity_tag(rel.score, name)
    stance = rel.stance.strip().rstrip(" .;:,")
    if stance:
        tag = f"{tag}, {stance}"
    # The reasons that still count most; faded-away ones aren't shown.
    counting = [m for m in rel.reasons if rel.weight_of(m) > 0]
    biggest = sorted(
        counting,
        key=lambda m: (abs(m.change or 0) * rel.weight_of(m), m.created_turn, m.id),
        reverse=True,
    )[:max_reasons]
    biggest.sort(key=lambda m: (m.created_turn, m.id))
    reasons = [f"{m.text.rstrip(' .')} ({int(m.change or 0):+d})" for m in biggest]
    if not reasons:
        return f"- {tag}."
    return f"- {tag}: {'; '.join(reasons)}."


def _name_pattern(name: str) -> re.Pattern[str] | None:
    cleaned = name.strip()
    if len(cleaned) < 2:
        return None
    if cleaned.isascii():
        return re.compile(rf"(?<![\w]){re.escape(cleaned)}(?![\w])", re.IGNORECASE)
    # Japanese and similar: no spaces between words, so match anywhere.
    return re.compile(re.escape(cleaned), re.IGNORECASE)


def named_dot_ids(dots: dict[str, Dot], text: str) -> set[str]:
    """Dots whose name or an alias appears in *text*."""
    found: set[str] = set()
    if not text.strip():
        return found
    for dot in dots.values():
        for name in (dot.name, *dot.aliases):
            pattern = _name_pattern(name)
            if pattern is not None and pattern.search(text):
                found.add(dot.id)
                break
    return found


@dataclass(frozen=True)
class DeskLine:
    """One picked line: a memory, an event's grouped note, or a relationship."""

    kind: str  # "memory" | "event_note" | "relationship"
    ref: str  # memory id or dot id


@dataclass(frozen=True)
class DeskPick:
    """Parts 1 and 2 of the desk, as picked at ``picked_turn``."""

    graph_version: int
    present: tuple[str, ...]
    picked_turn: int
    key_lines: tuple[DeskLine, ...] = ()
    here_lines: tuple[DeskLine, ...] = ()
    named: tuple[str, ...] = ()
    """Dots named in the recent turns (that have memories) when this was picked."""

    def matches(
        self, graph_version: int, present: tuple[str, ...], named: tuple[str, ...] = ()
    ) -> bool:
        """Still good: same graph, same people, and nothing newly named.

        A dot dropping out of the recent turns doesn't trigger a re-pick (that
        would churn the prompt cache); only a newly named one with memories does.
        """
        return (
            self.graph_version == graph_version
            and self.present == present
            and set(named) <= set(self.named)
        )

    def export_state(self) -> dict[str, Any]:
        return {
            "graph_version": self.graph_version,
            "present": list(self.present),
            "picked_turn": self.picked_turn,
            "key": [[line.kind, line.ref] for line in self.key_lines],
            "here": [[line.kind, line.ref] for line in self.here_lines],
            "named": list(self.named),
        }

    @classmethod
    def from_state(cls, data: dict[str, Any] | None) -> DeskPick | None:
        if not data:
            return None
        return cls(
            graph_version=int(data.get("graph_version") or 0),
            present=tuple(str(x) for x in data.get("present") or ()),
            picked_turn=int(data.get("picked_turn") or 0),
            key_lines=tuple(DeskLine(str(k), str(r)) for k, r in data.get("key") or ()),
            here_lines=tuple(DeskLine(str(k), str(r)) for k, r in data.get("here") or ()),
            named=tuple(str(x) for x in data.get("named") or ()),
        )


def pick_desk(
    graph: Graph,
    *,
    now: int,
    present: Iterable[str],
    named: Iterable[str] = (),
    recalled: Iterable[str] = (),
    key_budget: int,
    here_budget: int,
) -> DeskPick:
    """Choose the key memories and the here-and-now lines within their budgets.

    *recalled* is memory ids that memory search found close in meaning to the
    last few turns: like something just named, they come back however faded
    (if important enough), even with nobody linked to them present.
    """
    dots = graph.dots()
    present_ids = tuple(sorted(dot_id for dot_id in set(present) if dot_id in dots))
    named_ids = tuple(sorted({dot_id for dot_id in named if dot_id in dots}))
    focus = set(present_ids) | set(named_ids)

    scored: list[tuple[float, GraphMemory]] = []
    for memory in graph.active_memories():
        score = memory_score(graph, memory, now)
        if score >= DESK_MIN_SCORE:
            scored.append((score, memory))

    # -- Part 1: key memories ------------------------------------------------
    key_lines: list[DeskLine] = []
    key_ids: set[str] = set()
    used = line_cost(KEY_HEADING)
    per_event: dict[str, int] = {}
    noted: set[str] = set()
    # Most important first, so defining moments stay however old; then the faded score.
    by_weight = sorted(
        scored, key=lambda sm: (-sm[1].importance, -sm[0], -sm[1].created_turn, sm[1].id)
    )
    for _score, memory in by_weight:
        if memory.importance < KEY_MIN_IMPORTANCE or len(key_ids) >= MAX_KEY_MEMORIES:
            continue
        events = [d for d in memory.about if d in dots and dots[d].kind == "event"]
        full = [d for d in events if per_event.get(d, 0) >= MAX_PER_EVENT]
        if full:
            for dot_id in full:
                if dot_id in noted or not dots[dot_id].note:
                    continue
                cost = line_cost(event_note_line(dots[dot_id]))
                if used + cost <= key_budget:
                    key_lines.append(DeskLine("event_note", dot_id))
                    noted.add(dot_id)
                    used += cost
            continue
        cost = line_cost(memory_line(memory))
        if used + cost > key_budget:
            continue
        key_lines.append(DeskLine("memory", memory.id))
        key_ids.add(memory.id)
        used += cost
        for dot_id in events:
            per_event[dot_id] = per_event.get(dot_id, 0) + 1

    # -- Part 2: here and now --------------------------------------------------
    here_memories: list[DeskLine] = []
    relationship_lines: list[DeskLine] = []
    used = line_cost(HERE_HEADING)
    # People present come first: their relationship lines.
    for dot_id in sorted(present_ids, key=lambda d: (dots[d].name.lower(), d)):
        if dots[dot_id].kind != "character":
            continue
        rel = graph.relationship(dot_id, now)
        text = person_line(rel, dots[dot_id].name, dots[dot_id].note)
        if not text:
            continue
        cost = line_cost(text)
        if used + cost <= here_budget:
            relationship_lines.append(DeskLine("relationship", dot_id))
            used += cost

    ranked: list[tuple[float, GraphMemory]] = []
    named_set = set(named_ids)
    recalled_set = set(recalled)
    # Feelings about someone with a person line are shown there, as reasons.
    with_line = {line.ref for line in relationship_lines}
    for memory in graph.active_memories():
        if memory.id in key_ids:
            continue
        if memory.kind == "feels" and with_line.intersection(memory.about):
            continue
        hits = len(focus.intersection(memory.about))
        by_meaning = memory.id in recalled_set and memory.importance >= RECALL_MIN_IMPORTANCE
        if not hits and not by_meaning:
            continue
        score = memory_score(graph, memory, now)
        # Fading decides what shows unprompted. Something just named brings back
        # its memories however old, if they were ever worth it (importance 3+);
        # so does a memory close in meaning to the moment, and a big one (6+)
        # about someone or something here.
        big = memory.importance >= BIG_MEMORY_IMPORTANCE
        recalled = (
            by_meaning
            or (bool(named_set.intersection(memory.about)) and memory.importance >= HERE_MIN_SCORE)
            or big
        )
        if score < HERE_MIN_SCORE and not recalled:
            continue
        rank = score + HERE_RECENCY_BONUS * fade_factor(memory, now) + HERE_FOCUS_BONUS * hits
        if by_meaning:
            rank += HERE_RECALL_BONUS
        if big:
            rank += HERE_BIG_BONUS
        ranked.append((rank, memory))
    order = [m for _r, m in sorted(ranked, key=lambda rm: (-rm[0], -rm[1].created_turn, rm[1].id))]
    # One reserved slot: the most important big memory about someone or something
    # here, however old, so a crowd of fresh small ones can't push it out.
    big_here = [m for m in order if m.importance >= BIG_MEMORY_IMPORTANCE and focus & set(m.about)]
    reserved = max(big_here, key=lambda m: m.importance, default=None)
    chosen: set[str] = set()
    for memory in ([reserved] if reserved is not None else []) + order:
        if memory.id in chosen or len(chosen) >= MAX_HERE_MEMORIES:
            continue
        cost = line_cost(memory_line(memory))
        if used + cost > here_budget:
            continue
        chosen.add(memory.id)
        used += cost
    # Shown in rank order.
    here_memories = [DeskLine("memory", m.id) for m in order if m.id in chosen]

    return DeskPick(
        graph_version=graph.version,
        present=present_ids,
        picked_turn=int(now),
        key_lines=tuple(key_lines),
        here_lines=tuple(here_memories + relationship_lines),
        named=named_ids,
    )


def _line_text(graph: Graph, dots: dict[str, Dot], line: DeskLine, now: int) -> str | None:
    if line.kind == "memory":
        memory = graph.get_memory(line.ref)
        return memory_line(memory) if memory is not None else None
    dot = dots.get(line.ref)
    if dot is None:
        return None
    if line.kind == "event_note":
        return event_note_line(dot) if dot.note else None
    if line.kind == "relationship":
        rel = graph.relationship(line.ref, now)
        return person_line(rel, dot.name, dot.note) or None
    return None


def render_pick_sections(graph: Graph, pick: DeskPick | None) -> list[list[str]]:
    """Text sections for parts 1 and 2 (empty sections left out)."""
    if pick is None:
        return []
    dots = graph.dots()
    sections: list[list[str]] = []
    for heading, lines in ((KEY_HEADING, pick.key_lines), (HERE_HEADING, pick.here_lines)):
        # Scores are worked out as of the pick, so the text stays the same
        # (prompt cache) until the desk is picked again.
        texts = [
            text for line in lines if (text := _line_text(graph, dots, line, pick.picked_turn))
        ]
        if texts:
            sections.append([heading, *texts])
    return sections
