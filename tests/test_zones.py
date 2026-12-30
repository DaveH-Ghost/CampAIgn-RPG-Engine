"""Zones: which tagged places people were in, handed to memory modules as a hook
(MemoryRecordContext.zones, MemoryObserveContext.zones / actor_zones / nearby_tags)."""

from __future__ import annotations

from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.zones import zones_at


def _cafe():
    s = Session.from_default()
    for aid in [a.id for a in s.area.agents]:
        s.delete_agent(aid)
    s.create_area(area_id="cafe", width=6, height=4)
    for area_id in list(s.areas):
        if area_id != "cafe":
            s.delete_area(area_id)
    # Table 1's zone covers its two chairs (1,1) and (2,1); a plain rug has no tags.
    table = s.create_object(
        name="Table 1",
        position=(1, 1),
        area_id="cafe",
        width=2,
        height=1,
        blocks_movement=False,
        tags=["table"],
    ).object
    s.create_object(name="Rug", position=(4, 2), area_id="cafe", blocks_movement=False)
    mika = s.create_agent(name="Mika", position=(0, 3), area_id="cafe").agent
    anne = s.create_agent(name="Anne", position=(5, 3), area_id="cafe").agent
    return s, table, mika, anne


def _record_contexts(agent) -> list[tuple[str, object]]:
    """Wrap the agent's memory module so every context it gets is kept."""
    module = agent.memory._module
    seen: list[tuple[str, object]] = []
    turn, observe = module.record_turn, module.record_observation

    def record_turn(record, ctx):
        seen.append(("own", ctx))
        return turn(record, ctx)

    def record_observation(event, ctx):
        seen.append(("saw", ctx))
        return observe(event, ctx)

    module.record_turn, module.record_observation = record_turn, record_observation
    return seen


def test_zones_at_area_and_tagged_objects_only():
    s, table, _mika, _anne = _cafe()
    area = s.areas["cafe"]
    assert zones_at(area, (2, 1), "cafe") == ("area:cafe", f"object:{table.id}")
    assert zones_at(area, (4, 2), "cafe") == ("area:cafe",)  # rug: no tags
    assert zones_at(area, (2, 1)) == (f"object:{table.id}",)  # area id unknown


def test_memory_modules_are_told_who_was_where():
    s, table, mika, anne = _cafe()
    at_table = f"object:{table.id}"
    seen = _record_contexts(mika)
    # Anne sits at Table 1 and orders; Mika watches from the counter.
    turn = AgentCompoundTurn(reasoning="x", move="2,1", action="none", say="An espresso, please.")
    assert s.run_compound_turn(turn, agent_id=anne.id).ok
    watched = [ctx for kind, ctx in seen if kind == "saw"]
    assert watched and all(ctx.zones == ("area:cafe",) for ctx in watched)
    assert watched[-1].actor_zones == ("area:cafe", at_table)
    assert "table" in watched[-1].nearby_tags

    # Mika walks over to the table herself.
    turn = AgentCompoundTurn(reasoning="x", move="1,1", action="none", say="Coming up!")
    assert s.run_compound_turn(turn, agent_id=mika.id).ok
    kind, own = seen[-1]
    assert kind == "own" and own.zones == ("area:cafe", at_table)

    # GM narration: Mika's zones at that moment, no actor zones.
    assert s.emit_area_event("The espresso machine hisses.").ok
    kind, event = seen[-1]
    assert kind == "saw" and event.zones == ("area:cafe", at_table) and event.actor_zones == ()


def test_memory_modules_that_keep_names_hear_about_a_rename():
    s, _table, mika, anne = _cafe()
    heard = []
    mika.memory._module.note_agent_renamed = lambda agent_id, name: heard.append((agent_id, name))
    assert s.edit_agent(anne.id, name="Annie").ok
    assert heard == [(anne.id, "Annie")]


def test_an_area_zone_carries_what_the_room_looks_like():
    """Memory can keep what a place looked like: the room text is only in the
    prompt while you're there (Dec 29 2026)."""
    import copy
    import pickle

    from campaign_rpg_engine.area import Area
    from campaign_rpg_engine.zones import Zone, zones_at

    area = Area(area_description="A small room with four crates.")
    zone = zones_at(area, (0, 0), "crate_room")[0]
    assert zone == "area:crate_room" and zone.description == "A small room with four crates."
    for kept in (copy.deepcopy(zone), pickle.loads(pickle.dumps(zone))):
        assert kept.description == zone.description
    assert Zone("object:t1", "Table 1").description == ""
