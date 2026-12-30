"""Parity: the locked-verb schema never grammar-blocks an action the engine accepts.

A schema that misses a valid action is a real break (the model would be
unable to take it), so these tests brute-force every target + verb candidate
in several scenes and check, independently of how the schema is built, that
everything the engine accepts this turn validates against the per-turn schema.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest
from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.actions import interact as interact_mod
from campaign_rpg_engine.actions.interact import validate_interact_request
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args, create_object_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.turn_schema import build_locked_turn_schema
from campaign_rpg_engine.object_action import ObjectAction
from campaign_rpg_engine.perception import build_passive_vision, perform_look
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.turn_verbs import registry as verb_registry
from campaign_rpg_engine.turn_verbs.registry import TurnVerbRegistration

COOKIE_SCENE = Path(__file__).parent / "fixtures" / "scenes" / "cookie_contest_scene.json"

# Texts the engine returns when it rejects an interact before doing anything.
INTERACT_REJECTIONS = (
    "That object does not exist.",
    "is not an action you can perform on",
    "is a trigger, not an interact action",
    "is not available on",
    "from here.",
)


# --- a tiny validator for the JSON Schema subset the builder may use ----------


def matches(schema: dict, value) -> bool:
    if "anyOf" in schema:
        return any(matches(s, value) for s in schema["anyOf"])
    if "const" in schema and value != schema["const"]:
        return False
    if "enum" in schema and value not in schema["enum"]:
        return False
    kind = schema.get("type")
    if kind == "null" and value is not None:
        return False
    if kind == "string" and not isinstance(value, str):
        return False
    if kind == "array":
        if not isinstance(value, list):
            return False
        return all(matches(schema.get("items", {}), item) for item in value)
    if kind == "object":
        if not isinstance(value, dict):
            return False
        props = schema.get("properties", {})
        if any(k not in value for k in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and any(k not in props for k in value):
            return False
        return all(matches(props[k], v) for k, v in value.items() if k in props)
    return True


def turn_dict(**fields) -> dict:
    base = {
        "reasoning": "r",
        "move": None,
        "look": None,
        "action": "none",
        "target": None,
        "verb": None,
        "to": None,
        "say": None,
        "shout": None,
        "tone": None,
    }
    base.update(fields)
    return base


# --- scenes -------------------------------------------------------------------


def default_scene() -> Session:
    area = create_initial_area()
    return Session(area, active_agent_id=area.get_agent().id)


def cookie_scene() -> Session:
    return Session.from_snapshot(json.loads(COOKIE_SCENE.read_text(encoding="utf-8")))


def synthetic_scene() -> Session:
    area = create_initial_area()
    hero = area.get_agent()
    hero.move_speed = 1  # makes the far chest's actions [far]
    chest, err = create_object_from_args(
        area,
        'name "Chest" pdesc "A chest." desc "Old oak." at 4,4 '
        'action open range 1 result "It creaks open." passive "{actor} opens the chest."',
    )
    assert chest is not None, err
    chest.actions["kick"] = ObjectAction(name="kick", range=1, result="Thud.", passive_result="")
    chest.actions["search"] = ObjectAction(
        name="search", range=1, result="Dust.", passive_result=""
    )
    chest.actions["unlock"] = ObjectAction(
        name="unlock", range=1, result="Click.", passive_result="", enabled=False
    )
    chest.actions["snap"] = ObjectAction(
        name="snap", range=0, result="Snap.", passive_result="", kind="trigger"
    )
    secret, err = create_object_from_args(
        area,
        'name "Secret Lever" pdesc "A lever." desc "Hidden." at 0,4 '
        'action pull range 1 result "Clunk." passive "{actor} pulls a lever."',
    )
    assert secret is not None, err
    secret.hidden = True
    create_agent_from_args(area, 'name "Goblin" personality "x" at 0,0')
    create_agent_from_args(area, 'name "Mimic" personality "y" at 4,0')
    assert "[far] open" in build_passive_vision(hero, area)
    return Session(area, active_agent_id=hero.id)


SCENES = {"default": default_scene, "cookie_contest": cookie_scene, "synthetic": synthetic_scene}


def _all_agents(session: Session):
    return [a for area in session.areas.values() for a in area.agents]


def _candidates(session: Session) -> tuple[list[str], list[str]]:
    ids: set[str] = {"obj_does_not_exist", "agent_nobody", "not an id"}
    verbs: set[str] = {"eat", "look", "talk", "give", "nonsense"}
    for area in session.areas.values():
        for obj in area.get_objects():
            ids.add(obj.id)
            verbs.update(obj.actions)
        ids.update(a.id for a in area.agents)
    return sorted(ids), sorted(verbs)


def _cases():
    for scene in SCENES:
        for agent_index in range(2):
            yield scene, agent_index


@pytest.fixture
def give_verb(monkeypatch):
    """A registered special/inventory-style turn verb that targets agents."""
    reg = TurnVerbRegistration(executor=lambda *_a: "You hand it over.")
    monkeypatch.setitem(verb_registry._REGISTRY, "give_item", reg)
    return "give_item"


def _scene_agent(scene: str, agent_index: int):
    session = SCENES[scene]()
    agents = _all_agents(session)
    if agent_index >= len(agents):
        pytest.skip(f"{scene} has only {len(agents)} agent(s)")
    agent = agents[agent_index]
    return session, agent, session.get_area_for_agent(agent)


# --- parity tests ---------------------------------------------------------------


@pytest.mark.parametrize(("scene", "agent_index"), list(_cases()))
def test_every_engine_accepted_interact_is_allowed(scene, agent_index, give_verb):
    session, agent, area = _scene_agent(scene, agent_index)
    schema = build_locked_turn_schema(agent, area)
    ids, verbs = _candidates(session)
    accepted = 0
    for target in ids:
        for verb in verbs:
            ok = not isinstance(validate_interact_request(agent, area, target, verb), ActionOutcome)
            allowed = matches(schema, turn_dict(action="interact", target=target, verb=verb))
            assert allowed == ok, (
                f"{scene}/{agent.id}: {target} {verb} engine={ok} schema={allowed}"
            )
            accepted += ok
    if scene != "default" or agent_index == 0:
        assert accepted, "scene should have at least one valid interact"


@pytest.mark.parametrize(("scene", "agent_index"), list(_cases()))
def test_schema_blocked_interacts_are_rejected_end_to_end(scene, agent_index):
    """Everything the schema blocks is rejected by a real engine turn (deep copy)."""
    session, agent, area = _scene_agent(scene, agent_index)
    schema = build_locked_turn_schema(agent, area)
    ids, verbs = _candidates(session)
    for target in ids:
        for verb in verbs:
            if matches(schema, turn_dict(action="interact", target=target, verb=verb)):
                continue
            sim = copy.deepcopy(session)
            sim_agent = sim.get_agent(agent.id)
            start = sim_agent.position
            turn = AgentCompoundTurn(reasoning="r", action="interact", target=target, verb=verb)
            result = sim.run_compound_turn(turn, agent_id=agent.id)
            steps = [s for s in result.record.steps if s.kind == "interact"]
            assert steps, f"{target} {verb}: no interact step"
            text = str(steps[0].result)
            assert any(r in text for r in INTERACT_REJECTIONS), (
                f"{scene}/{agent.id}: schema blocks {target} {verb} but engine said {text!r}"
            )
            assert sim_agent.position == start


@pytest.mark.parametrize(("scene", "agent_index"), list(_cases()))
def test_every_engine_accepted_look_is_allowed(scene, agent_index):
    session, agent, area = _scene_agent(scene, agent_index)
    schema = build_locked_turn_schema(agent, area)
    ids, _ = _candidates(session)
    assert matches(schema, turn_dict(look=None))
    for target in ids:
        sim = copy.deepcopy(session)
        sim_agent = sim.get_agent(agent.id)
        outcome = perform_look(sim_agent, sim.get_area_for_agent(sim_agent), target)
        engine_ok = not outcome.result.startswith("You don't see anything like that")
        if engine_ok:
            assert matches(schema, turn_dict(look=target)), f"{scene}: look {target} blocked"


@pytest.mark.parametrize(("scene", "agent_index"), list(_cases()))
def test_escape_hatches_and_agent_targets(scene, agent_index, give_verb):
    session, agent, area = _scene_agent(scene, agent_index)
    schema = build_locked_turn_schema(agent, area)
    others = [a.id for a in _all_agents(session) if a.id != agent.id]
    ids, _ = _candidates(session)
    # none, and move/say free text
    assert matches(schema, turn_dict())
    assert matches(schema, turn_dict(move="2,3", say="Hello!"))
    assert matches(schema, turn_dict(move="obj_anything", say=None))
    # emote: undirected, at any entity, or at free text
    for target in [None, "the moon", *ids, *others]:
        assert matches(schema, turn_dict(action="emote", target=target, verb="waved"))
    # registered verbs (special / inventory ids), at agents, free text or nothing
    for verb in verb_registry.list_registered_turn_verbs():
        for target in [None, "apple", *others]:
            assert matches(schema, turn_dict(action="verb", target=target, verb=verb))
    # agents are never interact targets, and the engine agrees
    for other in others:
        assert not matches(schema, turn_dict(action="interact", target=other, verb="eat"))
        assert isinstance(validate_interact_request(agent, area, other, "eat"), ActionOutcome)


def test_engine_pydantic_parse_accepts_every_schema_variant(give_verb):
    """Every shape the schema allows parses as AgentCompoundTurn (no JSON failures)."""
    session = synthetic_scene()
    agent = session.get_active_agent()
    schema = build_locked_turn_schema(agent, session.get_area_for_agent(agent))
    for variant in schema["anyOf"]:
        props = variant["properties"]
        action = props["action"]["const"]
        target = props["target"].get("const")
        verbs = props["verb"].get("enum") or (
            [None] if props["verb"].get("type") == "null" else ["waved"]
        )
        for verb in verbs:
            data = turn_dict(action=action, target=target, verb=verb)
            assert matches(schema, data)
            AgentCompoundTurn.model_validate(data)


def test_eaten_cookie_leaves_engine_and_schema_together():
    session = cookie_scene()
    agent = _all_agents(session)[0]
    area = session.get_area_for_agent(agent)
    cookie = next(o for o in area.get_objects() if o.id.startswith("obj_cookie_"))
    turn = AgentCompoundTurn(reasoning="r", action="interact", target=cookie.id, verb="eat")
    session.run_compound_turn(turn, agent_id=agent.id)
    for who in _all_agents(session):
        schema = build_locked_turn_schema(who, session.get_area_for_agent(who))
        assert not matches(schema, turn_dict(action="interact", target=cookie.id, verb="eat"))
        assert isinstance(
            validate_interact_request(who, session.get_area_for_agent(who), cookie.id, "eat"),
            ActionOutcome,
        )


def test_interact_phases_uses_the_shared_validator(monkeypatch):
    """Guard: the engine path really goes through validate_interact_request."""
    sentinel = ActionOutcome(result="sentinel rejection")
    monkeypatch.setattr(interact_mod, "validate_interact_request", lambda *_a: sentinel)
    area = create_initial_area()
    agent = area.get_agent()
    result = interact_mod.interact_phases(agent, area, "obj_ball_01", "kick")
    assert result.outcome is sentinel
