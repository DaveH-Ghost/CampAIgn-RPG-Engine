
"""Provider-agnostic LLM_FORCE_JSON: OpenRouter wrapped strict schema, alias precedence."""

import json
import os

import pytest
from campaign_rpg_engine import (
    get_llm_force_json,
    get_llm_force_json_setting,
    set_llm_force_json,
)
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.llm import client as llm_client
from campaign_rpg_engine.llm.client import build_response_format, get_compound_turn
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.turn_schema import LOCKED_TURN_SCHEMA_NAME
from campaign_rpg_engine.session import Session

FLAT = {
    "reasoning": "ok",
    "move": None,
    "look": None,
    "action": "none",
    "target": None,
    "verb": None,
    "say": None,
}


def _client_returning(calls, content):
    class FakeMessage:
        pass

    FakeMessage.content = content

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
def env(monkeypatch):
    for name in ("LLM_FORCE_JSON", "LOCAL_LLM_FORCE_JSON"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    llm_client.clear_turn_schemas()
    yield monkeypatch
    llm_client.clear_turn_schemas()


def _calls(env, content=None):
    calls: list[dict] = []
    text = content if content is not None else json.dumps(FLAT)
    env.setattr(llm_client, "get_llm_client", lambda: _client_returning(calls, text))
    return calls


def _session():
    area = create_initial_area()
    session = Session(area)
    agent = session.get_active_agent()
    return session, agent


def _no_provider_filtering(call):
    # A reasoning-only extra_body is allowed (LLM_REASONING); provider routing is not.
    extra = call.get("extra_body")
    if extra is not None:
        assert set(extra) == {"reasoning"}
    assert "provider" not in call
    blob = json.dumps(call)
    assert "require_parameters" not in blob
    assert '"provider"' not in blob


# --- setting resolution -------------------------------------------------------


@pytest.mark.parametrize(
    "provider,expected",
    [("local", "json_schema"), ("openrouter", "json"), ("featherless", "json")],
)
def test_default_is_auto_per_provider(env, provider, expected):
    # Neither LLM_FORCE_JSON nor LOCAL_LLM_FORCE_JSON set.
    env.setenv("LLM_PROVIDER", provider)
    assert get_llm_force_json_setting() == "auto"
    assert get_llm_force_json() == expected


@pytest.mark.parametrize("name", ["LLM_FORCE_JSON", "LOCAL_LLM_FORCE_JSON"])
@pytest.mark.parametrize("provider,expected", [("local", "json_schema"), ("openrouter", "json")])
def test_blank_values_use_auto_default(env, name, provider, expected):
    env.setenv("LLM_PROVIDER", provider)
    env.setenv("LLM_FORCE_JSON", "   ")
    env.setenv("LOCAL_LLM_FORCE_JSON", "")
    env.setenv(name, "  ")
    assert get_llm_force_json() == expected


@pytest.mark.parametrize("value", ["auto", "AUTO", "default"])
@pytest.mark.parametrize("provider,expected", [("local", "json_schema"), ("openrouter", "json")])
def test_explicit_auto_resolves_per_provider(env, value, provider, expected):
    env.setenv("LLM_PROVIDER", provider)
    env.setenv("LLM_FORCE_JSON", value)
    assert get_llm_force_json_setting() == "auto"
    assert get_llm_force_json() == expected


def test_setter_accepts_auto(env):
    env.setenv("LLM_FORCE_JSON", "off")  # let monkeypatch restore the setter write
    set_llm_force_json("auto")
    assert os.environ["LLM_FORCE_JSON"] == "auto"
    env.setenv("LLM_PROVIDER", "openrouter")
    assert get_llm_force_json() == "json"


@pytest.mark.parametrize("value", ["off", "0", "false", "no", "none"])
def test_explicit_off_still_turns_it_off(env, value):
    env.setenv("LLM_FORCE_JSON", value)
    assert get_llm_force_json() == "off"


def test_alias_off_and_json_still_turn_it_off(env):
    env.setenv("LOCAL_LLM_FORCE_JSON", "off")
    assert get_llm_force_json() == "off"
    env.setenv("LOCAL_LLM_FORCE_JSON", "json")
    assert get_llm_force_json() == "json"
    # A blank new name still falls back to the alias.
    env.setenv("LLM_FORCE_JSON", "")
    env.setenv("LOCAL_LLM_FORCE_JSON", "off")
    assert get_llm_force_json() == "off"


def test_default_local_sends_locked_schema(env):
    env.setenv("LLM_PROVIDER", "local")
    calls = _calls(env)
    session, agent = _session()
    get_compound_turn(session.build_prompt(agent.id))
    _no_provider_filtering(calls[0])
    fmt = calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == LOCKED_TURN_SCHEMA_NAME


def test_default_openrouter_sends_plain_json(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("OPENROUTER_API_KEY", "test-key")
    calls = _calls(env)
    session, agent = _session()
    get_compound_turn(session.build_prompt(agent.id))
    _no_provider_filtering(calls[0])
    assert calls[0]["response_format"] == {"type": "json_object"}


def test_default_featherless_still_plain_json(env):
    env.setenv("LLM_PROVIDER", "featherless")
    assert build_response_format(AgentCompoundTurn, {"anyOf": []}) == {"type": "json_object"}


@pytest.mark.parametrize(
    "value,expected",
    [
        ("json_schema", "json_schema"),
        ("schema", "json_schema"),
        ("1", "json_schema"),
        ("TRUE", "json_schema"),
        ("on", "json_schema"),
        ("yes", "json_schema"),
        ("json", "json"),
        ("json_object", "json"),
        ("json_schema_static", "json_schema_static"),
        ("static_schema", "json_schema_static"),
        ("static", "json_schema_static"),
        ("off", "off"),
        ("0", "off"),
        ("nonsense", "off"),
    ],
)
def test_new_name_accepts_old_aliases(env, value, expected):
    env.setenv("LLM_FORCE_JSON", value)
    assert get_llm_force_json() == expected


def test_alias_used_when_new_name_unset_or_blank(env):
    env.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    assert get_llm_force_json() == "json_schema"
    env.setenv("LLM_FORCE_JSON", "   ")
    assert get_llm_force_json() == "json_schema"


def test_new_name_wins_over_alias(env):
    env.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    env.setenv("LLM_FORCE_JSON", "off")
    assert get_llm_force_json() == "off"
    env.setenv("LOCAL_LLM_FORCE_JSON", "off")
    env.setenv("LLM_FORCE_JSON", "json_schema_static")
    assert get_llm_force_json() == "json_schema_static"


def test_setter_writes_new_name_and_overrides_alias(env):
    env.setenv("LLM_FORCE_JSON", "off")  # let monkeypatch restore the setter writes
    env.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    set_llm_force_json("static")
    assert get_llm_force_json() == "json_schema_static"
    set_llm_force_json("off")
    assert get_llm_force_json() == "off"
    with pytest.raises(ValueError):
        set_llm_force_json("bogus")


# --- payloads per provider / mode --------------------------------------------


@pytest.mark.parametrize("provider", ["local", "openrouter", "featherless"])
@pytest.mark.parametrize("mode", ["off", "json"])
def test_off_and_json_keep_plain_json_mode(env, provider, mode):
    env.setenv("LLM_PROVIDER", provider)
    env.setenv("LLM_FORCE_JSON", mode)
    assert build_response_format(AgentCompoundTurn, {"anyOf": []}) == {"type": "json_object"}


@pytest.mark.parametrize("mode", ["json_schema", "json_schema_static"])
def test_featherless_always_plain_json(env, mode):
    env.setenv("LLM_PROVIDER", "featherless")
    env.setenv("LLM_FORCE_JSON", mode)
    assert build_response_format(AgentCompoundTurn, {"anyOf": []}) == {"type": "json_object"}


def _has_const(node):
    if isinstance(node, dict):
        return "const" in node or any(_has_const(v) for v in node.values())
    if isinstance(node, list):
        return any(_has_const(v) for v in node)
    return False


def test_openrouter_locked_schema_wrapped_strict(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_FORCE_JSON", "json_schema")
    calls = _calls(env)
    session, agent = _session()
    prompt = session.build_prompt(agent.id)
    get_compound_turn(prompt)
    call = calls[0]
    _no_provider_filtering(call)
    fmt = call["response_format"]
    assert fmt["type"] == "json_schema"
    js = fmt["json_schema"]
    assert js["name"] == LOCKED_TURN_SCHEMA_NAME
    assert js["strict"] is True
    root = js["schema"]
    assert root["type"] == "object"
    assert root["required"] == ["turn"]
    assert root["additionalProperties"] is False
    inner = root["properties"]["turn"]
    assert "anyOf" in inner
    assert not _has_const(inner)
    locked = session.build_turn_response_schema(agent.id)
    assert len(inner["anyOf"]) == len(locked["anyOf"])
    for variant in inner["anyOf"]:
        assert variant["additionalProperties"] is False
        assert set(variant["required"]) == set(variant["properties"])


def test_openrouter_locked_mode_without_prompt_schema_falls_back_to_static(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_FORCE_JSON", "json_schema")
    fmt = build_response_format(AgentCompoundTurn, None)
    assert fmt["json_schema"]["name"] == "AgentCompoundTurn"


def test_openrouter_static_schema_wrapped_not_strict(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_FORCE_JSON", "json_schema_static")
    calls = _calls(env)
    session, agent = _session()
    get_compound_turn(session.build_prompt(agent.id))
    _no_provider_filtering(calls[0])
    js = calls[0]["response_format"]["json_schema"]
    assert js["name"] == "AgentCompoundTurn"
    assert js["strict"] is False
    assert js["schema"]["properties"]["turn"] == AgentCompoundTurn.model_json_schema()
    assert js["schema"]["additionalProperties"] is False


@pytest.mark.parametrize("mode", ["json_schema", "json_schema_static"])
def test_local_schema_payload_unchanged_no_wrapper(env, mode):
    env.setenv("LLM_PROVIDER", "local")
    env.setenv("LLM_FORCE_JSON", mode)
    calls = _calls(env)
    session, agent = _session()
    get_compound_turn(session.build_prompt(agent.id))
    fmt = calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert "strict" not in fmt["json_schema"]
    schema = fmt["json_schema"]["schema"]
    assert "turn" not in schema.get("properties", {})
    if mode == "json_schema":
        assert fmt["json_schema"]["name"] == LOCKED_TURN_SCHEMA_NAME
        assert schema == session.build_turn_response_schema(agent.id)
        assert _has_const(schema)
    else:
        assert schema == AgentCompoundTurn.model_json_schema()


def test_local_alias_still_works_with_new_name(env):
    env.setenv("LLM_PROVIDER", "local")
    env.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    assert build_response_format(AgentCompoundTurn)["type"] == "json_schema"


# --- unwrap parsing -------------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"turn": FLAT}),
        json.dumps(FLAT),
        "``` json\n" + json.dumps({"turn": FLAT}) + "\n```",
    ],
)
def test_openrouter_parses_wrapped_and_flat_replies(env, content):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_FORCE_JSON", "json_schema")
    _calls(env, content)
    session, agent = _session()
    result = get_compound_turn(session.build_prompt(agent.id))
    assert result.parsed.action == "none"
    assert result.parsed.reasoning == "ok"


def test_unwrap_only_when_wrapper_sent(env):
    env.setenv("LLM_PROVIDER", "local")
    env.setenv("LLM_FORCE_JSON", "json_schema")
    _calls(env, json.dumps({"turn": FLAT}))
    session, agent = _session()
    with pytest.raises(llm_client.LLMParseError):
        get_compound_turn(session.build_prompt(agent.id))


def test_unwrap_helper_leaves_other_shapes():
    assert llm_client.unwrap_wrapped_turn("not json") == "not json"
    both = json.dumps({"turn": FLAT, "reasoning": "x"})
    assert llm_client.unwrap_wrapped_turn(both) == both
    assert json.loads(llm_client.unwrap_wrapped_turn(json.dumps({"turn": FLAT}))) == FLAT
