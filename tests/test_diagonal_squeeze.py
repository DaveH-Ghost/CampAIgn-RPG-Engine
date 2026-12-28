"""No diagonal squeeze between two blocked corners (2.0.2)."""

from campaign_rpg_engine.actions.move import move as do_move
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area, GridBounds
from campaign_rpg_engine.memory import Memory
from campaign_rpg_engine.object import Object
from campaign_rpg_engine.occupancy import can_step, diagonal_squeeze_blocked
from campaign_rpg_engine.pathfinding import find_path


def _agent(agent_id: str, pos: tuple[int, int], *, blocks: bool = False) -> Agent:
    return Agent(
        id=agent_id,
        name=agent_id,
        personality="",
        position=pos,
        memory=Memory(),
        move_speed=30,
        blocks_movement=blocks,
    )


def _wall(obj_id: str, pos: tuple[int, int], **kwargs) -> Object:
    return Object(
        id=obj_id,
        name="Iron bars",
        description="",
        position=pos,
        blocks_movement=True,
        **kwargs,
    )


def _two_tall_cage() -> tuple[Area, Agent]:
    """The old manual cage: bars 2 tall at x=7, door at 8,2, bars at 9,2."""
    area = Area(bounds=GridBounds.square(10))
    captive = _agent("agent_captive", (9, 1))
    area.add_agent(captive)
    area.add_object(_wall("obj_bars_left", (7, 0), height=2))
    area.add_object(_wall("obj_cage_door", (8, 2)))
    area.add_object(_wall("obj_bars_right", (9, 2)))
    return area, captive


def test_captive_cannot_slip_out_through_the_cage_corner():
    area, captive = _two_tall_cage()

    assert diagonal_squeeze_blocked(area, (8, 1), (7, 2), captive.id)
    assert not can_step(area, (8, 1), (7, 2), captive.id)
    assert find_path(captive.position, (0, 9), area, captive.id) == []


def test_move_out_of_the_cage_goes_nowhere():
    area, captive = _two_tall_cage()

    do_move(captive, area, "0,9")

    assert captive.position in {(8, 0), (9, 0), (8, 1), (9, 1)}


def test_corner_of_a_single_wall_can_still_be_cut():
    area = Area(bounds=GridBounds.square(5))
    mover = _agent("agent_mover", (1, 1))
    area.add_agent(mover)
    area.add_object(_wall("obj_wall", (2, 1)))

    assert can_step(area, (1, 1), (2, 2), mover.id)
    assert find_path((1, 1), (2, 2), area, mover.id) == [(1, 1), (2, 2)]


def test_people_never_close_a_corner():
    area = Area(bounds=GridBounds.square(5))
    mover = _agent("agent_mover", (1, 1))
    area.add_agent(mover)
    area.add_agent(_agent("agent_guard_a", (2, 1), blocks=True))
    area.add_agent(_agent("agent_guard_b", (1, 2), blocks=True))

    assert can_step(area, (1, 1), (2, 2), mover.id)
    assert find_path((1, 1), (2, 2), area, mover.id) == [(1, 1), (2, 2)]


def test_wall_with_a_person_beside_it_does_not_close_the_corner():
    area = Area(bounds=GridBounds.square(5))
    mover = _agent("agent_mover", (1, 1))
    area.add_agent(mover)
    area.add_object(_wall("obj_wall", (2, 1)))
    area.add_agent(_agent("agent_guard", (1, 2), blocks=True))

    assert can_step(area, (1, 1), (2, 2), mover.id)


def test_movement_exception_on_the_bars_opens_the_corner_for_that_mover():
    area, captive = _two_tall_cage()
    door = area.get_object_by_id("obj_cage_door")
    assert door is not None
    door.movement_exceptions.append(captive.id)

    assert not diagonal_squeeze_blocked(area, (8, 1), (7, 2), captive.id)


def test_path_around_a_diagonal_crack_goes_the_long_way():
    area = Area(bounds=GridBounds.square(5))
    mover = _agent("agent_mover", (1, 1))
    area.add_agent(mover)
    area.add_object(_wall("obj_wall_a", (2, 1)))
    area.add_object(_wall("obj_wall_b", (1, 2)))

    path = find_path((1, 1), (2, 2), area, mover.id)

    assert path
    assert path[1] != (2, 2)
    for a, b in zip(path, path[1:], strict=False):
        assert not diagonal_squeeze_blocked(area, a, b, mover.id)
