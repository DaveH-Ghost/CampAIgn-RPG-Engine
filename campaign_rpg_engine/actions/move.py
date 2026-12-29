"""

move.py



Coordinate and entity-id move for V0.2 / V0.4.0a–b.



V0.4.0a: ``move_target`` may be ``x,y`` or ``agent_*`` / ``obj_*``.

V0.4.0b: when ``agent.move_speed`` is set, walk up to N steps (5e pathing).

"""

from __future__ import annotations

from campaign_rpg_engine.action_outcome import ActionOutcome
from campaign_rpg_engine.agent import Agent
from campaign_rpg_engine.area import Area
from campaign_rpg_engine.coordinates import format_coordinate
from campaign_rpg_engine.move_target import (
    MoveTargetError,
    entity_goal_blocks_movement,
    format_already_at_message,
    format_move_arrival_message,
    format_move_arrival_passive,
    format_move_towards_message,
    format_move_towards_passive,
    format_unreachable_message,
    resolve_move_target,
)
from campaign_rpg_engine.occupancy import (
    find_blocker_between,
    footprint_tiles_for_entity,
    is_tile_enterable,
    resolve_standable_goal,
)
from campaign_rpg_engine.pathfinding import find_path, walk_with_pathfinding


def move(
    agent: Agent,
    area: Area,
    target: str,
    *,
    session=None,
    trigger_fired=None,
) -> ActionOutcome:
    """Move the agent toward a coordinate or entity-id target tile."""

    try:
        resolved = resolve_move_target(area, target)

    except MoveTargetError as exc:
        return ActionOutcome(
            result=f"This action wasn't recognized, {exc}",
        )

    goal = resolved.position

    goal_label = format_coordinate(*goal)

    goal_blocks = entity_goal_blocks_movement(area, resolved, agent.id)

    if resolved.entity_id:
        tiles = footprint_tiles_for_entity(area, resolved.entity_id)
        ignore_tiles = tiles if tiles else None
    else:
        ignore_tiles = None

    if not area.is_valid_position(goal):
        return ActionOutcome(
            result=(
                "This action wasn't recognized, ERR:INVALID_COORDINATES, "
                f"{goal_label} is outside the room."
            ),
        )

    standable_goal = resolve_standable_goal(area, goal, agent.id, from_pos=agent.position)

    if standable_goal is None:
        blocker = find_blocker_between(
            area,
            agent.position,
            goal,
            agent.id,
            ignore_tiles=ignore_tiles,
        )

        return ActionOutcome(
            result=format_unreachable_message(resolved, goal_label, blocker),
        )

    if agent.position == standable_goal:
        return ActionOutcome(
            result=format_already_at_message(
                resolved,
                agent.position,
                standable_goal,
                goal_blocks_movement=goal_blocks,
            ),
        )

    if agent.move_speed is None:
        if not is_tile_enterable(area, standable_goal, agent.id):
            blocker = find_blocker_between(
                area,
                agent.position,
                goal,
                agent.id,
                ignore_tiles=ignore_tiles,
            )

            return ActionOutcome(
                result=format_unreachable_message(resolved, goal_label, blocker),
            )

        path = find_path(agent.position, standable_goal, area, agent.id)
        if not path:
            # The tile is free but walled off (a locked cage): unlimited speed
            # arrives instantly, it does not pass through walls.
            blocker = find_blocker_between(
                area,
                agent.position,
                goal,
                agent.id,
                ignore_tiles=ignore_tiles,
            )
            return ActionOutcome(
                result=format_unreachable_message(resolved, goal_label, blocker),
            )
        if session is not None and trigger_fired is not None and len(path) > 1:
            from campaign_rpg_engine.triggers import advance_agent_along_path

            advance_agent_along_path(
                agent,
                area,
                path,
                session=session,
                trigger_fired=trigger_fired,
            )
        else:
            agent.position = standable_goal
            if session is not None and trigger_fired is not None:
                from campaign_rpg_engine.triggers import evaluate_triggers_at_position

                evaluate_triggers_at_position(session, agent, area, trigger_fired)

        if _left_area(agent, area):
            return _arrived_elsewhere(agent, resolved, standable_goal, goal_blocks)
        if agent.position != standable_goal:
            # A trigger stopped or moved them on the way (a trap, ice): say where
            # they really are, not where they meant to go.
            return ActionOutcome(
                result=format_move_towards_message(resolved, agent.position, area=area),
                passive_result=format_move_towards_passive(
                    agent.name, resolved, agent.position, area=area
                ),
            )

        return ActionOutcome(
            result=format_move_arrival_message(
                resolved,
                agent.position,
                goal_blocks_movement=goal_blocks,
            ),
            passive_result=format_move_arrival_passive(
                agent.name,
                resolved,
                agent.position,
                goal_blocks_movement=goal_blocks,
            ),
        )

    if not find_path(agent.position, standable_goal, area, agent.id):
        blocker = find_blocker_between(
            area,
            agent.position,
            goal,
            agent.id,
            ignore_tiles=ignore_tiles,
        )

        return ActionOutcome(
            result=format_unreachable_message(resolved, goal_label, blocker),
        )

    final_pos, reached, path = walk_with_pathfinding(
        agent.position, standable_goal, agent.move_speed, area, agent.id
    )

    if session is not None and trigger_fired is not None:
        from campaign_rpg_engine.triggers import advance_agent_along_path

        final_pos, halted = advance_agent_along_path(
            agent,
            area,
            path,
            session=session,
            trigger_fired=trigger_fired,
        )
        if halted:
            reached = False
        if _left_area(agent, area):
            return _arrived_elsewhere(agent, resolved, standable_goal, goal_blocks)
    else:
        agent.position = final_pos

    if not area.is_valid_position(final_pos):
        return ActionOutcome(
            result=(
                "This action wasn't recognized, ERR:INVALID_COORDINATES, "
                f"{format_coordinate(*final_pos)} is outside the room."
            ),
        )

    if reached:
        return ActionOutcome(
            result=format_move_arrival_message(
                resolved,
                agent.position,
                goal_blocks_movement=goal_blocks,
            ),
            passive_result=format_move_arrival_passive(
                agent.name,
                resolved,
                agent.position,
                goal_blocks_movement=goal_blocks,
            ),
        )

    no_path_remaining = not find_path(final_pos, standable_goal, area, agent.id)

    blocker = (
        find_blocker_between(
            area,
            final_pos,
            goal,
            agent.id,
            ignore_tiles=ignore_tiles,
        )
        if no_path_remaining and resolved.entity_id
        else None
    )

    return ActionOutcome(
        result=format_move_towards_message(
            resolved,
            final_pos,
            blocker_name=blocker,
            area=area,
        ),
        passive_result=format_move_towards_passive(
            agent.name,
            resolved,
            final_pos,
            area=area,
        ),
    )


