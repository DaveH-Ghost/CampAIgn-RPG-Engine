"""
speech.py

Say, shout and listen (2.0 dev, Chronicle prerequisite).

* **say** is spoken *to* people (``to``: one or more agent ids or names in the
  same area). Only they hear the words, plus anyone listening to the speaker
  or to one of them. Others in the area who can see the speaker get
  "<A> is talking to <B>." (no words).
* **shout** is heard by everyone active in the area.
* One speech per turn: say or shout, never both.
* **tone** (up to two words from :data:`TONE_WORDS`) travels with the line;
  every hearer sees it and takes it as true. (A positive / neutral /
  negative ``feel`` was tried and dropped, Dec 30 2026: it only repeated the
  tone, contradicted it, or said neutral.)
* **listen** is a normal turn action aimed at someone who is talking (said
  something with say on their latest turn). The listener gets that person's
  last line now, and everything they say or hear with say until the
  listener's own next turn.

Who hears what is worked out when the turn is committed
(:func:`campaign_rpg_engine.observations.broadcast_actor_turn`), using the
session's :class:`SpeechState`.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area

TONE_WORDS: tuple[str, ...] = (
    "friendly",
    "teasing",
    "sarcastic",
    "angry",
    "worried",
    "sad",
    "happy",
    "excited",
    "flirty",
    "apologetic",
    "grateful",
    "curious",
    "nervous",
    "serious",
    "insulting",
    "praising",
)
MAX_TONE_WORDS = 2

# Witness kind for the "<A> is talking to <B>." line bystanders get. A memory
# module can leave it out (it says a conversation happened, not what was said).
TALKING_WITNESS_KIND = "talking"

SAY_NEEDS_TARGET_NOTE = (
    'Your "say" had no "to" (who you are talking to, from the people here). '
    'Add "to" ("everyone" if the whole room should hear).'
)
SAY_AND_SHOUT_NOTE = 'Your reply had both "say" and "shout"; use only one of them per turn.'


def clean_tone(values: Any) -> tuple[str, ...]:
    """Keep up to two known tone words (lowercase, no repeats); drop anything else."""
    if values is None:
        return ()
    if isinstance(values, str):
        values = [values]
    out: list[str] = []
    for value in values if isinstance(values, Iterable) else ():
        word = str(value).strip().lower()
        if word in TONE_WORDS and word not in out:
            out.append(word)
        if len(out) >= MAX_TONE_WORDS:
            break
    return tuple(out)


def tag_text(tone: Sequence[str]) -> str:
    """`` (teasing, sarcastic)``; empty for a line with no tone."""
    return f" ({', '.join(tone)})" if tone else ""


def join_names(names: Sequence[str]) -> str:
    """``A``, ``A and B``, ``A, B and C``."""
    names = [n for n in names if n]
    if not names:
        return ""
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


EVERYONE_TARGET = "everyone"
"""Emote target or say "to" meaning the whole area (Dave, Dec 31)."""


def is_everyone_target(target: str | None) -> bool:
    return (target or "").strip().lower() == EVERYONE_TARGET


@dataclass(frozen=True)
class SpeechLine:
    """One line of speech: a say to people, or a shout."""

    speaker_id: str
    speaker_name: str
    text: str
    shout: bool = False
    to_ids: tuple[str, ...] = ()
    to_names: tuple[str, ...] = ()
    tone: tuple[str, ...] = ()

    @property
    def tags(self) -> str:
        return tag_text(self.tone)

    @property
    def to_everyone(self) -> bool:
        """A say to "everyone": heard like a shout, worded as a say."""
        return self.shout and self.to_names == (EVERYONE_TARGET,)

    def actor_text(self) -> str:
        if self.to_everyone:
            return f'You said to everyone{self.tags}: "{self.text}"'
        if self.shout:
            return f'You shouted{self.tags}: "{self.text}"'
        return f'You said to {join_names(self.to_names)}{self.tags}: "{self.text}"'

    def heard_text(self, observer_id: str) -> str:
        """What a hearer gets (a target sees "you")."""
        if self.to_everyone:
            return f'{self.speaker_name} says to everyone{self.tags}: "{self.text}"'
        if self.shout:
            return f'{self.speaker_name} shouts{self.tags}: "{self.text}"'
        if observer_id in self.to_ids:
            others = [n for i, n in zip(self.to_ids, self.to_names) if i != observer_id]
            to = join_names(["you", *others])
        else:
            to = join_names(self.to_names)
        return f'{self.speaker_name} says to {to}{self.tags}: "{self.text}"'

    def talking_text(self, observer_id: str) -> str:
        """What a bystander sees: who is talking to whom, not the words."""
        names = ["you" if i == observer_id else n for i, n in zip(self.to_ids, self.to_names)]
        return f"{self.speaker_name} is talking to {join_names(names)}."

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "speaker_id": self.speaker_id,
            "speaker_name": self.speaker_name,
            "text": self.text,
        }
        if self.shout:
            data["shout"] = True
        if self.to_ids:
            data["to_ids"] = list(self.to_ids)
            data["to_names"] = list(self.to_names)
        if self.tone:
            data["tone"] = list(self.tone)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SpeechLine:
        return cls(
            speaker_id=str(data.get("speaker_id", "")),
            speaker_name=str(data.get("speaker_name", "")),
            text=str(data.get("text", "")),
            shout=bool(data.get("shout", False)),
            to_ids=tuple(str(x) for x in data.get("to_ids") or ()),
            to_names=tuple(str(x) for x in data.get("to_names") or ()),
            tone=clean_tone(data.get("tone")),
        )


def says_to_everyone(to: Sequence[str] | None) -> bool:
    """True when *to* is just "everyone": the whole area hears. Names listed with
    it win (Dave, Jan 1): ``["Rurik", "everyone"]`` is said to Rurik, since
    naming someone means you're talking to them ("everyone" is then ignored)."""
    names = [str(name) for name in (to or ()) if str(name).strip()]
    return bool(names) and all(is_everyone_target(name) for name in names)


