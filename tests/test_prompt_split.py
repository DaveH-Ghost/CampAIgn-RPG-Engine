"""Fixed system/user prompt layout (2.0): order, split, lorebooks, [far], verb, client."""

from __future__ import annotations

import json
import logging

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm import client as llm_client
from campaign_rpg_engine.llm.client import build_chat_messages, get_compound_turn
from campaign_rpg_engine.llm.prompt_messages import PromptMessages
from campaign_rpg_engine.llm.turn_schema import available_turn_verbs
from campaign_rpg_engine.lorebook import load_lorebook_from_dict
from campaign_rpg_engine.prompt_blocks import (
    PromptBlock,
    canonicalize_prompt_blocks,
    default_prompt_blocks,
    prompt_block_role,
)
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import build_save_snapshot, load_session_from_snapshot
from campaign_rpg_engine.turn_verbs.registry import (
    clear_turn_verbs_for_tests,
    list_registered_turn_verbs,
    register_turn_verb,
)

FAR_TEXT = "marked [far] are out of reach"


def _full_session() -> Session:
    session = Session.from_default()
    session.set_coordinate_mode("full")
    session.set_vision_units("", None)
    return session


def _two_agent_session() -> Session:
    area = create_initial_area()
    create_agent_from_args(
        area,
        'name "Goblin" pdesc "A goblin." desc "A green goblin." '
        'personality "Secret goblin mind." at 0,3',
    )
    return Session(area)


def _book(entries: dict) -> object:
    return load_lorebook_from_dict({"entries": entries}, book_id="world")


# --- fixed order + split ---------------------------------------------------------


def test_default_layout_is_fixed_system_then_user():
    blocks = default_prompt_blocks()
    assert [(b.name, prompt_block_role(b)) for b in blocks] == [
        ("grid_description", "system"),
        ("compound_rules", "system"),
        ("move_instructions", "system"),
        ("output_format", "system"),
        ("lorebook_constant", "system"),
        ("area_description", "system"),
        ("character", "system"),
        ("lorebook_triggered", "user"),
        ("memory", "user"),
        ("current_situation", "user"),
        ("passive_vision", "user"),
    ]
    assert all(b.type != "text" for b in blocks)


def test_system_holds_rules_and_character_user_holds_memory_and_vision():
    session = _full_session()
    messages = session.build_prompt_messages()
    system, user = messages.system, messages.user
    assert system.startswith("You exist inside")
    order = [
        system.index("Compound turn order"),
        system.index("You may move to"),
        system.index("JSON only (no markdown):"),
        system.index("You are in "),
        system.index("You are Explorer."),
    ]
    assert order == sorted(order)
    assert "Memory:" not in system and "Passive Vision:" not in system
    assert user.startswith("Memory:")
    assert user.index("Memory:") < user.index("Passive Vision:")
    assert "Compound turn order" not in user and "You are Explorer." not in user
    assert session.build_prompt() == messages.combined()
    assert messages.combined() == f"{system}\n\n{user}"


def test_build_prompt_remembers_split_for_client():
    session = _full_session()
    prompt = session.build_prompt()
    messages = build_chat_messages(prompt)
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[0]["content"] + "\n\n" + messages[1]["content"] == prompt
    # Unknown strings stay a single user message.
    assert build_chat_messages("hello") == [{"role": "user", "content": "hello"}]


def test_two_agents_share_system_prefix_up_to_room_block():
    session = _two_agent_session()
    explorer, goblin = session.area.agents[0], session.area.agents[1]
    sys_a = session.build_prompt_messages(explorer.id).system
    sys_b = session.build_prompt_messages(goblin.id).system
    room = session.area.get_area_description()
    assert room and room in sys_a and room in sys_b
    prefix_a = sys_a[: sys_a.index(room) + len(room)]
    prefix_b = sys_b[: sys_b.index(room) + len(room)]
    assert prefix_a == prefix_b
    assert sys_a != sys_b  # character text differs after the room
    # Same agent, next turn: the whole system message is unchanged.
    assert session.build_prompt_messages(explorer.id).system == sys_a


# --- lorebooks -------------------------------------------------------------------


