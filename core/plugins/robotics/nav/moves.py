"""A body's small movements where it stands: its gestures. Pure words and numbers; bridge.py plays them.

A move is a few STEPS, played one after another:
  ("turn", degrees[, deg_per_s[, pivot]])   by its gyro; + is to its left. pivot 0 turns it about its centre. pivot 1 turns it
                                            about its FRONT wheels (they stand still and its tail swings), pivot -1 about its
                                            rear wheels (its nose swings): both need a body that can slide sideways.
  ("slide", forward m/s, left m/s, seconds) a short push with no eyes on where it ends: centimetres, never more
  ("wait", seconds)
When the steps are done it turns back to the heading it began at.

Gentle on the motors (floor, 2026-12-25): a swing at 60 degrees a second about one axle runs the other axle's
wheels at their limit and throws them into reverse; 25 to 30, and arcs of 8 degrees a side, look right and sound right.

"room" is how much clear floor a move wants beyond the body's own circle (metres): the bridge measures from the
body's centre to the nearest wall of its map, to floor it has never seen, and to whatever its lidar sees right now,
and refuses a move that has not got it. A lidar that looks ahead only does not see what was put down BEHIND the
body since the map was made: the moves are kept small for that.

"sideways": the move slides or pivots, so a body that cannot (its hello states no sideways speed) is not offered it.

A robot's arm will bring its own steps; the list a body offers then grows by its add-on's.
"""

MOVES = {
    "wag": {"says": "wags its tail: front wheels still, its back end swings side to side (pleased, playful)", "room": 0.14, "sideways": True,
            "steps": [("turn", 8, 30, 1), ("turn", -16, 30, 1), ("turn", 16, 30, 1), ("turn", -16, 30, 1), ("turn", 8, 30, 1)]},
    "no": {"says": "shakes its head: its nose swings left and right (no, disagreeing)", "room": 0.14, "sideways": True,
           "steps": [("turn", 8, 25, -1), ("turn", -16, 25, -1), ("turn", 16, 25, -1), ("turn", -8, 25, -1)]},
    "yes": {"says": "nods: two small steps forward and back (yes, agreeing)", "room": 0.10,
            "steps": [("slide", 0.10, 0, 0.45), ("slide", -0.10, 0, 0.45), ("slide", 0.10, 0, 0.45), ("slide", -0.10, 0, 0.45)]},
    "shimmy": {"says": "shimmies: slides left and right on the spot (excited)", "room": 0.14, "sideways": True,
               "steps": [("slide", 0, 0.15, 0.5), ("slide", 0, -0.15, 1.0), ("slide", 0, 0.15, 1.0), ("slide", 0, -0.15, 0.5)]},
    "spin": {"says": "spins once round on the spot (joy, showing off)", "room": 0.02,
             "steps": [("turn", 180, 60), ("turn", 180, 60)]},
    "look left right": {"says": "looks left, then right, then ahead again (curious, looking for someone)", "room": 0.02,
             "steps": [("turn", 35, 45), ("wait", 0.8), ("turn", -70, 45), ("wait", 0.8), ("turn", 35, 45)]},
    "startle": {"says": "a small hop back and a look to both sides (surprised)", "room": 0.14,
                "steps": [("slide", -0.10, 0, 0.5), ("wait", 0.3), ("turn", 15, 60), ("turn", -30, 60), ("turn", 15, 60), ("slide", 0.10, 0, 0.5)]},
    "dance": {"says": "a little dance: sways left and right, then turns once round (celebrating)", "room": 0.02,
              "steps": [("turn", 20, 30), ("turn", -40, 30), ("turn", 20, 30), ("turn", 180, 40), ("turn", 180, 40)]},
}
TURN_ROOM = 0.02                                  # a plain turn where it stands: the body's circle and a little


def offered(sideways=True):
    """name -> what it looks like, for a body that can (or cannot) slide sideways."""
    return {name: m["says"] for name, m in MOVES.items() if sideways or not m.get("sideways")}
