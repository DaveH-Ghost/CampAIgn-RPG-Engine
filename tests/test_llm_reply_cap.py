"""Reply length cap: far above real replies, so only a runaway is cut off, and safely."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.llm import client as client_mod
from campaign_rpg_engine.llm.client import (
    DEFAULT_LLM_MAX_REPLY_TOKENS,
    HIGH_REASONING_MAX_REPLY_TOKENS,
    LLMParseError,
    get_llm_max_reply_tokens,
    get_structured_turn,
    get_text_completion,
)
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn

GOOD_TURN = '{"reasoning": "Wait.", "move": null, "look": null, "say": null, "action": "none"}'


def _fake_client(monkeypatch, content: str, finish_reason: str = "stop") -> list[dict]:
    calls: list[dict] = []

    class Message:
        pass

    class Choice:
        pass

    message = Message()
    message.content = content
    choice = Choice()
    choice.message = message
    choice.finish_reason = finish_reason

    class Response:
        choices = [choice]
        usage = None

    class Completions:
        @staticmethod
        def create(**kwargs):
            calls.append(kwargs)
            return Response()

    class Client:
        chat = type("Chat", (), {"completions": Completions()})()

    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.setattr(client_mod, "get_llm_client", lambda: Client())
    return calls


def test_default_cap_is_generous_and_can_be_changed(monkeypatch):
    monkeypatch.delenv("LLM_MAX_REPLY_TOKENS", raising=False)
    monkeypatch.delenv("LLM_REASONING", raising=False)
    assert get_llm_max_reply_tokens() == DEFAULT_LLM_MAX_REPLY_TOKENS == 32_000
    # Hidden reasoning counts toward the cap: more room when reasoning is high.
    monkeypatch.setenv("LLM_REASONING", "high")
    assert get_llm_max_reply_tokens() == HIGH_REASONING_MAX_REPLY_TOKENS
    monkeypatch.setenv("LLM_MAX_REPLY_TOKENS", "50000")
    assert get_llm_max_reply_tokens() == 50_000
    for off in ("0", "off", "none"):
        monkeypatch.setenv("LLM_MAX_REPLY_TOKENS", off)
        assert get_llm_max_reply_tokens() is None
    monkeypatch.setenv("LLM_MAX_REPLY_TOKENS", "lots")
    assert get_llm_max_reply_tokens() == HIGH_REASONING_MAX_REPLY_TOKENS


def test_every_call_sends_the_cap(monkeypatch):
    monkeypatch.delenv("LLM_MAX_REPLY_TOKENS", raising=False)
    monkeypatch.delenv("LLM_REASONING", raising=False)
    calls = _fake_client(monkeypatch, GOOD_TURN)
    assert get_structured_turn("prompt", AgentCompoundTurn).parsed.action == "none"
    assert get_text_completion("prompt").parsed == GOOD_TURN
    assert get_text_completion("prompt", max_tokens=4000).parsed == GOOD_TURN
    assert [c["max_tokens"] for c in calls] == [32_000, 32_000, 4000]
    # Cap off: nothing sent (the provider's own limit applies).
    monkeypatch.setenv("LLM_MAX_REPLY_TOKENS", "off")
    get_text_completion("prompt")
    assert "max_tokens" not in calls[-1]


def test_a_reply_cut_off_by_the_cap_fails_clearly(monkeypatch):
    monkeypatch.delenv("LLM_MAX_REPLY_TOKENS", raising=False)
    _fake_client(monkeypatch, '{"reasoning": "Oskar said: " \\t: " He said', "length")
    with pytest.raises(LLMParseError) as turn_error:
        get_structured_turn("prompt", AgentCompoundTurn)
    assert "ERR:REPLY_TOO_LONG" in str(turn_error.value)
    assert "nothing was applied" in str(turn_error.value)
    assert turn_error.value.raw_response.startswith('{"reasoning"')
    with pytest.raises(LLMParseError, match="REPLY_TOO_LONG"):
        get_text_completion("prompt")
    # A normal reply that happens to end on "length" without our cap isn't ours to judge.
    monkeypatch.setenv("LLM_MAX_REPLY_TOKENS", "off")
    _fake_client(monkeypatch, GOOD_TURN, "length")
    assert get_structured_turn("prompt", AgentCompoundTurn).parsed.action == "none"


def test_line_reader_uses_its_own_small_cap(monkeypatch):
    import importlib.util
    import sys

    from campaign_rpg_engine.memory_modules.affinity_3 import line_reader as patched

    # The test setup swaps call_line_reader for a fake; load a fresh copy for the real one.
    spec = importlib.util.spec_from_file_location("line_reader_copy", patched.__file__)
    line_reader = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "line_reader_copy", line_reader)
    spec.loader.exec_module(line_reader)

    seen = {}

    def fake(prompt, **kwargs):
        seen.update(kwargs)
        raise LLMParseError("ERR:REPLY_TOO_LONG: cut off", raw_response="")

    monkeypatch.setattr(client_mod, "get_text_completion", fake)
    with pytest.raises(LLMParseError):
        line_reader.call_line_reader("prompt")
    assert seen["max_tokens"] == line_reader.READER_MAX_TOKENS == 4000
    # Through the shared reader, a cut-off read just means no label.
    reading = line_reader._read("Who was first?", ("table",), line_reader.call_line_reader, 1)
    assert reading is None


def _fake_sequence(monkeypatch, replies: list[tuple[str, str]]) -> list[dict]:
    """A fake client that answers with each (content, finish_reason) in turn."""
    calls: list[dict] = []

    def make(content, reason):
        message = type("Message", (), {"content": content})()
        choice = type("Choice", (), {"message": message, "finish_reason": reason})()
        return type("Response", (), {"choices": [choice], "usage": None})()

    class Completions:
        @staticmethod
        def create(**kwargs):
            calls.append(kwargs)
            return make(*replies[min(len(calls), len(replies)) - 1])

    class Client:
        chat = type("Chat", (), {"completions": Completions()})()

    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.delenv("LLM_MAX_REPLY_TOKENS", raising=False)
    monkeypatch.setattr(client_mod, "get_llm_client", lambda: Client())
    return calls


@pytest.mark.parametrize(
    "bad",
    [("not json at all", "stop"), ('{"reasoning": "loop loop', "length"), ("", "stop")],
    ids=["invalid-json", "cut-off", "empty"],
)
def test_a_bad_reply_is_asked_for_once_more(monkeypatch, bad):
    calls = _fake_sequence(monkeypatch, [bad, (GOOD_TURN, "stop")])
    assert get_structured_turn("prompt", AgentCompoundTurn).parsed.action == "none"
    assert len(calls) == 2


def test_two_bad_replies_fail_and_say_so(monkeypatch):
    calls = _fake_sequence(monkeypatch, [("not json", "stop"), ("still not json", "stop")])
    with pytest.raises(LLMParseError) as error:
        get_structured_turn("prompt", AgentCompoundTurn)
    assert len(calls) == 2
    assert "ERR:INVALID_JSON" in str(error.value) and "(failed twice)" in str(error.value)
    assert error.value.raw_response == "still not json"

    calls = _fake_sequence(monkeypatch, [("", "stop"), ("table 1", "stop")])
    assert get_text_completion("prompt").parsed == "table 1"
    assert len(calls) == 2
    _fake_sequence(monkeypatch, [("", "stop")])
    with pytest.raises(client_mod.LLMEmptyReplyError, match="failed twice"):
        get_text_completion("prompt")


def test_other_errors_are_not_retried_here(monkeypatch):
    from campaign_rpg_engine.llm.client import PromptTooLargeError

    tries = []

    def too_big(*args, **kwargs):
        tries.append(1)
        raise PromptTooLargeError(200_000, 100_000)

    monkeypatch.setattr(client_mod, "_structured_turn_once", too_big)
    with pytest.raises(PromptTooLargeError):
        get_structured_turn("prompt", AgentCompoundTurn)
    assert tries == [1]
