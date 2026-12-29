"""Affinity 3, Step 2: the desk (what goes into the prompt), with hand-made graphs."""

from __future__ import annotations

import json
import random

from campaign_rpg_engine.area_event import AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.llm.token_estimate import estimate_prompt_tokens
from campaign_rpg_engine.memory_modules.affinity_3 import Affinity3Module
from campaign_rpg_engine.memory_modules.affinity_3.desk import (
    DESK_MIN_SCORE,
    HERE_HEADING,
    KEY_HEADING,
    MAX_HERE_MEMORIES,
    MAX_PER_EVENT,
    RECENT_HEADING,
    desk_score,
)
from campaign_rpg_engine.memory_modules.base import (
    MemoryObserveContext,
    MemoryRecordContext,
    WitnessedEvent,
)
from campaign_rpg_engine.memory_modules.registry import create_module_from_state
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.turn_record import TurnRecord, TurnStep


def _at_turn(module: Affinity3Module, turn: int, text: str = "Time passes.") -> None:
    """Move the module's clock (its newest notebook stamp) to *turn*."""
    event = WitnessedEvent(turn, AREA_EVENT_ACTOR_ID, AREA_EVENT_ACTOR_NAME, text, (-1, -1))
    module.record_observation(event, MemoryObserveContext(observer_id="me"))


def _say(module: Affinity3Module, n: int, turn: int, text: str) -> None:
    step = TurnStep(
        kind="speak", reasoning="", target=None, content=text, result=f"You say: {text}"
    )
    record = TurnRecord(turn_number=n, steps=[step], result=f"You say: {text}", reasoning="")
    module.record_turn(record, MemoryRecordContext("me", n, session_turn=turn))


def _kai_module() -> Affinity3Module:
    module = Affinity3Module()
    graph = module.graph
    graph.add_dot("character", "Kai", dot_id="agent_kai")
    graph.add_dot("character", "Lina", dot_id="agent_lina")
    graph.add_dot("place", "The bakery", dot_id="place_bakery")
    return module


def _section(text: str, heading: str) -> list[str]:
    lines = text.splitlines()
    if heading not in lines:
        return []
    out: list[str] = []
    for line in lines[lines.index(heading) + 1 :]:
        if not line.strip():
            break
        out.append(line)
    return out


# ----------------------------------------------------------------------
# Layout
# ----------------------------------------------------------------------


def test_desk_layout_key_then_here_then_recent():
    module = _kai_module()
    graph = module.graph
    graph.add_memory(
        "You promised Lina you would find her brother.",
        "did",
        about=["agent_lina"],
        turns=[1],
        importance=9,
    )
    graph.add_memory(
        "Kai showed you the back door of the bakery.",
        "saw",
        about=["agent_kai", "place_bakery"],
        turns=[2],
        importance=4,
    )
    graph.add_memory(
        "Kai shared his bread with you.",
        "feels",
        about=["agent_kai"],
        turns=[2],
        importance=4,
        change=1,
    )
    graph.set_stance("agent_kai", "kind neighbour", turn=2)
    _say(module, 1, 3, "Good morning.")

    desk = module.render_desk(present=["agent_kai"])
    lines = desk.splitlines()
    assert lines.index(KEY_HEADING) < lines.index(HERE_HEADING) < lines.index(RECENT_HEADING)
    key = _section(desk, KEY_HEADING)
    here = _section(desk, HERE_HEADING)
    assert key[0] == "- You promised Lina you would find her brother."
    # Nothing in part 1 is repeated in part 2.
    assert not set(key) & set(here)
    assert here[-1] == (
        "- You are mildly positive toward Kai (1), kind neighbour: "
        "Kai shared his bread with you (+1)."
    )
    assert "You say: Good morning." in desk


def test_empty_graph_desk_is_just_recent_turns():
    module = Affinity3Module()
    _say(module, 1, 1, "Hello.")
    assert module.render_desk(present=["agent_x"]) == module.render_recent()


def test_relationship_lines_only_for_people_present():
    module = _kai_module()
    module.graph.add_memory(
        "Lina lied to you.", "feels", about=["agent_lina"], turns=[1], importance=6, change=-2
    )
    module.graph.add_memory(
        "Kai helped you.", "feels", about=["agent_kai"], turns=[1], importance=6, change=2
    )
    _at_turn(module, 2)
    here = _section(module.render_desk(present=["agent_kai"]), HERE_HEADING)
    assert any("toward Kai" in line for line in here)
    assert not any("toward Lina" in line or "Lina (" in line for line in here)


