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
    for name in ("LOCAL_LLM_BASE_URL", "LOCAL_LLM_API_KEY", "LOCAL_LLM_MODEL"):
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
        {"base_url": "http://localhost:11434/v1", "api_key": "local"}
    ]


def test_local_client_custom_base_url_and_key(local_env):
    local_env.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:1234/v1")
    local_env.setenv("LOCAL_LLM_API_KEY", "secret")
    get_llm_client()
    assert _RecordingOpenAI.instances == [
        {"base_url": "http://127.0.0.1:1234/v1", "api_key": "secret"}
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
    assert calls[0]["response_format"] == {"type": "json_object"}
