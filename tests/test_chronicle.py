"""Chronicle memory module, versions 1 and 2 (docs/chronicle/requirements.md)."""

from __future__ import annotations

import json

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


CARD_CALLS: list[dict] = []


@pytest.fixture(autouse=True)
def _fake_cards(monkeypatch):
    """No network: a card update gives everyone +1 and a note naming who wrote it."""
    CARD_CALLS.clear()

    def fake(*, agent_name, memories, cards, memory_count=0, **_kw):
        CARD_CALLS.append({"agent": agent_name, "memories": memories, "cards": cards})
        return (
            [
                {
                    "agent_id": c["agent_id"],
                    "name": c["name"],
                    "delta": 1,
                    "summary": f"note by {agent_name}",
                }
                for c in cards
            ],
            [min(10, n) for n in range(1, memory_count + 1)],
        )

    monkeypatch.setattr("campaign_rpg_engine.llm.chronicle_update.generate_card_updates", fake)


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


def test_failed_steps_make_no_memory_line_but_results_stay():
    session, explorer, pip, ottilie = _scene()
    missing = session.run_compound_turn(_turn(look="obj_nothing_here"), agent_id=explorer)
    assert missing.record.steps[0].nothing_happened
    assert "anything like that" in missing.record.steps[0].result  # the character is still told
    assert len(_module(session, explorer).rounds()) == 0
    session.run_compound_turn(_turn(look=pip), agent_id=explorer)
    assert "You looked at Pip. A boy." in _desk(session, explorer)  # a real result stays
    assert "Explorer examines Pip" in _desk(session, ottilie)  # and witnesses still see it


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


# -- version 2: cards --------------------------------------------------------


def _talk_rounds(session, ids, count):
    explorer, pip, _ottilie = ids
    for i in range(count):
        _round(session, ids, explorer={"say": f"Line {i}.", "to": [pip]})


def test_cards_update_every_8_rounds_for_people_and_places():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _talk_rounds(session, ids, 8)
    session.get_agent(pip).memory.ensure_ready_for_turn()
    assert not [c for c in CARD_CALLS if c["agent"] == "Pip"]  # 8th round still going on
    _talk_rounds(session, ids, 1)
    session.get_agent(pip).memory.ensure_ready_for_turn()
    calls = [c for c in CARD_CALLS if c["agent"] == "Pip"]
    assert len(calls) == 1
    keys = [c["agent_id"] for c in calls[0]["cards"]]
    assert keys[0] == explorer and keys[-1].startswith(chron.PLACE_PREFIX)
    assert "Line 0." in calls[0]["memories"] and "Line 7." in calls[0]["memories"]
    cards = _module(session, pip).cards_view()
    assert cards[explorer]["score"] == 1 and cards[explorer]["summary"] == "note by Pip"
    desk = _desk(session, pip)
    assert desk.index("Places:") < desk.index("People:")
    assert "(you are here now)" in desk
    assert "You are mildly positive toward Explorer (1): note by Pip" in desk
    # Ottilie never spoke, so Pip has no card for her.
    assert ottilie not in cards


def test_cards_off_is_version_1():
    session, explorer, pip, ottilie = _scene()
    _module(session, pip).cards = False
    _talk_rounds(session, (explorer, pip, ottilie), 10)
    assert not [c for c in CARD_CALLS if c["agent"] == "Pip"]
    assert "People:" not in _desk(session, pip)


def test_going_inactive_or_leaving_runs_the_pending_update():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _talk_rounds(session, ids, 3)
    session.set_agent_inactive(pip)
    session.get_agent(pip).memory.ensure_ready_for_turn()
    assert len([c for c in CARD_CALLS if c["agent"] == "Pip"]) == 1
    # Nothing new since: a second settle makes no call.
    session.get_agent(pip).memory.settle()
    assert len([c for c in CARD_CALLS if c["agent"] == "Pip"]) == 1
    # Leaving the area (a transfer) settles too.
    _talk_rounds(session, ids, 2)
    session.create_area(area_id="street", description="A street.", width=5, height=5)
    session.transfer_agent(explorer, "street", (1, 1))
    session.get_agent(explorer).memory.ensure_ready_for_turn()
    assert [c for c in CARD_CALLS if c["agent"] == "Explorer"]


