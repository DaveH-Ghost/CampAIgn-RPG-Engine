from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from campaign_rpg_engine.speech import SpeechLine

StepKind = Literal["move", "look", "speak", "interact", "emote", "verb", "listen"]


@dataclass
class TurnStep:
    """One sub-step inside a compound agent turn (V0.2.5 ingestion hook)."""

    kind: StepKind
    reasoning: str
    target: str | None
    content: str | None
    result: str
    passive_result: str = ""
    passive_witness_exclude_agent_ids: tuple[str, ...] = ()
    fact: bool = False
    """Passive line is an engine fact (see ``ActionOutcome.fact``)."""
    about: tuple[str, ...] = ()
    """Agent ids the passive line is about."""
    nothing_happened: bool = False
    """The action failed or found nothing (see ``ActionOutcome.nothing_happened``)."""
    speech: SpeechLine | None = None
    """For a speak step that was heard: who it was said to and its tone (used to
    decide who hears the words when the turn is committed). For a listen step:
    the line heard on starting to listen. Not saved with memory."""


@dataclass
class TurnRecord:
    """
    A record of one compound agent turn in the agent's history.

    One TurnRecord per agent turn (move + optional look + optional turn action).
    """

    turn_number: int
    steps: list[TurnStep]
    result: str
    reasoning: str
