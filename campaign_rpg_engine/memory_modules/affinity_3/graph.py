"""Affinity 3 graph: dots, memories and the relationship ledger (spec section 5).

Append-only: dots, dot updates, memories and stances are only ever added.
A change is a new entry (a dot update, a memory that ``replaces`` an older
impression, a newer stance), so undo can go back to any earlier copy.

The only mutable part is the usage record per memory (``last_used_turn``,
``times_used``), which the desk keeps for fading.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace
from typing import Any

from campaign_rpg_engine.memory_modules.affinity_ladder import clamp_affinity

DOT_KINDS: tuple[str, ...] = ("character", "place", "thing", "event")
MEMORY_KINDS: tuple[str, ...] = ("did", "saw", "told", "knows", "feels")
IMPORTANCE_MIN = 1
IMPORTANCE_MAX = 10
CHANGE_MIN = -2
CHANGE_MAX = 2

LEDGER_FRESH_TURNS = 100
"""A relationship reason counts fully for this many session turns."""
LEDGER_HALF_LIFE = 300
"""After that, a small reason's weight halves every this many session turns..."""
LEDGER_MIN_WEIGHT = 0.1
"""...and stops counting once it falls under this."""
BIG_REASON_IMPORTANCE = 7
"""A reason this important (or with a change of 2) never fades; a memory this
important is never covered by a summary."""
COVER_KINDS = ("did", "saw", "told")
"""Memory kinds a summary can cover (feelings and impressions stay separate)."""


def is_big_reason(memory: GraphMemory) -> bool:
    return abs(memory.change or 0) >= CHANGE_MAX or memory.importance >= BIG_REASON_IMPORTANCE


def reason_weight(memory: GraphMemory, now: int | None) -> float:
    """How much a ``feels`` reason still counts (1.0 = fully, 0 = faded away).

    Big reasons (change 2 or importance 7+) and recent ones count fully; small
    old ones fade. Old feelings fade unless renewed: a renewal is simply a newer
    reason. ``now=None`` means no fading.
    """
    if now is None or is_big_reason(memory):
        return 1.0
    age = int(now) - memory.created_turn
    if age <= LEDGER_FRESH_TURNS:
        return 1.0
    weight = 0.5 ** ((age - LEDGER_FRESH_TURNS) / LEDGER_HALF_LIFE)
    return weight if weight >= LEDGER_MIN_WEIGHT else 0.0


def clamp_importance(value: int) -> int:
    return max(IMPORTANCE_MIN, min(IMPORTANCE_MAX, int(value)))


def clamp_change(value: int) -> int:
    return max(CHANGE_MIN, min(CHANGE_MAX, int(value)))


@dataclass(frozen=True)
class Dot:
    """A person, place, thing or event the character knows about."""

    id: str
    """Engine id for characters and objects; made by the memory system otherwise."""
    kind: str
    name: str
    aliases: tuple[str, ...] = ()
    note: str = ""
    """One short line. For an event, also the grouped summary of its repeats."""
    created_turn: int = 0


@dataclass(frozen=True)
class DotUpdate:
    """A later change to a dot: a new note, more aliases, and/or a new name
    (the old name becomes an alias, so mentions of it still match)."""

    dot_id: str
    turn: int
    note: str | None = None
    add_aliases: tuple[str, ...] = ()
    name: str | None = None


@dataclass(frozen=True)
class GraphMemory:
    """One filed memory: a short second-person, past-tense sentence linking dots."""

    id: str
    text: str
    kind: str
    about: tuple[str, ...]
    turns: tuple[int, ...]
    """Session turns it came from (required)."""
    importance: int
    created_turn: int
    told_by: str | None = None
    change: int | None = None
    """For ``feels``: relationship change -2..+2."""
    replaces: str | None = None
    """For ``knows``: the older impression this one replaces."""
    covers: tuple[str, ...] = ()
    """Older small memories this one sums up (they are kept, marked covered)."""
    zones: tuple[str, ...] = ()
    """Zones of the turns it came from (set by code after filing, never by the writer)."""


@dataclass(frozen=True)
class Stance:
    """A short stance toward a person ("rival, but respects her skill"). Newest wins."""

    about: str
    text: str
    turn: int


@dataclass(frozen=True)
class Merge:
    """Dot ``from_id`` turned out to be the same as ``into_id`` (places, things, events)."""

    from_id: str
    into_id: str
    turn: int


