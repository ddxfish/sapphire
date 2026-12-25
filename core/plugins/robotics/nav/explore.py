"""Where to go next to learn more of the house: the nearest open edge of the map the body can reach.

    goal, left = explore.pick(L, seen, (x, y), tried)      # (x, y) in mm or None; how many edges are left

An EDGE is floor the lidar has seen that borders floor it has not: a doorway never entered, the far side of
a room seen from its door, the strip behind a sofa. The body is sent to stand beside the nearest one that
it can get to with room to spare; standing there (and the way there) is what fills the map in. Spots it
was already sent to (`tried`, mm) are left alone, whether it got there or not: an edge it cannot reach,
or one that stays an edge however long it looks (a mirror, an open cupboard), is tried once.

Pure numbers, no ROS: bridge.py calls it, and it can be run on a saved map by hand to see what it would do:

    python explore.py house.npz X_MM Y_MM
"""
import math, sys
from collections import deque
import numpy as np
from scipy.ndimage import distance_transform_edt, label, binary_dilation

import mapper as mp

CELL = 4                                         # map cells to a side of one of ours: 10 cm
ROOM = 0.30                                      # metres of clear floor wanted around a spot it is sent to, and along the way
EDGE_MIN = 5                                     # an edge shorter than this many cells (half a metre) is a crack, not a way on
NEAR_EDGE = 0.6                                  # metres: it stands this near the edge, at most
TRIED = 0.7                                      # metres around a spot it was sent to before that are not chosen again
FAR = 40.0                                       # metres of path: no edge farther off than this is gone for


def coarse(L, seen):
    """The map on 10 cm cells: floor it has seen, walls (as mapper.walls gives them), and metres to the nearest wall."""
    n = mp.SIZE // CELL
    block = lambda a: a.reshape(n, CELL, n, CELL)
    wall = block(mp.walls(L)).any((1, 3))
    floor = block(seen).any((1, 3)) & ~wall
    return floor, wall, distance_transform_edt(~wall) * (mp.RES * CELL / 1000)


def paths(start, ok):
    """Cells of path from `start` (row, column) to every cell it can reach over `ok`; -1 where it cannot."""
    far = np.full(ok.shape, -1, np.int32)
    far[start] = 0
    q = deque([start])
    while q:
        i, j = q.popleft()
        for a, b in ((i + 1, j), (i - 1, j), (i, j + 1), (i, j - 1)):
            if 0 <= a < ok.shape[0] and 0 <= b < ok.shape[1] and ok[a, b] and far[a, b] < 0:
                far[a, b] = far[i, j] + 1
                q.append((a, b))
    return far


def pick(L, seen, at, tried=()):
    """See the top of the file. Returns ((x, y) in mm or None, the number of edges it could still go to)."""
    floor, wall, room = coarse(L, seen)
    n, size = floor.shape[0], mp.RES * CELL
    cell = lambda x, y: (int(np.clip((mp.ORG * mp.RES - x) / size, 0, n - 1)), int(np.clip((mp.ORG * mp.RES - y) / size, 0, n - 1)))
    spot = lambda i, j: ((mp.ORG / CELL - i - 0.5) * size, (mp.ORG / CELL - j - 0.5) * size)
    unseen = ~floor & ~wall
    edge = floor & binary_dilation(unseen, structure=np.ones((3, 3)))
    pieces, count = label(edge, structure=np.ones((3, 3)))
    if count:
        sizes = np.bincount(pieces.ravel())
        edge &= sizes[pieces] >= EDGE_MIN
    safe = floor & (room >= ROOM)
    here = cell(*at)
    if not safe[here]:                           # it stands closer to something than it would be sent: start from the nearest roomy cell
        ii, jj = np.nonzero(safe[max(here[0] - 8, 0):here[0] + 9, max(here[1] - 8, 0):here[1] + 9])
        if not len(ii):
            return None, 0
        k = np.argmin((ii - min(here[0], 8)) ** 2 + (jj - min(here[1], 8)) ** 2)
        here = (int(ii[k]) + max(here[0] - 8, 0), int(jj[k]) + max(here[1] - 8, 0))
    far = paths(here, safe)
    stand = safe & (far >= 0) & (far <= FAR * 1000 / size) & binary_dilation(edge, iterations=int(NEAR_EDGE * 1000 / size))
    for tx, ty in tried:
        ti, tj = cell(tx, ty)
        r = int(TRIED * 1000 / size)
        ii, jj = np.ogrid[:n, :n]
        stand &= (ii - ti) ** 2 + (jj - tj) ** 2 > r * r
    groups, count = label(stand, structure=np.ones((3, 3)))
    if not count:
        return None, 0
    best = None
    for g in range(1, count + 1):
        ii, jj = np.nonzero(groups == g)
        k = np.argmin(far[ii, jj] - 2 * room[ii, jj] / (size / 1000))       # the nearest by path, leaning to the roomier of near cells
        if best is None or far[ii[k], jj[k]] < best[0]:
            best = (int(far[ii[k], jj[k]]), (int(ii[k]), int(jj[k])))
    return spot(*best[1]), count


if __name__ == "__main__":
    z = np.load(sys.argv[1])
    L, seen = z["L"], np.unpackbits(z["seen"]).astype(bool).reshape(mp.SIZE, mp.SIZE)
    at, tried = (float(sys.argv[2]), float(sys.argv[3])), []
    for k in range(int(sys.argv[4]) if len(sys.argv) > 4 else 12):
        goal, left = pick(L, seen, at, tried)
        if goal is None:
            print("no edge left that it can reach")
            break
        print(f"{k + 1:2d}: to {goal[0]:7.0f}, {goal[1]:7.0f} mm, {math.hypot(goal[0] - at[0], goal[1] - at[1]) / 1000:4.1f} m off in a straight line, {left} edges to choose from")
        tried.append(goal)
        at = goal                                # as if it got there and nothing new was seen: the order it would try them in
