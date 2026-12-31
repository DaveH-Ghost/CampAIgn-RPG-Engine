"""Tests for emote turn action (V0.4.2)."""

import pytest
from campaign_rpg_engine.actions.emote import emote
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.compound_arg_parse import parse_compound_step_arg
from campaign_rpg_engine.emote_phrasing import (
    emote_target_phrase_for_actor,
    emote_target_phrase_for_witness,
    emote_target_phrase_neutral,
    format_emote_line,
    normalize_emote_verb,
)
from campaign_rpg_engine.llm.prompt import build_compound_prompt
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.simulation import run_compound_turn


def test_emote_at_object():
    area = create_initial_area()
    agent = area.get_agent()
    sign = area.get_object_by_id("obj_sign_01")
    assert sign is not None

    outcome = emote(agent, area, sign.id, "pointed")
    assert outcome.result == "[emote] Explorer pointed at the Wooden Sign."
    assert outcome.passive_result == "[emote] Explorer pointed at the Wooden Sign."


def test_emote_at_agent():
    area = create_initial_area()
    explorer = area.get_agent()
    goblin = Agent(
        id="agent_goblin_01",
        name="Goblin",
        personality="Grumpy.",
        description="A goblin.",
        position=(2, 2),
    )
    area.add_agent(goblin)

    outcome = emote(explorer, area, goblin.id, "smiled")
    assert outcome.result == "[emote] Explorer smiled at Goblin."
    assert outcome.passive_result == "[emote] Explorer smiled at Goblin."


def test_emote_at_self():
    area = create_initial_area()
    agent = area.get_agent()
    outcome = emote(agent, area, agent.id, "smiled")
    assert outcome.result == "[emote] Explorer smiled at Explorer."


def test_emote_without_target():
    area = create_initial_area()
    agent = area.get_agent()
    outcome = emote(agent, area, "", "nodded")
    assert outcome.result == "[emote] Explorer nodded."
    assert outcome.passive_result == "[emote] Explorer nodded."


def test_normalize_emote_verb_strips_leading_name_and_periods():
    assert normalize_emote_verb("Explorer", "nodded") == "nodded"
    assert normalize_emote_verb("Explorer", "nodded.") == "nodded"
    assert normalize_emote_verb("Explorer", "nodded..") == "nodded"
    assert normalize_emote_verb("Explorer", "Explorer nodded") == "nodded"
    assert normalize_emote_verb("Explorer", "Explorer nodded.") == "nodded"
    assert normalize_emote_verb("Explorer", "explorer NODDED..") == "NODDED"
    assert normalize_emote_verb("Explorer", "Explorer Explorer waved.") == "waved"
    assert normalize_emote_verb("Sir Reginald", "Sir Reginald bowed deeply.") == ("bowed deeply")
    # Do not strip name prefixes inside longer words.
    assert normalize_emote_verb("Ann", "Annoyed look.") == "Annoyed look"


def test_emote_dedupes_leading_name_in_verb():
    area = create_initial_area()
    agent = area.get_agent()
    outcome = emote(agent, area, "", "Explorer nodded..")
    assert outcome.result == "[emote] Explorer nodded."
    assert outcome.passive_result == "[emote] Explorer nodded."


def test_emote_schema_allows_null_target():
    turn = AgentCompoundTurn(
        reasoning="Agree quietly.",
        action="emote",
        target=None,
        verb="nodded",
    )
    assert turn.action == "emote"
    assert turn.target is None
    assert turn.verb == "nodded"


def test_phrasing_helpers():
    area = create_initial_area()
    agent = area.get_agent()
    assert emote_target_phrase_neutral(area, "obj_sign_01") == "the Wooden Sign"
    assert emote_target_phrase_for_actor(area, agent, agent.id) == "Explorer"
    goblin = Agent(
        id="agent_goblin_01",
        name="Goblin",
        personality="x",
        description="x",
        position=(0, 0),
    )
    area.add_agent(goblin)
    assert emote_target_phrase_for_witness(area, goblin.id, goblin) == "you"


