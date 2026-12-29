"""Broadcast observable agent actions to other agents' memory modules."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME
from campaign_rpg_engine.emote_phrasing import emote_target_phrase_for_witness, format_emote_line
from campaign_rpg_engine.memory_modules.base import WitnessedEvent
from campaign_rpg_engine.perception import get_visible_look_target_ids
from campaign_rpg_engine.turn_record import TurnStep
from campaign_rpg_engine.zones import area_tags, zones_at

_PRIMARY_WITNESS_KINDS = frozenset({"move", "speak", "emote", "interact", "verb"})


def observable_witness_steps(steps: list[TurnStep]) -> list[TurnStep]:
    """
    Return turn steps that should be broadcast to observing agents.

    move, speak, emote, and interact are always included when they have
    ``passive_result``. look is included only when no primary action ran —
    so witnesses still see that the actor did something rather than nothing.
    """
    has_primary = any(step.kind in _PRIMARY_WITNESS_KINDS for step in steps)
    witness_steps: list[TurnStep] = []
    for step in steps:
        if step.kind in _PRIMARY_WITNESS_KINDS:
            if step.passive_result:
                witness_steps.append(step)
        elif step.kind == "look" and not has_primary and step.passive_result:
            witness_steps.append(step)
    return witness_steps


def can_observe_agent(observer: Agent, actor: Agent, area: Area) -> bool:
    """Return True if the actor appears in the observer's passive vision."""
    if observer.id == actor.id:
        return False
    return actor.id in get_visible_look_target_ids(observer, area)


def _witness_text_for_emote(
    actor: Agent,
    area: Area,
    emote_step: TurnStep,
    observer: Agent,
) -> str:
    action_name = (emote_step.content or "").strip()
    target = (emote_step.target or "").strip()
    if not target:
        return format_emote_line(actor.name, action_name, "")
    phrase = emote_target_phrase_for_witness(area, target, observer)
    return format_emote_line(actor.name, action_name, phrase, target)


def _witness_text_for_step(
    actor: Agent,
    area: Area,
    step: TurnStep,
    observer: Agent,
) -> str:
    if step.kind == "emote":
        return _witness_text_for_emote(actor, area, step, observer)
    return step.passive_result or ""


def broadcast_actor_turn(
    area: Area,
    actor: Agent,
    *,
    session_turn: int,
    steps: list[TurnStep],
    departed_from: tuple[int, int] | None = None,
    area_id: str | None = None,
) -> None:
    """
    Record the actor's observable actions in each observing agent's memory module.

    *departed_from* is set when the actor left *area* during the turn (a door,
    a trap): everyone active in the room they left sees the turn, and the
    events carry the spot they left from.

    Emits one witnessed event per observable step (see ``observable_witness_steps``).
    Emote steps use per-observer target phrasing (``you`` for the emote target).
    Inactive observers are skipped (they record nothing). A step marked as a
    fact (``TurnStep.fact``) is passed on as ``WitnessedEvent.fact``, with the
    step's ``about`` ids (or the actor when none are given).
    """
    witness_steps = observable_witness_steps(steps)
    if not witness_steps:
        return
    actor_zones = zones_at(area, departed_from or actor.position, area_id)
    tags = area_tags(area)

    for observer in area.agents:
        if observer.inactive:
            continue
        if observer.id == actor.id:
            continue
        if departed_from is None and not can_observe_agent(observer, actor, area):
            continue
        for step in witness_steps:
            if observer.id in step.passive_witness_exclude_agent_ids:
                continue
            text = _witness_text_for_step(actor, area, step, observer)
            if not text:
                continue
            fact = step.fact and step.kind != "emote"
            about = tuple(step.about) or ((actor.id,) if fact else ())
            event = WitnessedEvent(
                session_turn=session_turn,
                actor_id=actor.id,
                actor_name=actor.name,
                text=text,
                actor_position=departed_from or actor.position,
                fact=fact,
                about=about,
                kind=step.kind,
            )
            observer.memory.record_observation(
                event,
                observer_id=observer.id,
                zones=zones_at(area, observer.position, area_id),
                actor_zones=actor_zones,
                nearby_tags=tags,
            )


def broadcast_arrival(
    area: Area, actor: Agent, *, session_turn: int, area_id: str | None = None
) -> None:
    """Tell those in *area* who can see *actor* that they just arrived."""
    actor_zones = zones_at(area, actor.position, area_id)
    for observer in area.agents:
        if observer.inactive or not can_observe_agent(observer, actor, area):
            continue
        observer.memory.record_observation(
            WitnessedEvent(
                session_turn=session_turn,
                actor_id=actor.id,
                actor_name=actor.name,
                text=f"{actor.name} arrives.",
                actor_position=actor.position,
            ),
            observer_id=observer.id,
            zones=zones_at(area, observer.position, area_id),
            actor_zones=actor_zones,
        )


def broadcast_area_event(
    *,
    session_turn: int,
    text: str,
    agents: list[Agent],
    fact: bool = False,
    about: Sequence[str] = (),
    zones_for: Callable[[Agent], tuple[str, ...]] | None = None,
    tags_for: Callable[[Agent], tuple[str, ...]] | None = None,
) -> None:
    """
    Record an area event in the given agents' memory modules.

    Uses a pseudo-actor so area events are distinct from agent passive_result.
    *fact* marks an engine fact (this certainly happened); *about* lists the
    agent ids the event concerns. Memory modules that don't use them ignore them.
    *zones_for* gives each agent's current zones (``campaign_rpg_engine.zones``)
    and *tags_for* the tags in its area.
    Inactive agents are skipped (they record nothing).
    """
    if not agents:
        return

    event = WitnessedEvent(
        session_turn=session_turn,
        actor_id=AREA_EVENT_ACTOR_ID,
        actor_name=AREA_EVENT_ACTOR_NAME,
        text=text,
        actor_position=(-1, -1),
        fact=fact,
        about=tuple(about),
    )
    for agent in agents:
        if agent.inactive:
            continue
        agent.memory.record_observation(
            event,
            observer_id=agent.id,
            zones=zones_for(agent) if zones_for is not None else (),
            nearby_tags=tags_for(agent) if tags_for is not None else (),
        )
