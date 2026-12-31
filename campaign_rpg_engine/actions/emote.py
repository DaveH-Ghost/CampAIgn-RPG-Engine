"""Emote turn action — gesture at an entity, free-text target, or undirected (V0.4.2)."""

from __future__ import annotations

from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.emote_phrasing import (
    emote_target_phrase_for_actor,
    emote_target_phrase_neutral,
    emote_targets,
    format_emote_line,
    format_emote_line_multi,
    normalize_emote_verb,
)


def emote(agent: Agent, area: Area, target: str, action_name: str) -> ActionOutcome:
    """Perform a past-tense emote, optionally directed at *target*.

    Both actor ``result`` and witness ``passive_result`` are third-person and
    tagged with ``[emote]`` so models treat the beat as cosmetic roleplay.
    """
    verb = normalize_emote_verb(agent.name, action_name)
    from campaign_rpg_engine.speech import is_everyone_target

    targets = emote_targets(target)
    if not targets or any(is_everyone_target(t) for t in targets):
        line = format_emote_line(agent.name, verb, "")
        return ActionOutcome(result=line, passive_result=line)
    actor_phrases = [emote_target_phrase_for_actor(area, agent, t) for t in targets]
    neutral_phrases = [emote_target_phrase_neutral(area, t) for t in targets]
    return ActionOutcome(
        result=format_emote_line_multi(agent.name, verb, actor_phrases, targets),
        passive_result=format_emote_line_multi(agent.name, verb, neutral_phrases, targets),
    )