@dataclass(frozen=True)
class Removal:
    """The GM took a memory out (it stays in the save, hidden everywhere)."""

    memory_id: str
    turn: int


@dataclass
class Usage:
    last_used_turn: int = 0
    times_used: int = 0
    looked_up_turn: int | None = None
    """Last session turn a lookup put this memory on the desk (the recall boost)."""


@dataclass(frozen=True)
class Relationship:
    """Ledger view for one person: score, stance and the reasons behind the score."""

    dot_id: str
    score: int
    stance: str
    reasons: tuple[GraphMemory, ...]
    weights: tuple[float, ...] = ()
    """How much each reason still counts (same order as ``reasons``)."""

    def weight_of(self, memory: GraphMemory) -> float:
        for reason, weight in zip(self.reasons, self.weights, strict=False):
            if reason.id == memory.id:
                return weight
        return 1.0


@dataclass
class Graph:
    """One character's filed memories. See the module docstring."""

    _dots: list[Dot] = field(default_factory=list)
    _dot_updates: list[DotUpdate] = field(default_factory=list)
    _memories: list[GraphMemory] = field(default_factory=list)
    _stances: list[Stance] = field(default_factory=list)
    _merges: list[Merge] = field(default_factory=list)
    _removals: list[Removal] = field(default_factory=list)
    _usage: dict[str, Usage] = field(default_factory=dict)
    _next_id: int = 1
    # Lookup helpers (rebuilt on load; not saved).
    _dot_ids: set[str] = field(default_factory=set, repr=False)
    _memory_index: dict[str, int] = field(default_factory=dict, repr=False)
    _dots_view: dict[str, Dot] | None = field(default=None, repr=False)

    def _reindex(self) -> None:
        self._dot_ids = {dot.id for dot in self._dots}
        self._memory_index = {memory.id: i for i, memory in enumerate(self._memories)}
        self._dots_view = None

    # ------------------------------------------------------------------
    # Reading
    # ------------------------------------------------------------------

    @property
    def version(self) -> int:
        """Grows by one with every added entry (used to know when to re-pick the desk)."""
        return (
            len(self._dots)
            + len(self._dot_updates)
            + len(self._memories)
            + len(self._stances)
            + len(self._merges)
            + len(self._removals)
        )

    def resolve(self, dot_id: str) -> str:
        """Follow merges: the id a (possibly merged-away) dot now lives under."""
        seen: set[str] = set()
        merged = {m.from_id: m.into_id for m in self._merges}
        while dot_id in merged and dot_id not in seen:
            seen.add(dot_id)
            dot_id = merged[dot_id]
        return dot_id

    def dots(self) -> dict[str, Dot]:
        """Current dots by id, with their updates applied."""
        if self._dots_view is not None:
            return dict(self._dots_view)
        result = {dot.id: dot for dot in self._dots}
        for update in self._dot_updates:
            dot = result[update.dot_id]
            name = update.name or dot.name
            aliases = list(dot.aliases)
            for alias in (*update.add_aliases, dot.name):
                if alias and alias not in aliases and alias != name:
                    aliases.append(alias)
            aliases = [a for a in aliases if a != name]
            result[dot.id] = Dot(
                id=dot.id,
                kind=dot.kind,
                name=name,
                aliases=tuple(aliases),
                note=dot.note if update.note is None else update.note,
                created_turn=dot.created_turn,
            )
        for merge in self._merges:
            old = result.pop(merge.from_id, None)
            target_id = self.resolve(merge.into_id)
            target = result.get(target_id)
            if old is None or target is None:
                continue
            aliases = list(target.aliases)
            for alias in (old.name, *old.aliases):
                if alias and alias not in aliases and alias != target.name:
                    aliases.append(alias)
            result[target_id] = Dot(
                id=target.id,
                kind=target.kind,
                name=target.name,
                aliases=tuple(aliases),
                note=target.note or old.note,
                created_turn=target.created_turn,
            )
        self._dots_view = result
        return dict(result)

    def get_dot(self, dot_id: str) -> Dot | None:
        return self.dots().get(dot_id)

    def has_dot(self, dot_id: str) -> bool:
        return dot_id in self._dot_ids

    @property
    def memories(self) -> tuple[GraphMemory, ...]:
        """Every memory ever filed, oldest first (replaced ones included)."""
        return tuple(self._memories)

    def get_memory(self, memory_id: str) -> GraphMemory | None:
        index = self._memory_index.get(memory_id)
        return None if index is None else self._memories[index]

    def removed_ids(self) -> set[str]:
        """Memories the GM took out."""
        return {r.memory_id for r in self._removals}

    def replaced_ids(self) -> set[str]:
        removed = self.removed_ids()
        return {m.replaces for m in self._memories if m.replaces and m.id not in removed}

    def covered_ids(self) -> set[str]:
        """Memories summed up by a newer one (kept, but off the desk). If the GM
        removes the summary, the memories it covered come back."""
        removed = self.removed_ids()
        return {mid for m in self._memories if m.id not in removed for mid in m.covers}

    def active_memories(self) -> list[GraphMemory]:
        """Memories not replaced, covered or removed (links follow merges)."""
        replaced = self.replaced_ids() | self.covered_ids() | self.removed_ids()
        active = [memory for memory in self._memories if memory.id not in replaced]
        if not self._merges:
            return active
        out: list[GraphMemory] = []
        for memory in active:
            about = tuple(dict.fromkeys(self.resolve(d) for d in memory.about))
            out.append(memory if about == memory.about else replace(memory, about=about))
        return out

    def usage(self, memory_id: str) -> Usage:
        return self._usage.get(memory_id) or Usage()

    def stance_for(self, dot_id: str) -> str:
        for stance in reversed(self._stances):
            if stance.about == dot_id:
                return stance.text
        return ""

    # ------------------------------------------------------------------
    # Relationship ledger
    # ------------------------------------------------------------------

    def relationship(self, dot_id: str, now: int | None = None) -> Relationship | None:
        """Ledger for a character dot, or None when there's nothing between you.

        Score = sum of the ``feels`` changes about that person, each times its
        :func:`reason_weight` at session turn *now* (small, old reasons fade;
        big and recent ones count fully), rounded and clamped to -10..+10.
        Without *now* nothing fades.
        """
        reasons = tuple(
            memory
            for memory in self.active_memories()
            if memory.kind == "feels" and memory.change is not None and dot_id in memory.about
        )
        stance = self.stance_for(dot_id)
        if not reasons and not stance:
            return None
        weights = tuple(reason_weight(memory, now) for memory in reasons)
        total = sum(int(m.change or 0) * w for m, w in zip(reasons, weights, strict=True))
        # Round halves away from zero (+2.5 -> 3, -2.5 -> -3), the same both ways.
        score = clamp_affinity(int(math.copysign(math.floor(abs(total) + 0.5), total)))
        return Relationship(
            dot_id=dot_id, score=score, stance=stance, reasons=reasons, weights=weights
        )

    def relationship_ids(self) -> list[str]:
        """Character dots that have a ledger entry (a reason or a stance)."""
        ids: list[str] = []
        dots = self.dots()
        for memory in self._memories:
            if memory.kind == "feels" and memory.change is not None:
                ids.extend(dot_id for dot_id in memory.about if dot_id not in ids)
        ids.extend(stance.about for stance in self._stances if stance.about not in ids)
        return [dot_id for dot_id in ids if dots.get(dot_id) and dots[dot_id].kind == "character"]

    # ------------------------------------------------------------------
    # Adding (the only way to change the graph)
    # ------------------------------------------------------------------

    def new_id(self, prefix: str) -> str:
        while True:
            candidate = f"{prefix}_{self._next_id}"
            self._next_id += 1
            if not self.has_dot(candidate) and self.get_memory(candidate) is None:
                return candidate

    def add_dot(
        self,
        kind: str,
        name: str,
        *,
        dot_id: str | None = None,
        aliases: tuple[str, ...] | list[str] = (),
        note: str = "",
        turn: int = 0,
    ) -> Dot:
        """Add a dot. Characters and things should pass their engine id as *dot_id*."""
        if kind not in DOT_KINDS:
            raise ValueError(f"Unknown dot kind {kind!r} (expected one of {DOT_KINDS}).")
        cleaned = (name or "").strip()
        if not cleaned:
            raise ValueError("A dot needs a name.")
        resolved = (dot_id or "").strip() or self.new_id(kind)
        if self.has_dot(resolved):
            raise ValueError(f"Dot {resolved!r} already exists.")
        dot = Dot(
            id=resolved,
            kind=kind,
            name=cleaned,
            aliases=tuple(a.strip() for a in aliases if a and a.strip()),
            note=(note or "").strip(),
            created_turn=int(turn),
        )
        self._dots.append(dot)
        self._dot_ids.add(dot.id)
        self._dots_view = None
        return dot

    def update_dot(
        self,
        dot_id: str,
        *,
        turn: int,
        note: str | None = None,
        add_aliases: tuple[str, ...] | list[str] = (),
    ) -> DotUpdate:
        """Give a dot a new note (e.g. an event's grouped summary) or more aliases."""
        if not self.has_dot(dot_id):
            raise ValueError(f"Unknown dot {dot_id!r}.")
        update = DotUpdate(
            dot_id=dot_id,
            turn=int(turn),
            note=None if note is None else note.strip(),
            add_aliases=tuple(a.strip() for a in add_aliases if a and a.strip()),
        )
        self._dot_updates.append(update)
        self._dots_view = None
        return update

    def rename_dot(self, dot_id: str, name: str, *, turn: int) -> DotUpdate:
        """Give a dot a new name (e.g. the GM renamed a character); the old name
        stays as an alias."""
        if not self.has_dot(dot_id):
            raise ValueError(f"Unknown dot {dot_id!r}.")
        cleaned = (name or "").strip()
        if not cleaned:
            raise ValueError("A dot needs a name.")
        update = DotUpdate(dot_id=dot_id, turn=int(turn), name=cleaned)
        self._dot_updates.append(update)
        self._dots_view = None
        return update

    def add_memory(
        self,
        text: str,
        kind: str,
        *,
        about: tuple[str, ...] | list[str],
        turns: tuple[int, ...] | list[int],
        importance: int,
        created_turn: int | None = None,
        told_by: str | None = None,
        change: int | None = None,
        replaces: str | None = None,
        covers: tuple[str, ...] | list[str] = (),
        memory_id: str | None = None,
        zones: tuple[str, ...] | list[str] = (),
    ) -> GraphMemory:
        """File one memory. Importance and change are clamped; links must be known dots.

        *covers* lists older memories this one sums up (consolidation). Only small
        ``did`` / ``saw`` / ``told`` memories (importance under
        ``BIG_REASON_IMPORTANCE``) that are still active can be covered, by a
        memory of one of those kinds; big events and feelings always stay separate.
        """
        if kind not in MEMORY_KINDS:
            raise ValueError(f"Unknown memory kind {kind!r} (expected one of {MEMORY_KINDS}).")
        cleaned = (text or "").strip()
        if not cleaned:
            raise ValueError("A memory needs text.")
        turn_list = tuple(int(t) for t in turns)
        if not turn_list:
            raise ValueError("A memory needs the session turn(s) it came from.")
        about_ids = tuple(dict.fromkeys(self.resolve(str(a)) for a in about))
        unknown = [dot_id for dot_id in about_ids if not self.has_dot(dot_id)]
        if unknown:
            raise ValueError(f"Unknown dot id(s) {unknown!r}.")
        if told_by is not None and not self.has_dot(told_by):
            raise ValueError(f"Unknown dot id {told_by!r} for told_by.")
        if replaces is not None and self.get_memory(replaces) is None:
            raise ValueError(f"Unknown memory {replaces!r} to replace.")
        cover_ids = tuple(dict.fromkeys(str(c) for c in covers))
        if cover_ids:
            if kind not in COVER_KINDS:
                raise ValueError(f"Only {COVER_KINDS} memories can cover others.")
            hidden = self.replaced_ids() | self.covered_ids()
            for cid in cover_ids:
                old = self.get_memory(cid)
                if old is None:
                    raise ValueError(f"Unknown memory {cid!r} to cover.")
                if old.kind not in COVER_KINDS or old.importance >= BIG_REASON_IMPORTANCE:
                    raise ValueError(f"Memory {cid!r} is too important or personal to cover.")
                if cid in hidden:
                    raise ValueError(f"Memory {cid!r} is already covered or replaced.")
        resolved = (memory_id or "").strip() or self.new_id("m")
        if self.get_memory(resolved) is not None:
            raise ValueError(f"Memory {resolved!r} already exists.")
        memory = GraphMemory(
            id=resolved,
            text=cleaned,
            kind=kind,
            about=about_ids,
            turns=turn_list,
            importance=clamp_importance(importance),
            created_turn=max(turn_list) if created_turn is None else int(created_turn),
            told_by=told_by if kind == "told" else None,
            change=clamp_change(change) if (kind == "feels" and change is not None) else None,
            replaces=replaces,
            covers=cover_ids,
            zones=tuple(dict.fromkeys(str(z) for z in zones)),
        )
        self._memory_index[memory.id] = len(self._memories)
        self._memories.append(memory)
        return memory

    def remove_memory(self, memory_id: str, *, turn: int) -> Removal:
        """GM: take a memory out. It stays in the save, hidden everywhere."""
        if self.get_memory(memory_id) is None:
            raise ValueError(f"Unknown memory {memory_id!r}.")
        if memory_id in self.removed_ids():
            raise ValueError(f"Memory {memory_id!r} is already removed.")
        removal = Removal(memory_id=memory_id, turn=int(turn))
        self._removals.append(removal)
        return removal

    def edit_memory(
        self,
        memory_id: str,
        *,
        turn: int,
        text: str | None = None,
        importance: int | None = None,
        change: int | None = None,
    ) -> GraphMemory:
        """GM: correct a memory. The old one is removed and a corrected copy added
        (same kind, links and turns), so the history stays append-only."""
        old = self.get_memory(memory_id)
        if old is None:
            raise ValueError(f"Unknown memory {memory_id!r}.")
        if memory_id in self.removed_ids():
            raise ValueError(f"Memory {memory_id!r} was removed.")
        new_text = old.text if text is None else text
        if not new_text.strip():
            raise ValueError("A memory needs text.")
        self.remove_memory(memory_id, turn=turn)
        try:
            return self.add_memory(
                new_text,
                old.kind,
                about=old.about,
                turns=old.turns,
                importance=old.importance if importance is None else importance,
                created_turn=old.created_turn,
                told_by=old.told_by,
                change=old.change if change is None else change,
                replaces=old.replaces,
                covers=old.covers,
                zones=old.zones,
            )
        except ValueError:
            self._removals.pop()
            raise

    def set_stance(self, dot_id: str, text: str, *, turn: int) -> Stance:
        """Set the stance toward a person (replaces the old one; the old one is kept)."""
        if not self.has_dot(dot_id):
            raise ValueError(f"Unknown dot {dot_id!r}.")
        stance = Stance(about=dot_id, text=(text or "").strip(), turn=int(turn))
        self._stances.append(stance)
        return stance

    def merge_dots(self, from_id: str, into_id: str, *, turn: int) -> Merge:
        """Record that two place/thing/event dots are the same. Characters never merge."""
        current = self.dots()
        source = current.get(from_id)
        target = current.get(self.resolve(into_id))
        if source is None or target is None:
            raise ValueError(f"Can't merge {from_id!r} into {into_id!r}: unknown dot.")
        if source.id == target.id:
            raise ValueError("Can't merge a dot into itself.")
        if source.kind == "character" or target.kind == "character":
            raise ValueError("Characters can't be merged (they use engine ids).")
        if source.kind != target.kind:
            raise ValueError(f"Can't merge a {source.kind} into a {target.kind}.")
        merge = Merge(from_id=source.id, into_id=target.id, turn=int(turn))
        self._merges.append(merge)
        self._dots_view = None
        return merge

    def mark_used(self, memory_id: str, turn: int, *, relevant: bool) -> None:
        """Record that the desk picked this memory (relevant = picked for the here and now)."""
        usage = self._usage.setdefault(memory_id, Usage())
        usage.last_used_turn = int(turn)
        if relevant:
            usage.times_used += 1

    def mark_looked_up(self, memory_id: str, turn: int) -> None:
        """Record that a lookup put this memory on the desk. Only the newest
        lookup counts (the boost is never stacked); importance is unchanged."""
        usage = self._usage.setdefault(memory_id, Usage())
        usage.looked_up_turn = int(turn)

    # ------------------------------------------------------------------
    # Save / load
    # ------------------------------------------------------------------

    def export_state(self) -> dict[str, Any]:
        return {
            "next_id": self._next_id,
            "dots": [_dot_to_dict(dot) for dot in self._dots],
            "dot_updates": [_update_to_dict(u) for u in self._dot_updates],
            "memories": [_memory_to_dict(m) for m in self._memories],
            "stances": [{"about": s.about, "text": s.text, "turn": s.turn} for s in self._stances],
            "merges": [
                {"from": m.from_id, "into": m.into_id, "turn": m.turn} for m in self._merges
            ],
            "removed": [{"memory": r.memory_id, "turn": r.turn} for r in self._removals],
            "usage": {memory_id: _usage_to_dict(u) for memory_id, u in sorted(self._usage.items())},
        }

    @classmethod
    def from_state(cls, data: dict[str, Any] | None) -> Graph:
        data = data or {}
        graph = cls()
        graph._dots = [_dot_from_dict(item) for item in data.get("dots") or []]
        graph._dot_updates = [_update_from_dict(item) for item in data.get("dot_updates") or []]
        graph._memories = [_memory_from_dict(item) for item in data.get("memories") or []]
        graph._merges = [
            Merge(from_id=str(m["from"]), into_id=str(m["into"]), turn=int(m.get("turn") or 0))
            for m in data.get("merges") or []
        ]
        graph._removals = [
            Removal(memory_id=str(r["memory"]), turn=int(r.get("turn") or 0))
            for r in data.get("removed") or []
        ]
        graph._stances = [
            Stance(about=str(s["about"]), text=str(s.get("text") or ""), turn=int(s["turn"]))
            for s in data.get("stances") or []
        ]
        graph._usage = {
            str(memory_id): Usage(
                last_used_turn=int(u.get("last_used_turn") or 0),
                times_used=int(u.get("times_used") or 0),
                looked_up_turn=(
                    int(u["looked_up_turn"]) if u.get("looked_up_turn") is not None else None
                ),
            )
            for memory_id, u in (data.get("usage") or {}).items()
        }
        graph._next_id = int(data.get("next_id") or 1)
        graph._reindex()
        return graph


