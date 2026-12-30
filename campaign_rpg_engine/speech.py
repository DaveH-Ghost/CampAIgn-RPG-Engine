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
    'Add "to", or use "shout" to speak to everyone here.'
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

    def actor_text(self) -> str:
        if self.shout:
            return f'You shouted{self.tags}: "{self.text}"'
        return f'You said to {join_names(self.to_names)}{self.tags}: "{self.text}"'

    def heard_text(self, observer_id: str) -> str:
        """What a hearer gets (a target sees "you")."""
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
    if say and not resolve_speech_targets(agent, area, getattr(turn, "to", None)):
        return SAY_NEEDS_TARGET_NOTE
    return None


@dataclass
class SpeechState:
    """Who is talking (said something with say on their latest turn) and who listens."""

    talking: dict[str, SpeechLine] = field(default_factory=dict)
    listening: dict[str, str] = field(default_factory=dict)
    """listener id -> speaker id, until the listener's next turn."""

    def start_turn(self, agent_id: str) -> None:
        """A new turn ends the agent's listening and their 'is talking' state."""
        self.listening.pop(agent_id, None)
        self.talking.pop(agent_id, None)

    def forget_agent(self, agent_id: str) -> None:
        self.start_turn(agent_id)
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

    def listeners_for(self, line: SpeechLine) -> set[str]:
        """Who listens to the speaker or to one of the people spoken to."""
        heard = {line.speaker_id, *line.to_ids}
        return {listener for listener, speaker in self.listening.items() if speaker in heard}

    def to_dict(self) -> dict[str, Any]:
        return {
            "talking": {aid: line.to_dict() for aid, line in self.talking.items()},
            "listening": dict(self.listening),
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
        )
