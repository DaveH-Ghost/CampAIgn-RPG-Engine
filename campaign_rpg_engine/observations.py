"""Broadcast observable agent actions to other agents' memory modules."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME
from campaign_rpg_engine.emote_phrasing import emote_target_phrase_for_witness, format_emote_line
from campaign_rpg_engine.memory_modules.base import MemoryStamp, WitnessedEvent
from campaign_rpg_engine.perception import get_visible_look_target_ids
from campaign_rpg_engine.turn_record import TurnStep
from campaign_rpg_engine.zones import area_tags, zones_at

if TYPE_CHECKING:
    from campaign_rpg_engine.speech import SpeechState

_PRIMARY_WITNESS_KINDS = frozenset({"move", "speak", "emote", "interact", "verb", "listen"})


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
    from campaign_rpg_engine.emote_phrasing import emote_targets, format_emote_line_multi
    from campaign_rpg_engine.speech import is_everyone_target

    action_name = (emote_step.content or "").strip()
    # A name counts like its id, so the person aimed at reads "you".
    targets = [_emote_target_agent_id(area, t) or t for t in emote_targets(emote_step.target)]
    if not targets or any(is_everyone_target(t) for t in targets):
        return format_emote_line(actor.name, action_name, "")
    phrases = [emote_target_phrase_for_witness(area, t, observer) for t in targets]
    return format_emote_line_multi(actor.name, action_name, phrases, targets)


def _witness_text_for_step(
    actor: Agent,
    area: Area,
    step: TurnStep,
    observer: Agent,
) -> str:
    if step.kind == "emote":
        return _witness_text_for_emote(actor, area, step, observer)
    return step.passive_result or ""


def _speech_for_observer(
    step: TurnStep,
    observer: Agent,
    *,
    sees_actor: bool,
    listeners: set[str],
) -> tuple[str, str]:
    """``(text, kind)`` an observer gets for a heard speak step; empty text: nothing.

    Shouts and the people spoken to (and their listeners) hear the words
    anywhere in the area; others who can see the speaker get "is talking to".
    """
    line = step.speech
    if line is None:
        return "", ""
    if line.shout or observer.id in line.to_ids or observer.id in listeners:
        return line.heard_text(observer.id), "speak"
    if sees_actor:
        from campaign_rpg_engine.speech import TALKING_WITNESS_KIND

        return line.talking_text(observer.id), TALKING_WITNESS_KIND
    return "", ""


def _emote_target_agent_id(area: Area, target: str | None) -> str | None:
    """The agent an emote is aimed at (id or name), or None."""
    wanted = (target or "").strip().lower()
    if not wanted:
        return None
    for agent in area.agents:
        if wanted in (agent.id.lower(), agent.name.lower()):
            return agent.id
    return None


def broadcast_actor_turn(
    area: Area,
    actor: Agent,
    *,
    session_turn: int,
    steps: list[TurnStep],
    departed_from: tuple[int, int] | None = None,
    area_id: str | None = None,
    speech_state: SpeechState | None = None,
    show_position: bool = True,
    stamp: MemoryStamp | None = None,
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

    Emotes (Dave, Dec 31): with *speech_state*, an emote is seen by its target,
    anyone with attention on the actor and anyone listening to them (who can
    see the actor); target "everyone" shows it to everyone who can see them.

    Speech (``TurnStep.speech``): a shout is heard by everyone active in the
    area; a say by the people spoken to, anyone listening to the speaker or
    to them, and anyone with attention on the speaker (*speech_state*),
    wherever they stand in the area; everyone else
    who can see the speaker gets "<A> is talking to <B>." (kind ``talking``).
    """
    witness_steps = observable_witness_steps(steps)
    if not witness_steps:
        return
    actor_zones = zones_at(area, departed_from or actor.position, area_id)
    tags = area_tags(area)
    from campaign_rpg_engine.speech import is_everyone_target

    emote_audience: dict[int, set[str] | None] = {}
    for index, step in enumerate(witness_steps):
        if (
            step.kind == "emote"
            and speech_state is not None
            and not is_everyone_target(step.target)
        ):
            from campaign_rpg_engine.emote_phrasing import emote_targets

            aimed = [_emote_target_agent_id(area, t) for t in emote_targets(step.target)]
            emote_audience[index] = speech_state.emote_audience(actor.id, [a for a in aimed if a])

    for observer in area.agents:
        if observer.inactive:
            continue
        if observer.id == actor.id:
            continue
        sees_actor = departed_from is not None or can_observe_agent(observer, actor, area)
        for index, step in enumerate(witness_steps):
            if observer.id in step.passive_witness_exclude_agent_ids:
                continue
            audience = emote_audience.get(index)
            if audience is not None and observer.id not in audience:
                continue
            kind = step.kind
            if step.kind == "speak" and step.speech is not None:
                listeners = (
                    speech_state.listeners_for(step.speech) if speech_state is not None else set()
                )
                text, kind = _speech_for_observer(
                    step, observer, sees_actor=sees_actor, listeners=listeners
                )
            elif not sees_actor:
                continue
            else:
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
                kind=kind,
                show_position=show_position,
            )
            observer.memory.record_observation(
                event,
                observer_id=observer.id,
                zones=zones_at(area, observer.position, area_id),
                actor_zones=actor_zones,
                nearby_tags=tags,
                stamp=stamp,
                area_id=area_id,
            )


def broadcast_arrival(
    area: Area,
    actor: Agent,
    *,
    session_turn: int,
    area_id: str | None = None,
    show_position: bool = True,
    stamp: MemoryStamp | None = None,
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
                show_position=show_position,
            ),
            observer_id=observer.id,
            zones=zones_at(area, observer.position, area_id),
            actor_zones=actor_zones,
            stamp=stamp,
            area_id=area_id,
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
    stamp: MemoryStamp | None = None,
    area_id_for: Callable[[Agent], str | None] | None = None,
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
            stamp=stamp,
            area_id=area_id_for(agent) if area_id_for is not None else None,
        )
