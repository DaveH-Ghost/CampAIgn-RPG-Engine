"""
LLM structured output schemas — V0.2.5 single-call compound turns.

One AgentCompoundTurn per agent turn: optional move, then optional look, then turn action.
V0.4.1a: reasoning and speak content are truncated at sentence boundaries.
V0.4.4c: compact JSON keys (move, look, say, action, verb); legacy 0.4.3 keys normalized.
Leading-dot key repair (``.reasoning`` → ``reasoning``) for flaky structured outputs.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from campaign_rpg_engine.coordinates import CoordinateParseError
from campaign_rpg_engine.llm.text_truncation import (
    REASONING_MAX_CHARS,
    SPEAK_MAX_CHARS,
    count_sentences,
    truncate_at_sentence_boundary,
)
from campaign_rpg_engine.move_target import validate_move_target_syntax

TurnActionType = Literal["interact", "emote", "verb", "listen", "none"]

MAX_SPEAK_CHARACTERS = SPEAK_MAX_CHARS
MAX_REASONING_CHARACTERS = REASONING_MAX_CHARS

_LEGACY_KEY_MAP = {
    "move_target": "move",
    "look_target": "look",
    "content": "say",
    "turn_action": "action",
    "action_name": "verb",
}


def count_speak_sentences(text: str) -> int:
    """Count sentences; ellipsis runs are not sentence boundaries."""
    return count_sentences(text)


def _truncate_reasoning(v: str) -> str:
    return truncate_at_sentence_boundary(v, REASONING_MAX_CHARS)


def _truncate_say(v: str | None) -> str | None:
    if v is None:
        return v
    text = v.strip()
    if not text:
        return v
    return truncate_at_sentence_boundary(text, SPEAK_MAX_CHARS)


def _list_target(target: list[Any], action: Any) -> str | None:
    """A target sent as a list (Dave, Jan 1: emotes aim at several people, like
    say's ``to``). Emote: joined with ", " (``emote_phrasing.emote_targets``
    splits it again); other actions take one target, so a list of one is
    unwrapped and a longer one is an error."""
    names = list(dict.fromkeys(str(t).strip() for t in target if str(t).strip()))
    if len(names) <= 1:
        return names[0] if names else None
    if action == "emote":
        from campaign_rpg_engine.speech import is_everyone_target

        everyone = next((n for n in names if is_everyone_target(n)), None)
        return everyone or ", ".join(names)
    raise ValueError(
        f"ERR:INVALID_TARGET: {action} takes one target, not a list ({', '.join(names)})"
    )


def normalize_compound_turn_payload(data: Any) -> Any:
    """Map legacy 0.4.3 JSON keys to V0.4.4 compact keys.

    Also strips a leading ``.`` from keys (some models emit ``.reasoning`` etc.).
    Non-dotted keys win when both forms are present.
    """
    if not isinstance(data, dict):
        return data
    out: dict[Any, Any] = {}
    for key, value in data.items():
        if isinstance(key, str) and key.startswith(".") and len(key) > 1:
            clean = key[1:]
            if clean not in out:
                out[clean] = value
            continue
        out[key] = value
    for legacy, compact in _LEGACY_KEY_MAP.items():
        if legacy in out and compact not in out:
            out[compact] = out.pop(legacy)
        elif legacy in out:
            out.pop(legacy)
    return out


class AgentCompoundTurn(BaseModel):
    """Structured output for one compound agent turn (move → look → say/shout → action)."""

    reasoning: str = Field(
        description="Private thoughts for the full turn (~400 chars max).",
    )
    move: str | None = Field(
        default=None,
        description='Grid coordinate "x,y", entity id (obj_* / agent_*), or null to stay.',
    )
    look: str | None = Field(
        default=None,
        description="Entity id to examine after moving, or null to skip look.",
    )
    say: str | None = Field(
        default=None,
        description="Optional dialogue spoken to the people in ``to`` (~500 chars max).",
    )
    to: list[str] | None = Field(
        default=None,
        description="Who the say is spoken to: agent ids (or names) in the same area.",
    )
    shout: str | None = Field(
        default=None,
        description='Old key, still read: becomes a say to "everyone" (whole area hears).',
    )
    tone: list[str] | None = Field(
        default=None,
        description="Up to two tone words for the say/shout (unknown words are dropped).",
    )
    action: TurnActionType = Field(
        description='Turn-ending action: "interact", "emote", "verb", "listen", or "none".',
    )
    target: str | None = Field(
        default=None,
        description=(
            "Object or agent id (or free text) for interact; optional for emote "
            "(omit for undirected gestures; a list aims it at several people) and verb."
        ),
    )
    verb: str | None = Field(
        default=None,
        description="Object action name (interact), past-tense emote verb (emote), or registered verb id (verb).",
    )

    @model_validator(mode="before")
    @classmethod
    def normalize_legacy_keys(cls, data: Any) -> Any:
        data = normalize_compound_turn_payload(data)
        if isinstance(data, dict):
            # A reply with none of the turn's keys is the wrong shape, not a slip.
            looks_like_turn = any(
                key in data for key in ("reasoning", "move", "look", "say", "to", "shout")
            )
            # Reasoning is private thoughts only: a null or missing value (an
            # occasional model slip) becomes blank instead of failing the turn.
            # The field stays required in the JSON schema sent to the model.
            if data.get("reasoning") is None:
                data = {**data, "reasoning": ""}
            # "shout" was replaced by a say to "everyone" (Dave, Dec 31). An old
            # reply, save or manual turn with shout becomes that; a say sent with
            # it wins (one speech per turn).
            shout = data.get("shout")
            if isinstance(shout, str) and shout.strip():
                if not str(data.get("say") or "").strip():
                    data = {**data, "say": shout, "to": ["everyone"]}
                data = {**data, "shout": None}
            # Harmless slips don't cost the turn: a missing action is "none", and
            # "none" ignores a leftover target or verb (the say and move still run).
            if data.get("action") in (None, "") and looks_like_turn:
                data = {**data, "action": "none"}
            if data.get("action") == "none" and (data.get("target") or data.get("verb")):
                data = {**data, "target": None, "verb": None}
            target = data.get("target")
            if isinstance(target, list):
                data = {**data, "target": _list_target(target, data.get("action"))}
            action = data.get("action")
            if action == "speak":
                raise ValueError(
                    'ERR:INVALID_JSON: turn_action "speak" is removed; use say for dialogue'
                )
        return data

    _dropped_action: str | None = PrivateAttr(default=None)
    """Set by :func:`salvage_turn_with_broken_action`: why the action was dropped."""

    @property
    def dropped_action(self) -> str | None:
        return self._dropped_action

    @field_validator("reasoning", mode="before")
    @classmethod
    def join_reasoning_list(cls, v: Any) -> Any:
        # A model sometimes sends its thoughts as a list of strings; join them
        # instead of losing the turn (Dec 31 tavern, Maelis).
        if isinstance(v, list):
            return " ".join(str(x).strip() for x in v if x is not None and str(x).strip())
        return v

    @field_validator("reasoning")
    @classmethod
    def validate_reasoning(cls, v: str) -> str:
        return _truncate_reasoning(v)

    @field_validator("move")
    @classmethod
    def validate_move(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if not str(v).strip():
            return None
        try:
            return validate_move_target_syntax(v)
        except CoordinateParseError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("say", "shout")
    @classmethod
    def validate_say(cls, v: str | None) -> str | None:
        return _truncate_say(v)

    @field_validator("to", mode="before")
    @classmethod
    def validate_to(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str):
            v = [v]
        if not isinstance(v, list):
            return None
        names = [str(x).strip() for x in v if x is not None and str(x).strip()]
        return names or None

    @field_validator("tone", mode="before")
    @classmethod
    def validate_tone(cls, v: Any) -> list[str] | None:
        from campaign_rpg_engine.speech import clean_tone

        return list(clean_tone(v)) or None

    @model_validator(mode="after")
    def validate_action_fields(self) -> AgentCompoundTurn:
        if self.action == "interact":
            if not self.target or not str(self.target).strip():
                raise ValueError("ERR:INVALID_TARGET: interact requires target object id")
            if not self.verb or not str(self.verb).strip():
                if str(self.target).strip().startswith("agent_"):
                    raise ValueError(
                        "ERR:INVALID_TARGET: interact is for objects in the room, not people "
                        f"({str(self.target).strip()}). To get something from a person, ask them "
                        'with "say"; actions on people (attack, give, search...) use '
                        '"action": "verb" with the verb listed in your prompt.'
                    )
                raise ValueError("ERR:INVALID_TARGET: interact requires verb")
        elif self.action == "emote":
            if not self.verb or not str(self.verb).strip():
                raise ValueError("ERR:INVALID_TARGET: emote requires verb")
            # target is optional — undirected emotes (nod, smile) omit it
        elif self.action == "verb":
            if not self.verb or not str(self.verb).strip():
                raise ValueError("ERR:INVALID_TARGET: verb action requires verb id")
            from campaign_rpg_engine.turn_verbs.registry import get_turn_verb_registration

            reg = get_turn_verb_registration(str(self.verb).strip())
            if reg is None:
                from campaign_rpg_engine.turn_verbs.registry import list_registered_turn_verbs

                known = ", ".join(list_registered_turn_verbs()) or "(none)"
                raise ValueError(
                    f"ERR:INVALID_TARGET: unknown turn verb {self.verb!r}. Known: {known}."
                )
            if reg.validate_turn is not None:
                err = reg.validate_turn(self)
                if err:
                    raise ValueError(err)
        elif self.action == "listen":
            if not self.target or not str(self.target).strip():
                raise ValueError("ERR:INVALID_TARGET: listen requires target (who to listen to)")
        return self


def _action_only_errors(exc: ValidationError) -> str | None:
    """The message when every error is an action-field error (the model-level
    ERR:INVALID_TARGET checks), else None."""
    messages = []
    for err in exc.errors():
        msg = str(err.get("msg", ""))
        if err.get("loc") or "ERR:INVALID_TARGET" not in msg:
            return None
        messages.append(msg.split("ERR:INVALID_TARGET:", 1)[1].strip())
    return "; ".join(messages) or None


def salvage_turn_with_broken_action(content: str) -> AgentCompoundTurn | None:
    """An AI reply whose only problem is its action keeps its move, look and say
    (Dave, Jan 1): the action becomes "none" and the turn records why, so the
    character is told instead of the whole turn being lost. None when the reply
    has other problems (or none at all)."""
    import json

    try:
        AgentCompoundTurn.model_validate_json(content)
        return None
    except ValidationError as exc:
        problem = _action_only_errors(exc)
    if problem is None:
        return None
    try:
        data = json.loads(content)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    action = str(data.get("action") or "")
    verb = str(data.get("verb") or "").strip()
    data = {**data, "action": "none", "target": None, "verb": None}
    try:
        turn = AgentCompoundTurn.model_validate(data)
    except ValidationError:
        return None
    what = verb if action in ("verb", "interact", "emote") and verb else action
    turn._dropped_action = f"Your {what} didn't happen: {problem}" if what else problem
    return turn
