"""Targets written as names work like ids (Dave, Jan 1)."""

from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session
from campaign_rpg_engine.target_names import resolve_target_names


def _scene():
    area = create_initial_area()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3')
    session = Session(area, active_agent_id=area.get_agent().id)
    return session, area


def _turn(**fields) -> AgentCompoundTurn:
    return AgentCompoundTurn(**{"reasoning": "r", "action": "none", **fields})


def test_interact_and_look_accept_names():
    session, area = _scene()
    explorer = area.get_agent()
    turn = _turn(action="interact", target="ceramic ball", verb="kick", look="Wooden Sign")
    resolved = resolve_target_names(area, turn)
    assert (resolved.target, resolved.look) == ("obj_ball_01", "obj_sign_01")
    result = session.run_compound_turn(turn, agent_id=explorer.id)
    assert result.ok and "kick" in result.message.lower()


def test_listen_accepts_a_name_and_ids_are_left_alone():
    _, area = _scene()
    pip = area.get_agent_by_name("Pip")
    assert resolve_target_names(area, _turn(action="listen", target="pip")).target == pip.id
    assert resolve_target_names(area, _turn(action="listen", target=pip.id)).target == pip.id
    # Unknown names stay as written, so the usual error explains it.
    assert resolve_target_names(area, _turn(action="listen", target="Nobody")).target == "Nobody"


def test_same_name_takes_the_first():
    _, area = _scene()
    create_agent_from_args(area, 'name "Pip" pdesc "B." desc "B." personality "x" at 4,4')
    first = next(a for a in area.agents if a.name == "Pip")
    assert resolve_target_names(area, _turn(action="listen", target="Pip")).target == first.id


def test_plugin_resolvers_get_unmatched_targets():
    from campaign_rpg_engine import target_names

    session, area = _scene()
    explorer = area.get_agent()

    def resolver(sess, agent, ar, turn):
        return "obj_ball_01" if turn.target == "my ball" else None

    target_names.register_target_resolver(resolver)
    try:
        turn = _turn(action="interact", target="my ball", verb="kick")
        out = target_names.resolve_target_names(area, turn, session=session, agent=explorer)
        assert out.target == "obj_ball_01"
    finally:
        target_names._RESOLVERS.remove(resolver)
