"""Protocol and shared types for memory modules."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from campaign_rpg_engine.turn_record import TurnRecord

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area


@dataclass(frozen=True)
class WitnessedEvent:
    """Something the observer saw another agent do (from passive_result at commit time)."""

    session_turn: int
    actor_id: str
    actor_name: str
    text: str
    actor_position: tuple[int, int]
    """True when the engine or a plugin states this certainly happened (an engine fact)."""
    fact: bool = False
    """Agent ids this event is about (optional; empty when not given)."""
    about: tuple[str, ...] = ()
    """Turn step kind it came from ("speak", "move", "interact", ...); empty for
    area events and when unknown."""
    kind: str = ""
    """False in relative coordinate mode: memory shows no "(Name at (x, y))" after the
    line, since characters there never see grid numbers."""
    show_position: bool = True


@dataclass(frozen=True)
class MemoryStamp:
    """When something was recorded: the world clock's round, and its game time
    (seconds since Day 1, 00:00) when the clock is on, else ``None``."""

    round: int | None = None
    clock_seconds: int | None = None


@dataclass(frozen=True)
class MemoryRecordContext:
    agent_id: str
    turn_number: int
    agent_name: str = ""
    """Other agents in the same area at record time: (id, name)."""
    nearby_agents: tuple[tuple[str, str], ...] = ()
    """Owner personality text for consolidation prompts."""
    personality: str = ""
    """Owner passive (non-detailed) description — labeled “appearance” in consolidation prompts."""
    appearance: str = ""
    """Other agents in the area: (name, passive_description)."""
    other_agents: tuple[tuple[str, str], ...] = ()
    """Session turn of this own turn (same numbering as ``WitnessedEvent.session_turn``).

    ``None`` when the caller doesn't know it (direct ``Memory.record_turn`` calls)."""
    session_turn: int | None = None
    """Zones the owner is in at record time (``campaign_rpg_engine.zones``)."""
    zones: tuple[str, ...] = ()
    """Round and game time of the turn (``None`` when the caller doesn't know)."""
    stamp: MemoryStamp | None = None
    """Id of the area the owner is in (``None`` when unknown)."""
    area_id: str | None = None


@dataclass(frozen=True)
class MemoryObserveContext:
    observer_id: str
    """Zones the observer is in when it happens (``campaign_rpg_engine.zones``)."""
    zones: tuple[str, ...] = ()
    """Zones the actor is in (empty for area events)."""
    actor_zones: tuple[str, ...] = ()
    """Tags in the area where it happened (area, objects, agents), sorted."""
    nearby_tags: tuple[str, ...] = ()
    """Round and game time when it happened (``None`` when the caller doesn't know)."""
    stamp: MemoryStamp | None = None
    """Id of the area the observer is in (``None`` when unknown)."""
    area_id: str | None = None


@dataclass(frozen=True)
class MemoryRenderContext:
    agent: Agent
    area: Area


class MemoryModule(Protocol):
    """Prompt memory for one agent. Look knowledge stays on Memory facade."""

    module_id: str

    def record_turn(self, record: TurnRecord, ctx: MemoryRecordContext) -> None:
        """Ingest the observer's own committed turn."""

    def record_observation(self, event: WitnessedEvent, ctx: MemoryObserveContext) -> None:
        """Ingest another agent's observable action this observer witnessed."""

    def render(self, ctx: MemoryRenderContext) -> str:
        """Body text for the Memory: prompt section (no header)."""

    @property
    def total_turns(self) -> int:
        """Monotonic count of this agent's own turns (for TurnRecord numbering)."""

    @property
    def stored_turns(self) -> list[TurnRecord]:
        """
        Own turns kept verbatim in the prompt detail buffer.

        Meaning is module-specific: full retained window (``recent_turns``),
        salience-selected storage (``salient_turns``), or post-consolidation
        detail only (``rolling_summary`` — see that module's ``summary`` property
        for consolidated history).
        """

    def export_state(self) -> dict[str, Any]:
        """Serialize config and runtime buffers for session save/load."""

    def restore_state(self, data: dict[str, Any]) -> None:
        """Restore config and runtime buffers from :meth:`export_state`."""


@runtime_checkable
class TurnGatedMemoryModule(Protocol):
    """Memory module that may block turn start until async work completes."""

    def ensure_ready_for_turn(self) -> None:
        """Block until the module is ready to record another own turn."""
