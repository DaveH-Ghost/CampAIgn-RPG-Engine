"""Sleep and wake (Dave, Jan 1 2027).

A sleeping character is inactive (no turns, no AI calls, records nothing) until
it wakes: after a number of rounds, at a clock time, or when someone uses the
``wake`` verb on it. On waking it catches up like any inactive character
(``Session.set_agent_inactive``). Others see "  - wake (asleep)" under it.

``Agent.asleep`` holds when it wakes: ``{"until_round": n}`` (the world clock's
round, counted even while the clock is off) or ``{"until_seconds": s}`` (clock
time; needs the clock on). Saved with the game.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from campaign_rpg_engine.action_outcome import ActionOutcome

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.session import Session

WAKE_VERB = "wake"
WAKE_RANGE = 1
WAKE_HINT = "wake (asleep)"


def put_to_sleep(
    session: Session,
    agent: Agent,
    *,
    rounds: int | None = None,
    until_seconds: int | None = None,
) -> str | None:
    """Make *agent* sleep; returns an error message, or None when asleep."""
    clock = session.world_clock
    if until_seconds is not None:
        if not clock.enabled:
            return "The world clock is off, so there's no time to sleep until."
        agent.asleep = {"until_seconds": int(until_seconds)}
    else:
        agent.asleep = {"until_round": clock.round + max(1, int(rounds or 1))}
    from campaign_rpg_engine.busy import stop_busy

    stop_busy(agent, session.get_area_for_agent(agent))
    register_wake_verb()
    session.set_agent_inactive(agent.id, True)
    return None


def wake_agent(session: Session, agent: Agent) -> None:
    if not agent.asleep:
        return
    agent.asleep = None
    session.set_agent_inactive(agent.id, False)


def wake_due_sleepers(session: Session) -> list[str]:
    """Wake everyone whose time is up (after a round ends or the GM moves the
    clock); returns their ids."""
    clock = session.world_clock
    woken: list[str] = []
    for area in session.areas.values():
        for agent in list(area.agents):
            asleep = agent.asleep
            if not asleep:
                continue
            due = ("until_round" in asleep and clock.round >= int(asleep["until_round"])) or (
                "until_seconds" in asleep
                and clock.enabled
                and clock.seconds >= int(asleep["until_seconds"])
            )
            if due:
                wake_agent(session, agent)
                woken.append(agent.id)
    return woken


def sleeper_hints(agent: Agent, area: Any) -> dict[str, str]:
    """For passive vision: sleeping agent id -> the wake hint."""
    return {other.id: WAKE_HINT for other in area.agents if other.id != agent.id and other.asleep}


def _validate_wake(turn) -> str | None:
    if not (turn.target or "").strip():
        return "ERR:INVALID_TARGET: wake requires target (who to wake)"
    return None


def _wake_target(turn) -> str | None:
    target = (turn.target or "").strip()
    return target or None


def _wake_executor(session: Session, agent: Agent, area: Any, turn) -> ActionOutcome | str:
    target = session.get_agent((turn.target or "").strip()) if session is not None else None
    if target is None or target not in area.agents:
        return f"There's nobody called {turn.target!r} here to wake."
    if not target.asleep:
        return f"{target.name} isn't asleep."
    wake_agent(session, target)
    return ActionOutcome(
        result=f"You wake {target.name}.",
        passive_result=f"{agent.name} wakes {target.name}.",
    )


def register_wake_verb() -> None:
    """Add the ``wake`` verb. Done the first time someone falls asleep (or a save
    with a sleeper loads), not at startup, so games where nobody sleeps keep
    their prompt (and its cache) unchanged. Registering again is harmless."""
    from campaign_rpg_engine.turn_verbs.registry import register_turn_verb

    register_turn_verb(
        WAKE_VERB,
        _wake_executor,
        description="Wake someone who is asleep (target = their id)",
        validate_turn=_validate_wake,
        path_range=WAKE_RANGE,
        path_target_from_turn=_wake_target,
    )
