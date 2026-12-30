"""World clock: game time that moves forward one step per round.

Always a 24-hour day. The clock counts seconds since Day 1, 00:00.

**Rounds (the repeat rule).** The engine has no turn order of its own, so a round
ends when an agent that already acted this round acts again. With five agents
taking turns, turn six starts round two (the same as an initiative order
wrapping); if the GM only runs two agents, a round is two turns, so the clock
never gets stuck. Inactive agents never act, so they never hold a round open.

When a round ends the clock moves forward by ``seconds_per_round`` and the
session emits a ``round_ended`` event (``round``: the round that ended,
``clock_seconds``: the time after the step).

The clock is off by default (existing games keep their prompts unchanged).
When it's on, every agent sees the time in its current situation lines, for
example "It is Day 2, 9:40 AM (morning)."
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

SECONDS_PER_DAY = 24 * 60 * 60
DEFAULT_START_SECONDS = 8 * 60 * 60  # Day 1, 8:00 AM
DEFAULT_SECONDS_PER_ROUND = 5 * 60
MAX_SECONDS_PER_ROUND = SECONDS_PER_DAY

ROUND_ENDED_EVENT = "round_ended"


def part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 17:
        return "afternoon"
    if 17 <= hour < 21:
        return "evening"
    return "night"


def format_clock(seconds: int) -> str:
    """``Day 2, 9:40 AM (morning)`` for *seconds* since Day 1, 00:00."""
    seconds = max(0, int(seconds))
    day = seconds // SECONDS_PER_DAY + 1
    in_day = seconds % SECONDS_PER_DAY
    hour, minute = in_day // 3600, (in_day % 3600) // 60
    shown_hour = hour % 12 or 12
    suffix = "AM" if hour < 12 else "PM"
    return f"Day {day}, {shown_hour}:{minute:02d} {suffix} ({part_of_day(hour)})"


def clock_seconds(day: int, hour: int, minute: int = 0) -> int:
    """Seconds since Day 1, 00:00 for a day number (1 = first day) and time."""
    if day < 1:
        raise ValueError("day must be 1 or more")
    if not 0 <= hour <= 23:
        raise ValueError("hour must be 0-23")
    if not 0 <= minute <= 59:
        raise ValueError("minute must be 0-59")
    return (day - 1) * SECONDS_PER_DAY + hour * 3600 + minute * 60


@dataclass
class WorldClock:
    enabled: bool = False
    seconds: int = DEFAULT_START_SECONDS
    seconds_per_round: int = DEFAULT_SECONDS_PER_ROUND
    round: int = 1
    acted_this_round: list[str] = field(default_factory=list)

    # -- time ---------------------------------------------------------------

    def text(self) -> str:
        return format_clock(self.seconds)

    def seconds_for_turn(self, agent_id: str) -> int:
        """The time *agent_id*'s next turn happens at (a new round if it already acted)."""
        if agent_id in self.acted_this_round:
            return self.seconds + self.seconds_per_round
        return self.seconds

    def text_for_turn(self, agent_id: str) -> str:
        return format_clock(self.seconds_for_turn(agent_id))

    # -- rounds -------------------------------------------------------------

    def note_turn(self, agent_id: str) -> int | None:
        """Count *agent_id*'s turn; return the round that just ended, if one did."""
        ended: int | None = None
        if agent_id in self.acted_this_round:
            ended = self.round
            self.round += 1
            self.acted_this_round = []
            if self.enabled:
                self.seconds += self.seconds_per_round
        self.acted_this_round.append(agent_id)
        return ended

    def forget_agent(self, agent_id: str) -> None:
        if agent_id in self.acted_this_round:
            self.acted_this_round.remove(agent_id)

    # -- GM controls ----------------------------------------------------------

    def set_time(self, day: int, hour: int, minute: int = 0) -> None:
        self.seconds = clock_seconds(day, hour, minute)

    def skip(self, seconds: int) -> None:
        if seconds < 0:
            raise ValueError("can only skip forward")
        self.seconds += int(seconds)

    def set_seconds_per_round(self, seconds: int) -> None:
        seconds = int(seconds)
        if not 1 <= seconds <= MAX_SECONDS_PER_ROUND:
            raise ValueError("time per round must be between 1 second and 24 hours")
        self.seconds_per_round = seconds

    # -- save -----------------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "seconds": self.seconds,
            "seconds_per_round": self.seconds_per_round,
            "round": self.round,
            "acted_this_round": list(self.acted_this_round),
        }

    def to_public_dict(self) -> dict[str, Any]:
        data = self.to_dict()
        data["text"] = self.text()
        return data

    @classmethod
    def from_dict(cls, data: Any) -> WorldClock:
        if not isinstance(data, dict):
            return cls()
        clock = cls()
        clock.enabled = bool(data.get("enabled", False))
        try:
            clock.seconds = max(0, int(data.get("seconds", clock.seconds)))
            per_round = int(data.get("seconds_per_round", clock.seconds_per_round))
            clock.seconds_per_round = min(max(1, per_round), MAX_SECONDS_PER_ROUND)
            clock.round = max(1, int(data.get("round", 1)))
        except (TypeError, ValueError):
            return cls()
        acted = data.get("acted_this_round") or []
        clock.acted_this_round = [str(a) for a in acted if isinstance(a, str)]
        return clock


def world_clock_situation_line(session: Any, agent: Any, _area: Any) -> str | None:
    """Current-situation line with the time of this agent's turn, when the clock is on."""
    clock: WorldClock | None = getattr(session, "world_clock", None)
    if clock is None or not clock.enabled:
        return None
    return f"It is {clock.text_for_turn(agent.id)}."
