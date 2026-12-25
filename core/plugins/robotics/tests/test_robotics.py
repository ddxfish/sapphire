# core/plugins/robotics/tests/test_robotics.py - the parts of Robotics that run inside Sapphire: what she calls a
# place, her drive actions' own reading of their values, the gestures as data, the panorama's sheet.
# No robot, no navigator, no ROS: a Robot object with its state filled in by hand, and fleet.do_move caught.
# The navigator's own programs (nav/bridge.py, mapper.py, explore.py) run in the plugin's environment and are
# not imported here.
import base64
import io
import math

import pytest
from PIL import Image

from plugins.robotics import drive, fleet
from plugins.robotics.nav import moves

PLACES = ["Back Door", "Kitchen Middle", "Laundry Room", "Living Room Middle", "Front Window", "Front Door",
          "Server Room", "Bedroom Center", "Hallway End", "House Middle"]
DEVICE = {"id": "rover", "label": "Rover"}


@pytest.fixture
def robot(monkeypatch):
    r = fleet.Robot("rover", 8767)
    r.label, r.on, r.spec = "Rover", True, {"wheel_span": 0.2, "battery_cells": 3}
    r.s.update(up=True, car=True, placed=True, nav2=True, pose=[0.0, 0.0, 0.0], north=0.0, batt=11800,
               pins=[[1000.0 * k, 0.0, None, name] for k, name in enumerate(PLACES)])
    monkeypatch.setattr(fleet, "find", lambda name="": r)
    monkeypatch.setattr(fleet, "learn_key", lambda *a: None)
    return r


@pytest.fixture
def asked(robot, monkeypatch):
    """Every small move her actions ask for, in order: (the word for it, what was asked)."""
    seen = []
    monkeypatch.setattr(fleet, "do_move", lambda r, what, **m: seen.append((what, m)))
    return seen


# ---- what she calls a place
@pytest.mark.parametrize("said, place", [
    ("Kitchen Middle", "Kitchen Middle"), ("KITCHEN  middle", "Kitchen Middle"),
    ("middle of the living room", "Living Room Middle"), ("middle of the bedroom", "Bedroom Center"),
    ("the bedroom", "Bedroom Center"), ("bedroom centre", "Bedroom Center"), ("living room", "Living Room Middle"),
    ("the kitchen", "Kitchen Middle"), ("hall", "Hallway End"), ("end of the hallway", "Hallway End"),
    ("middle of the server room", "Server Room"), ("the window", "Front Window"), ("laundry", "Laundry Room"),
    ("middle of the house", "House Middle"),
])
def test_a_place_is_found_by_what_she_calls_it(robot, said, place):
    assert fleet.pin(robot, said)[3] == place


@pytest.mark.parametrize("said, could", [
    ("the door", ["Back Door", "Front Door"]), ("front", ["Front Window", "Front Door"]),
    ("middle", ["Kitchen Middle", "Living Room Middle", "Bedroom Center", "House Middle"]),
    ("the room", ["Laundry Room", "Living Room Middle", "Server Room"]),
])
def test_a_name_that_fits_two_places_is_nobodys(robot, said, could):
    found, names = fleet.match(robot, said)
    assert found is None and names == could
    words = fleet.no_place(robot, said)
    assert "say which" in words and "Nothing was sent" in words and all(f"'{c}'" in words for c in could)


def test_a_name_that_fits_nothing_says_so_with_the_places(robot):
    assert fleet.pin(robot, "garage") is None and fleet.pin(robot, "") is None
    words = fleet.no_place(robot, "garage")
    assert "knows no place 'garage'" in words and "nothing was sent" in words and "Kitchen Middle" in words


# ---- go
def test_go_to_an_unknown_place_is_refused_at_once_and_nothing_is_started(robot, monkeypatch):
    spawned = []
    monkeypatch.setattr(drive, "_agents", lambda: type("A", (), {"spawn": lambda self, *a, **k: spawned.append((a, k)) or {"name": "Errand"}})())
    monkeypatch.setattr(drive, "_chat", lambda: "kitchen")
    told, ok = drive.run(DEVICE, "drive", "go", "the garage", {}, {}, None)
    assert not ok and "knows no place" in told and not spawned
    told, ok = drive.run(DEVICE, "drive", "go", "the door", {}, {}, None)
    assert not ok and "say which" in told and not spawned


def test_go_carries_the_places_own_name_and_the_facing(robot, monkeypatch):
    spawned = []
    monkeypatch.setattr(drive, "_agents", lambda: type("A", (), {"spawn": lambda self, *a, **k: spawned.append((a, k)) or {"name": "Errand"}})())
    monkeypatch.setattr(drive, "_chat", lambda: "kitchen")
    told, ok = drive.run(DEVICE, "drive", "go", "middle of the bedroom, facing south", {}, {}, None)
    assert ok and "'Bedroom Center', facing south" in told and "agent Errand reports in this chat" in told
    (kind, mission), kw = spawned[0]
    assert kind == "robot_errand" and kw["chat"] == "kitchen"
    assert kw["options"] == {"robot": "rover", "place": "Bedroom Center", "face": "south"}


# ---- where it stands
@pytest.mark.parametrize("value, degrees", [("right 90", -90), ("left", 90), ("left 45 degrees", 45), ("around", 180),
                                            ("90 right", -90), ("right 30°", -30)])