def test_lorebook_blocks_absent_when_nothing_loaded_or_matched():
    session = _full_session()
    plain = session.build_prompt_messages()
    assert "World info" not in plain.combined()
    for part in (plain.system, plain.user):
        assert "\n\n\n" not in part
        assert part == part.strip()
    session.update_lorebook(
        _book({"0": {"uid": 0, "key": ["zzz-never"], "content": "Unmatched.", "order": 0}})
    )
    unmatched = session.build_prompt_messages()
    assert unmatched == plain


def test_constant_entries_in_system_triggered_entries_in_user():
    session = _full_session()
    session.update_lorebook(
        _book(
            {
                "0": {"uid": 0, "key": [], "constant": True, "content": "CONST FACT.", "order": 0},
                "1": {"uid": 1, "key": ["ball"], "content": "BALL LORE.", "order": 1},
            }
        )
    )
    messages = session.build_prompt_messages()
    assert "World info:\nCONST FACT." in messages.system
    assert messages.system.index("CONST FACT.") < messages.system.index("You are in ")
    assert messages.system.index("JSON only") < messages.system.index("CONST FACT.")
    assert "BALL LORE." not in messages.system
    assert messages.user.startswith("World info (relevant now):\nBALL LORE.")
    assert messages.user.index("BALL LORE.") < messages.user.index("Memory:")
    combined = messages.combined()
    assert combined.count("CONST FACT.") == 1
    assert combined.count("BALL LORE.") == 1


def test_legacy_lorebook_slot_does_not_duplicate_entries():
    session = _full_session()
    session.update_lorebook(
        _book({"0": {"uid": 0, "key": [], "constant": True, "content": "ONCE.", "order": 0}})
    )
    legacy = list(default_prompt_blocks()) + [
        PromptBlock(type="slot", name="lorebook", options={"lorebook_id": "world"})
    ]
    assert session.set_prompt_blocks(legacy) is None
    assert session.build_prompt().count("ONCE.") == 1


# --- old saved orders --------------------------------------------------------------


def test_old_saved_custom_order_ignored_without_crash(caplog):
    session = _full_session()
    snapshot = build_save_snapshot(session)
    snapshot["prompt_blocks"] = [
        {"type": "slot", "name": "character", "options": {"include_description": False}},
        {"type": "text", "content": "\n\nPassive Vision:\n"},
        {"type": "slot", "name": "passive_vision"},
        {"type": "text", "content": "\n\n"},
        {"type": "section", "name": "compound_rules", "content": "OLD CUSTOM RULES"},
        {"type": "text", "content": "\n\nMemory:\n"},
        {"type": "slot", "name": "memory"},
        {"type": "text", "content": "Custom tail."},
    ]
    with caplog.at_level(logging.WARNING):
        restored = load_session_from_snapshot(json.loads(json.dumps(snapshot)))
    notes = [r.getMessage() for r in caplog.records if "Prompt layout" in r.getMessage()]
    assert len(notes) == 1 and "\n" not in notes[0]
    assert "order ignored" in notes[0]
    names = [b.name for b in restored.get_prompt_blocks()]
    assert names == [b.name for b in default_prompt_blocks()]
    messages = restored.build_prompt_messages()
    # Edited text and slot options survive; order and custom text do not.
    assert "OLD CUSTOM RULES" in messages.system
    assert "Description:" not in messages.system
    assert "Custom tail." not in messages.combined()
    assert messages.system.startswith("You exist inside")
    assert messages.user.startswith("Memory:")
    # Saving again stores the fixed layout.
    again = load_session_from_snapshot(build_save_snapshot(restored))
    assert again.build_prompt() == restored.build_prompt()


def test_canonicalize_default_layout_has_no_notes():
    fixed, notes = canonicalize_prompt_blocks(default_prompt_blocks())
    assert fixed == default_prompt_blocks()
    assert notes == []


# --- [far] and verb ---------------------------------------------------------------


def test_far_explanation_appears_once_in_system():
    session = _full_session()
    messages = session.build_prompt_messages()
    assert messages.combined().count(FAR_TEXT) == 1
    assert FAR_TEXT in messages.system
    assert FAR_TEXT not in messages.user


