"""
Per-turn locked-verb response schema (2.0 dev).

Builds a JSON Schema for one compound turn from what the acting agent can see
right now, so grammar-constrained decoding (``response_format`` json_schema)
only allows valid ``target -> verb`` pairs for ``interact``:

* parity with engine validation: every enum is derived from the same function
  the engine uses to accept or reject that field, so the schema can never
  grammar-block an action the engine would accept this turn:
  - ``interact``: one variant per object, ``target`` ``const`` the object id and
    ``verb`` an ``enum`` of exactly the action names
    ``actions.interact.validate_interact_request`` accepts (``[far]`` ones
    included: the validator does not check range, interact paths closer);
    hidden / deleted objects, disabled or trigger actions and agents are
    rejected by that validator, so they never appear;
  - ``look``: ``enum`` of ``perception.get_visible_look_target_ids`` (what
    ``perform_look`` checks) or null;
  - ``verb`` action: ``enum`` of the turn-verb registry the validator looks up;
* escape hatches stay available every turn: ``emote`` (free verb, free-text or
  null target, which the engine accepts), ``verb`` (when any verbs are
  registered), and ``none``; ``move`` and ``say`` are free strings or null;
* speech: ``to`` is a list of the other agents in the area plus "everyone" (or null),
  ``tone`` a list of tone words; the
  ``listen`` action exists only when someone in the area is talking, and its
  target is one of them (``SpeechState.listenable_ids``, what ``listen`` accepts).
  "say needs to" is not expressed here: the engine asks
  once more instead (``Session.request_compound_turn``).

The schema keeps to widely supported JSON Schema features: ``type``, ``enum``,
``const``, ``anyOf``, ``required``, ``additionalProperties: false``. The root
is an ``anyOf`` of object variants that share the flat compact keys the parser
already expects, so :class:`AgentCompoundTurn` parsing and engine validation
are unchanged (engine validation remains the safety net).

Note for the separate OpenRouter item: OpenAI strict mode requires an object
root (no root ``anyOf``); Ollama / llama.cpp grammars accept it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from campaign_rpg_engine.agent import Agent
    from campaign_rpg_engine.area import Area

LOCKED_TURN_SCHEMA_NAME = "AgentCompoundTurnLocked"

# Reasoning first so the model plans first; speech before action (with action
# first, models wrote "action": "say" for talking turns). Words before "to",
# so the model fills "to" right after naming whoever it addressed.
TURN_KEYS: tuple[str, ...] = (
    "reasoning",
    "move",
    "look",
    "say",
    "to",
    "tone",
    "action",
    "target",
    "verb",
)

_NULL: dict[str, Any] = {"type": "null"}
_STRING: dict[str, Any] = {"type": "string"}


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, dict(_NULL)]}


def _ids_or_null(ids: list[str]) -> dict[str, Any]:
    if not ids:
        return dict(_NULL)
    return _nullable({"type": "string", "enum": list(ids)})


def interact_targets_for_agent(agent: Agent, area: Area) -> dict[str, list[str]]:
    """Map object id -> action names the engine's interact validator accepts now.

    Single source of truth: delegates to
    :func:`campaign_rpg_engine.actions.interact.get_valid_interact_targets`,
    which runs ``validate_interact_request`` (the exact gate ``interact_phases``
    uses) over every object/action in the area. Nothing is hand-listed and
    the prompt text is never parsed.
    """
    from campaign_rpg_engine.actions.interact import get_valid_interact_targets

    return get_valid_interact_targets(agent, area)


def _variant(
    common: dict[str, dict[str, Any]],
    *,
    action: str,
    target: dict[str, Any],
    verb: dict[str, Any],
) -> dict[str, Any]:
    props = {
        "reasoning": common["reasoning"],
        "move": common["move"],
        "look": common["look"],
        "say": common["say"],
        "to": common["to"],
        "tone": common["tone"],
        "action": {"type": "string", "const": action},
        "target": target,
        "verb": verb,
    }
    return {
        "type": "object",
        "properties": props,
        "required": list(TURN_KEYS),
        "additionalProperties": False,
    }


def without_reasoning_key(schema: dict[str, Any]) -> dict[str, Any]:
    """*schema* with ``reasoning`` dropped from every variant (reasoning field off)."""
    variants = []
    for variant in schema.get("anyOf", []):
        props = {k: v for k, v in variant.get("properties", {}).items() if k != "reasoning"}
        required = [k for k in variant.get("required", []) if k != "reasoning"]
        variants.append({**variant, "properties": props, "required": required})
    return {**schema, "anyOf": variants}


def available_turn_verbs() -> list[str]:
    """Turn verbs the ``verb`` action may use right now (empty: no ``verb`` action).

    Single source of truth shared by the locked schema (a ``verb`` variant
    exists only when this is non-empty) and the prompt text (the ``verb`` rule
    and JSON-template option are hidden when it is empty). The registry is
    process-wide, so the answer is the same for every agent and turn, which
    keeps the cached system message stable.
    """
    from campaign_rpg_engine.turn_verbs.registry import list_registered_turn_verbs

    return [verb for verb in list_registered_turn_verbs() if verb]


def build_locked_turn_schema(
    agent: Agent,
    area: Area,
    *,
    turn_verbs: list[str] | None = None,
    listenable_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Return the per-turn JSON Schema (root ``anyOf`` of action variants)."""
    from campaign_rpg_engine.perception import get_visible_look_target_ids

    if turn_verbs is None:
        turn_verbs = available_turn_verbs()
    from campaign_rpg_engine.speech import TONE_WORDS

    visible_ids = list(dict.fromkeys(get_visible_look_target_ids(agent, area)))
    other_ids = [other.id for other in area.agents if other.id != agent.id]
    common: dict[str, dict[str, Any]] = {
        "reasoning": dict(_STRING),
        # move stays free text ("x,y" or an entity id); the engine validates it.
        "move": _nullable(dict(_STRING)),
        "look": _ids_or_null(visible_ids),
        "say": _nullable(dict(_STRING)),
        "to": _nullable(
            {"type": "array", "items": {"type": "string", "enum": [*other_ids, "everyone"]}}
        )
        if other_ids
        else dict(_NULL),
        "tone": _nullable({"type": "array", "items": {"type": "string", "enum": list(TONE_WORDS)}}),
    }

    variants: list[dict[str, Any]] = []
    for target_id, verbs in interact_targets_for_agent(agent, area).items():
        variants.append(
            _variant(
                common,
                action="interact",
                target={"type": "string", "const": target_id},
                verb={"type": "string", "enum": list(verbs)},
            )
        )
    variants.append(
        # Emote accepts any free-text target, a list of them (several people), or
        # none, so it is not locked.
        _variant(
            common,
            action="emote",
            target={
                "anyOf": [dict(_STRING), {"type": "array", "items": dict(_STRING)}, dict(_NULL)]
            },
            verb=dict(_STRING),
        )
    )
    registered = [v for v in turn_verbs if v]
    if registered:
        variants.append(
            _variant(
                common,
                action="verb",
                target=_nullable(dict(_STRING)),
                verb={"type": "string", "enum": registered},
            )
        )
    if listenable_ids:
        variants.append(
            _variant(
                common,
                action="listen",
                target={"type": "string", "enum": list(listenable_ids)},
                verb=dict(_NULL),
            )
        )
    variants.append(_variant(common, action="none", target=dict(_NULL), verb=dict(_NULL)))
    return {"anyOf": variants}


def summarize_locked_turn_schema(schema: dict[str, Any]) -> list[str]:
    """Short human-readable lines (``action target=... verb=...``) for logs."""
    lines: list[str] = []
    for variant in schema.get("anyOf", []):
        props = variant.get("properties", {})
        action = props.get("action", {}).get("const", "?")
        target = props.get("target", {})
        verb = props.get("verb", {})
        if "const" in target:
            tgt = target["const"]
        elif target.get("type") == "null":
            tgt = "null"
        elif "enum" in target:
            tgt = "[" + ", ".join(target["enum"]) + "]"
        elif "enum" in target.get("anyOf", [{}])[0]:
            tgt = "visible id or null"
        elif "anyOf" in target:
            tgt = "any or null"
        else:
            tgt = "any"
        if "enum" in verb:
            vb = "[" + ", ".join(verb["enum"]) + "]"
        elif verb.get("type") == "null":
            vb = "null"
        else:
            vb = "free text"
        lines.append(f"{action} target={tgt} verb={vb}")
    return lines
