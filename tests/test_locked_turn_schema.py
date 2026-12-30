"""Per-turn locked-verb response schema (2.0 dev, TODO "Per-target locked verbs")."""

import json

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args, create_object_from_args
from campaign_rpg_engine.llm import client as llm_client
from campaign_rpg_engine.llm.client import (
    build_response_format,
    get_compound_turn,
    get_structured_turn,
)
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.turn_schema import (
    LOCKED_TURN_SCHEMA_NAME,
    TURN_KEYS,
    build_locked_turn_schema,
    summarize_locked_turn_schema,
)
from campaign_rpg_engine.session import Session

ALLOWED_KEYWORDS = {
    "type",
    "enum",
    "const",
    "anyOf",
    "required",
    "properties",
    "additionalProperties",
    "items",  # arrays: to / tone (plain JSON Schema, supported by strict mode and grammars)
}


def _cookie_area():
    area = create_initial_area()
    agent = area.get_agent()
    agent.position = (0, 0)
    create_object_from_args(
        area,
        'name "Cookie" pdesc "A cookie." desc "Tasty." at 1,0 '
        "action eat range 1 handler delete_self "
        'result "Yum." passive "{actor} ate it."',
    )
    create_object_from_args(
        area,
        'name "Far Cookie" pdesc "A cookie." desc "Tasty." at 4,4 '
        "action eat range 1 handler delete_self "
        'result "Yum." passive "{actor} ate it."',
    )
    create_object_from_args(area, 'name "Rock" pdesc "A rock." desc "Just a rock." at 4,0')
    create_agent_from_args(area, 'name "Goblin" personality "x" at 0,4')
    return area, agent


def _obj(area, object_id):
    return next((o for o in area.get_objects() if o.id == object_id), None)


def _ids_by_name(area):
    return {o.name: o.id for o in area.get_objects()}


def _variants(schema, action):
    return [v for v in schema["anyOf"] if v["properties"]["action"]["const"] == action]


def _interact_map(schema):
    return {
        v["properties"]["target"]["const"]: v["properties"]["verb"]["enum"]
        for v in _variants(schema, "interact")
    }


def _walk_keywords(node, found):
    if isinstance(node, dict):
        for key, value in node.items():
            found.add(key)
            if key == "properties":
                for sub in value.values():
                    _walk_keywords(sub, found)
            else:
                _walk_keywords(value, found)
    elif isinstance(node, list):
        for item in node:
            _walk_keywords(item, found)


def test_interact_targets_paired_with_real_actions():
    from campaign_rpg_engine.perception import build_passive_vision

    area, agent = _cookie_area()
    agent.move_speed = 1
    ids = _ids_by_name(area)
    assert "[far] eat" in build_passive_vision(agent, area)
    schema = build_locked_turn_schema(agent, area)
    imap = _interact_map(schema)
    assert imap[ids["Cookie"]] == ["eat"]
    # [far] actions stay in the enum (interact walks closer; engine validates range).
    assert imap[ids["Far Cookie"]] == ["eat"]
    assert imap[ids["Ceramic Ball"]] == sorted(
        n
        for n, a in _obj(area, ids["Ceramic Ball"]).actions.items()
        if a.enabled and a.kind != "trigger"
    )


def test_non_interactable_hidden_disabled_and_agents_excluded():
    area, agent = _cookie_area()
    ids = _ids_by_name(area)
    ball = _obj(area, ids["Ceramic Ball"])
    for action in ball.actions.values():
        action.enabled = False
    _obj(area, ids["Far Cookie"]).hidden = True
    schema = build_locked_turn_schema(agent, area)
    imap = _interact_map(schema)
    assert ids["Rock"] not in imap
    assert ids["Ceramic Ball"] not in imap
    assert ids["Far Cookie"] not in imap
    assert not any(t.startswith("agent_") for t in imap)
    # Visible-but-inert objects can still be looked at / emoted at.
    look_enum = _variants(schema, "none")[0]["properties"]["look"]["anyOf"][0]["enum"]
    assert ids["Rock"] in look_enum
    assert ids["Far Cookie"] not in look_enum
    assert any(i.startswith("agent_") for i in look_enum)