def resolve_speech_targets(agent: Agent, area: Area, to: Sequence[str] | None) -> list[Agent]:
    """Agents in *area* named by *to* (ids first, then names, case ignored).

    The speaker and unknown names are dropped; order is kept, no repeats.
    """
    if not to:
        return []
    others = [a for a in area.agents if a.id != agent.id]
    by_id = {a.id: a for a in others}
    by_name = {a.name.strip().lower(): a for a in others}
    found: list[Agent] = []
    for raw in to:
        key = str(raw or "").strip()
        if not key:
            continue
        target = by_id.get(key) or by_name.get(key.lower())
        if target is not None and target not in found:
            found.append(target)
    return found


def speech_problem(agent: Agent, area: Area, turn: Any) -> str | None:
    """The retry note for a turn whose speech can't work, else None.

    Two cases: say together with shout, and a say with nobody here in ``to``.
    """
    say = str(getattr(turn, "say", None) or "").strip()
    shout = str(getattr(turn, "shout", None) or "").strip()
    if say and shout:
        return SAY_AND_SHOUT_NOTE
    to = getattr(turn, "to", None)
    if say and not says_to_everyone(to) and not resolve_speech_targets(agent, area, to):
        return SAY_NEEDS_TARGET_NOTE
    return None


ATTENTION_ROUNDS = 3
"""Rounds attention lasts after two people last said something to each other."""

GROUP_ATTENTION_ROUNDS = 1
"""Rounds the people a line was said to stay linked to each other (Dave, Dec 31:
a waitress's "Last orders!" to two tables shouldn't join them for long)."""


def _pair(a: str, b: str) -> str:
    return "|".join(sorted((a, b)))


