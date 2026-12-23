"""OpenRouter session id header (sticky routing for prompt caching)."""

import json
from types import SimpleNamespace

import pytest
from campaign_rpg_engine import get_llm_session_id, set_llm_session_id
from campaign_rpg_engine.llm import client as llm_client
from campaign_rpg_engine.llm.client import (
    OPENROUTER_SESSION_HEADER,
    build_openrouter_session_headers,
    get_structured_turn,
    get_text_completion,
)
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

FLAT = {
    "reasoning": "ok",
    "move": None,
    "look": None,
    "action": "none",
    "target": None,
    "verb": None,
    "say": None,
}


def _client(calls):
    class FakeResponse:
        choices = [SimpleNamespace(message=SimpleNamespace(content=json.dumps(FLAT)))]
        usage = None

    class FakeCompletions:
        @staticmethod
        def create(**kwargs):
            calls.append(kwargs)
            return FakeResponse()

    return SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("LLM_REASONING", raising=False)
    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    monkeypatch.setattr(llm_client, "_llm_session_id", None)
    calls: list[dict] = []
    monkeypatch.setattr(llm_client, "get_llm_client", lambda: _client(calls))
    yield monkeypatch, calls


def test_openrouter_requests_share_one_session_header(env):
    monkeypatch, calls = env
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    get_structured_turn("prompt one", AgentCompoundTurn)
    get_structured_turn("prompt two", AgentCompoundTurn)
    get_text_completion("summary prompt")
    ids = {call["extra_headers"][OPENROUTER_SESSION_HEADER] for call in calls}
    assert len(ids) == 1
    session_id = ids.pop()
    assert session_id == get_llm_session_id()
    assert session_id.startswith("campaign-")
    assert len(session_id) <= 256


def test_session_header_never_filters_providers(env):
    monkeypatch, calls = env
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("LLM_REASONING", "off")
    get_structured_turn("prompt", AgentCompoundTurn)
    call = calls[0]
    assert call["extra_body"] == {"reasoning": {"effort": "none"}}
    blob = json.dumps(call, default=str)
    assert '"provider"' not in blob
    assert "require_parameters" not in blob
    assert "allow_fallbacks" not in blob


@pytest.mark.parametrize("provider", ["featherless", "local"])
def test_session_header_only_for_openrouter(env, provider):
    monkeypatch, calls = env
    monkeypatch.setenv("LLM_PROVIDER", provider)
    assert build_openrouter_session_headers() is None
    get_structured_turn("prompt", AgentCompoundTurn)
    get_text_completion("prompt")
    for call in calls:
        assert "extra_headers" not in call


def test_set_llm_session_id(env):
    monkeypatch, calls = env
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    set_llm_session_id("  game-42  ")
    assert get_llm_session_id() == "game-42"
    set_llm_session_id("x" * 300)
    assert len(get_llm_session_id()) == 256
    first = get_llm_session_id()
    set_llm_session_id(None)
    assert get_llm_session_id() != first
    assert get_llm_session_id().startswith("campaign-")
    set_llm_session_id("")
    assert build_openrouter_session_headers() is None
    get_structured_turn("prompt", AgentCompoundTurn)
    assert "extra_headers" not in calls[0]