def _dot_to_dict(dot: Dot) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": dot.id,
        "kind": dot.kind,
        "name": dot.name,
        "created_turn": dot.created_turn,
    }
    if dot.aliases:
        data["aliases"] = list(dot.aliases)
    if dot.note:
        data["note"] = dot.note
    return data


def _dot_from_dict(data: dict[str, Any]) -> Dot:
    return Dot(
        id=str(data["id"]),
        kind=str(data["kind"]),
        name=str(data["name"]),
        aliases=tuple(str(a) for a in data.get("aliases") or ()),
        note=str(data.get("note") or ""),
        created_turn=int(data.get("created_turn") or 0),
    )


def _update_to_dict(update: DotUpdate) -> dict[str, Any]:
    data: dict[str, Any] = {"dot_id": update.dot_id, "turn": update.turn}
    if update.note is not None:
        data["note"] = update.note
    if update.add_aliases:
        data["add_aliases"] = list(update.add_aliases)
    if update.name:
        data["name"] = update.name
    return data


def _update_from_dict(data: dict[str, Any]) -> DotUpdate:
    note = data.get("note")
    return DotUpdate(
        dot_id=str(data["dot_id"]),
        turn=int(data["turn"]),
        note=None if note is None else str(note),
        add_aliases=tuple(str(a) for a in data.get("add_aliases") or ()),
        name=str(data["name"]) if data.get("name") else None,
    )


