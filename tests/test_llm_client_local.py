"""Local provider (OpenAI-compatible local servers such as Ollama)."""

import pytest
from campaign_rpg_engine.llm import client as llm_client
from campaign_rpg_engine.llm.client import (
    get_llm_client,
    get_llm_provider,
    get_structured_turn,
    resolve_llm_model,
)
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn


class _RecordingOpenAI:
    instances: list[dict] = []

    def __init__(self, **kwargs):
        _RecordingOpenAI.instances.append(kwargs)


@pytest.fixture
def local_env(monkeypatch):
    for name in (
        "LOCAL_LLM_BASE_URL",
        "LOCAL_LLM_API_KEY",
        "LOCAL_LLM_MODEL",
        "LLM_FORCE_JSON",
        "LOCAL_LLM_FORCE_JSON",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "local")
    _RecordingOpenAI.instances = []
    monkeypatch.setattr(llm_client, "OpenAI", _RecordingOpenAI)
    return monkeypatch


def test_provider_local(local_env):
    assert get_llm_provider() == "local"


def test_provider_ollama_alias(local_env):
    local_env.setenv("LLM_PROVIDER", " Ollama ")
    assert get_llm_provider() == "local"


def test_unknown_provider_still_falls_back_to_openrouter(local_env):
    local_env.setenv("LLM_PROVIDER", "something-else")
    assert get_llm_provider() == "openrouter"


def test_local_client_defaults(local_env):
    get_llm_client()
    assert _RecordingOpenAI.instances == [
        {
            "base_url": "http://localhost:11434/v1",
            "api_key": "local",
            "timeout": 300.0,
            "max_retries": 1,
        }
    ]


def test_local_client_custom_base_url_and_key(local_env):
    local_env.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    local_env.setenv("LOCAL_LLM_API_KEY", "secret")
    get_llm_client()
    assert _RecordingOpenAI.instances == [
        {
            "base_url": "http://127.0.0.1:1234/v1",
            "api_key": "secret",
            "timeout": 300.0,
            "max_retries": 1,
        }
    ]


def test_local_client_needs_no_cloud_keys(local_env):
    local_env.delenv("OPENROUTER_API_KEY", raising=False)
    local_env.delenv("FEATHERLESS_API_KEY", raising=False)
    get_llm_client()
    assert len(_RecordingOpenAI.instances) == 1


def test_local_model_from_env(local_env):
    local_env.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    assert resolve_llm_model() == "qwen2.5:7b"
    assert resolve_llm_model("llama3.2") == "llama3.2"


def test_local_model_required(local_env):
    with pytest.raises(RuntimeError, match="LOCAL_LLM_MODEL"):
        resolve_llm_model()


def test_local_structured_turn_uses_local_model(local_env):
    calls = []

    class FakeMessage:
        content = (
            '{"reasoning": "ok", "move": null, "look": null, "say": null,'
            ' "action": "none", "target": null, "verb": null}'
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

    class FakeClient:
        chat = type("Chat", (), {"completions": FakeCompletions()})()

    local_env.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    local_env.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    local_env.setattr(llm_client, "get_llm_client", lambda: FakeClient())

    result = get_structured_turn("prompt", AgentCompoundTurn)
    assert result.parsed.action == "none"
    assert calls[0]["model"] == "qwen2.5:7b"
    # Default structured-output mode is json_schema: static schema here, since no
    # per-turn schema was passed or remembered for this prompt.
    fmt = calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "AgentCompoundTurn"


# --- opt-in forced JSON (LOCAL_LLM_FORCE_JSON) --------------------------------


def _fake_turn_client(calls):
    class FakeMessage:
        content = (
            '{"reasoning": "ok", "move": null, "look": null, "say": null,'
            ' "action": "none", "target": null, "verb": null}'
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
def turn_calls(local_env):
    calls: list[dict] = []
    local_env.delenv("LOCAL_LLM_FORCE_JSON", raising=False)
    local_env.delenv("LLM_FORCE_JSON", raising=False)
    local_env.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    local_env.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    local_env.setattr(llm_client, "get_llm_client", lambda: _fake_turn_client(calls))
    return calls


@pytest.mark.parametrize("value", ["1", "true", "on", "yes", "json_schema", "SCHEMA"])
def test_local_force_json_schema_sends_turn_schema(turn_calls, local_env, value):
    local_env.setenv("LOCAL_LLM_FORCE_JSON", value)
    result = get_structured_turn("prompt", AgentCompoundTurn)
    assert result.parsed.action == "none"
    fmt = turn_calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    schema = fmt["json_schema"]["schema"]
    assert fmt["json_schema"]["name"] == "AgentCompoundTurn"
    assert schema["properties"]["action"]["enum"] == ["interact", "emote", "verb", "listen", "none"]
    assert set(schema["required"]) == {"reasoning", "action"}
    assert {"move", "look", "say", "target", "verb"} <= set(schema["properties"])


@pytest.mark.parametrize("value", ["json", "json_object"])
def test_local_force_json_object_keeps_json_mode(turn_calls, local_env, value):
    local_env.setenv("LOCAL_LLM_FORCE_JSON", value)
    get_structured_turn("prompt", AgentCompoundTurn)
    assert turn_calls[0]["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("value", ["0", "false", "off", "nonsense"])
def test_local_force_json_explicit_off_keeps_json_mode(turn_calls, local_env, value):
    local_env.setenv("LOCAL_LLM_FORCE_JSON", value)
    get_structured_turn("prompt", AgentCompoundTurn)
    assert turn_calls[0]["response_format"] == {"type": "json_object"}


def test_local_force_json_default_is_locked_schema(turn_calls, local_env):
    # Nothing set: the default is json_schema (static fallback, no prompt schema here).
    get_structured_turn("prompt", AgentCompoundTurn)
    fmt = turn_calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert fmt["json_schema"]["name"] == "AgentCompoundTurn"


def test_force_json_featherless_keeps_json_mode(turn_calls, local_env):
    local_env.setenv("LLM_PROVIDER", "featherless")
    local_env.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    get_structured_turn("prompt", AgentCompoundTurn)
    assert turn_calls[0]["response_format"] == {"type": "json_object"}


def test_force_json_alias_now_applies_to_openrouter_wrapped(turn_calls, local_env):
    # Since LLM_FORCE_JSON became provider-agnostic, the old alias also reaches
    # OpenRouter: static schema (no per-turn schema passed here), wrapped.
    local_env.setenv("LLM_PROVIDER", "openrouter")
    local_env.setenv("LOCAL_LLM_FORCE_JSON", "json_schema")
    get_structured_turn("prompt", AgentCompoundTurn)
    fmt = turn_calls[0]["response_format"]
    assert fmt["type"] == "json_schema"
    assert list(fmt["json_schema"]["schema"]["properties"]) == ["turn"]
    extra = turn_calls[0].get("extra_body")
    assert extra is None or set(extra) == {"reasoning"}
    assert "provider" not in turn_calls[0]
