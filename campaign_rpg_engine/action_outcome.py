"""Action result types — first-person result for the actor, passive for observers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from campaign_rpg_engine.speech import SpeechLine


@dataclass(frozen=True)
class ActionOutcome:
    """Result of executing one action."""

    result: str
    """First-person feedback for the acting agent (stored in TurnRecord)."""

    passive_result: str = ""
    """
    Third-person summary for other agents' passive vision.

    Empty when the action did not succeed or has nothing observable.
    """

    passive_witness_exclude_agent_ids: tuple[str, ...] = ()
    """Observer agent ids that should not receive this step's passive witness."""

    fact: bool = False
    """
    Engine fact: the passive line certainly happened (item taken, door opened).

    Carried into witnesses' ``WitnessedEvent.fact``. Memory modules that don't
    use it ignore it.
    """

    about: tuple[str, ...] = ()
    """Agent ids the passive line is about (the actor is used when empty and ``fact``)."""

    speech: SpeechLine | None = None
    """For say/shout: the line, so the right people hear it (see ``campaign_rpg_engine.speech``)."""

    nothing_happened: bool = False
    """
    The action failed or found nothing ("That object does not exist.", "You don't see
    anything like that to look at."). The actor is still told; memory modules may leave
    the line out of memories (Jan 2 2027: Chronicle does).
    """