def test_turn_reads_a_side_and_degrees(asked, robot, value, degrees):
    told, ok = drive.run(DEVICE, "drive", "turn", value, {}, {}, None)
    assert ok and asked == [("turn", {"turn": degrees})] and "Rover turned" in told


@pytest.mark.parametrize("value", ["", "90", "sideways", "left 0", "right 720"])
def test_a_turn_it_cannot_read_moves_nothing(asked, robot, value):
    told, ok = drive.run(DEVICE, "drive", "turn", value, {}, {}, None)
    assert not ok and not asked


def test_face_turns_to_a_compass_heading_on_its_map(asked, robot):
    robot.s["north"] = 1.0                           # the map's north is 1 rad to the left of its x axis
    told, ok = drive.run(DEVICE, "drive", "face", "east", {}, {}, None)
    assert ok and asked[0][0] == "turn" and asked[0][1]["face"] == pytest.approx(1.0 - math.pi / 2)
    robot.s["north"] = None
    told, ok = drive.run(DEVICE, "drive", "face", "east", {}, {}, None)
    assert not ok and "no compass yet" in told and len(asked) == 1


def test_gestures_are_listed_done_by_name_and_an_unknown_one_moves_nothing(asked, robot):
    told, ok = drive.run(DEVICE, "drive", "gesture", "", {}, {}, None)
    assert ok and all(f"  {name}: " in told for name in moves.MOVES)
    told, ok = drive.run(DEVICE, "drive", "gesture", "Wag", {}, {}, None)
    assert ok and asked == [("wag", {"name": "wag"})] and "did its wag" in told
    told, ok = drive.run(DEVICE, "drive", "gesture", "moonwalk", {}, {}, None)
    assert not ok and "no gesture 'moonwalk'" in told and len(asked) == 1


def test_a_move_that_did_not_happen_is_an_answer_not_a_success(robot, monkeypatch):
    def refuse(r, what, **m):
        raise fleet.Problem("Rover did not turn: there is not the room here.")
    monkeypatch.setattr(fleet, "do_move", refuse)
    assert drive.run(DEVICE, "drive", "turn", "left", {}, {}, None) == ("Rover did not turn: there is not the room here.", False)


def test_a_body_that_cannot_slide_is_not_offered_the_moves_that_slide(robot):
    robot.spec = {}
    offered = fleet.gestures(robot)
    assert offered and not any(moves.MOVES[name].get("sideways") for name in offered)


def test_what_she_is_offered(robot):
    acts = drive.describe(DEVICE, {})["drive"]["actions"]
    assert {"places", "go", "where", "face", "turn", "gesture", "panorama", "stop"} <= set(acts)
    assert all(acts[a].get("owner") for a in ("free", "on", "off"))           # a stopped robot is freed by a person


# ---- the gestures as data
def test_every_gesture_is_small_and_made_of_steps_the_bridge_plays():
    for name, m in moves.MOVES.items():
        assert m["says"] and 0 <= m["room"] <= 0.2, name
        assert name == name.lower().strip() and m["steps"], name
        for step in m["steps"]:
            if step[0] == "turn":
                assert 0 < abs(step[1]) <= 180 and 0 < (step[2] if len(step) > 2 else 45) <= 60, (name, step)
                pivot = step[3] if len(step) > 3 else 0
                assert pivot in (-1, 0, 1) and (not pivot or m.get("sideways")), (name, step)
            elif step[0] == "slide":
                assert abs(step[1]) <= 0.2 and abs(step[2]) <= 0.2 and 0 < step[3] <= 1.5, (name, step)
                assert abs(step[1]) * step[3] <= 0.1 and abs(step[2]) * step[3] <= 0.16, (name, step)   # centimetres, never more
                assert not step[2] or m.get("sideways"), (name, step)
            else:
                assert step[0] == "wait" and 0 < step[1] <= 2, (name, step)
        back = sum(s[1] * s[3] for s in m["steps"] if s[0] == "slide")
        side = sum(s[2] * s[3] for s in m["steps"] if s[0] == "slide")
        assert abs(back) < 0.02 and abs(side) < 0.02, f"{name} does not end where it began"


# ---- small things
def test_charge_from_a_packs_voltage():
    assert fleet.charge(12600) == 100 and fleet.charge(9900) == 0 and 35 <= fleet.charge(11400) <= 45


def test_compass_words_and_headings_agree(robot):
    for word, bearing in (("north", 0), ("east", 90), ("south", 180), ("west", 270)):
        assert fleet.heading_word(robot, fleet.facing(robot, word)) == word
        assert fleet.heading_word(robot, fleet.facing(robot, str(bearing))) == word
    with pytest.raises(fleet.Problem):
        fleet.facing(robot, "upwards")


def test_the_panoramas_sheet_is_one_picture_of_six():
    views = [(f"view {k}", Image.new("RGB", (640, 480), (30 * k, 80, 160))) for k in range(6)]
    sheet = Image.open(io.BytesIO(drive._sheet(views)))
    assert sheet.format == "JPEG" and sheet.size == (1536, 828)
    assert len(base64.b64encode(drive._sheet(views))) < 2_000_000
