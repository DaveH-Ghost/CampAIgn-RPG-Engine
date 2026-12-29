"""Affinity 3 notebook: the raw, append-only log of what a character did and saw.

Every entry is stamped with the session turn it happened on. Entries are never
edited or removed; undo works by restoring an earlier ``export_state`` copy.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any, Literal

from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID
from campaign_rpg_engine.memory_modules.base import WitnessedEvent
from campaign_rpg_engine.memory_modules.serialization import (
    deserialize_turn_record,
    deserialize_witnessed_event,
    serialize_turn_record,
    serialize_witnessed_event,
)
from campaign_rpg_engine.turn_record import TurnRecord

EntrySource = Literal["own_turn", "witnessed", "area_event"]
ENTRY_SOURCES: tuple[str, ...] = ("own_turn", "witnessed", "area_event")


@dataclass(frozen=True)
class NotebookEntry:
    """One notebook line: an own turn, a witnessed action or an area event."""

    index: int
    """Position in the notebook (0, 1, 2, ...)."""
    session_turn: int
    source: EntrySource
    record: TurnRecord | None = None
    """The own turn (``source == "own_turn"``)."""
    event: WitnessedEvent | None = None
    """The witnessed action or area event (other sources)."""
    zones: tuple[str, ...] = ()
    """Zones the owner was in at the time (``campaign_rpg_engine.zones``)."""
    actor_zones: tuple[str, ...] = ()
    """Zones the actor of a witnessed line was in (empty otherwise)."""

    @property
    def fact(self) -> bool:
        """True when the engine marked this as certainly happened."""
        if self.event is not None:
            return self.event.fact
        if self.record is not None:
            return any(step.fact for step in self.record.steps)
        return False

    @property
    def about(self) -> tuple[str, ...]:
        """Agent ids this entry is about (from the engine's ``about`` marks)."""
        if self.event is not None:
            return self.event.about
        ids: list[str] = []
        for step in self.record.steps if self.record is not None else ():
            for agent_id in step.about:
                if agent_id not in ids:
                    ids.append(agent_id)
        return tuple(ids)

    @property
    def text(self) -> str:
        if self.event is not None:
            return self.event.text
        return self.record.result if self.record is not None else ""


class Notebook:
    """Append-only list of :class:`NotebookEntry`. There is no edit or delete."""

    def __init__(self) -> None:
        self._entries: list[NotebookEntry] = []

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def entries(self) -> tuple[NotebookEntry, ...]:
        return tuple(self._entries)

    @property
    def last_session_turn(self) -> int:
        return self._entries[-1].session_turn if self._entries else 0

    def append_turn(
        self, record: TurnRecord, session_turn: int, *, zones: tuple[str, ...] = ()
    ) -> NotebookEntry:
        # Copy: TurnRecord is mutable and the caller keeps its own reference.
        entry = NotebookEntry(
            index=len(self._entries),
            session_turn=int(session_turn),
            source="own_turn",
            record=copy.deepcopy(record),
            zones=tuple(str(z) for z in zones),
        )
        self._entries.append(entry)
        return entry

    def append_event(
        self,
        event: WitnessedEvent,
        *,
        zones: tuple[str, ...] = (),
        actor_zones: tuple[str, ...] = (),
    ) -> NotebookEntry:
        source: EntrySource = "area_event" if event.actor_id == AREA_EVENT_ACTOR_ID else "witnessed"
        entry = NotebookEntry(
            index=len(self._entries),
            session_turn=int(event.session_turn),
            source=source,
            event=event,
            zones=tuple(str(z) for z in zones),
            actor_zones=tuple(str(z) for z in actor_zones) if source == "witnessed" else (),
        )
        self._entries.append(entry)
        return entry

    def export_state(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for entry in self._entries:
            item: dict[str, Any] = {"session_turn": entry.session_turn, "source": entry.source}
            if entry.record is not None:
                item["record"] = serialize_turn_record(entry.record)
            if entry.event is not None:
                item["event"] = serialize_witnessed_event(entry.event)
            if entry.zones:
                item["zones"] = list(entry.zones)
            if entry.actor_zones:
                item["actor_zones"] = list(entry.actor_zones)
            items.append(item)
        return items

    @classmethod
    def from_state(cls, items: list[dict[str, Any]]) -> Notebook:
        notebook = cls()
        for index, item in enumerate(items or []):
            source = str(item.get("source") or "")
            if source not in ENTRY_SOURCES:
                raise ValueError(f"Unknown notebook entry source {source!r}.")
            record = item.get("record")
            event = item.get("event")
            notebook._entries.append(
                NotebookEntry(
                    index=index,
                    session_turn=int(item.get("session_turn") or 0),
                    source=source,  # type: ignore[arg-type]
                    record=deserialize_turn_record(record) if record is not None else None,
                    event=deserialize_witnessed_event(event) if event is not None else None,
                    zones=tuple(str(z) for z in item.get("zones") or ()),
                    actor_zones=tuple(str(z) for z in item.get("actor_zones") or ()),
                )
            )
        return notebook
