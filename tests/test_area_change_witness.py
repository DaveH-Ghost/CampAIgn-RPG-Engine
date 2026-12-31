"""Who sees what when someone leaves for another area mid-turn (door, trap)."""

from __future__ import annotations

import pytest
from campaign_rpg_engine import ObjectAction, Session, register_interaction_handler
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn


def _to_room_b(session, area, agent, obj, action):
    session.transfer_agent(agent.id, "room_b", (0, 1))


def _build(kind: str):
    register_interaction_handler("test_to_room_b", _to_room_b)
    s = Session.from_default()
    for aid in [a.id for a in s.area.agents]:
        s.delete_agent(aid)
    for area_id in ("room_a", "room_b", "room_c"):
        s.create_area(area_id=area_id, description=area_id, width=5, height=3)
    if kind == "trap":
        act = ObjectAction(
            name="tip",
            range=0,
            kind="trigger",
            halt_movement=True,
            delete_after_trigger=False,
            handler_id="test_to_room_b",
            result="The floor drops you into {actor_end_area}!",
            passive_result="The floor tips under {actor}; they vanish from {actor_start_area}!",
        )
    else:
        act = ObjectAction(
            name="go",
            range=0 if kind == "step_on" else 1,
            handler_id="test_to_room_b",
            result="You go through the door into {actor_end_area}.",
            passive_result="{actor} goes through the door to {actor_end_area}.",
        )
    s.create_object(
        name="Door",
        position=(4, 1),
        area_id="room_a",
        passive_description="A door.",
        blocks_movement=False,
        actions={act.name: act},
    )
    ids = {}
    for name, area_id, pos in (
        ("Wren", "room_a", (3, 1)),
        ("Oskar", "room_a", (0, 0)),
        ("Bea", "room_b", (3, 2)),
        ("Cal", "room_c", (0, 0)),
    ):
        ids[name] = s.create_agent(
            name=name, position=pos, area_id=area_id, memory_module="recent_turns"
        ).agent.id
    for area_id in list(s.areas):
        if area_id not in ("room_a", "room_b", "room_c"):
            s.delete_area(area_id)
    s.set_active_area("room_c")  # elsewhere on purpose
    door = next(o for o in s.areas["room_a"].get_objects() if o.name == "Door")
    return s, ids, door


def _seen(s, agent_id) -> str:
    agent = s.get_agent(agent_id)
    return agent.memory.render_prompt_block(agent, s.get_area_for_agent(agent)) or ""


@pytest.mark.parametrize("kind", ["beside", "step_on", "trap"])
def test_everyone_sees_the_right_thing(kind):
    s, ids, door = _build(kind)
    if kind == "beside":
        turn = AgentCompoundTurn(reasoning="x", action="interact", target=door.id, verb="go")
    elif kind == "step_on":
        turn = AgentCompoundTurn(
            reasoning="x", move="4,1", action="interact", target=door.id, verb="go"
        )
    else:
        turn = AgentCompoundTurn(reasoning="x", move="4,1", action="none")
    assert s.run_compound_turn(turn, agent_id=ids["Wren"]).ok
    assert s.agent_area[ids["Wren"]] == "room_b"

    wren, oskar, bea, cal = (_seen(s, ids[n]) for n in ("Wren", "Oskar", "Bea", "Cal"))
    if kind == "trap":
        assert "The floor drops you into room_b!" in wren
        assert "The floor tips under Wren; they vanish from room_a!" in oskar
    else:
        assert "You go through the door into room_b." in wren
        assert "Wren goes through the door to room_b." in oskar
    assert "Wren arrives." in bea
    assert "Wren" not in cal and "floor" not in cal


def test_trap_line_comes_after_the_turn_and_the_mover_is_told():
    """A trigger fired mid-turn: onlookers get it after the mover's say/emote,
    and the mover's own turn result includes the trigger's result."""
    s, ids, door = _build("trap")
    turn = AgentCompoundTurn(
        reasoning="x",
        move="4,1",
        to=[ids["Oskar"]],
        say="Goodbye.",
        action="emote",
        verb="waved",
    )
    result = s.run_compound_turn(turn, agent_id=ids["Wren"])
    assert "The floor drops you into room_b!" in result.message
    oskar = _seen(s, ids["Oskar"])
    order = [
        oskar.index('Wren says to you: "Goodbye."'),
        oskar.index("[emote] Wren waved"),
        oskar.index("The floor tips under Wren"),
    ]
    assert order == sorted(order), oskar
    # Told once, not twice.
    assert _seen(s, ids["Wren"]).count("The floor drops you into room_b!") == 1
