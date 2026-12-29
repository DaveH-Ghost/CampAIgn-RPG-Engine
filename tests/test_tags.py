"""GM tags on areas, objects and agents (used by memory lookups)."""

from __future__ import annotations

from campaign_rpg_engine import Session
from campaign_rpg_engine.edit.field_appliers import parse_tags


def test_parse_tags_trims_lowers_and_drops_repeats():
    assert parse_tags(" Table, cup ,TABLE,, テーブル ") == ["table", "cup", "テーブル"]
    assert parse_tags(["Room", "room", " Kitchen "]) == ["room", "kitchen"]
    assert parse_tags("") == []


def test_tags_on_create_edit_and_save_load():
    s = Session.from_default()
    assert s.create_area(area_id="cafe", width=5, height=5, tags=["Room", "cafe"]).ok
    obj = s.create_object(name="Table 1", position=(1, 1), area_id="cafe", tags=["table"]).object
    agent = s.create_agent(name="Mika", position=(2, 2), area_id="cafe", tags=["Maid"]).agent
    assert s.areas["cafe"].tags == ["room", "cafe"]
    assert obj.tags == ["table"]
    assert agent.tags == ["maid"]

    assert s.edit_object(obj.id, tags=["table", "window seat"]).ok
    assert s.edit_agent(agent.id, tags=[]).ok
    assert s.edit_area("cafe", tags=["room"]).ok
    assert obj.tags == ["table", "window seat"]
    assert agent.tags == []

    loaded = Session.from_snapshot(s.to_save_dict())
    area = loaded.areas["cafe"]
    assert area.tags == ["room"]
    assert next(o for o in area.get_objects() if o.name == "Table 1").tags == [
        "table",
        "window seat",
    ]
    assert loaded.get_agent("Mika").tags == []


def test_old_saves_without_tags_still_load():
    s = Session.from_default()
    data = s.to_save_dict()
    for area in data["areas"].values():
        area.pop("tags", None)
        for obj in area.get("objects", []):
            obj.pop("tags", None)
    for agent in data.get("agents", []):
        agent.pop("tags", None)
    loaded = Session.from_snapshot(data)
    assert all(a.tags == [] for a in loaded.areas.values())


def test_tags_from_commands():
    s = Session.from_default()
    from campaign_rpg_engine.edit.area_edit import create_area_from_args, edit_area_from_args

    assert create_area_from_args(s, 'id hall tags "Room, hall" width 4 height 3').ok
    assert s.areas["hall"].tags == ["room", "hall"]
    assert edit_area_from_args(s, 'hall tags "corridor"').ok
    assert s.areas["hall"].tags == ["corridor"]
