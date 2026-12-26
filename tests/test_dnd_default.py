"""New sessions default to D&D style: relative bearings with 5 ft per tile."""

from campaign_rpg_engine.session import Session
from campaign_rpg_engine.session_persistence import (
    build_save_snapshot,
    load_session_from_snapshot,
)


def _vision(session: Session) -> str:
    prompt = session.build_prompt()
    return prompt[prompt.index("Passive Vision:") :]


def test_fresh_session_defaults_to_relative_ft5():
    session = Session.from_default()
    assert session.coordinate_mode == "relative"
    assert session.vision_units == "ft"
    assert session.vision_units_per_tile == 5


def test_fresh_session_vision_uses_bearings_and_feet():
    session = Session.from_default()
    prompt = session.build_prompt()
    vision = _vision(session)
    # Explorer at (1, 1); sign at (2, 4) is south, 3 tiles = 15 ft.
    assert "Wooden Sign (obj_sign_01), South of you, 15 ft away" in vision
    assert "You are at" not in vision
    assert "(2, 4)" not in vision
    assert "Each tile is 5 ft." in prompt
    assert "northwest" not in prompt


def test_fresh_session_can_switch_back_to_full_coordinates():
    session = Session.from_default()
    assert session.set_coordinate_mode("full") is None
    session.set_vision_units("", None)
    vision = _vision(session)
    assert "You are at (1, 1)." in vision
    assert "Wooden Sign (obj_sign_01), (2, 4)" in vision
    assert "ft away" not in vision


def test_new_default_round_trip_in_save():
    session = Session.from_default()
    restored = load_session_from_snapshot(build_save_snapshot(session))
    assert restored.coordinate_mode == "relative"
    assert restored.vision_units == "ft"
    assert restored.vision_units_per_tile == 5
    assert restored.build_prompt() == session.build_prompt()


def test_saved_full_mode_loads_as_full():
    session = Session.from_default()
    session.set_coordinate_mode("full")
    session.set_vision_units("", None)
    restored = load_session_from_snapshot(build_save_snapshot(session))
    assert restored.coordinate_mode == "full"
    assert restored.vision_units == ""
    assert restored.vision_units_per_tile is None
    assert "You are at (1, 1)." in _vision(restored)


def test_old_save_without_mode_or_units_keeps_legacy_behavior():
    data = build_save_snapshot(Session.from_default())
    for key in ("coordinate_mode", "vision_units", "vision_units_per_tile"):
        data.pop(key, None)
    restored = load_session_from_snapshot(data)
    assert restored.coordinate_mode == "full"
    assert restored.vision_units == ""
    assert restored.vision_units_per_tile is None
    vision = _vision(restored)
    assert "You are at (1, 1)." in vision
    assert "Wooden Sign (obj_sign_01), (2, 4)" in vision


def test_old_save_relative_without_units_keeps_saved_units():
    session = Session.from_default()
    session.set_vision_units("", None)
    data = build_save_snapshot(session)
    assert data["coordinate_mode"] == "relative"
    restored = load_session_from_snapshot(data)
    assert restored.coordinate_mode == "relative"
    assert restored.vision_units == ""
    assert restored.vision_units_per_tile is None