def test_a_failed_card_update_keeps_the_rounds_for_next_time(monkeypatch):
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)

    def broken(**_kw):
        raise RuntimeError("provider down")

    monkeypatch.setattr("campaign_rpg_engine.llm.chronicle_update.generate_card_updates", broken)
    _talk_rounds(session, ids, 3)
    module = _module(session, pip)
    module.settle()
    module.ensure_ready_for_turn()
    assert module.cards_view() == {}
    assert all(not r.carded for r in module.rounds())


def test_cards_save_and_load():
    session, explorer, pip, ottilie = _scene()
    _talk_rounds(session, (explorer, pip, ottilie), 3)
    module = _module(session, pip)
    module.settle()
    module.ensure_ready_for_turn()
    data = module.export_state()
    copy = create_module_from_state("chronicle", data)
    assert copy.cards_view() == module.cards_view()
    assert all(r.carded for r in copy.rounds())


def test_template_config_keeps_text_and_switch_settings():
    from campaign_rpg_engine.memory_modules.registry import create_module, export_module_config

    module = create_module("chronicle", budget=3000, search="keyword", cards=False)
    assert export_module_config(module) == {
        "budget": 3000,
        "search": "keyword",
        "cards": False,
        "crop": True,
        "max_memories": 0,
    }


def test_cards_show_before_any_memory():
    """Cards given at the start (a character's history) show on the first prompt."""
    session, explorer, pip, ottilie = _scene()
    module = _module(session, pip)
    state = module.export_state()
    state["card_data"] = {ottilie: {"name": "Ottilie", "score": 5, "summary": "Your boss."}}
    module.restore_state(state)
    assert _desk(session, pip) == "People:\n- You have warm feelings toward Ottilie (5): Your boss."


def test_vectors_are_packed_halved_and_saved_small():
    from array import array

    v = chron._unit([3.0, 4.0] + [0.0] * 300)
    assert isinstance(v, array) and len(v) == chron.VECTOR_SIZE == 128
    assert abs(v[0] - 0.6) < 1e-6 and abs(v[1] - 0.8) < 1e-6
    memory = chron.ChronicleRound(round=1, clock=None, area="cafe", lines=["hi"], vector=v)
    saved = memory.to_dict()["vector"]
    assert isinstance(saved, str) and len(saved) < 700  # 128 numbers as base64
    back = chron.ChronicleRound.from_dict(memory.to_dict()).vector
    assert isinstance(back, array) and list(back) == list(v)


def test_old_saves_with_256_number_vectors_still_load():
    old = [0.0] * 256
    old[0], old[200] = 0.6, 0.8  # unit length at 256, not once cut to 128
    loaded = chron.ChronicleRound.from_dict(
        {"round": 1, "clock": None, "area": "cafe", "lines": ["hi"], "vector": old}
    ).vector
    assert len(loaded) == 128 and abs(loaded[0] - 1.0) < 1e-6  # cut, then scaled again


def test_a_hit_is_kept_when_its_neighbours_do_not_fit():
    module = chron.ChronicleModule(budget=600)  # lookup room: 150 tokens
    long = ["Filler: " + "the rain keeps falling on the long grey street " * 12]
    before = chron.ChronicleRound(round=1, clock=None, area="market", lines=long, dropped=True)
    hit = chron.ChronicleRound(
        round=2, clock=None, area="track", lines=["Kestrel: look for number 27."], dropped=True
    )
    after = chron.ChronicleRound(round=3, clock=None, area="market", lines=long, dropped=True)
    module._rounds = [before, hit, after]
    module._scores = lambda rounds: [1.0 if r is hit else 0.0 for r in rounds]
    assert module._round_tokens(hit) + module._round_tokens(before) > 150
    assert module._lookup_split() == ([hit], [before, after])  # neighbours fit as headers
    module.budget = 60  # lookup room: 15 tokens, only the find fits
    assert module._round_tokens(hit) <= 15
    assert module._lookups() == [hit]