@pytest.fixture
def no_turn_verbs():
    saved = list_registered_turn_verbs()
    assert saved == [], "tests expect an empty turn-verb registry by default"
    clear_turn_verbs_for_tests()
    yield
    clear_turn_verbs_for_tests()


def test_verb_hidden_when_no_turn_verbs(no_turn_verbs):
    session = _full_session()
    system = session.build_prompt_messages().system
    assert available_turn_verbs() == []
    assert '- verb: action "verb"' not in system
    assert '"verb" |' not in system
    assert "special/inventory id" not in system
    assert '"action": "interact" | "emote" | "listen" | "none"' in system
    schema = session.build_turn_response_schema()
    actions = {v["properties"]["action"]["const"] for v in schema["anyOf"]}
    assert "verb" not in actions


def test_verb_shown_when_turn_verbs_exist(no_turn_verbs):
    register_turn_verb("wave", lambda *a, **k: None, description="Wave hello")
    session = _full_session()
    system = session.build_prompt_messages().system
    assert '- verb: action "verb" + verb (special/inventory id; one of: wave)' in system
    assert '"action": "interact" | "emote" | "verb" | "listen" | "none"' in system
    schema = session.build_turn_response_schema()
    actions = {v["properties"]["action"]["const"] for v in schema["anyOf"]}
    assert "verb" in actions


def test_verb_hidden_in_relative_mode_too(no_turn_verbs):
    session = Session.from_default()
    session.set_coordinate_mode("relative")
    system = session.build_prompt_messages().system
    assert '- verb: action "verb"' not in system
    assert '"verb" |' not in system


# --- client ------------------------------------------------------------------------

FLAT = {
    "reasoning": "ok",
    "move": None,
    "look": None,
    "action": "none",
    "target": None,
    "verb": None,
    "say": None,
}


def _fake_client(calls):
    class FakeMessage:
        content = json.dumps(FLAT)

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


@pytest.mark.parametrize("provider", ["local", "openrouter", "featherless"])
def test_client_sends_system_and_user_for_each_provider(monkeypatch, provider):
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.delenv("LLM_FORCE_JSON", raising=False)
    monkeypatch.delenv("LOCAL_LLM_FORCE_JSON", raising=False)
    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", "1000000")
    monkeypatch.setenv("LOCAL_LLM_MODEL", "qwen2.5:7b")
    calls: list[dict] = []
    monkeypatch.setattr(llm_client, "get_llm_client", lambda: _fake_client(calls))
    session = _full_session()
    prompt = session.build_prompt()
    get_compound_turn(prompt)
    # Passing PromptMessages directly works the same way.
    get_compound_turn(session.build_prompt_messages())
    assert len(calls) == 2
    for call in calls:
        roles = [m["role"] for m in call["messages"]]
        assert roles == ["system", "user"]
        assert call["messages"][0]["content"].startswith("You exist inside")
        assert call["messages"][1]["content"].startswith("Memory:")
        # Default "auto": locked schema for local, plain JSON for hosted providers.
        if provider == "local":
            assert call["response_format"]["type"] == "json_schema"
        else:
            assert call["response_format"] == {"type": "json_object"}
        extra = call.get("extra_body")
        assert extra is None or set(extra) == {"reasoning"}
        assert "provider" not in call
        assert "require_parameters" not in json.dumps(call)


def test_input_limit_counts_both_messages(monkeypatch):
    session = _full_session()
    messages = session.build_prompt_messages()
    sys_tokens = (len(messages.system) + 3) // 4
    # Limit fits the user message alone but not system + user.
    monkeypatch.setenv("LLM_MAX_INPUT_TOKENS", str(sys_tokens))
    monkeypatch.setattr(llm_client, "get_llm_client", lambda: _fake_client([]))
    with pytest.raises(llm_client.PromptTooLargeError):
        get_compound_turn(messages)


def test_prompt_messages_helpers():
    pm = PromptMessages(system="S", user="U")
    assert pm.combined() == "S\n\nU"
    assert pm.to_chat_messages() == [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "U"},
    ]
    assert "=== SYSTEM MESSAGE ===" in pm.format_labeled()
    assert PromptMessages(system="", user="U").to_chat_messages() == [
        {"role": "user", "content": "U"}
    ]
