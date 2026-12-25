"""The mapper as a thing you feed one scan at a time (map.py feeds it a whole file; the cockpit feeds it live).

    m = Mapper(near_mm=150)
    x, y, heading = m.add(scan)          # scan = one "scan" message from the link; pose in mm and radians

Each scan is slid and turned until it lies on the map built so far, and that gives the body's
movement. If the scan carries "yaw" (a gyro heading, degrees, left = +) the gyro says how far the
body turned since the last scan, so the search for the turn is narrow, and the scan is straightened
first: the lidar takes a tenth of a second to go round, and a turning body smears that.

The map is evidence per 25 mm cell (.L): up by one each time a scan laid into the map hits the cell,
down a little each time a beam passes through it. So the map can change its mind: a box left in the
hall grows into a wall over a few passes, and one taken away fades. .seen marks every cell a beam
has reached. save()/load() keep a map between runs, and locate() finds the body on a loaded map
from one scan.

EXPERIMENT. No loop closing: errors add up over a long run.
"""
import math
import numpy as np
from scipy.ndimage import binary_dilation, gaussian_filter, label

RES, SIZE = 25.0, 1200                           # mm a cell; cells a side (30 m)
ORG = SIZE // 2
BOOT = 5                                         # first scans are laid down where they are
HIT, MISS, TOP, BOTTOM = 1.0, 0.3, 8.0, -4.0     # evidence: per scan that hits a cell, per scan that passes it, and the limits
WALL = 3.0                                       # evidence at which a cell is drawn as a wall
SPECK = 12                                       # a piece of wall of fewer cells than this (2.5 cm each: under 7.5 x 10 cm) is a dot, not a wall
SURE = 0.25                                      # a scan fitting worse than this is not laid into the map...
GROWN = 50                                       # ...once the map is this many scans old. A newborn map takes everything:
                                                 # a body already moving when the map starts fits badly at first, and a map
                                                 # that refused those scans would never grow at all.
cell = lambda v: np.clip((ORG - np.asarray(v) / RES).astype(np.intp), 0, SIZE - 1)   # x -> row (ahead is up), y -> column


def world(pose, px, py):
    c, s = math.cos(pose[2]), math.sin(pose[2])
    return pose[0] + c * px - s * py, pose[1] + s * px + c * py


def search(field, px, py, pose, dxy, sxy, dth, sth):
    """Try every shift and turn in the window; return the pose where the scan lies best on the walls."""
    offs = np.arange(-dxy, dxy + 1e-6, sxy)
    lean = 0.02 * len(px) * (offs[:, None] ** 2 + offs[None, :] ** 2) / dxy ** 2    # ties go to "did not move"
    best, arg = -1e18, pose
    for th in pose[2] + np.arange(-dth, dth + 1e-9, sth):
        wx, wy = world((pose[0], pose[1], th), px, py)
        i, j = cell(wx[None, :] + offs[:, None]), cell(wy[None, :] + offs[:, None])
        score = field[i[:, None, :], j[None, :, :]].sum(-1) - lean - 0.02 * len(px) * ((th - pose[2]) / dth) ** 2
        k = divmod(int(score.argmax()), len(offs))
        if score[k] > best:
            best, arg = score[k], (pose[0] + offs[k[0]], pose[1] + offs[k[1]], th)
    return arg, best


def walls(L):
    """Where the map has walls, for a person's picture and for a planner alike: evidence of WALL or more,
    without the dots. A lidar leaves single points where nothing stands (a glint off a door frame, a leg that
    walked by while the map was made); drawn as walls they closed a hallway to the planner (2026-12-24).
    Something small that really stands there is seen by the lidar when the body comes to it. Finding the
    body on the map still uses every mark (_fields): dots cost that nothing."""
    w = L >= WALL
    pieces, n = label(w, structure=np.ones((3, 3)))
    return w & (np.bincount(pieces.ravel())[pieces] >= SPECK) if n else w


def join(scans, near, far, most=2400):
    """Scans taken while the body turned on the spot, as ONE scan of everything it saw, as if from the heading
    of the first. scans: [(yaw in degrees, left = +, the scan's "a", its "d")]. A lidar that sees half a circle
    sees the whole room this way, and locate() can tell rooms apart that one look cannot."""
    pts, ref, last = [], scans[0][0], scans[0][0]
    for yaw, a, d in scans:
        a, d = np.array(a, float) / 100.0, np.array(d, float)
        step, last = (yaw - last + 180) % 360 - 180, yaw
        if not len(a):
            continue
        a = a + step * (1 - ((a - a[0]) % 360) / 360)            # straightened as add() does: early points were seen from an earlier heading
        keep = (d >= near) & (d <= far)
        a, d = np.radians(a[keep]), d[keep]
        px, py, th = d * np.cos(a), -d * np.sin(a), math.radians(yaw - ref)
        pts.append(np.stack([math.cos(th) * px - math.sin(th) * py, math.sin(th) * px + math.cos(th) * py], 1))
    pts = np.unique((np.concatenate(pts) / 50).round().astype(int), axis=0) * 50.0       # one point for each 50 mm of what was seen
    if len(pts) > most:
        pts = pts[np.random.default_rng(0).permutation(len(pts))[:most]]                 # thinned evenly, not by rows of the grid
    return {"a": (np.degrees(np.arctan2(-pts[:, 1], pts[:, 0])) * 100).tolist(), "d": np.hypot(pts[:, 0], pts[:, 1]).tolist()}