def _trail_scene():
    module = chron.ChronicleModule(budget=4000, crop=False)
    chat = ["Filler: " + "the rain keeps falling on the long grey street " * 3]
    rounds = [
        chron.ChronicleRound(round=1, clock=None, area="home", lines=chat, dropped=True),
        chron.ChronicleRound(round=2, clock=None, area="track", lines=["Number 27."], dropped=True),
        chron.ChronicleRound(round=3, clock=None, area="market", lines=chat, dropped=True),
        chron.ChronicleRound(round=4, clock=None, area="cafe", lines=["Chat now."]),
    ]
    module._rounds = rounds
    return module, rounds


def test_a_neighbour_shows_only_its_header():
    module, rounds = _trail_scene()
    home, track, market, _cafe = rounds
    module._scores = lambda rs: [1.0 if r is track else 0.0 for r in rs]
    desk = module.render(None)
    assert "Number 27." in desk
    assert "Filler:" not in desk  # the neighbours' lines stay off the desk
    assert desk.count(chron.TRAIL_LINE) == 2
    for block in desk.split("\n\n"):  # every header has a line of its own under it
        assert len(block.splitlines()) >= 2
    assert f"Round 1, home:\n- {chron.TRAIL_LINE}" in desk
    assert module._trail_tokens(home) < module._round_tokens(home)


def test_a_neighbour_that_is_a_find_too_shows_in_full():
    module, rounds = _trail_scene()
    home, track, market, _cafe = rounds
    module._scores = lambda rs: [{id(track): 1.0, id(market): 0.5}.get(id(r), 0.0) for r in rs]
    hits, trail = module._lookup_split()
    assert hits == [track, market] and trail == [home]  # market moved from trail to finds
    desk = module.render(None)
    assert desk.count(chron.TRAIL_LINE) == 1
    assert desk.count("Filler:") == 1  # market in full, home as a header


def test_recent_memories_are_never_cut_to_a_header():
    module, rounds = _trail_scene()
    _home, track, market, cafe = rounds
    market.dropped = False  # still recent: shown in full, never a neighbour
    module._scores = lambda rs: [1.0 if r is track else 0.0 for r in rs]
    hits, trail = module._lookup_split()
    assert market not in trail and cafe not in trail
    desk = module.render(None)
    assert desk.count(chron.TRAIL_LINE) == 1  # only home
    assert "Filler:" in desk  # market's lines, in full


def test_keyword_search_marks_down_long_memories():
    short = chron.ChronicleRound(
        round=1, clock=None, area="a", lines=["Race number 27, look for it."]
    )
    long = chron.ChronicleRound(
        round=2,
        clock=None,
        area="b",
        lines=[
            "A race night at the market: " + "lights, noise, crowds and stalls everywhere. " * 15
        ],
    )
    filler = [
        chron.ChronicleRound(round=3 + n, clock=None, area="c", lines=[f"Quiet talk {n}."])
        for n in range(6)
    ]
    rounds = [short, long, *filler]
    scores = chron._keyword_scores(
        "What was the race number?", [r.body() for r in rounds], [r.body() for r in rounds]
    )
    assert scores[0] > scores[1] > 0
    assert all(s == 0 for s in scores[2:])


def test_qwen3_search_text_gets_the_task_line(monkeypatch):
    module = chron.ChronicleModule()
    module._rounds = [chron.ChronicleRound(round=1, clock=None, area="cafe", lines=["Hi."])]
    monkeypatch.setattr(
        "campaign_rpg_engine.llm.client.resolve_embed_model", lambda: "qwen/qwen3-embedding-8b"
    )
    text = module._embed_query()
    assert text.startswith("Instruct: ") and text.endswith("Hi.")
    monkeypatch.setattr("campaign_rpg_engine.llm.client.resolve_embed_model", lambda: "other-embed")
    assert not module._embed_query().startswith("Instruct:")