def test_escape_hatches_present():
    area, agent = _cookie_area()
    schema = build_locked_turn_schema(agent, area, turn_verbs=["give"])
    actions = [v["properties"]["action"]["const"] for v in schema["anyOf"]]
    assert {"emote", "verb", "none"} <= set(actions)
    emote = _variants(schema, "emote")[0]["properties"]
    assert emote["verb"] == {"type": "string"}
    assert {"type": "null"} in emote["target"]["anyOf"]
    none = _variants(schema, "none")[0]["properties"]
    assert none["target"] == {"type": "null"} and none["verb"] == {"type": "null"}
    assert _variants(schema, "verb")[0]["properties"]["verb"]["enum"] == ["give"]
    for variant in schema["anyOf"]:
        props = variant["properties"]
        assert list(props) == list(TURN_KEYS)
        assert variant["required"] == list(TURN_KEYS)
        assert variant["additionalProperties"] is False
        assert {"type": "null"} in props["move"]["anyOf"]
        assert {"type": "string"} in props["move"]["anyOf"]
        assert {"type": "string"} in props["say"]["anyOf"]


def test_no_verb_variant_without_registered_verbs():
    area, agent = _cookie_area()
    schema = build_locked_turn_schema(agent, area, turn_verbs=[])
    assert not _variants(schema, "verb")


def test_only_widely_supported_keywords():
    area, agent = _cookie_area()
    found: set[str] = set()
    _walk_keywords(build_locked_turn_schema(agent, area, turn_verbs=["give"]), found)
    assert found <= ALLOWED_KEYWORDS
    json.dumps(build_locked_turn_schema(agent, area))


def test_eaten_cookie_disappears_next_turn():
    area, agent = _cookie_area()
    ids = _ids_by_name(area)
    session = Session(area, active_agent_id=agent.id)
    assert ids["Cookie"] in _interact_map(session.build_turn_response_schema(agent.id))
    turn = AgentCompoundTurn(
        reasoning="eat it", action="interact", target=ids["Cookie"], verb="eat"
    )
    session.run_compound_turn(turn, agent_id=agent.id)
    assert _obj(area, ids["Cookie"]) is None
    imap = _interact_map(session.build_turn_response_schema(agent.id))
    assert ids["Cookie"] not in imap
    assert ids["Far Cookie"] in imap


def test_summary_lines():
    area, agent = _cookie_area()
    ids = _ids_by_name(area)
    lines = summarize_locked_turn_schema(build_locked_turn_schema(agent, area, turn_verbs=[]))
    assert f"interact target={ids['Cookie']} verb=[eat]" in lines
    assert "none target=null verb=null" in lines
    assert "emote target=any or null verb=free text" in lines


def test_session_schema_falls_back_to_none_on_error(monkeypatch):
    area, agent = _cookie_area()
    session = Session(area, active_agent_id=agent.id)

    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr("campaign_rpg_engine.llm.turn_schema.build_locked_turn_schema", boom)
    assert session.build_turn_response_schema(agent.id) is None


# --- client wiring -------------------------------------------------------------


def _fake_turn_client(calls):
    class FakeMessage:
        content = (
            '{"reasoning": "ok", "move": null, "look": null, "action": "none",'
            ' "target": null, "verb": null, "say": null}'
        )

    class FakeChoice:
        message = FakeMessage()

    class FakeResponse:
        choices = [FakeChoice()]
        usage = None

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            calls.append(kwargs)
            return FakeResponse()

    return type(
        "FakeClient", (), {"chat": type("Chat", (), {"completions": FakeCompletions()})()}
    )()


