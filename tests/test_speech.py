"""Say (to people), shout (whole area), tone tags and listen (2.0 dev)."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.turn_schema import build_locked_turn_schema
from campaign_rpg_engine.llm.types import LLMResponse
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import load_session_from_snapshot
from campaign_rpg_engine.speech import (
    SAY_NEEDS_TARGET_NOTE,
    SpeechLine,
    SpeechState,
    clean_tone,
    tag_text,
)


def _scene() -> tuple[Session, str, str, str]:
    """Explorer, Pip and Ottilie in one small room (all can see each other)."""
    area = create_initial_area()
    explorer = area.get_agent()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3')
    create_agent_from_args(
        area, 'name "Ottilie" pdesc "A woman." desc "A woman." personality "x" at 3,0'
    )
    pip = area.get_agent_by_name("Pip")
    ottilie = area.get_agent_by_name("Ottilie")
    return Session(area, active_agent_id=explorer.id), explorer.id, pip.id, ottilie.id


def _turn(**fields) -> AgentCompoundTurn:
    return AgentCompoundTurn(**{"reasoning": "r", "action": "none", **fields})


def _memory(session: Session, agent_id: str) -> str:
    agent = session.get_agent(agent_id)
    return agent.memory.render_prompt_block(agent, session.get_area_for_agent(agent))


# --- tags ---------------------------------------------------------------------


def test_tone_keeps_two_known_words():
    assert clean_tone(["Teasing", "made-up", "teasing", "angry", "sad"]) == ("teasing", "angry")
    assert clean_tone(None) == ()
    assert tag_text(()) == ""
    assert tag_text(("teasing", "angry")) == " (teasing, angry)"


def test_turn_schema_cleans_tags_and_accepts_a_single_name_for_to():
    # A stray "feel" key (dropped Dec 30) from an old prompt or model habit is ignored.
    turn = _turn(say="Hi", to="Pip", tone=["sarcastic", "nope"], feel="weird")
    assert turn.to == ["Pip"]
    assert turn.tone == ["sarcastic"]
    assert not hasattr(turn, "feel")


# --- say / shout ----------------------------------------------------------------


def test_say_is_heard_by_the_target_and_others_only_see_a_conversation():
    session, explorer, pip, ottilie = _scene()
    result = session.run_compound_turn(
        _turn(say="The key is under the mat.", to=[pip], tone=["serious"]), agent_id=explorer
    )
    assert result.ok
    assert 'You said to Pip (serious): "The key is under the mat."' in result.message

    pip_memory = _memory(session, pip)
    assert 'Explorer says to you (serious): "The key is under the mat."' in pip_memory

    ottilie_memory = _memory(session, ottilie)
    assert "Explorer is talking to Pip." in ottilie_memory
    assert "under the mat" not in ottilie_memory


def test_say_to_two_people_names_both_and_targets_by_name_work():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(
        _turn(say="Both of you, listen.", to=["pip", "Ottilie"]), agent_id=explorer
    )
    assert 'Explorer says to you and Ottilie: "Both of you, listen."' in _memory(session, pip)
    assert 'Explorer says to you and Pip: "Both of you, listen."' in _memory(session, ottilie)


def test_say_with_nobody_here_is_not_heard():
    session, explorer, pip, ottilie = _scene()
    result = session.run_compound_turn(_turn(say="Hello?", to=["Nobody"]), agent_id=explorer)
    assert "Nobody heard you" in result.message
    assert "Hello?" not in _memory(session, pip)
    assert "Hello?" not in _memory(session, ottilie)
    assert explorer not in session.speech.talking


def test_old_shout_key_becomes_a_say_to_everyone_with_tags():
    # "shout" left the reply format (Dec 31); old replies and saves still work.
    session, explorer, pip, ottilie = _scene()
    result = session.run_compound_turn(_turn(shout="Fire!", tone=["worried"]), agent_id=explorer)
    assert 'You said to everyone (worried): "Fire!"' in result.message
    for other in (pip, ottilie):
        assert 'Explorer says to everyone (worried): "Fire!"' in _memory(session, other)
    # Like the old shout, it's not "talking" (nothing to listen in on).
    assert explorer not in session.speech.talking


def test_say_and_shout_together_keeps_the_say():
    session, explorer, pip, ottilie = _scene()
    result = session.run_compound_turn(
        _turn(say="Psst.", to=[pip], shout="HEY!"), agent_id=explorer
    )
    assert "HEY!" not in result.message
    assert "HEY!" not in _memory(session, ottilie)
    assert 'Explorer says to you: "Psst."' in _memory(session, pip)


def test_inactive_target_hears_nothing():
    session, explorer, pip, _ = _scene()
    session.get_agent(pip).inactive = True
    session.run_compound_turn(_turn(say="Wake up.", to=[pip]), agent_id=explorer)
    assert "Wake up." not in _memory(session, pip)


# --- listen -------------------------------------------------------------------------


def test_listen_shows_only_on_someone_talking():
    session, explorer, pip, ottilie = _scene()
    agent = session.get_agent(ottilie)
    area = session.get_area_for_agent(agent)
    assert session.speech.listenable_ids(agent, area) == []
    schema = build_locked_turn_schema(agent, area, listenable_ids=[])
    assert not [v for v in schema["anyOf"] if v["properties"]["action"]["const"] == "listen"]

    session.run_compound_turn(_turn(say="Secret plan.", to=[pip]), agent_id=explorer)
    assert session.speech.listenable_ids(agent, area) == [explorer]
    # Pip is spoken to: he may still listen (to hear what others say to Explorer).
    pip_agent = session.get_agent(pip)
    assert session.speech.listenable_ids(pip_agent, area) == [explorer]
    assert "  - listen (talking to you)" in session.build_prompt(pip)
    vision = session.build_prompt(ottilie)
    assert "  - listen (talking to Pip)" in vision
    schema = build_locked_turn_schema(
        agent, area, listenable_ids=session.speech.listenable_ids(agent, area)
    )
    listen = [v for v in schema["anyOf"] if v["properties"]["action"]["const"] == "listen"]
    assert listen and listen[0]["properties"]["target"]["enum"] == [explorer]


def test_listen_hears_last_line_then_both_sides_until_the_next_turn():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(_turn(say="Meet me at noon.", to=[pip]), agent_id=explorer)

    result = session.run_compound_turn(_turn(action="listen", target=explorer), agent_id=ottilie)
    assert 'You listen to Explorer. Explorer says to Pip: "Meet me at noon."' in result.message
    step = result.record.steps[-1]
    assert step.kind == "listen" and step.speech.text == "Meet me at noon."
    # Everyone who can see it sees the listening, like any action.
    assert "Ottilie listens to Explorer." in _memory(session, explorer)
    assert "Ottilie listens to Explorer." in _memory(session, pip)

    # Pip answers Explorer: Ottilie hears it (said to the one she listens to).
    session.run_compound_turn(_turn(say="Noon works.", to=[explorer]), agent_id=pip)
    assert 'Pip says to Explorer: "Noon works."' in _memory(session, ottilie)

    # Ottilie's next turn ends the listening.
    session.run_compound_turn(_turn(), agent_id=ottilie)
    assert ottilie not in session.speech.listening
    session.run_compound_turn(_turn(say="Bring the map.", to=[pip]), agent_id=explorer)
    assert "Bring the map." not in _memory(session, ottilie)
    assert "Explorer is talking to Pip." in _memory(session, ottilie)


def test_listen_to_someone_talking_to_you_does_not_repeat_the_line():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(_turn(say="Meet me at noon.", to=[pip]), agent_id=explorer)
    result = session.run_compound_turn(_turn(action="listen", target=explorer), agent_id=pip)
    assert "You listen to Explorer." in result.message
    assert result.message.count("Meet me at noon.") == 0
    assert result.record.steps[-1].speech is None
    assert _memory(session, pip).count("Meet me at noon.") == 1
    # Ottilie then talks to Explorer: Pip hears it through listening.
    session.run_compound_turn(_turn(say="I'll be there too.", to=[explorer]), agent_id=ottilie)
    assert 'Ottilie says to Explorer: "I\'ll be there too."' in _memory(session, pip)


def test_listen_to_someone_not_talking_fails():
    session, explorer, pip, ottilie = _scene()
    result = session.run_compound_turn(_turn(action="listen", target=pip), agent_id=ottilie)
    assert "isn't talking to anyone" in result.message
    assert ottilie not in session.speech.listening
    assert "listens" not in _memory(session, pip)


def test_talking_ends_when_the_speaker_takes_a_turn_without_say():
    session, explorer, pip, _ = _scene()
    session.run_compound_turn(_turn(say="One.", to=[pip]), agent_id=explorer)
    assert explorer in session.speech.talking
    session.run_compound_turn(_turn(), agent_id=explorer)
    assert explorer not in session.speech.talking


# --- saves, undo, delete -------------------------------------------------------------


def test_speech_state_survives_save_and_load_and_old_saves_load_empty():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(_turn(say="Hi.", to=[pip], tone=["friendly"]), agent_id=explorer)
    session.run_compound_turn(_turn(action="listen", target=explorer), agent_id=ottilie)
    data = session.to_save_dict()
    loaded = load_session_from_snapshot(data)
    assert loaded.speech.listening == {ottilie: explorer}
    assert loaded.speech.talking[explorer] == SpeechLine(
        speaker_id=explorer,
        speaker_name="Explorer",
        text="Hi.",
        to_ids=(pip,),
        to_names=("Pip",),
        tone=("friendly",),
    )
    data.pop("speech")
    old = load_session_from_snapshot(data)
    assert old.speech.talking == {} and old.speech.listening == {}


def test_deleting_an_agent_forgets_their_talking_and_listeners():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(_turn(say="Hi.", to=[pip]), agent_id=explorer)
    session.run_compound_turn(_turn(action="listen", target=explorer), agent_id=ottilie)
    assert session.delete_agent(explorer).ok
    assert session.speech.talking == {}
    assert session.speech.listening == {}


# --- the one retry ---------------------------------------------------------------------


def _fake_llm(monkeypatch, replies: list[AgentCompoundTurn], retried_first: bool = False):
    import campaign_rpg_engine.llm.client as client

    prompts: list[str] = []

    def fake(prompt, **kwargs):
        prompts.append(prompt)
        index = len(prompts) - 1
        return LLMResponse(
            parsed=replies[index],
            prompt_tokens=100,
            completion_tokens=10,
            total_tokens=110,
            retried=retried_first and index == 0,
        )

    monkeypatch.setattr(client, "get_compound_turn", fake)
    return prompts


def test_say_without_to_is_asked_once_more_with_a_note_at_the_bottom(monkeypatch):
    session, explorer, pip, _ = _scene()
    prompts = _fake_llm(
        monkeypatch,
        [_turn(say="Hello."), _turn(say="Hello.", to=[pip])],
    )
    prompt, response = session.request_compound_turn(explorer)
    assert len(prompts) == 2
    assert SAY_NEEDS_TARGET_NOTE not in prompts[0]
    assert prompts[1].endswith(SAY_NEEDS_TARGET_NOTE)
    assert prompt == prompts[1]
    assert response.parsed.to == [pip]
    assert (response.prompt_tokens, response.completion_tokens, response.total_tokens) == (
        200,
        20,
        220,
    )


def test_request_uses_the_ask_function_it_is_given():
    session, explorer, pip, _ = _scene()
    calls: list[bool] = []

    def ask(prompt, retry_bad_reply):
        calls.append(retry_bad_reply)
        turn = _turn(say="Hi.") if len(calls) == 1 else _turn(say="Hi.", to=[pip])
        return LLMResponse(parsed=turn)

    _, response = session.request_compound_turn(explorer, ask=ask)
    assert calls == [True, False]
    assert response.parsed.to == [pip]


@pytest.mark.parametrize("retried_first", [True, False])
def test_no_speech_retry_after_another_retry_or_when_speech_is_fine(monkeypatch, retried_first):
    session, explorer, pip, _ = _scene()
    first = _turn(say="Hello.") if retried_first else _turn(say="Hello.", to=[pip])
    prompts = _fake_llm(monkeypatch, [first], retried_first=retried_first)
    session.request_compound_turn(explorer)
    assert len(prompts) == 1


# --- attention --------------------------------------------------------------------


def _round(session, ids, **turns):
    """One round: each of the three acts once (a turn dict per name, else nothing)."""
    for name, aid in zip(("explorer", "pip", "ottilie"), ids):
        session.run_compound_turn(_turn(**turns.get(name, {})), agent_id=aid)


def test_a_line_follows_its_listeners_conversation():
    # The waitress (Explorer) serves Pip's table, then Ottilie's. Pip is linked
    # to her but not to Ottilie, so her "order?" to Ottilie doesn't reach him,
    # and Ottilie's answer doesn't either (Dave, Dec 31).
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "Your ale, Pip.", "to": [pip]})
    _round(session, ids, explorer={"say": "Can I take your order?", "to": [ottilie]})
    assert "Can I take your order?" not in _memory(session, pip)
    _round(session, ids, ottilie={"say": "Stew, please.", "to": [explorer]})
    assert "Stew, please." not in _memory(session, pip)
    # The waitress is linked to both, so she hears Ottilie talk to Pip.
    _round(session, ids, ottilie={"say": "Hello Pip.", "to": [pip]})
    assert 'Ottilie says to Pip: "Hello Pip."' in _memory(session, explorer)


def test_aimed_emotes_follow_the_conversation_too():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "Your ale, Pip.", "to": [pip]})
    _round(session, ids, explorer={"say": "Evening.", "to": [ottilie]})
    _round(
        session,
        ids,
        explorer={"action": "emote", "verb": "winked", "target": ottilie},
    )
    assert "winked" not in _memory(session, pip)
    assert "winked" in _memory(session, ottilie)


def test_group_links_last_one_round_and_speaker_links_three():
    # "Last orders!" to both tables links them only briefly (Dave, Dec 31).
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    state = session.speech
    _round(session, ids, explorer={"say": "Last orders!", "to": [pip, ottilie]})
    _round(session, ids)
    assert state.has_attention(pip, ottilie)
    _round(session, ids)
    assert not state.has_attention(pip, ottilie)
    assert state.has_attention(explorer, pip) and state.has_attention(explorer, ottilie)
    # Saved and loaded with the game.
    again = type(state).from_dict(state.to_dict())
    assert again.group_attention == state.group_attention


def test_a_line_said_to_a_group_links_the_group():
    # The prom slip: Daniel (Explorer) answers both girls; then Brooke (Pip) tells
    # only Daniel "Ottilie, congrats." Ottilie hears it: the group line linked them.
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "I choose Ottilie.", "to": [pip, ottilie]})
    assert session.speech.has_attention(pip, ottilie)
    _round(session, ids, pip={"say": "Ottilie, congrats.", "to": [explorer]})
    assert 'Pip says to Explorer: "Ottilie, congrats."' in _memory(session, ottilie)


def test_one_to_one_lines_link_nobody_else():
    # A barkeep serving people one at a time doesn't join them into one conversation.
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "Your ale, Pip.", "to": [pip]})
    _round(session, ids, explorer={"say": "Your stew, Ottilie.", "to": [ottilie]})
    assert not session.speech.has_attention(pip, ottilie)
    _round(session, ids, pip={"say": "Thanks.", "to": [explorer]})
    assert 'Pip says to Explorer: "Thanks."' not in _memory(session, ottilie)


def test_attention_lasts_three_rounds_and_a_reply_refreshes_it():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    state = session.speech
    _round(session, ids, explorer={"say": "Hi.", "to": [ottilie]})
    for _ in range(3):
        _round(session, ids)
    assert state.has_attention(explorer, ottilie)
    # Ottilie answers: refreshed for both.
    _round(session, ids, ottilie={"say": "Hi back.", "to": [explorer]})
    for _ in range(3):
        _round(session, ids)
    assert state.has_attention(explorer, ottilie)
    _round(session, ids)
    assert not state.has_attention(explorer, ottilie)
    _round(session, ids, explorer={"say": "Gone now.", "to": [pip]})
    assert "Gone now." not in _memory(session, ottilie)


def test_shout_gives_no_attention_and_attention_is_saved():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(_turn(shout="Fire!"), agent_id=explorer)
    assert session.speech.attention == {}
    session.run_compound_turn(_turn(say="Hi.", to=[pip]), agent_id=explorer)
    restored = SpeechState.from_dict(session.speech.to_dict())
    assert restored.has_attention(pip, explorer)
    assert restored.round == session.speech.round


def test_relative_mode_keeps_grid_positions_out_of_memory():
    session, explorer, pip, ottilie = _scene()
    session.set_coordinate_mode("relative")
    session.run_compound_turn(_turn(say="Hi Pip.", to=[pip]), agent_id=explorer)
    assert 'Explorer says to you: "Hi Pip."\n' in _memory(session, pip) + "\n"
    assert "Explorer at (" not in _memory(session, pip)
    # Full mode keeps them (and the setting survives a save).
    session.set_coordinate_mode("full")
    session.run_compound_turn(_turn(say="Still here.", to=[pip]), agent_id=explorer)
    assert 'Explorer says to you: "Still here." (Explorer at (' in _memory(session, pip)
    from campaign_rpg_engine.memory_modules.base import WitnessedEvent
    from campaign_rpg_engine.memory_modules.serialization import (
        deserialize_witnessed_event,
        serialize_witnessed_event,
    )

    event = WitnessedEvent(1, "a", "A", "A waves.", (1, 2), show_position=False)
    assert deserialize_witnessed_event(serialize_witnessed_event(event)).show_position is False


def test_vision_shown_to_people_follows_the_coordinate_mode():
    session, explorer, _pip, _ottilie = _scene()
    session.set_coordinate_mode("relative")
    vision = session.passive_vision_for(explorer)
    assert "You are at" not in vision and "of you" in vision
    assert session.snapshot()["passive_vision"] == vision
    session.set_coordinate_mode("full")
    assert session.passive_vision_for(explorer).startswith("You are at (")


# --- emotes (Dave, Dec 31): seen by the target and the conversation -----------


def test_emote_is_seen_by_its_target_not_the_room():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"action": "emote", "verb": "winked", "target": pip})
    assert "Explorer winked at you" in _memory(session, pip)
    assert "winked" not in _memory(session, ottilie)
    # A target given by name works too.
    _round(session, ids, explorer={"action": "emote", "verb": "nodded", "target": "Ottilie"})
    assert "nodded" in _memory(session, ottilie)


def test_emote_without_target_is_seen_by_the_conversation_and_listeners():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"action": "emote", "verb": "sighed"})
    assert "sighed" not in _memory(session, pip) + _memory(session, ottilie)
    _round(session, ids, explorer={"say": "Hi Pip.", "to": [pip]})
    _round(session, ids, explorer={"action": "emote", "verb": "rubbed his neck"})
    assert "rubbed his neck" in _memory(session, pip)
    assert "rubbed his neck" not in _memory(session, ottilie)


def test_emote_to_everyone_is_seen_by_the_whole_area():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(
        session,
        ids,
        explorer={"action": "emote", "verb": "raised his mug high", "target": "everyone"},
    )
    for other in (pip, ottilie):
        text = _memory(session, other)
        assert "Explorer raised his mug high." in text
        assert "at everyone" not in text


def test_say_to_everyone_is_heard_by_the_whole_area_without_attention():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "Evening, all!", "to": ["everyone"]})
    for other in (pip, ottilie):
        assert 'Explorer says to everyone: "Evening, all!"' in _memory(session, other)
    assert not session.speech.attention  # like a shout: nobody's attention changes
    # No "nobody heard you" retry note for it.
    turn = _turn(say="Hi all.", to=["Everyone"])
    assert session.speech_problem(turn, explorer) is None


def test_names_listed_with_everyone_win():
    # Dagna's slip (Jan 1): to ["Rurik", "everyone"] is said to Rurik only.
    session, explorer, pip, ottilie = _scene()
    result = session.run_compound_turn(
        _turn(say="My heart.", to=[pip, "everyone"]), agent_id=explorer
    )
    assert 'You said to Pip: "My heart."' in result.message
    assert "My heart." not in _memory(session, ottilie)


# --- emotes aimed at several people (Dave, Jan 1) -------------------------------


def test_an_emote_can_be_aimed_at_several_people():
    area = create_initial_area()
    explorer = area.get_agent().id
    for spec in (
        '"Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3',
        '"Ottilie" pdesc "A woman." desc "A woman." personality "x" at 3,0',
        '"Bram" pdesc "A man." desc "A man." personality "x" at 3,3',
    ):
        create_agent_from_args(area, "name " + spec)
    pip, ottilie, bram = (area.get_agent_by_name(n).id for n in ("Pip", "Ottilie", "Bram"))
    session = Session(area, active_agent_id=explorer)
    result = session.run_compound_turn(
        _turn(action="emote", verb="raised my cup", target=["Pip", ottilie]), agent_id=explorer
    )
    assert result.ok, result.message
    assert "Explorer raised their cup at Pip and Ottilie." in _memory(session, explorer)
    assert "Explorer raised their cup at you and Ottilie." in _memory(session, pip)
    assert "Explorer raised their cup at Pip and you." in _memory(session, ottilie)
    assert "raised" not in _memory(session, bram)  # not aimed at him, not in the conversation


def test_names_are_not_added_twice_and_everyone_wins():
    session, explorer, pip, ottilie = _scene()
    session.run_compound_turn(
        _turn(action="emote", verb="raised a cup toward Pip", target=[pip, ottilie]),
        agent_id=explorer,
    )
    assert "Explorer raised a cup toward Pip." in _memory(session, ottilie)
    turn = _turn(action="emote", verb="waved", target=[pip, "everyone"])
    assert turn.target == "everyone"


def test_only_emote_takes_a_list_of_targets():
    assert _turn(action="listen", target=["agent_pip_01"]).target == "agent_pip_01"
    with pytest.raises(ValueError, match="takes one target"):
        _turn(action="listen", target=["agent_pip_01", "agent_ottilie_01"])
    session, explorer, _pip, _ottilie = _scene()
    agent = session.get_agent(explorer)
    schema = build_locked_turn_schema(agent, session.get_area_for_agent(agent))
    text = str(schema)
    assert "'type': 'array', 'items': {'type': 'string'}" in text