def _left_area(agent: Agent, area: Area) -> bool:
    """True when a trigger on the way (a door, a pit) took the mover to another area."""
    return all(other is not agent for other in area.agents)


def _arrived_elsewhere(agent, resolved, goal, goal_blocks) -> ActionOutcome:
    """They reached the tile that sent them on; their new spot is in another area,
    so report the tile they stepped onto, not a position in the old room."""
    return ActionOutcome(
        result=format_move_arrival_message(resolved, goal, goal_blocks_movement=goal_blocks),
        passive_result=format_move_arrival_passive(
            agent.name, resolved, goal, goal_blocks_movement=goal_blocks
        ),
    )


def simulate_move_final_position(
    agent: Agent,
    area: Area,
    target: str,
) -> tuple[int, int] | None:
    """
    Predict where *agent* would end after ``move(target)``, without mutating state.

    Returns ``None`` when the move cannot begin (bad target, unreachable standable).
    """
    try:
        resolved = resolve_move_target(area, target)
    except MoveTargetError:
        return None

    goal = resolved.position
    if not area.is_valid_position(goal):
        return None

    standable_goal = resolve_standable_goal(area, goal, agent.id, from_pos=agent.position)
    if standable_goal is None:
        return None
    if agent.position == standable_goal:
        return agent.position

    if agent.move_speed is None:
        if not is_tile_enterable(area, standable_goal, agent.id):
            return None
        if not find_path(agent.position, standable_goal, area, agent.id):
            return None
        return standable_goal

    if not find_path(agent.position, standable_goal, area, agent.id):
        return None
    final_pos, _reached, _path = walk_with_pathfinding(
        agent.position,
        standable_goal,
        agent.move_speed,
        area,
        agent.id,
    )
    return final_pos