@dataclass
class SpeechState:
    """Who is talking (said something with say on their latest turn), who listens,
    and who has attention on whom.

    **Attention** (Dave, Dec 30): say/listen are about attention, not secrets.
    When A says something to B, A and B have attention on each other (both
    ways) for :data:`ATTENTION_ROUNDS` rounds, refreshed whenever either says
    something to the other. While they do, each hears *everything* the other
    says, to anyone, so a name forgotten in ``to`` doesn't drop someone out of
    a conversation they're in. It's hidden from prompts; it only decides who
    hears what. Listening stays a short look-in until the listener's next turn.
    """

    talking: dict[str, SpeechLine] = field(default_factory=dict)
    listening: dict[str, str] = field(default_factory=dict)
    """listener id -> speaker id, until the listener's next turn."""
    attention: dict[str, int] = field(default_factory=dict)
    group_attention: dict[str, int] = field(default_factory=dict)
    """Links between people a line was said to together: "idA|idB" -> round,
    lasting :data:`GROUP_ATTENTION_ROUNDS`."""
    """"idA|idB" (sorted) -> the round they last said something to each other."""
    round: int = 1
    """The current round (the session sets it from the world clock each turn)."""

    def refresh_attention(self, speaker_id: str, to_ids: Iterable[str]) -> None:
        """*speaker_id* said something to *to_ids*: attention both ways, from now.

        A line said to several people also links them to each other: they're in
        the same conversation, so a later line one of them says to the speaker
        alone still reaches the others. One-to-one lines link nobody else, so a
        barkeep serving people one at a time doesn't become a hub.
        """
        group = [other for other in dict.fromkeys(to_ids) if other != speaker_id]
        for i, other in enumerate(group):
            self.attention[_pair(speaker_id, other)] = self.round
            for third in group[i + 1 :]:
                self.group_attention[_pair(other, third)] = self.round
        for store, rounds in (
            (self.attention, ATTENTION_ROUNDS),
            (self.group_attention, GROUP_ATTENTION_ROUNDS),
        ):
            for key, last in list(store.items()):
                if self.round - last > rounds:
                    del store[key]

    def has_attention(self, a: str, b: str) -> bool:
        key = _pair(a, b)
        last = self.attention.get(key)
        if last is not None and self.round - last <= ATTENTION_ROUNDS:
            return True
        last = self.group_attention.get(key)
        return last is not None and self.round - last <= GROUP_ATTENTION_ROUNDS

    def attentive_to(self, speaker_id: str) -> set[str]:
        """Everyone with attention on *speaker_id* right now."""
        out: set[str] = set()
        for key in [*self.attention, *self.group_attention]:
            a, _, b = key.partition("|")
            if speaker_id in (a, b):
                other = b if a == speaker_id else a
                if self.has_attention(speaker_id, other):
                    out.add(other)
        return out

    def start_turn(self, agent_id: str) -> None:
        """A new turn ends the agent's listening and their 'is talking' state."""
        self.listening.pop(agent_id, None)
        self.talking.pop(agent_id, None)

    def forget_agent(self, agent_id: str) -> None:
        self.start_turn(agent_id)
        for store in (self.attention, self.group_attention):
            for key in [k for k in store if agent_id in k.split("|")]:
                del store[key]
        for listener, speaker in list(self.listening.items()):
            if speaker == agent_id:
                del self.listening[listener]

    def listenable_ids(self, agent: Agent, area: Area) -> list[str]:
        """Active people in *area* who are talking right now.

        Includes someone talking to *agent*: listening to them also brings what
        others say to them (Dave, Dec 30).
        """
        return [
            other.id
            for other in area.agents
            if other.id != agent.id and not other.inactive and other.id in self.talking
        ]

    def listen_hints_for(self, agent: Agent, area: Area) -> dict[str, str]:
        """For passive vision: talking person's id -> "talking to <names>"."""
        hints: dict[str, str] = {}
        for other_id in self.listenable_ids(agent, area):
            line = self.talking[other_id]
            names = ["you" if i == agent.id else n for i, n in zip(line.to_ids, line.to_names)]
            hints[other_id] = f"talking to {join_names(names)}"
        return hints

    def emote_audience(self, actor_id: str, target: str | list[str] | None) -> set[str]:
        """Who sees an emote (Dave, Dec 31): its targets (one id or a list, Jan 1),
        anyone listening to *actor_id*, and anyone with attention on them (aimed
        at someone: only those also linked to a target, like a say). Target
        "everyone": the caller shows it to the whole area instead."""
        raw = [target] if isinstance(target, str) else list(target or [])
        aimed = [t.strip() for t in raw if t and t.strip()]
        out = self.in_conversation(actor_id, aimed) if aimed else self.attentive_to(actor_id)
        out |= {listener for listener, speaker in self.listening.items() if speaker == actor_id}
        out.update(aimed)
        return out - {actor_id}

    def in_conversation(self, speaker_id: str, to_ids: Iterable[str]) -> set[str]:
        """People with attention on *speaker_id* and on at least one of *to_ids*
        (Dave, Dec 31): a line follows its listeners' conversation. A waitress's
        "Can I take your order?" to table 2 doesn't reach table 1, who are linked
        to her but to nobody at table 2; a name forgotten inside a group is still
        caught (the group line linked them)."""
        to_set = set(to_ids)
        return {
            other
            for other in self.attentive_to(speaker_id)
            if other in to_set or any(self.has_attention(other, t) for t in to_set)
        }

    def listeners_for(self, line: SpeechLine) -> set[str]:
        """Who hears a say besides the people it's said to: anyone listening to
        the speaker or to one of them, and anyone in the conversation
        (:meth:`in_conversation`)."""
        heard = {line.speaker_id, *line.to_ids}
        out = {listener for listener, speaker in self.listening.items() if speaker in heard}
        return (out | self.in_conversation(line.speaker_id, line.to_ids)) - {line.speaker_id}

    def to_dict(self) -> dict[str, Any]:
        return {
            "talking": {aid: line.to_dict() for aid, line in self.talking.items()},
            "listening": dict(self.listening),
            "attention": dict(self.attention),
            "group_attention": dict(self.group_attention),
            "round": self.round,
        }

    @classmethod
    def from_dict(cls, data: Any) -> SpeechState:
        if not isinstance(data, dict):
            return cls()
        talking_raw = data.get("talking") or {}
        listening_raw = data.get("listening") or {}
        return cls(
            talking={
                str(aid): SpeechLine.from_dict(line)
                for aid, line in talking_raw.items()
                if isinstance(line, dict)
            },
            listening={str(k): str(v) for k, v in listening_raw.items()},
            attention={str(k): int(v) for k, v in (data.get("attention") or {}).items()},
            group_attention={
                str(k): int(v) for k, v in (data.get("group_attention") or {}).items()
            },
            round=int(data.get("round", 1) or 1),
        )
