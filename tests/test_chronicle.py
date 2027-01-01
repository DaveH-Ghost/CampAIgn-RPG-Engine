"""Chronicle memory module, version 1 (docs/chronicle/requirements.md)."""

from __future__ import annotations

import pytest
from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.memory import Memory
from campaign_rpg_engine.memory_modules import chronicle as chron
from campaign_rpg_engine.memory_modules.registry import create_module_from_state
from campaign_rpg_engine.session import Session


@pytest.fixture(autouse=True)
def _no_embeddings(monkeypatch):
    """No network in tests: keyword search unless a test fakes vectors."""
    monkeypatch.setattr("campaign_rpg_engine.llm.client.get_embeddings", lambda texts: None)


def _scene(budget: int = chron.DEFAULT_BUDGET):
    area = create_initial_area()
    explorer = area.get_agent()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3')
    create_agent_from_args(
        area, 'name "Ottilie" pdesc "A woman." desc "A woman." personality "x" at 3,0'
    )
    pip, ottilie = area.get_agent_by_name("Pip"), area.get_agent_by_name("Ottilie")
    for agent in (explorer, pip, ottilie):
        agent.memory = Memory(module_id="chronicle", budget=budget)
    session = Session(area, active_agent_id=explorer.id)
    session.set_world_clock(enabled=True, day=1, hour=9, seconds_per_round=600)
    return session, explorer.id, pip.id, ottilie.id


def _turn(**fields) -> AgentCompoundTurn:
    return AgentCompoundTurn(**{"reasoning": "r", "action": "none", **fields})


def _round(session, ids, **turns):
    for name, aid in zip(("explorer", "pip", "ottilie"), ids, strict=True):
        session.run_compound_turn(_turn(**turns.get(name, {})), agent_id=aid)


def _desk(session, agent_id) -> str:
    agent = session.get_agent(agent_id)
    return agent.memory.render_prompt_block(agent, session.get_area_for_agent(agent))


def _module(session, agent_id) -> chron.ChronicleModule:
    return session.get_agent(agent_id).memory.module


def test_one_round_is_one_memory_with_time_place_and_who():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(
        session,
        ids,
        explorer={"say": "Morning, Pip.", "to": [pip]},
        pip={"say": "Morning!", "to": [explorer]},
    )
    _round(session, ids, ottilie={"say": "Morning, all.", "to": ["everyone"]})
    desk = _desk(session, pip)
    rounds = _module(session, pip).rounds()
    assert len(rounds) == 2
    assert desk.startswith(f"Day 1 (today), 9:00 AM, {rounds[0].area} (with Explorer):")
    assert '- Explorer says to you: "Morning, Pip."' in desk
    assert '- You said to Explorer: "Morning!"' in desk
    assert "Day 1 (today), 9:10 AM" in desk
    # The newest round is still going on, and already says who it's with.
    _round(session, ids, explorer={"say": "Still here?", "to": [pip]})
    assert _desk(session, pip).splitlines()[-2].endswith("(with Explorer):")
    # Ottilie only saw "talking", which makes no memory; her yawn is hers alone here.
    assert "talking" not in _desk(session, ottilie)


def test_moves_and_rounds_with_nothing_kept_make_no_memory():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"move": "1,1"})
    _round(session, ids, explorer={"say": "Hello.", "to": [pip]})
    assert len(_module(session, ottilie).rounds()) == 0
    assert len(_module(session, pip).rounds()) == 1


def test_the_day_word_is_worked_out_fresh():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "Night market tonight?", "to": [pip]})
    session.set_world_clock(day=3, hour=10)
    _round(session, ids, explorer={"say": "Back again.", "to": [pip]})
    desk = _desk(session, pip)
    assert "Day 1 (2 days ago), 9:00 AM" in desk
    assert "Day 3 (today), 10:10 AM" in desk  # the new round moved the clock on


def test_without_the_clock_rounds_are_numbered():
    session, explorer, pip, ottilie = _scene()
    session.set_world_clock(enabled=False)
    _round(session, (explorer, pip, ottilie), explorer={"say": "Hi.", "to": [pip]})
    assert _desk(session, pip).startswith("Round ")


def test_old_rounds_drop_oldest_first_and_come_back_by_search():
    session, explorer, pip, ottilie = _scene(budget=600)
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "The vault code is 4417, keep it quiet.", "to": [pip]})
    for n in range(14):
        _round(
            session,
            ids,
            explorer={
                "say": f"Filler line number {n}: the weather today is grey, the wind is cold and the "
                "streets are wet from the long night of rain over the whole town.",
                "to": [pip],
            },
        )
    rounds = _module(session, pip).rounds()
    assert rounds[0].dropped and not rounds[-1].dropped
    assert all(not r.dropped for r in rounds[-chron.KEEP_LAST :])
    assert "4417" not in _desk(session, pip)
    _round(session, ids, explorer={"say": "What was the vault code again?", "to": [pip]})
    assert "4417" in _desk(session, pip)  # keyword lookup brought it back