def test_card_update_rates_each_memory():
    session, explorer, pip, ottilie = _scene()
    ids = (explorer, pip, ottilie)
    _talk_rounds(session, ids, 3)
    module = _module(session, pip)
    module.settle()
    module.ensure_ready_for_turn()
    rated = [r.importance for r in module.rounds() if r.carded]
    assert rated and rated == list(range(1, len(rated) + 1))
    assert "Memory 1: " in CARD_CALLS[-1]["memories"]
    back = chron.ChronicleRound.from_dict(module.rounds()[0].to_dict())
    assert back.importance == 1


def test_card_reply_split():
    from campaign_rpg_engine.llm.chronicle_update import split_card_reply

    cards = '[{"agent_id": "a", "delta": 0, "summary": "x"}]'
    assert split_card_reply(cards, 2) == (cards, None)  # a plain array: cards only
    rows, imp = split_card_reply('{"cards": ' + cards + ', "importance": [3, 12]}', 2)
    assert json.loads(rows)[0]["agent_id"] == "a" and imp == [3, 10]
    assert split_card_reply('{"cards": ' + cards + ', "importance": [3]}', 2)[1] is None


def test_crop_hides_older_recent_memories_that_neither_fit_nor_matter(monkeypatch):
    def fake(texts):
        return [[1.0, 0.0, 0.0] if "boat" in t else [0.0, 1.0, 0.2] for t in texts]

    monkeypatch.setattr("campaign_rpg_engine.llm.client.get_embeddings", fake)
    monkeypatch.setattr(chron, "CROP_AFTER", 5)  # the numbers this scene was built for
    monkeypatch.setattr(chron, "CROP_FIT", 0.6)
    module = chron.ChronicleModule(crop=True)
    old = [
        ("The boat launch is Thursday.", 7),  # fits now and matters: stays
        ("Nice weather today.", 2),  # neither: hidden
        ("The boat needs pitch.", 3),  # fits strongly: stays even though rated low
        ("More weather talk.", 6),  # matters, but doesn't fit: hidden
    ]
    rounds = [
        chron.ChronicleRound(round=n, clock=None, area="yard", lines=[text], importance=imp)
        for n, (text, imp) in enumerate(old)
    ]
    rounds += [
        chron.ChronicleRound(round=10 + n, clock=None, area="yard", lines=[f"Chat {n}."])
        for n in range(4)
    ]
    rounds.append(
        chron.ChronicleRound(round=20, clock=None, area="yard", lines=["Is the boat ready?"])
    )
    module._rounds = rounds
    module._crop_recent()
    assert [r.dropped for r in rounds[:4]] == [False, True, False, True]
    assert all(r.judged for r in rounds[:4])
    assert not any(r.dropped or r.judged for r in rounds[4:])  # the newest 5 aren't judged
    rounds[1].dropped = False  # judged once: never looked at again
    module._crop_recent()
    assert not rounds[1].dropped


def test_crop_is_on_by_default_and_saved():
    assert chron.ChronicleModule().crop is True
    module = chron.ChronicleModule(crop=False)
    back = chron.ChronicleModule()
    back.restore_state(module.export_state())
    assert back.crop is False
    from campaign_rpg_engine.memory_modules.registry import create_module

    assert create_module("chronicle", crop="off").crop is False


def test_crop_numbers_come_from_the_settings_file(tmp_path):
    assert (chron.CROP_AFTER, chron.CROP_STRONG, chron.CROP_FIT) == (3, 1.5, 1.0)
    settings = tmp_path / "chronicle.toml"
    settings.write_text("[crop]\nafter = 4\n", encoding="utf-8")
    assert chron._load_settings(settings) == {"crop": {"after": 4}}
    assert chron._load_settings(tmp_path / "missing.toml") == {}
    settings.write_text("[crop\n", encoding="utf-8")
    assert chron._load_settings(settings) == {}  # a broken file falls back to the defaults


