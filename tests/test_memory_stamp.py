"""Memory modules are told the round, game time and area (Chronicle, Jan 1 2027)."""

from __future__ import annotations

from campaign_rpg_engine.area import create_initial_area
from campaign_rpg_engine.area_edit import create_agent_from_args
from campaign_rpg_engine.llm.schemas import AgentCompoundTurn
from campaign_rpg_engine.session import Session


class _Spy:
    module_id = "spy"
    total_turns = 0
    stored_turns: list = []

    def __init__(self):
        self.turns, self.seen = [], []

    def record_turn(self, record, ctx):
        self.turns.append(ctx)

    def record_observation(self, event, ctx):
        self.seen.append(ctx)

    def render(self, ctx):
        return ""

    def export_state(self):
        return {}

    def restore_state(self, data):
        pass


def test_turns_and_observations_carry_round_time_and_area():
    area = create_initial_area()
    explorer = area.get_agent()
    create_agent_from_args(area, 'name "Pip" pdesc "A boy." desc "A boy." personality "x" at 0,3')
    pip = area.get_agent_by_name("Pip")
    session = Session(area, active_agent_id=explorer.id)
    spy_e, spy_p = _Spy(), _Spy()
    explorer.memory._module, pip.memory._module = spy_e, spy_p
    session.set_world_clock(enabled=True, day=2, hour=9)
    turn = AgentCompoundTurn(reasoning="r", action="none", say="Hi.", to=[pip.id])
    session.run_compound_turn(turn, agent_id=explorer.id)
    own, heard = spy_e.turns[-1], spy_p.seen[-1]
    area_id = session.agent_area[explorer.id]
    assert own.stamp.clock_seconds == heard.stamp.clock_seconds == (24 + 9) * 3600
    assert own.stamp.round == heard.stamp.round == session.world_clock.round
    assert own.area_id == heard.area_id == area_id
    session.emit_area_event("Rain starts.")
    assert spy_p.seen[-1].stamp.clock_seconds == (24 + 9) * 3600
    assert spy_p.seen[-1].area_id == area_id
    session.set_world_clock(enabled=False)
    session.run_compound_turn(turn, agent_id=explorer.id)
    assert spy_e.turns[-1].stamp.clock_seconds is None
