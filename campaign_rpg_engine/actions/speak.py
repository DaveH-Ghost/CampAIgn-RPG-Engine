"""
speak.py

Say (to people), shout (to the whole area) and listen. See
:mod:`campaign_rpg_engine.speech` for who hears what.
"""

from __future__ import annotations

from collections.abc import Sequence

from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.speech import (
    EVERYONE_TARGET,
    SpeechLine,
    SpeechState,
    clean_tone,
    resolve_speech_targets,
    says_to_everyone,
)

SAY_NO_TARGET_RESULT = (
    'Nobody heard you: say needs someone here to talk to (to), or "everyone" for the whole room.'
)


def speak(
    agent: Agent,
    area: Area,
    content: str,
    *,
    to: Sequence[str] | None = None,
    shout: bool = False,
    tone: Sequence[str] | None = None,
) -> ActionOutcome:
    """Say *content* to the people in *to*, or shout it to everyone in the area.

    A say with nobody here in *to* is not heard (no passive line).
    """
    text = (content or "").strip()
    tone_words = clean_tone(tone)
    if shout or says_to_everyone(to):
        # A say to "everyone" is heard like a shout (whole area, no attention).
        line = SpeechLine(
            speaker_id=agent.id,
            speaker_name=agent.name,
            text=text,
            shout=True,
            to_names=() if shout else (EVERYONE_TARGET,),
            tone=tone_words,
        )
    else:
        targets = resolve_speech_targets(agent, area, to)
        if not targets:
            return ActionOutcome(result=SAY_NO_TARGET_RESULT, nothing_happened=True)
        line = SpeechLine(
            speaker_id=agent.id,
            speaker_name=agent.name,
            text=text,
            to_ids=tuple(t.id for t in targets),
            to_names=tuple(t.name for t in targets),
            tone=tone_words,
        )
    # passive_result is the line a listener / hearer with no special phrasing
    # gets; broadcast_actor_turn phrases it per observer from ``speech``.
    return ActionOutcome(
        result=line.actor_text(),
        passive_result=line.heard_text(""),
        speech=line,
    )


def listen(
    agent: Agent,
    area: Area,
    target: str,
    state: SpeechState | None,
) -> ActionOutcome:
    """Start listening to someone who is talking; hear their last line now.

    Lasts until the listener's next turn (``SpeechState.start_turn``).
    The listening is a step / witness of kind ``listen``: bookkeeping like a
    move, which Chronicle leaves out of memory; the heard line is in
    ``ActionOutcome.speech``.
    """
    key = (target or "").strip()
    other = next(
        (
            a
            for a in area.agents
            if a.id != agent.id and (a.id == key or a.name.strip().lower() == key.lower())
        ),
        None,
    )
    if other is None:
        return ActionOutcome(
            result=f"There is nobody called {key!r} here to listen to.", nothing_happened=True
        )
    line = state.talking.get(other.id) if state is not None else None
    if line is None or other.inactive:
        return ActionOutcome(
            result=f"{other.name} isn't talking to anyone right now.", nothing_happened=True
        )
    state.listening[agent.id] = other.id
    # The last line was said to the listener: they heard it already, so it
    # isn't repeated (the listening still brings what others say to them).
    already_heard = agent.id in line.to_ids
    return ActionOutcome(
        result=f"You listen to {other.name}."
        + ("" if already_heard else f" {line.heard_text(agent.id)}"),
        passive_result=f"{agent.name} listens to {other.name}.",
        about=(other.id,),
        # The line heard, so a memory module can keep the words and leave out
        # the listening itself (like a move).
        speech=None if already_heard else line,
        # Already heard: the character learns nothing new, so memory leaves it out.
        nothing_happened=already_heard,
    )