def test_emote_does_not_repeat_target_already_named_in_text():
    # Verb text already names the target: no trailing "at <target>".
    assert (
        format_emote_line(
            "Grixa", "stomped her foot and pointed accusingly at the Explorer", "Explorer"
        )
        == "[emote] Grixa stomped her foot and pointed accusingly at the Explorer."
    )
    # Case-insensitive.
    assert format_emote_line("Grixa", "glared at THE explorer", "Explorer") == (
        "[emote] Grixa glared at THE explorer."
    )
    # Witness phrasing "you".
    assert format_emote_line("Grixa", "waved at you", "you") == "[emote] Grixa waved at you."
    # Object phrase with leading "the".
    assert format_emote_line("Explorer", "pointed at the Wooden Sign", "the Wooden Sign") == (
        "[emote] Explorer pointed at the Wooden Sign."
    )
    # Target not named: "at <target>" is still appended.
    assert format_emote_line("Explorer", "smiled", "Goblin") == "[emote] Explorer smiled at Goblin."
    # Whole-word check: "Annoyed" does not name "Ann".
    assert format_emote_line("Bob", "looked annoyed", "Ann") == "[emote] Bob looked annoyed at Ann."


def test_emote_text_ending_in_preposition_does_not_double_it():
    # Emote text already ends in "at": append only the target.
    assert format_emote_line("Barnaby", "shook a finger at", "Explorer") == (
        "[emote] Barnaby shook a finger at Explorer."
    )
    # Other trailing prepositions are kept as written, with no extra "at".
    assert format_emote_line("Grixa", "waved to", "Explorer") == "[emote] Grixa waved to Explorer."
    assert format_emote_line("Grixa", "leaned towards", "Goblin") == (
        "[emote] Grixa leaned towards Goblin."
    )
    # Case-insensitive, trailing punctuation and whitespace ignored.
    assert (
        format_emote_line("Grixa", "glared AT! ", "Explorer")
        == "[emote] Grixa glared AT! Explorer."
    )
    # No trailing preposition: existing "at <target>" format.
    assert format_emote_line("Grixa", "waved", "Explorer") == "[emote] Grixa waved at Explorer."
    # Whole word only: "bat" does not end in the preposition "at".
    assert format_emote_line("Grixa", "swung a bat", "Explorer") == (
        "[emote] Grixa swung a bat at Explorer."
    )
    # Target already named in the text: nothing appended.
    assert format_emote_line("Barnaby", "shook a finger at Explorer", "Explorer") == (
        "[emote] Barnaby shook a finger at Explorer."
    )


def test_emote_does_not_append_target_named_by_id():
    area = create_initial_area()
    agent = area.get_agent()
    goblin = Agent(
        id="agent_goblin_01",
        name="Goblin",
        personality="x",
        description="x",
        position=(0, 0),
    )
    area.add_agent(goblin)
    outcome = emote(agent, area, goblin.id, "waved at agent_goblin_01")
    assert outcome.result == "[emote] Explorer waved at agent_goblin_01."
    assert outcome.passive_result == "[emote] Explorer waved at agent_goblin_01."


def test_emote_action_result_has_no_duplicate_target():
    area = create_initial_area()
    agent = area.get_agent()
    goblin = Agent(
        id="agent_goblin_01",
        name="Goblin",
        personality="x",
        description="x",
        position=(0, 0),
    )
    area.add_agent(goblin)
    outcome = emote(agent, area, goblin.id, "pointed accusingly at the Goblin")
    assert outcome.result == "[emote] Explorer pointed accusingly at the Goblin."
    assert outcome.passive_result == "[emote] Explorer pointed accusingly at the Goblin."


def test_emote_witness_at_you_in_memory():
    area = create_initial_area()
    explorer = area.get_agent()
    create_agent_from_args(
        area,
        'name "Goblin" pdesc "A goblin." desc "x" personality "x" at 1,1',
    )
    goblin = area.get_agent_by_name("Goblin")

    run_compound_turn(
        explorer,
        area,
        AgentCompoundTurn(
            reasoning="Friendly.",
            action="emote",
            target=goblin.id,
            verb="smiled",
        ),
        turn_number=1,
        session_turn=1,
    )

    memory_text = goblin.memory.render_prompt_block(goblin, area)
    assert "[emote] Explorer smiled at you." in memory_text