class Mapper:
    straighten = 1.0                             # 0 = leave scans as they came (for comparing)
    frozen = False                               # True: a finished map. The body is followed on it and nothing is drawn into it,
                                                 # so an error in where the body thinks it is can never become a wall on the map
    def __init__(self, near_mm=500.0, far_mm=8000.0, gyro=True):
        self.near, self.far, self.gyro = near_mm, far_mm, gyro
        self.L = np.zeros((SIZE, SIZE), np.float32)          # evidence of a wall in each cell (see the top of this file)
        self.seen = np.zeros((SIZE, SIZE), bool)             # a beam has reached this cell
        self.mark = np.zeros((SIZE, SIZE), bool)             # scratch
        self.placed = True                                   # False: a loaded map, and locate() has not found the body yet
        self.old = []                                        # the paths of former runs on this map: arrays of x, y (mm)
        self.pins = []                                       # places someone marked on this map: [x, y (mm), heading (rad, nan = any), name]
        self.north = float("nan")                            # the heading (rad, on this map) that points north; nan = nobody has said
        self.pose, self.step, self.laid = (0.0, 0.0, 0.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        self.path, self.fit = [], []                         # (t, x, y, heading) per scan; how well each lay on the walls
        self.n, self.fresh, self.fields, self.yaw = 0, True, None, None
        self.points = (np.zeros(0), np.zeros(0))             # the last scan, straightened, in the body's frame

    def _fields(self):
        """The walls so far, blurred three ways: wide for the rough search, narrow for the exact one."""
        occ = np.where(self.L >= 2, self.L / TOP, 0).astype(np.float32)                      # well-seen walls count for more
        ii, jj = np.nonzero(occ)
        i0, i1, j0, j1 = max(ii.min() - 20, 0), ii.max() + 20, max(jj.min() - 20, 0), jj.max() + 20
        out = []
        for sigma in (4.0, 2.0, 1.0):
            f = np.zeros_like(self.L)
            f[i0:i1, j0:j1] = np.minimum(gaussian_filter(occ[i0:i1, j0:j1], sigma) * (2.5066 * sigma), 1)
            out.append(f)
        return out

    def add(self, m):
        a, d = np.array(m["a"], float) / 100.0, np.array(m["d"], float)
        yaw = m.get("yaw") if self.gyro else None
        turned = None if yaw is None or self.yaw is None else math.radians(yaw - self.yaw)   # since the last scan, by the gyro
        self.yaw = yaw
        if turned is not None and len(a):
            # Straighten: a point taken early in the turn was seen from a heading the body has since left.
            early = 1 - ((a - a[0]) % 360) / 360             # 1 = first point of the turn, 0 = last
            a = a + np.degrees(turned) * early * self.straighten
        keep = (d >= self.near) & (d <= self.far)
        a, d = np.radians(a[keep]), d[keep]
        px, py = d * np.cos(a), -d * np.sin(a)               # x ahead, y left (lidar angles run clockwise)
        self.points = (px, py)
        if self.n >= BOOT and len(px) > 30:
            if self.fresh:
                self.fields = self._fields()
            wide, mid, sharp = self.fields
            if turned is None:
                guess = tuple(p + s for p, s in zip(self.pose, self.step))            # keep moving as it was
                p, _ = search(wide, px, py, guess, 150, 50, math.radians(12), math.radians(1.5))
            else:
                guess = (self.pose[0] + self.step[0], self.pose[1] + self.step[1], self.pose[2] + turned)
                p, _ = search(wide, px, py, guess, 150, 50, math.radians(3), math.radians(1.5))
            p, _ = search(mid, px, py, p, 50, 12.5, math.radians(1.5), math.radians(0.375))
            p, score = search(sharp, px, py, p, 20, 5, math.radians(0.4), math.radians(0.1))
            self.step, self.pose = tuple(u - v for u, v in zip(p, self.pose)), p
            self.fit.append(score / len(px))
        pose = self.pose
        self.path.append((m["t"], *pose))
        # lay a scan into the map only after real movement, so standing still does not smear the walls
        self.fresh = self.n < BOOT or math.hypot(pose[0] - self.laid[0], pose[1] - self.laid[1]) > 50 \
            or abs(pose[2] - self.laid[2]) > math.radians(2)
        if self.frozen or (self.n >= GROWN and self.fit and self.fit[-1] < SURE):
            self.fresh = False                               # a finished map, or a scan that does not lie on it (lost): do not draw on it
        self.n += 1
        if self.fresh and len(px):
            self.laid = pose
            wx, wy = world(pose, px, py)
            hi, hj = cell(wx), cell(wy)
            r = np.arange(0, self.far, RES)[None, :]         # floor seen: along each beam, short of the hit
            on = r < (d[:, None] - 2 * RES)
            fi = cell((pose[0] + (wx - pose[0])[:, None] * r / d[:, None])[on])
            fj = cell((pose[1] + (wy - pose[1])[:, None] * r / d[:, None])[on])
            mark = self.mark                                 # each cell counts once per scan, however many beams touch it
            mark[fi, fj] = True
            mark[hi, hj] = False                             # a cell that was hit is not also "passed through"
            pi, pj = np.nonzero(mark[fi.min():fi.max() + 1, fj.min():fj.max() + 1])
            pi, pj = pi + fi.min(), pj + fj.min()
            self.L[pi, pj] = np.maximum(self.L[pi, pj] - MISS, BOTTOM)
            mark[fi, fj] = False
            mark[hi, hj] = True
            ui, uj = np.nonzero(mark[hi.min():hi.max() + 1, hj.min():hj.max() + 1])
            ui, uj = ui + hi.min(), uj + hj.min()
            self.L[ui, uj] = np.minimum(self.L[ui, uj] + HIT, TOP)
            mark[hi, hj] = False
            self.seen[pi, pj] = True
            self.seen[ui, uj] = True
        return pose

    # ---- keeping a map between runs
    def save(self, path):
        runs = (self.old + [self._trail()])[-30:]            # this run's path joins the former ones; the oldest drop off
        gap = np.full((1, 2), np.nan)
        np.savez_compressed(path, L=self.L, seen=np.packbits(self.seen), pose=np.array(self.pose), res=RES, north=np.array(self.north),
                            pins=np.array([p[:3] for p in self.pins], float).reshape(-1, 3), pin_names=np.array([p[3] for p in self.pins], dtype=str),
                            paths=np.concatenate([v for r in runs if len(r) > 1 for v in (r, gap)] or [gap]))

    def _trail(self):
        """This run's path, thinned to a point every 50 mm."""
        xy = np.array(self.path, float).reshape(-1, 4)[:, 1:3]
        if len(xy) < 2:
            return xy
        keep, last = [0], xy[0]
        for k in range(1, len(xy)):
            if math.hypot(*(xy[k] - last)) >= 50:
                keep.append(k)
                last = xy[k]
        return xy[keep]

    def load(self, path):
        """Take up a saved map. The body's place on it is unknown until locate() finds it."""
        z = np.load(path)
        if z["L"].shape != self.L.shape or float(z["res"]) != RES:
            raise ValueError("that map was made with a different grid")
        self.L, self.seen = z["L"].astype(np.float32), np.unpackbits(z["seen"]).astype(bool).reshape(SIZE, SIZE)
        self.pose = self.laid = tuple(float(v) for v in z["pose"])
        self.path, self.fit, self.step, self.yaw = [], [], (0.0, 0.0, 0.0), None
        self.n, self.fresh, self.placed = GROWN, True, False
        self.north = float(z["north"]) if "north" in z else float("nan")
        names = [str(n) for n in z["pin_names"]] if "pin_names" in z else []    # older maps: x, y only, no names
        self.pins = [[float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else float("nan"), names[i] if i < len(names) else f"place {i + 1}"]
                     for i, p in enumerate(z["pins"])] if "pins" in z else []
        if "paths" in z:
            xy = z["paths"]
            cut = np.nonzero(np.isnan(xy[:, 0]))[0]
            runs = [r[~np.isnan(r[:, 0])] for r in np.split(xy, cut)]
            self.old = [r for r in runs if len(r) > 1]
        elif "path" in z and len(z["path"]) > 1:             # a map saved before paths were kept apart
            self.old = [z["path"][:, 1:3]]

    def settle(self, m, guess, floor=0.5, reach=300, swing=15):
        """The body is thought to stand near `guess` (within `reach` mm and `swing` degrees of it): lay this one scan on
        the map there. Returns (pose, fit) and sets the pose if the scan lies well. A whole-room view (join)
        says WHICH place; it is blurred by the lidar swinging round the body's centre, so one sharp scan
        says exactly where."""
        a, d = np.radians(np.array(m["a"], float) / 100.0), np.array(m["d"], float)
        keep = (d >= self.near) & (d <= self.far)
        px, py = d[keep] * np.cos(a[keep]), -d[keep] * np.sin(a[keep])
        if len(px) < 60:
            return guess, 0.0
        wide, mid, sharp = self.fields = self._fields()
        p, _ = search(wide, px, py, guess, reach, 50, math.radians(swing), math.radians(1.5))
        p, _ = search(mid, px, py, p, 50, 12.5, math.radians(1.5), math.radians(0.375))
        p, score = search(sharp, px, py, p, 20, 5, math.radians(0.4), math.radians(0.1))
        if score / len(px) >= floor:
            self.pose = self.laid = p
            self.step, self.yaw, self.fresh, self.placed = (0.0, 0.0, 0.0), None, False, True
        return p, score / len(px)

    def locate(self, m, last_first=True, floor=0.55, clear=0.15):
        """Where on the map was this scan taken? Tries every stretch of seen floor at every heading.

        Returns (pose, fit, runner_up_fit): fit as in add() (1.0 = every point on a wall), and the fit of the
        best place that is somewhere else (0.5 m or 20 deg away). Sets the pose only if the answer is clear:
        it fits at least `floor` and is `clear` ahead of that other place.
        """
        a, d = np.radians(np.array(m["a"], float) / 100.0), np.array(m["d"], float)
        keep = (d >= self.near) & (d <= self.far)
        px, py = d[keep] * np.cos(a[keep]), -d[keep] * np.sin(a[keep])
        if len(px) < 60:
            return None, 0.0, 0.0
        wide, mid, sharp = self.fields = self._fields()
        occ = np.where(self.L >= 2, self.L / TOP, 0).astype(np.float32)
        rough = np.minimum(gaussian_filter(occ, 6.0) * (2.5066 * 6.0), 1)                 # 150 mm of forgiveness for the first pass
        # places the body could be: seen floor on a 200 mm lattice, not inside a wall or within 75 mm of one
        # (a body parked close among things is still a body: asking for more room than that hid it from this search)
        ok = self.seen & (self.L < 2) & ~binary_dilation(self.L >= 2, iterations=3)
        ci, cj = np.nonzero(ok[::8, ::8])
        cx, cy = (ORG - ci * 8) * RES, (ORG - cj * 8) * RES
        # ...and before all of those, the place the map last saw it: a body is usually where it was left
        cx, cy = np.r_[self.laid[0], cx], np.r_[self.laid[1], cy]
        sx, sy = px[::max(1, len(px) // 80)], py[::max(1, len(px) // 80)]                 # about 80 points are enough to tell rooms apart
        found, last = [], []                                                              # (score, x, y, heading): the best anywhere; the last known place
        for th in np.radians(np.arange(0, 360, 3.0)):
            c, s = math.cos(th), math.sin(th)
            rx, ry = c * sx - s * sy, s * sx + c * sy
            score = rough[cell(cx[:, None] + rx[None, :]), cell(cy[:, None] + ry[None, :])].sum(1)
            for k in np.argsort(score)[-3:]:
                found.append((float(score[k]), cx[k], cy[k], th))
            last.append((float(score[0]), cx[0], cy[0], th))
        found.sort(reverse=True)
        last.sort(reverse=True)
        best = []                                                                         # refined, one per distinct place
        for _, x, y, th in last[:3] + found[:40]:
            if any(math.hypot(x - b[1][0], y - b[1][1]) < 300 and abs((th - b[1][2] + math.pi) % (2 * math.pi) - math.pi) < math.radians(12) for b in best):
                continue
            p, _ = search(wide, px, py, (x, y, th), 200, 50, math.radians(4.5), math.radians(1.5))
            p, _ = search(mid, px, py, p, 50, 12.5, math.radians(1.5), math.radians(0.375))
            p, score = search(sharp, px, py, p, 20, 5, math.radians(0.4), math.radians(0.1))
            best.append((score / len(px), p))
            if len(best) >= 10:
                break
        best.sort(key=lambda b: -b[0])
        fit, pose = best[0]
        far = lambda b: math.hypot(b[1][0] - pose[0], b[1][1] - pose[1]) > 500 or \
            abs((b[1][2] - pose[2] + math.pi) % (2 * math.pi) - math.pi) > math.radians(20)
        other = max((b[0] for b in best[1:] if far(b)), default=0.0)
        # Clear = well ahead of the best place that is somewhere else. 0.08 ahead was not: two rooms that look alike
        # through a 190 degree lidar scored 0.70 and 0.61, the wrong one won and the body drove through walls (2026-12-24).
        if fit >= floor and fit - other >= clear:
            self.pose = self.laid = pose
            self.step, self.yaw, self.fresh, self.placed = (0.0, 0.0, 0.0), None, False, True
        return pose, fit, other
