"""Area-wide narrator/GM events visible to all agents in an area."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# WitnessedEvent pseudo-actor for memory ingest (not a real agent).
AREA_EVENT_ACTOR_ID = "__area__"
AREA_EVENT_ACTOR_NAME = "Environment"

DEFAULT_MAX_RECENT_AREA_EVENTS = 5


@dataclass(frozen=True)
class AreaEventRecord:
    """One room-wide event stored on the area and shown in passive vision."""

    session_turn: int
    text: str
    """True when the engine or a plugin states this certainly happened (an engine fact)."""
    fact: bool = False
    """Agent ids this event is about (optional)."""
    about: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Save/snapshot form; ``fact`` and ``about`` appear only when set."""
        data: dict[str, Any] = {"session_turn": self.session_turn, "text": self.text}
        if self.fact:
            data["fact"] = True
        if self.about:
            data["about"] = list(self.about)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AreaEventRecord:
        return cls(
            session_turn=int(data["session_turn"]),
            text=data["text"],
            fact=bool(data.get("fact", False)),
            about=tuple(str(item) for item in data.get("about") or ()),
        )


def parse_area_event_arg(arg: str) -> str:
    """Parse ``emit-event`` CLI argument (quoted or plain text)."""
    text = arg.strip()
    if not text:
        return ""
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        return text[1:-1].strip()
    return text