def _memory_to_dict(memory: GraphMemory) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": memory.id,
        "text": memory.text,
        "kind": memory.kind,
        "about": list(memory.about),
        "turns": list(memory.turns),
        "importance": memory.importance,
        "created_turn": memory.created_turn,
    }
    if memory.told_by is not None:
        data["told_by"] = memory.told_by
    if memory.change is not None:
        data["change"] = memory.change
    if memory.replaces is not None:
        data["replaces"] = memory.replaces
    if memory.covers:
        data["covers"] = list(memory.covers)
    if memory.zones:
        data["zones"] = list(memory.zones)
    return data


def _memory_from_dict(data: dict[str, Any]) -> GraphMemory:
    change = data.get("change")
    told_by = data.get("told_by")
    replaces = data.get("replaces")
    return GraphMemory(
        id=str(data["id"]),
        text=str(data["text"]),
        kind=str(data["kind"]),
        about=tuple(str(a) for a in data.get("about") or ()),
        turns=tuple(int(t) for t in data.get("turns") or ()),
        importance=clamp_importance(int(data.get("importance") or IMPORTANCE_MIN)),
        created_turn=int(data.get("created_turn") or 0),
        told_by=None if told_by is None else str(told_by),
        change=None if change is None else clamp_change(int(change)),
        replaces=None if replaces is None else str(replaces),
        covers=tuple(str(c) for c in data.get("covers") or ()),
        zones=tuple(str(z) for z in data.get("zones") or ()),
    )


def _usage_to_dict(usage: Usage) -> dict[str, int]:
    data = {"last_used_turn": usage.last_used_turn, "times_used": usage.times_used}
    if usage.looked_up_turn is not None:
        data["looked_up_turn"] = usage.looked_up_turn
    return data
