"""Provider choice and price list (Dave, Jan 1 2027)."""

from types import SimpleNamespace

import pytest
from campaign_rpg_engine.llm import client


@pytest.fixture(autouse=True)
def _reset(monkeypatch):
    monkeypatch.delenv("OPENROUTER_PROVIDER", raising=False)
    yield
    client.set_openrouter_provider_order(None)


def test_runtime_choice_beats_env_and_keeps_fallbacks(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    monkeypatch.setenv("OPENROUTER_PROVIDER", "parasail")
    assert client.get_openrouter_provider_order() == ["parasail"]
    client.set_openrouter_provider_order(["baidu"])
    assert client.build_provider_extra_body() == {
        "provider": {"order": ["baidu"], "allow_fallbacks": True}
    }
    client.set_openrouter_provider_order([])  # let OpenRouter choose
    assert client.build_provider_extra_body() is None
    client.set_openrouter_provider_order(None)  # back to the env
    assert client.get_openrouter_provider_order() == ["parasail"]


def test_the_answering_provider_is_remembered():
    reply = SimpleNamespace(model_extra={"provider": "InferenceNet"})
    assert client._note_provider(reply) == "InferenceNet"
    assert client.last_llm_provider() == "InferenceNet"


def test_blended_input_price_uses_the_cache_share():
    row = {"input": 1.0, "output": 2.0, "cache_read": 0.1, "caches": True}
    assert client.blended_input_price(row, 0.5) == pytest.approx(0.55)
    assert client.blended_input_price({**row, "caches": False}, 0.9) == pytest.approx(1.0)