def test_keyword_search_reads_japanese():
    # Jan 2 2027: no spaces, so a whole sentence was one word and never matched.
    assert "宿題" in chron._words("オーウェンさんの宿題は何ページでしたか")
    scores = chron._keyword_scores(
        "宿題は何ページ？",
        [
            "今日の宿題は四十二ページです",
            "ケーキがおいしい",
            "the cafe is busy",
            "雨が降っています",
        ],
        ["今日の宿題は四十二ページです", "ケーキがおいしい"],
    )
    assert scores[0] > 0 and scores[1] == 0
    assert chron._words("Shinagawa office") == {"shinagawa", "office"}


def test_other_names_bring_up_a_card():
    # Jan 2 2027: a question in Japanese wrote Owen as オーウェン, so his card never showed.
    assert chron._names_in("オーウェン", "オーウェンさんの会社はどこ？")
    assert chron._names_in("Owen", "Owen's office") and not chron._names_in("Owen", "Owens")
    assert not chron._names_in("", "anything")
    assert chron._names_in("オーエン", "オーウェンさんの会社は？")  # one name, two spellings
    assert chron._names_in("ビクター", "ヴィクターさん") and not chron._names_in("ケンジ", "ケーキ")
    module = chron.ChronicleModule()
    module._cards = {
        "agent_owen": {
            "name": "Owen",
            "score": 1,
            "summary": "Designs trains.",
            "names": ["オーウェン", "オーエン"],
        }
    }
    module._rounds = [
        chron.ChronicleRound(
            round=1, clock=None, area="bench", lines=["A friend asks: 「オーエンさんの仕事は？」"]
        )
    ]
    assert "Designs trains." in "\n".join(module._card_blocks(set()))
    module._rounds[0].lines = ["A friend asks about the weather."]
    assert "Designs trains." not in "\n".join(module._card_blocks(set()))


def test_card_update_reads_and_keeps_other_names():
    from campaign_rpg_engine.llm.chronicle_update import build_card_update_prompt, split_names

    prompt = build_card_update_prompt(
        agent_name="Kenji",
        memories="Memory 1: ...",
        max_chars=500,
        cards=[
            {
                "agent_id": "agent_owen",
                "name": "Owen",
                "score": 0,
                "summary": "",
                "names": ["オーエン"],
            }
        ],
    )
    assert "Other names: オーエン" in prompt and '"names"' in prompt
    rows = '[{"agent_id": "agent_owen", "names": ["オーウェン", "オーウェン", 5, ""]}, {"agent_id": "x"}]'
    assert split_names(rows) == {"agent_owen": ["オーウェン"]}
    assert split_names("not json") == {}
    module = chron.ChronicleModule()
    module._cards = {
        "agent_owen": {"name": "Owen", "score": 0, "summary": "", "names": ["オーエン"]}
    }
    snapshot = type("S", (), {"extra": {"rounds": []}})()
    module._apply_cards(
        (
            [
                {
                    "agent_id": "agent_owen",
                    "name": "Owen",
                    "delta": 0,
                    "summary": "",
                    "names": ["オーウェン", "オーエン"],
                }
            ],
            None,
        ),
        snapshot,
    )
    assert module._cards["agent_owen"]["names"] == ["オーエン", "オーウェン"]


def test_nothing_happened_is_saved_with_a_turn_step():
    from campaign_rpg_engine.memory_modules.serialization import (
        deserialize_turn_step,
        serialize_turn_step,
    )
    from campaign_rpg_engine.turn_record import TurnStep

    step = TurnStep("look", "r", None, None, "That object does not exist.", nothing_happened=True)
    assert deserialize_turn_step(serialize_turn_step(step)).nothing_happened
    plain = TurnStep("look", "r", None, None, "You looked at Pip.")
    assert "nothing_happened" not in serialize_turn_step(plain)
    assert not deserialize_turn_step(serialize_turn_step(plain)).nothing_happened