def test_here_and_now_includes_dots_named_in_recent_turns():
    module = Affinity3Module(desk_budget=600)  # key part has room for very little
    graph = module.graph
    graph.add_dot("place", "Ashford", dot_id="place_ashford")
    graph.add_dot("thing", "Old map", dot_id="obj_map")
    for i in range(60):  # short lines: the key part fills up with no gap left
        graph.add_memory(
            f"Bandit {i} ran.",
            "did",
            about=[],
            turns=[1],
            importance=8,
        )
    graph.add_memory(
        "Ashford's gate is shut after dark.",
        "saw",
        about=["place_ashford"],
        turns=[1],
        importance=3,
    )
    graph.add_memory(
        "The old map shows a tunnel.", "saw", about=["obj_map"], turns=[1], importance=3
    )
    _say(module, 1, 2, "Shall we head to Ashford tonight?")
    desk = module.render_desk()
    assert "- Ashford's gate is shut after dark." not in _section(desk, KEY_HEADING)
    here = _section(desk, HERE_HEADING)
    assert "- Ashford's gate is shut after dark." in here
    assert "- The old map shows a tunnel." not in here


# ----------------------------------------------------------------------
# Budget
# ----------------------------------------------------------------------


def test_desk_never_goes_over_budget_with_10000_memories():
    rng = random.Random(7)
    module = Affinity3Module()
    graph = module.graph
    people = [graph.add_dot("character", f"Person{i}", dot_id=f"agent_{i}").id for i in range(40)]
    events = [
        graph.add_dot("event", f"Battle {i}", note=f"Battle {i} was long.").id for i in range(20)
    ]
    for i in range(10_000):
        about = [rng.choice(people), rng.choice(events)]
        kind = rng.choice(["did", "saw", "told", "knows", "feels"])
        graph.add_memory(
            f"Memory number {i}: something happened with {about[0]} "
            + "and more " * rng.randint(0, 20),
            kind,
            about=about,
            turns=[rng.randint(1, 3000)],
            importance=rng.randint(1, 10),
            change=rng.choice([-2, -1, 1, 2]) if kind == "feels" else None,
            told_by=about[0] if kind == "told" else None,
        )
    for n in range(1, 30):
        _say(module, n, 3000 + n, "A long sentence about the weather and the road ahead. " * 3)

    for present in ([], people[:3], people):
        desk = module.render_desk(present=present)
        assert estimate_prompt_tokens(desk) <= module.desk_budget
        assert estimate_prompt_tokens("\n".join(_section(desk, KEY_HEADING))) <= module.key_budget
        assert estimate_prompt_tokens("\n".join(_section(desk, HERE_HEADING))) <= module.here_budget


# ----------------------------------------------------------------------
# Variety rule
# ----------------------------------------------------------------------


def test_variety_rule_at_most_two_memories_per_event():
    module = Affinity3Module()
    graph = module.graph
    war = graph.add_dot("event", "The war", note="The war killed most of the Ashford guard.").id
    graph.add_dot("character", "Tam", dot_id="agent_tam")
    for i in range(40):
        graph.add_memory(
            f"Guard {i} died in the war.", "saw", about=[war], turns=[10 + i], importance=9
        )
    graph.add_memory("You promised to rebuild the mill.", "did", about=[], turns=[5], importance=8)
    graph.add_memory(
        "Tam is your closest friend.",
        "feels",
        about=["agent_tam"],
        turns=[3],
        importance=8,
        change=2,
    )
    _at_turn(module, 60)

    key = _section(module.render_desk(), KEY_HEADING)
    war_lines = [line for line in key if "died in the war" in line]
    assert len(war_lines) == MAX_PER_EVENT
    assert key.count("- The war: The war killed most of the Ashford guard.") == 1
    # Key memories are a small core of 9-10s: the 8s wait for the here and now.
    assert "- You promised to rebuild the mill." not in key
    assert "- Tam is your closest friend." not in key


# ----------------------------------------------------------------------
# Fading
# ----------------------------------------------------------------------


def test_old_small_memories_fade_and_personal_ones_stay():
    module = _kai_module()
    graph = module.graph
    graph.add_memory(
        "You walked to the bakery.", "did", about=["place_bakery"], turns=[1], importance=2
    )
    graph.add_memory(
        "Kai stood up for you at the market.",
        "feels",
        about=["agent_kai"],
        turns=[1],
        importance=6,
        change=2,
    )
    graph.add_memory("A distant city fell to raiders.", "told", about=[], turns=[1], importance=9)
    graph.add_memory("You found a job at the mill.", "did", about=[], turns=[990], importance=7)
    _at_turn(module, 1000)

    desk = module.render_desk()
    key = _section(desk, KEY_HEADING)
    assert "- You walked to the bakery." not in desk  # old and small: gone
    # Key memories: only the 9-10 core, however old. A 7 isn't always on.
    assert key == ["- A distant city fell to raiders."]
    assert "You found a job at the mill." not in desk
    # Old but personal and big: back the moment Kai is here (as a reason on his line).
    desk = module.render_desk(present=["agent_kai"])
    here = _section(desk, HERE_HEADING)
    assert any("Kai stood up for you at the market" in line for line in here)
    # Faded memories are still in the graph.
    assert len(graph.memories) == 4


