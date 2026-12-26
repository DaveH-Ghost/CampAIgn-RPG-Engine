"""LLM request time limit: a hanging provider must not freeze the game."""

from __future__ import annotations

import openai
import pytest
from campaign_rpg_engine import LLMTimeoutError, get_llm_request_timeout
from campaign_rpg_engine.llm import client as llm_client


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("LLM_REQUEST_TIMEOUT", raising=False)
    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("FEATHERLESS_API_KEY", "test-key")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    return monkeypatch


@pytest.mark.parametrize(
    "provider,expected", [("openrouter", 90.0), ("featherless", 90.0), ("local", 300.0)]
)
def test_default_timeout_per_provider(env, provider, expected):
    env.setenv("LLM_PROVIDER", provider)
    assert get_llm_request_timeout() == expected


@pytest.mark.parametrize(
    "value,expected",
    [("45", 45.0), ("12.5", 12.5), ("0", None), ("off", None), ("-3", None), ("junk", 90.0)],
)
def test_timeout_setting(env, value, expected):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_REQUEST_TIMEOUT", value)
    assert get_llm_request_timeout() == expected


@pytest.mark.parametrize("provider", ["openrouter", "featherless", "local"])
def test_client_gets_timeout_and_one_retry(env, provider):
    env.setenv("LLM_PROVIDER", provider)
    env.setenv("LLM_REQUEST_TIMEOUT", "42")
    client = llm_client.get_llm_client()
    assert client.timeout == 42.0
    assert client.max_retries == 1


def _timeout_error() -> openai.APITimeoutError:
    """An APITimeoutError without building an HTTP request object.

    openai 2.x uses httpx and 3.x uses httpx2, so the test does not import
    either; the engine only checks the exception type.
    """
    exc = openai.APITimeoutError.__new__(openai.APITimeoutError)
    Exception.__init__(exc, "Request timed out.")
    return exc


def _hanging_client():
    class Completions:
        @staticmethod
        def create(**kwargs):
            raise _timeout_error()

    return type("C", (), {"chat": type("Chat", (), {"completions": Completions()})()})()


def test_structured_turn_timeout_becomes_clear_error(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setattr(llm_client, "get_llm_client", _hanging_client)
    with pytest.raises(LLMTimeoutError) as info:
        llm_client.get_compound_turn("system\n\nuser")
    err = info.value
    assert isinstance(err, RuntimeError)  # Studio shows RuntimeError messages
    assert err.timeout_seconds == 90.0
    assert "did not answer within 90 seconds" in str(err)
    assert "openrouter" in str(err)


def test_text_completion_timeout_becomes_clear_error(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setattr(llm_client, "get_llm_client", _hanging_client)
    with pytest.raises(LLMTimeoutError):
        llm_client.get_text_completion("summarize")