@pytest.fixture
def turn_calls(monkeypatch):
    calls: list[dict] = []
    monkeypatch.setenv("LLM_PROVIDER", "local")
    monkeypatch.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    monkeypatch.setattr(llm_client, "get_llm_client", lambda: _fake_turn_client(calls))
    llm_client.clear_turn_schemas()
    yield calls
    llm_client.clear_turn_schemas()


def test_local_payload_carries_dynamic_schema_from_build_prompt(turn_calls):
    area, agent = _cookie_area()
    ids = _ids_by_name(area)
    session = Session(area, active_agent_id=agent.id)
    prompt = session.build_prompt(agent.id)
    result = get_compound_turn(prompt)
    assert result.parsed.action == "none"
    fmt = turn_calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == LOCKED_TURN_SCHEMA_NAME
    sent = fmt["json_schema"]["schema"]
    assert _interact_map(sent)[ids["Cookie"]] == ["eat"]
    assert sent == session.build_turn_response_schema(agent.id)


def test_explicit_response_schema_wins(turn_calls):
    custom = {"anyOf": [{"type": "object", "properties": {}, "required": []}]}
    get_compound_turn("some prompt", response_schema=custom)
    assert turn_calls[0]["response_format"]["json_schema"]["schema"] == custom


def test_unknown_prompt_falls_back_to_static_schema(turn_calls):
    get_compound_turn("prompt nobody built")
    fmt = turn_calls[0]["response_format"]
    assert fmt["json_schema"]["name"] == "AgentCompoundTurn"
    assert fmt["json_schema"]["schema"] == AgentCompoundTurn.model_json_schema()


def test_build_failure_falls_back_to_static_schema(turn_calls, monkeypatch):
    area, agent = _cookie_area()
    session = Session(area, active_agent_id=agent.id)

    def boom(*_a, **_k):
        raise RuntimeError("boom")

    monkeypatch.setattr("campaign_rpg_engine.llm.turn_schema.build_locked_turn_schema", boom)
    get_compound_turn(session.build_prompt(agent.id))
    assert turn_calls[0]["response_format"]["json_schema"]["name"] == "AgentCompoundTurn"


def test_static_mode_keeps_static_schema(turn_calls, monkeypatch):
    monkeypatch.setenv("LOCAL_LLM_FORCE_JSON", "json_schema_static")
    area, agent = _cookie_area()
    session = Session(area, active_agent_id=agent.id)
    get_compound_turn(session.build_prompt(agent.id))
    assert turn_calls[0]["response_format"]["json_schema"]["name"] == "AgentCompoundTurn"


def test_featherless_never_gets_dynamic_schema(turn_calls, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "featherless")
    area, agent = _cookie_area()
    session = Session(area, active_agent_id=agent.id)
    prompt = session.build_prompt(agent.id)
    assert llm_client.lookup_turn_schema(prompt) is None
    get_compound_turn(prompt, response_schema={"anyOf": []})
    assert turn_calls[0]["response_format"] == {"type": "json_object"}


def test_openrouter_gets_dynamic_schema_wrapped(turn_calls, monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    area, agent = _cookie_area()
    session = Session(area, active_agent_id=agent.id)
    prompt = session.build_prompt(agent.id)
    assert llm_client.lookup_turn_schema(prompt) == session.build_turn_response_schema(agent.id)
    get_compound_turn(prompt)
    fmt = turn_calls[0]["response_format"]
    assert fmt["json_schema"]["name"] == LOCKED_TURN_SCHEMA_NAME
    assert fmt["json_schema"]["strict"] is True


def test_build_response_format_json_mode_ignores_schema(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "local")
    monkeypatch.setenv("LOCAL_LLM_FORCE_JSON", "json")
    assert build_response_format(AgentCompoundTurn, {"anyOf": []}) == {"type": "json_object"}


def test_get_structured_turn_accepts_response_schema(turn_calls):
    custom = {"anyOf": [{"type": "object"}]}
    get_structured_turn("p", AgentCompoundTurn, response_schema=custom)
    assert turn_calls[0]["response_format"]["json_schema"]["schema"] == custom
