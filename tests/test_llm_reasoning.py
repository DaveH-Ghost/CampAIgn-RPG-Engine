
"""LLM_REASONING setting (OpenRouter reasoning effort) and usage detail capture."""

import json
from types import SimpleNamespace

import pytest
from campaign_rpg_engine import get_llm_reasoning, set_llm_reasoning
from campaign_rpg_engine.llm import client as llm_client
from campaign_rpg_engine.llm.client import (
    build_reasoning_extra_body,
    get_structured_turn,
    get_text_completion,
    normalize_llm_reasoning,
    usage_cached_tokens,
    usage_reasoning_tokens,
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


def _client(calls, usage=None, content=None):
    text = content if content is not None else json.dumps(FLAT)

    class FakeResponse:
        choices = [SimpleNamespace(message=SimpleNamespace(content=text))]

    FakeResponse.usage = usage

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
    yield monkeypatch


def _calls(env, usage=None):
    calls: list[dict] = []
    env.setattr(llm_client, "get_llm_client", lambda: _client(calls, usage))
    return calls


def _assert_no_provider_filtering(call):
    assert "provider" not in call
    blob = json.dumps(call)
    assert "require_parameters" not in blob
    assert '"provider"' not in blob


def test_reasoning_defaults_to_default_and_sends_nothing(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    assert get_llm_reasoning() == "default"
    assert build_reasoning_extra_body() is None
    calls = _calls(env)
    get_structured_turn("prompt", AgentCompoundTurn)
    get_text_completion("prompt")
    assert len(calls) == 2
    for call in calls:
        assert "extra_body" not in call
        _assert_no_provider_filtering(call)


def test_reasoning_default_explicit(env):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_REASONING", "default")
    calls = _calls(env)
    get_structured_turn("prompt", AgentCompoundTurn)
    assert "extra_body" not in calls[0]


@pytest.mark.parametrize("value", ["off", "none", "OFF", " none "])
def test_reasoning_off_sends_effort_none_on_openrouter_both_calls(env, value):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_REASONING", value)
    assert get_llm_reasoning() == "off"
    calls = _calls(env)
    get_structured_turn("prompt", AgentCompoundTurn)
    get_text_completion("prompt")
    assert len(calls) == 2
    for call in calls:
        assert call["extra_body"] == {"reasoning": {"effort": "none"}}
        _assert_no_provider_filtering(call)


@pytest.mark.parametrize("provider", ["featherless", "local", "ollama"])
@pytest.mark.parametrize("value", ["off", "high"])
def test_reasoning_not_sent_for_featherless_or_local(env, provider, value):
    env.setenv("LLM_PROVIDER", provider)
    env.setenv("LLM_REASONING", value)
    assert build_reasoning_extra_body() is None
    calls = _calls(env)
    get_structured_turn("prompt", AgentCompoundTurn)
    get_text_completion("prompt")
    for call in calls:
        assert "extra_body" not in call


@pytest.mark.parametrize("mode", ["low", "medium", "high", "xhigh"])
def test_reasoning_effort_levels_sent_on_openrouter(env, mode):
    env.setenv("LLM_PROVIDER", "openrouter")
    env.setenv("LLM_REASONING", mode)
    calls = _calls(env)
    get_structured_turn("prompt", AgentCompoundTurn)
    get_text_completion("prompt")
    for call in calls:
        assert call["extra_body"] == {"reasoning": {"effort": mode}}


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("default", "default"),
        ("", "default"),
        ("off", "off"),
        ("none", "off"),
        ("low", "low"),
        ("medium", "medium"),
        ("HIGH", "high"),
        ("xhigh", "xhigh"),
        ("bogus", None),
    ],
)
def test_normalize_llm_reasoning(value, expected):
    assert normalize_llm_reasoning(value) == expected


@pytest.mark.parametrize("value", ["", "bogus", "minimal"])
def test_unknown_or_blank_env_means_default(env, value):
    env.setenv("LLM_REASONING", value)
    assert get_llm_reasoning() == "default"


def test_set_llm_reasoning_canonicalizes_and_rejects_unknown(env):
    set_llm_reasoning("none")
    assert get_llm_reasoning() == "off"
    set_llm_reasoning("XHigh")
    assert get_llm_reasoning() == "xhigh"
    with pytest.raises(ValueError):
        set_llm_reasoning("bogus")
    assert get_llm_reasoning() == "xhigh"


def test_usage_details_captured_from_attributes(env):
    usage = SimpleNamespace(
        prompt_tokens=1000,
        completion_tokens=2500,
        total_tokens=3500,
        prompt_tokens_details=SimpleNamespace(cached_tokens=640),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=2300),
    )
    calls = _calls(env, usage)
    resp = get_structured_turn("prompt", AgentCompoundTurn)
    assert (resp.prompt_tokens, resp.completion_tokens, resp.total_tokens) == (1000, 2500, 3500)
    assert resp.cached_tokens == 640
    assert resp.reasoning_tokens == 2300
    text = get_text_completion("prompt")
    assert text.cached_tokens == 640
    assert text.reasoning_tokens == 2300


def test_usage_details_captured_from_dicts(env):
    usage = {
        "prompt_tokens": 10,
        "completion_tokens": 20,
        "total_tokens": 30,
        "prompt_tokens_details": {"cached_tokens": 4},
        "completion_tokens_details": {"reasoning_tokens": 15},
    }
    assert usage_cached_tokens(usage) == 4
    assert usage_reasoning_tokens(usage) == 15


@pytest.mark.parametrize(
    "usage",
    [
        None,
        SimpleNamespace(prompt_tokens=1, completion_tokens=2, total_tokens=3),
        SimpleNamespace(
            prompt_tokens=1,
            completion_tokens=2,
            total_tokens=3,
            prompt_tokens_details=None,
            completion_tokens_details=None,
        ),
        SimpleNamespace(
            prompt_tokens=1,
            completion_tokens=2,
            total_tokens=3,
            prompt_tokens_details=SimpleNamespace(cached_tokens=None),
            completion_tokens_details=SimpleNamespace(reasoning_tokens=None),
        ),
        {"prompt_tokens_details": "weird", "completion_tokens_details": 5},
    ],
)
def test_usage_details_missing_are_none(env, usage):
    calls = _calls(env, usage)
    resp = get_structured_turn("prompt", AgentCompoundTurn)
    assert resp.reasoning_tokens is None
    assert resp.cached_tokens is None
    text = get_text_completion("prompt")
    assert text.reasoning_tokens is None
    assert text.cached_tokens is None


def test_usage_zero_details_stay_zero(env):
    usage = SimpleNamespace(
        prompt_tokens=1,
        completion_tokens=2,
        total_tokens=3,
        prompt_tokens_details=SimpleNamespace(cached_tokens=0),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=0),
    )
    calls = _calls(env, usage)
    resp = get_structured_turn("prompt", AgentCompoundTurn)
    assert resp.cached_tokens == 0
    assert resp.reasoning_tokens == 0
