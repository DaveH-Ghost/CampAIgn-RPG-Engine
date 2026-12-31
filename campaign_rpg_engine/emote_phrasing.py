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


_FIRST_PERSON = re.compile(r"\b(my|mine|myself)\b", re.IGNORECASE)
_THIRD_PERSON = {"my": "their", "mine": "theirs", "myself": "themself"}


def _third_person(text: str) -> str:
    """ "raised my goblet" -> "raised their goblet" (Dave, Dec 31): the line is read
    after the actor's name. Characters have no pronouns, so "their" is used."""

    def swap(m: re.Match[str]) -> str:
        word = _THIRD_PERSON[m.group(1).lower()]
        return word.capitalize() if m.group(1)[0].isupper() else word

    return _FIRST_PERSON.sub(swap, text)


def normalize_emote_verb(actor_name: str, verb: str) -> str:
    """
    Clean emote verb text from LLMs or players.

    - Drop leading copies of the actor's name (``Explorer nodded`` → ``nodded``).
    - Strip trailing periods (``nodded..`` → ``nodded``); ``format_emote_line``
      always adds a single final period.
    - First person becomes third (``raised my goblet`` → ``raised their goblet``;
      also mine/myself).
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

    return _third_person(text)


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


# Object pronouns that point at the emote target ("waved him off"). "her" is
# also a possessive ("flipped her hair"), so it only counts when it ends the
# text or is followed by a word that cannot be the noun it owns.
_TARGET_PRONOUNS = frozenset({"him", "them"})
_HER_FOLLOWERS = frozenset(
    {
        "off",
        "away",
        "back",
        "up",
        "down",
        "over",
        "out",
        "aside",
        "goodbye",
        "farewell",
        "a",
        "an",
        "the",
        "and",
        "with",
        "to",
        "toward",
        "towards",
        "in",
        "on",
        "into",
        "onto",
        "from",
        "as",
        "once",
        "again",
        "too",
    }
)


def emote_text_points_at_target(verb: str) -> bool:
    """True when *verb* already refers to the target with an object pronoun.

    ``waved him off`` and ``gave her a wink`` already say who the emote is aimed
    at, so ``at <target>`` would read as ``waved him off at Barnaby``.
    """
    words = re.findall(r"[a-z']+", (verb or "").casefold())
    for i, word in enumerate(words):
        if word in _TARGET_PRONOUNS:
            return True
        if word == "her":
            nxt = words[i + 1] if i + 1 < len(words) else ""
            if not nxt or nxt in _HER_FOLLOWERS or nxt.endswith("ly"):
                return True
    return False


# Prepositions an emote text may already end with ("shook a finger at", "waved to").
_TRAILING_PREPOSITIONS = frozenset({"at", "to", "toward", "towards", "with", "on", "for"})


def emote_text_ends_with_preposition(verb: str) -> bool:
    """True when the last word of *verb* is a preposition (trailing punctuation ignored)."""
    words = (verb or "").rstrip(" \t.!?,;:\u2026\"'\u201d\u2019").split()
    if not words:
        return False
    return words[-1].strip("\"'\u201c\u201d").casefold() in _TRAILING_PREPOSITIONS


def _emote_text_names_agent_first_name(verb: str, target_phrase: str, target_id: str) -> bool:
    """True when the target is an agent and *verb* uses its first name ("Barnaby").

    Only for agents: objects' first words are common words ("Wooden" in
    "Wooden Sign") that may appear in unrelated text.
    """
    if not target_id.startswith("agent_"):
        return False
    words = (target_phrase or "").split()
    if len(words) < 2 or len(words[0]) < 3:
        return False
    return emote_text_names_target(verb, words[0])


def format_emote_line(
    actor_name: str,
    action_name: str,
    target_phrase: str,
    target_id: str = "",
) -> str:
    """
    Format a third-person emote line tagged as cosmetic roleplay.

    The target is not appended when the emote text already names the target
    (by its shown phrase or its *target_id*) or points at it with an object
    pronoun (``waved him off``, ``gave her a wink``). When the emote text already ends
    with a preposition (``shook a finger at``, ``waved to``), only the target is
    appended, so the preposition is not doubled.
    """
    verb = normalize_emote_verb(actor_name, action_name)
    phrase = (target_phrase or "").strip()
    names_target = (
        emote_text_names_target(verb, phrase)
        or (bool(phrase) and emote_text_names_target(verb, target_id))
        or emote_text_points_at_target(verb)
        or _emote_text_names_agent_first_name(verb, phrase, target_id)
    )
    if not phrase or names_target:
        body = f"{actor_name} {verb}."
    elif emote_text_ends_with_preposition(verb):
        body = f"{actor_name} {verb} {phrase}."
    else:
        body = f"{actor_name} {verb} at {phrase}."
    return f"{EMOTE_TAG} {body}"


def emote_targets(target: str | None) -> list[str]:
    """The targets of an emote: several people are stored joined with ", "
    (``AgentCompoundTurn`` joins a target list)."""
    return [part.strip() for part in (target or "").split(",") if part.strip()]


def join_names(names: list[str]) -> str:
    """ "Garrick", "Garrick and Holt", "Ann, Garrick and Holt"."""
    if len(names) <= 1:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def format_emote_line_multi(
    actor_name: str,
    action_name: str,
    target_phrases: list[str],
    target_ids: list[str],
) -> str:
    """:func:`format_emote_line` for an emote aimed at several people (Dave, Jan 1).

    The names are appended ("raised their cup at Garrick and Holt") unless the
    text already names one of them or points at them ("waved them over"):
    appending only some would read twice."""
    if len(target_phrases) == 1:
        return format_emote_line(actor_name, action_name, target_phrases[0], target_ids[0])
    verb = normalize_emote_verb(actor_name, action_name)
    named = emote_text_points_at_target(verb) or any(
        emote_text_names_target(verb, phrase)
        or emote_text_names_target(verb, target_id)
        or _emote_text_names_agent_first_name(verb, phrase, target_id)
        for phrase, target_id in zip(target_phrases, target_ids, strict=True)
    )
    phrase = join_names(target_phrases)
    if named:
        body = f"{actor_name} {verb}."
    elif emote_text_ends_with_preposition(verb):
        body = f"{actor_name} {verb} {phrase}."
    else:
        body = f"{actor_name} {verb} at {phrase}."
    return f"{EMOTE_TAG} {body}"
