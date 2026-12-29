"""Embedding model settings, get_embeddings, and the optional OPENROUTER_PROVIDER."""

import pytest
from campaign_rpg_engine.llm import client as llm
from campaign_rpg_engine.llm.client import (
    DEFAULT_OPENROUTER_EMBED_MODEL,
    build_provider_extra_body,
    get_embeddings,
    resolve_embed_model,
)

_ENV = (
    "LLM_PROVIDER",
    "OPENROUTER_EMBED_MODEL",
    "FEATHERLESS_EMBED_MODEL",
    "LOCAL_EMBED_MODEL",
    "OPENROUTER_PROVIDER",
    "LLM_REASONING",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in _ENV:
        monkeypatch.delenv(name, raising=False)


def test_embed_model_follows_the_provider(monkeypatch):
    assert resolve_embed_model() == DEFAULT_OPENROUTER_EMBED_MODEL
    monkeypatch.setenv("OPENROUTER_EMBED_MODEL", " my/embedder ")
    assert resolve_embed_model() == "my/embedder"

    monkeypatch.setenv("LLM_PROVIDER", "featherless")
    assert resolve_embed_model() is None
    monkeypatch.setenv("FEATHERLESS_EMBED_MODEL", "fl/embedder")
    assert resolve_embed_model() == "fl/embedder"

    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    assert resolve_embed_model() is None
    monkeypatch.setenv("LOCAL_EMBED_MODEL", "qwen3-embedding:0.6b")
    assert resolve_embed_model() == "qwen3-embedding:0.6b"


class _Row:
    def __init__(self, index, embedding):
        self.index = index
        self.embedding = embedding


def _fake_client(calls, rows):
    class Embeddings:
        @staticmethod
        def create(**kwargs):
            calls.append(kwargs)
            return type("R", (), {"data": rows})()

    class Client:
        embeddings = Embeddings()

        def with_options(self, **kwargs):
            calls.append({"options": kwargs})
            return self

    return Client()


def test_get_embeddings_keeps_order_and_uses_the_model(monkeypatch):
    calls: list[dict] = []
    rows = [_Row(1, [0.0, 1.0]), _Row(0, [1.0, 0.0])]
    monkeypatch.setattr(llm, "get_llm_client", lambda: _fake_client(calls, rows))
    assert get_embeddings(["a", "b"]) == [[1.0, 0.0], [0.0, 1.0]]
    assert calls == [
        {"options": {"timeout": llm.DEFAULT_EMBED_TIMEOUT, "max_retries": 0}},
        {"model": DEFAULT_OPENROUTER_EMBED_MODEL, "input": ["a", "b"]},
    ]
    assert get_embeddings([]) == []


def test_get_embeddings_is_none_without_a_model(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "featherless")
    monkeypatch.setattr(llm, "get_llm_client", lambda: pytest.fail("no call expected"))
    assert get_embeddings(["a"]) is None


def test_get_embeddings_rejects_a_short_reply(monkeypatch):
    monkeypatch.setattr(llm, "get_llm_client", lambda: _fake_client([], [_Row(0, [1.0])]))
    with pytest.raises(RuntimeError):
        get_embeddings(["a", "b"])


def test_openrouter_provider_is_preferred_with_fallbacks(monkeypatch):
    assert build_provider_extra_body() is None
    assert "extra_body" not in llm._openrouter_request_kwargs()

    monkeypatch.setenv("OPENROUTER_PROVIDER", " parasail , deepinfra ,")
    body = {"provider": {"order": ["parasail", "deepinfra"], "allow_fallbacks": True}}
    assert build_provider_extra_body() == body
    monkeypatch.setenv("LLM_REASONING", "off")
    assert llm._openrouter_request_kwargs()["extra_body"] == {
        "reasoning": {"effort": "none"},
        **body,
    }

    monkeypatch.setenv("LLM_PROVIDER", "featherless")
    assert build_provider_extra_body() is None