# -- forgetting (Jan 2 2027) -----------------------------------------------------


def _old(made, importance=5, *, carded=True, dropped=True, area="yard", **extra):
    return chron.ChronicleRound(
        round=made,
        clock=None,
        area=area,
        lines=[f"Memory {made}."],
        dropped=dropped,
        carded=carded,
        importance=importance,
        made=made,
        **extra,
    )


def test_keep_score_matches_the_formula():
    module = chron.ChronicleModule()
    module._made = 500
    weather = _old(100, 2)  # never recalled, 400 memories ago
    big = _old(200, 8)
    detail = _old(10, 3, recalls=2, last_recalled=450)
    fresh = _old(480, 7)
    module._rounds = [weather, big, detail, fresh]
    assert module.keep_score(weather) == 2 - 4
    assert module.keep_score(big) == 8 - 3
    assert module.keep_score(detail) == 3 + 4 - 0.5  # each recall resets the clock
    assert module.keep_score(fresh) == 7 - 0.2
    assert module.keep_score(_old(500, 1, recalls=9, last_recalled=500)) == 1 + 6  # at most 3


def test_an_unrated_memory_uses_the_usual_importance():
    module = chron.ChronicleModule()
    module._made = 10
    module._rounds = [_old(1, 2), _old(2, 6), _old(3, 8), _old(10, None)]
    assert module.keep_score(module._rounds[-1]) == 6  # the median, no age yet
    module._rounds = [_old(10, None)]
    assert module.keep_score(module._rounds[0]) == chron.UNRATED_IMPORTANCE


def test_no_limit_forgets_nothing():
    module = chron.ChronicleModule()
    assert module.max_memories == 0
    module._rounds = [_old(n, 1) for n in range(1, 301)]
    module._made = 300
    module._forget()
    assert len(module._rounds) == 300


def test_only_old_carded_memories_are_forgotten_lowest_score_first():
    module = chron.ChronicleModule(max_memories=4)
    module._made = 400
    big = _old(50, 9)  # 9 - 3.5 = 5.5
    low = _old(60, 1)  # 1 - 3.4 = -2.4: goes first
    recalled = _old(70, 1, recalls=3, last_recalled=390)  # 1 + 6 - 0.1 = 6.9
    not_carded = _old(80, 1, carded=False)  # its card update hasn't run: stays
    recent = _old(90, 1, dropped=False)  # still recent: stays
    module._rounds = [big, low, recalled, not_carded, recent]
    module._forget()
    assert module._rounds == [big, recalled, not_carded, recent]
    module.max_memories = 3
    module._forget()
    assert module._rounds == [recalled, not_carded, recent]  # big (5.5) before recalled (6.9)
    module.max_memories = 1
    module._forget()
    assert module._rounds == [not_carded, recent]  # nothing else can go: it waits over the limit


def test_ties_forget_the_older_memory_first():
    module = chron.ChronicleModule(max_memories=2)
    module._made = 7
    older, newer = _old(5, 4), _old(6, 4)
    module._rounds = [older, newer, _old(7, 4, dropped=False)]
    module.keep_score = lambda memory, median=None: 1.0  # the same keep score
    module._forget()
    assert older not in module._rounds and newer in module._rounds


def test_version_1_without_cards_can_forget_uncarded_memories():
    module = chron.ChronicleModule(cards=False, max_memories=1)
    module._made = 3
    module._rounds = [_old(1, None, carded=False), _old(2, None, carded=False, dropped=False)]
    module._forget()
    assert len(module._rounds) == 1 and not module._rounds[0].dropped


def test_a_find_counts_as_a_recall_but_a_neighbour_never_does():
    module, rounds = _trail_scene()
    home, track, market, cafe = rounds
    for n, memory in enumerate(rounds, start=1):
        memory.made = n
    module._made = 4
    module._scores = lambda rs: [1.0 if r is track else 0.0 for r in rs]
    module.render(None)
    module.render(None)  # the same round, shown twice: one recall
    assert (track.recalls, track.last_recalled) == (1, 4)
    assert home.recalls == 0 and market.recalls == 0 and home.last_recalled is None
    module._made = 5
    module.render(None)
    assert (track.recalls, track.last_recalled) == (2, 5)