def test_emote_compound_turn_step():
    area = create_initial_area()
    agent = area.get_agent()
    sign = area.get_object_by_id("obj_sign_01")
    record = run_compound_turn(
        agent,
        area,
        AgentCompoundTurn(
            reasoning="Point.",
            action="emote",
            target=sign.id,
            verb="pointed",
        ),
        turn_number=1,
    )
    assert record.steps[-1].kind == "emote"
    assert record.result == "[emote] Explorer pointed at the Wooden Sign."


def test_emote_schema_validation():
    turn = AgentCompoundTurn(
        reasoning="x",
        action="emote",
        target="obj_sign_01",
        verb="waved",
    )
    assert turn.action == "emote"


def test_prompt_mentions_emote():
    area = create_initial_area()
    agent = area.get_agent()
    prompt = build_compound_prompt(agent, area)
    assert '"emote"' in prompt
    assert "nonverbal" in prompt.lower()
    assert "past-tense" in prompt.lower()
    assert "[emote]" in prompt
    assert "remember" in prompt.lower() or "socially" in prompt.lower()


def test_step_compound_emote():
    parsed = parse_compound_step_arg("emote obj_sign_01 pointed")
    assert parsed.turn.action == "emote"
    assert parsed.turn.target == "obj_sign_01"
    assert parsed.turn.verb == "pointed"


def test_step_compound_emote_without_target():
    parsed = parse_compound_step_arg("emote nodded")
    assert parsed.turn.action == "emote"
    assert parsed.turn.target is None
    assert parsed.turn.verb == "nodded"


@pytest.mark.parametrize(
    "verb,expected",
    [
        # Object pronoun already points at the target: no "at <target>".
        (
            "puffed up proudly and waved him off",
            "[emote] Grixa puffed up proudly and waved him off.",
        ),
        ("gave her a wink", "[emote] Grixa gave her a wink."),
        ("eyed her suspiciously", "[emote] Grixa eyed her suspiciously."),
        ("shooed them away", "[emote] Grixa shooed them away."),
        ("waved goodbye to her", "[emote] Grixa waved goodbye to her."),
        # Possessive "her" is not the target: still append it.
        ("flipped her hair", "[emote] Grixa flipped her hair at Barnaby Crumb."),
        ("waved cheerfully", "[emote] Grixa waved cheerfully at Barnaby Crumb."),
    ],
)
def test_emote_pronoun_already_points_at_target(verb, expected):
    assert format_emote_line("Grixa", verb, "Barnaby Crumb") == expected


def test_emote_first_name_of_agent_counts_as_naming_target():
    line = format_emote_line(
        "Grixa",
        "circled Barnaby slowly, peering at his waistcoat and pockets",
        "Barnaby Crumb",
        "agent_barnaby_crumb_01",
    )
    assert line == "[emote] Grixa circled Barnaby slowly, peering at his waistcoat and pockets."


def test_emote_first_word_of_object_does_not_count():
    # "Wooden" alone must not stand in for the "Wooden Sign" object.
    line = format_emote_line(
        "Grixa", "knocked on the wooden wall", "the Wooden Sign", "obj_sign_01"
    )
    assert line.endswith("at the Wooden Sign.")


def test_first_person_in_emotes_becomes_their():
    assert normalize_emote_verb("Rurik", "raised my goblet") == "raised their goblet"
    assert (
        normalize_emote_verb("Daniel", "rubbed the back of My neck, then braced myself")
        == "rubbed the back of Their neck, then braced themself"
    )
    assert normalize_emote_verb("Dagna", "tapped a glass of mine") == "tapped a glass of theirs"
    # Words that only contain "my" are left alone.
    assert (
        normalize_emote_verb("Ann", "found mystery in the myrtle") == "found mystery in the myrtle"
    )