def test_fading_score_numbers():
    module = _kai_module()
    small = module.graph.add_memory("Small.", "did", about=[], turns=[0], importance=2)
    big = module.graph.add_memory("Big.", "did", about=[], turns=[0], importance=9)
    assert desk_score(small, 0) == 2
    assert desk_score(small, 2000) < DESK_MIN_SCORE
    assert desk_score(big, 2000) > DESK_MIN_SCORE
    assert desk_score(big, 0, times_used=100) == 10  # usage bonus is capped at +1


# ----------------------------------------------------------------------
# Re-picking, save/load, undo
# ----------------------------------------------------------------------


def test_desk_is_repicked_only_when_graph_or_people_change():
    module = _kai_module()
    module.graph.add_memory(
        "Kai is a baker.", "knows", about=["agent_kai"], turns=[1], importance=5
    )
    module.render_desk(present=["agent_kai"])
    first = module.desk_pick
    assert first is not None

    for n in range(1, 6):
        _say(module, n, n + 1, "Chatting.")
        module.render_desk(present=["agent_kai"])
        assert module.desk_pick is first  # same graph, same people: same pick

    module.render_desk(present=["agent_kai", "agent_lina"])  # Lina arrives
    second = module.desk_pick
    assert second is not first

    module.graph.add_memory(
        "Lina sells flowers.", "saw", about=["agent_lina"], turns=[6], importance=4
    )
    module.render_desk(present=["agent_kai", "agent_lina"])  # new memory filed
    assert module.desk_pick is not second
    # A present person who isn't a dot doesn't cause a re-pick.
    third = module.desk_pick
    module.render_desk(present=["agent_kai", "agent_lina", "agent_stranger"])
    assert module.desk_pick is third


def test_save_load_gives_the_identical_desk():
    module = _kai_module()
    module.graph.add_memory(
        "Kai is a baker.", "knows", about=["agent_kai"], turns=[1], importance=5
    )
    module.graph.add_memory(
        "Kai gave you bread.", "feels", about=["agent_kai"], turns=[2], importance=6, change=1
    )
    _say(module, 1, 3, "Thanks, Kai.")
    desk = module.render_desk(present=["agent_kai"])
    state = module.export_state()
    json.dumps(state)

    loaded = create_module_from_state("affinity_3", json.loads(json.dumps(state)))
    assert loaded.render_desk(present=["agent_kai"]) == desk
    assert loaded.export_state() == module.export_state()


def test_undo_gives_back_the_desk_from_before_the_turn():
    module = _kai_module()
    module.graph.add_memory(
        "Kai is a baker.", "knows", about=["agent_kai"], turns=[1], importance=5
    )
    _say(module, 1, 2, "Morning.")
    desk_before = module.render_desk(present=["agent_kai"])
    before = module.export_state()

    _say(module, 2, 3, "I broke the cup.")
    module.graph.add_memory(
        "You broke Kai's cup.", "did", about=["agent_kai"], turns=[3], importance=6
    )
    module.render_desk(present=["agent_kai", "agent_lina"])
    assert module.export_state() != before

    module.restore_state(before)
    assert module.export_state() == before
    assert module.render_desk(present=["agent_kai"]) == desk_before


# ----------------------------------------------------------------------
# Through a real session: prompt, inactive, player secret
# ----------------------------------------------------------------------


def _wave() -> AgentCompoundTurn:
    return AgentCompoundTurn(reasoning="Greet.", action="emote", target=None, verb="waves")


def test_desk_in_the_prompt_and_the_player_secret():
    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Hero", position=(2, 0), memory_module="affinity_3", is_player=True)
    mira = session.get_agent("Mira")
    hero = session.get_agent("Hero")
    assert mira is not None and hero is not None

    module = mira.memory.module
    assert isinstance(module, Affinity3Module)
    module.graph.add_dot("character", "Hero", dot_id=hero.id)
    module.graph.add_memory(
        "Hero pulled you out of the river.",
        "feels",
        about=[hero.id],
        turns=[0],
        importance=9,
        change=2,
    )
    assert session.run_compound_turn(_wave(), agent_id=hero.id).ok
    assert session.run_compound_turn(_wave(), agent_id=mira.id).ok

    prompt = session.build_prompt(mira.id)
    assert "Hero pulled you out of the river." in prompt
    assert "toward Hero (2)" in prompt  # Hero is present: relationship line

    desk = mira.memory.render_prompt_block(mira, session.area)
    for text in (desk, json.dumps(module.export_state())):
        assert "player" not in text.lower()


