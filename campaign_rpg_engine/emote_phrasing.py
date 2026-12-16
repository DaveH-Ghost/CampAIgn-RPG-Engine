"""Target phrasing for emote turn actions (V0.4.2)."""

from __future__ import annotations

import re

from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area

EMOTE_TAG = "[emote]"


def _strip_leading_actor_name(actor_name: str, text: str) -> str:
    """Remove *actor_name* when it is a leading whole-word prefix of *text*."""
    name = (actor_name or "").strip()
    if not name or not text:
        return text
    if len(text) < len(name):
        return text
    if text[: len(name)].casefold() != name.casefold():
        return text
    rest = text[len(name) :]
    # Avoid stripping name prefixes inside longer words ("Ann" from "Annoyed").
    if rest and rest[0].isalnum():
        return text
    return rest.lstrip(" ,:-\t")


def normalize_emote_verb(actor_name: str, verb: str) -> str:
    """
    Clean emote verb text from LLMs or players.

    - Drop leading copies of the actor's name (``Explorer nodded`` → ``nodded``).
    - Strip trailing periods (``nodded..`` → ``nodded``); ``format_emote_line``
      always adds a single final period.
    """
    text = (verb or "").strip()
    while text.endswith("."):
        text = text[:-1].rstrip()

    name = (actor_name or "").strip()
    if name:
        while True:
            stripped = _strip_leading_actor_name(name, text).strip()
            while stripped.endswith("."):
                stripped = stripped[:-1].rstrip()
            if stripped == text:
                break
            text = stripped

    return text


def emote_target_phrase_neutral(area: Area, target: str) -> str:
    """Third-person target label for stored passive_result."""
    obj = area.get_object_by_id(target)
    if obj is not None:
        return f"the {obj.name}"
    other = area.get_agent_by_id(target)
    if other is not None:
        return other.name
    return target


def emote_target_phrase_for_actor(area: Area, actor: Agent, target: str) -> str:
    """Target label for the actor's own emote result line (third person)."""
    if target == actor.id:
        return actor.name
    return emote_target_phrase_neutral(area, target)


def emote_target_phrase_for_witness(
    area: Area,
    target: str,
    observer: Agent,
) -> str:
    """Target label for a witness (uses ``you`` when they are the emote target)."""
    other = area.get_agent_by_id(target)
    if other is not None and other.id == observer.id:
        return "you"
    return emote_target_phrase_neutral(area, target)


def emote_text_names_target(verb: str, target_phrase: str) -> bool:
    """
    True when *verb* already names the emote target (case-insensitive, whole word).

    Checks the phrase as shown (``the Explorer``, ``you``) and without a leading
    ``the``, so ``pointed accusingly at the Explorer`` is not followed by
    ``at Explorer``.
    """
    phrase = (target_phrase or "").strip().rstrip(".")
    if not phrase or not verb:
        return False
    names = {phrase}
    if phrase.casefold().startswith("the "):
        names.add(phrase[4:].strip())
    text = verb.casefold()
    for name in names:
        if not name:
            continue
        if re.search(rf"(?<!\w){re.escape(name.casefold())}(?!\w)", text):
            return True
    return False


def format_emote_line(actor_name: str, action_name: str, target_phrase: str) -> str:
    """
    Format a third-person emote line tagged as cosmetic roleplay.

    ``at <target>`` is not appended when the emote text already names the target.
    """
    verb = normalize_emote_verb(actor_name, action_name)
    phrase = (target_phrase or "").strip()
    if not phrase or emote_text_names_target(verb, phrase):
        body = f"{actor_name} {verb}."
    else:
        body = f"{actor_name} {verb} at {phrase}."
    return f"{EMOTE_TAG} {body}"