def test_forgetting_state_is_saved_and_old_saves_load():
    module = chron.ChronicleModule(max_memories=40)
    module._rounds = [_old(1, 3, recalls=2, last_recalled=7), _old(2, 5)]
    module._made = 9
    back = chron.ChronicleModule()
    back.restore_state(module.export_state())
    assert back.max_memories == 40 and back._made == 9
    assert (back._rounds[0].recalls, back._rounds[0].last_recalled, back._rounds[0].made) == (
        2,
        7,
        1,
    )
    old_save = module.export_state()
    del old_save["made"], old_save["max_memories"]
    for row in old_save["rounds"]:
        del row["made"]
    back.restore_state(old_save)
    assert [r.made for r in back._rounds] == [1, 2] and back._made == 2
    assert back.max_memories == chron.MAX_MEMORIES


def test_max_memories_comes_from_the_template_and_settings_file(tmp_path):
    from campaign_rpg_engine.memory_modules.registry import create_module, export_module_config

    module = create_module("chronicle", max_memories="40")
    assert module.max_memories == 40
    assert export_module_config(module)["max_memories"] == 40
    with pytest.raises(ValueError):
        chron.ChronicleModule(max_memories=-1)
    settings = tmp_path / "chronicle.toml"
    settings.write_text("[forget]\nmax_memories = 200\nage_per_point = 50\n", encoding="utf-8")
    assert chron._load_settings(settings)["forget"] == {"max_memories": 200, "age_per_point": 50}
    assert (chron.RECALL_POINTS, chron.RECALL_MAX, chron.AGE_PER_POINT) == (2, 3, 100)


def test_a_long_game_stays_under_the_limit_and_keeps_what_keeps_coming_up(monkeypatch):
    def flat(*, cards, memory_count=0, **_kw):  # every memory rated 2: only recalls differ
        rows = [
            {"agent_id": c["agent_id"], "name": c["name"], "delta": 0, "summary": "n"}
            for c in cards
        ]
        return rows, [2] * memory_count

    monkeypatch.setattr("campaign_rpg_engine.llm.chronicle_update.generate_card_updates", flat)
    session, explorer, pip, ottilie = _scene(budget=600)  # small desk: memories age out fast
    ids = (explorer, pip, ottilie)
    module = _module(session, pip)
    module.max_memories = 40
    _round(session, ids, explorer={"say": "The vault code is 4417.", "to": [pip]})
    for n in range(300):
        line = f"Chore number {n} is done, the crates are stacked."
        if n % 25 == 0:
            line = f"Is the vault code still 4417? Chore {n} is done."  # brings it back up
        _round(session, ids, explorer={"say": line, "to": [pip]})
        _desk(session, pip)  # the desk is shown every turn in a game: lookups happen here
        memories = module.rounds()
        can_go = [r for r in memories if r.dropped and r.carded and r is not module._rounds[-1]]
        assert len(memories) <= 40 or not can_go  # over only while nothing can go
        assert len(memories) <= 40 + chron.CARD_EVERY + 8  # never far over
        made = [r.made for r in module._rounds]
        assert made == sorted(made) and len(set(made)) == len(made)
    memories = module.rounds()
    assert len(memories) <= 40 + chron.CARD_EVERY
    assert "Chore number 299" in _desk(session, pip)  # the newest always stay
    assert any("The vault code is 4417." in r.body() for r in memories)  # found again: kept
    assert not any("Chore number 3 " in r.body() for r in memories)  # old filler: forgotten
    assert module._made == 301
    back = chron.ChronicleModule()
    back.restore_state(module.export_state())
    assert back.rounds() == memories and back.max_memories == 40