def test_inactive_character_costs_nothing():
    session = Session.from_default()
    session.create_agent(name="Mira", position=(1, 0), memory_module="affinity_3")
    session.create_agent(name="Bran", position=(2, 0), memory_module="affinity_3")
    mira = session.get_agent("Mira")
    bran = session.get_agent("Bran")
    assert mira is not None and bran is not None
    module = mira.memory.module
    assert isinstance(module, Affinity3Module)
    module.graph.add_dot("character", "Bran", dot_id=bran.id)
    module.graph.add_memory(
        "Bran owes you money.", "knows", about=[bran.id], turns=[0], importance=5
    )
    before = module.export_state()

    assert session.set_agent_inactive(mira.id).ok
    for _ in range(5):
        assert session.run_compound_turn(_wave(), agent_id=bran.id).ok
        session.emit_area_event("Rain falls.")
    assert module.export_state() == before


def test_relationship_line_shows_the_faded_score_and_hides_faded_reasons():
    from campaign_rpg_engine.memory_modules.affinity_3.graph import (
        LEDGER_FRESH_TURNS,
        LEDGER_HALF_LIFE,
    )

    module = _kai_module()
    graph = module.graph
    for turn in (1, 2, 3):
        graph.add_memory(
            f"Kai mocked your accent ({turn}).",
            "feels",
            about=["agent_kai"],
            turns=[turn],
            importance=3,
            created_turn=turn,
            change=-1,
        )
    graph.add_memory(
        "Kai pulled you out of the river.",
        "feels",
        about=["agent_kai"],
        turns=[4],
        importance=9,
        created_turn=4,
        change=2,
    )
    _at_turn(module, 5)
    line = next(
        x for x in _section(module.render_desk(present=["agent_kai"]), HERE_HEADING) if "Kai (" in x
    )
    assert "(-1)" in line and "mocked" in line  # -3 + 2 = -1, grudges shown
    _at_turn(module, 5 + LEDGER_FRESH_TURNS + 10 * LEDGER_HALF_LIFE)
    graph.add_dot("place", "The river", dot_id="place_river")  # graph change -> re-pick
    line = next(
        x for x in _section(module.render_desk(present=["agent_kai"]), HERE_HEADING) if "Kai (" in x
    )
    assert "river" in line and "mocked" not in line  # the old grudges faded away
    assert "(+2)" in line


def test_budget_is_a_ceiling_not_a_target():
    """200 small memories about someone present don't fill the desk."""
    module = _kai_module()
    for turn in range(1, 201):
        module.graph.add_memory(
            f"Kai hummed a tune ({turn}).", "saw", about=["agent_kai"], turns=[turn], importance=3
        )
    module.graph.add_memory(
        "Kai saved you from the fire.", "saw", about=["agent_kai"], turns=[150], importance=9
    )
    _at_turn(module, 201)
    desk = module.render_desk(present=["agent_kai"])
    key = _section(desk, KEY_HEADING)
    here = _section(desk, HERE_HEADING)
    assert key == ["- Kai saved you from the fire."]  # only notable ones are key
    assert len(here) <= MAX_HERE_MEMORIES
    assert estimate_prompt_tokens(desk) < module.desk_budget // 2


def test_an_old_memory_comes_back_the_moment_it_is_named():
    """500 turns later someone mentions the contest: no graph change needed."""
    module = _kai_module()
    graph = module.graph
    contest = graph.add_dot("event", "Cookie contest").id
    graph.add_memory("You won the cookie contest.", "did", about=[contest], turns=[5], importance=6)
    for i in range(12):  # newer big moments crowd the key memories
        graph.add_memory(
            f"You fought off raiders at the bridge ({i}).",
            "did",
            about=[],
            turns=[400 + i],
            importance=9,
        )
    _at_turn(module, 500)
    desk = module.render_desk()
    assert "- You won the cookie contest." not in desk
    _say(module, 1, 501, "Did you hear? Someone won the cookie contest against a great baker.")
    desk = module.render_desk()
    assert "- You won the cookie contest." in _section(desk, HERE_HEADING)
    # Once it's on the desk, more talk about it doesn't re-pick (prompt cache).
    pick = module._pick
    _say(module, 2, 502, "The cookie contest was years ago.")
    module.render_desk()
    assert module._pick is pick