def test_vector_search_is_used_when_there_is_an_embedding_model(monkeypatch):
    session, explorer, pip, ottilie = _scene(budget=600)
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "Tomas wants his own hoverboard shop.", "to": [pip]})
    for n in range(14):
        _round(
            session,
            ids,
            explorer={
                "say": f"Filler {n}: the weather today is grey, the wind is cold and the streets are "
                "wet from the long night of rain over the whole town.",
                "to": [pip],
            },
        )
    calls = []

    def fake(texts):
        calls.append(len(texts))
        return [[1.0, 0.0] if "hoverboard" in t or "saving" in t else [0.0, 1.0] for t in texts]

    monkeypatch.setattr("campaign_rpg_engine.llm.client.get_embeddings", fake)
    _round(session, ids, explorer={"say": "What is Tomas saving for?", "to": [pip]})
    assert "hoverboard shop" in _desk(session, pip)
    assert calls, "rounds and the query were embedded"
    before = len(calls)
    _desk(session, pip)  # same query: nothing new to embed
    assert len(calls) == before


def test_a_failed_embedding_call_falls_back_to_keywords(monkeypatch):
    session, explorer, pip, ottilie = _scene(budget=600)
    ids = (explorer, pip, ottilie)
    _round(session, ids, explorer={"say": "The vault code is 4417.", "to": [pip]})
    for n in range(14):
        _round(
            session,
            ids,
            explorer={
                "say": f"Filler {n}: the weather today is grey, the wind is cold and the streets are "
                "wet from the long night of rain over the whole town.",
                "to": [pip],
            },
        )

    def broken(texts):
        raise RuntimeError("network down")

    monkeypatch.setattr("campaign_rpg_engine.llm.client.get_embeddings", broken)
    _round(session, ids, explorer={"say": "The vault code?", "to": [pip]})
    assert "4417" in _desk(session, pip)


def test_a_lookup_brings_its_neighbours_in_another_spot():
    module = chron.ChronicleModule(budget=4000)
    module._rounds = [
        chron.ChronicleRound(
            round=1, clock=None, area="Cafe", lines=["Ordered tea."], dropped=True
        ),
        chron.ChronicleRound(round=2, clock=None, area="Cafe", lines=["Still here."], dropped=True),
        chron.ChronicleRound(
            round=3, clock=None, area="Market", lines=["Bought lanterns."], dropped=True
        ),
        chron.ChronicleRound(round=4, clock=None, area="Park", lines=["Saw a race."], dropped=True),
        chron.ChronicleRound(round=5, clock=None, area="Park", lines=["Walked home."]),
    ]
    hit = module._rounds[2]
    assert module._neighbours(hit) == [module._rounds[1], module._rounds[3]]
    assert module._neighbours(module._rounds[1]) == [module._rounds[2]]  # round 1 is the same spot


def test_memory_survives_save_and_load():
    session, explorer, pip, ottilie = _scene()
    _round(session, (explorer, pip, ottilie), explorer={"say": "Remember me.", "to": [pip]})
    state = _module(session, pip).export_state()
    copy = create_module_from_state("chronicle", state)
    assert copy.export_state() == state
    assert "Remember me." in copy.render(None)


def test_budget_must_be_sensible():
    with pytest.raises(ValueError):
        chron.ChronicleModule(budget=10)


def test_search_uses_the_latest_round_and_object_zones_read_plainly():
    module = chron.ChronicleModule(budget=4000)
    module._rounds = [
        chron.ChronicleRound(round=1, clock=None, area="Park", lines=["Race talk, lots of it."]),
        chron.ChronicleRound(
            round=2, clock=None, area="Bench", lines=["A friend asks: what's your dad's job?"]
        ),
    ]
    query = module._query_text()
    assert "dad's job" in query and "Race talk" not in query
    assert chron._zone(("area:cafe", "object:obj_table_3_01")) == "table 3"


def test_mixed_search_ranks_by_both_lists():
    # Round 0 is found by both lists; round 1 tops vectors only; round 2 tops keywords only.
    mixed = chron._rank_mix([0.8, 0.9, 0.0], [2.0, 0.0, 3.0])
    assert mixed[0] > mixed[1] and mixed[0] > mixed[2]
    with pytest.raises(ValueError):
        chron.ChronicleModule(search="magic")
