"""The fleet: every robot Sapphire has, each with its own navigator and a line to it.

A robot is a device (System > Devices) with a connection whose driver a robot add-on names in its
manifest:  "robotics": {"bodies": [{"driver": "hiwonder-jetauto", "radius": 0.24, "lidar_ahead": 0.095, "back": 0,
"top": 0.25, "link_port": 8765, "battery_cells": 3}]}.  The connection's config gives the body's address ("host") and
may give "top_mps". Nothing here knows one make of robot from another: a body is anything that speaks
the link (hello with its own speeds, scans up, "v" down, its reflexes on board).

For each robot that is ON, nav/run.py runs in the plugin's own env (hub + bridge + Nav2) with its data in
user/robotics/<device id>/, and one thread here holds a line to its hub on 127.0.0.1. Everything else
in the plugin (the page's socket, her device actions, the errand agent) goes through this module:

    import importlib; fleet = importlib.import_module("plugins.robotics.fleet")

Which robots are on is kept in the plugin's state, so they come back with Sapphire.
"""
import importlib, json, logging, math, socket, threading, time
from pathlib import Path
from core import acting, paths
from core.paths import PROJECT_ROOT

logger = logging.getLogger(__name__)
NAME = "robotics"
HERE = Path(__file__).parent
PORT0 = 8767                                     # the first robot's hub port on 127.0.0.1; the next takes the next
COMPASS = {"north": 0, "northeast": 45, "east": 90, "southeast": 135, "south": 180, "southwest": 225, "west": 270, "northwest": 315,
           "n": 0, "ne": 45, "e": 90, "se": 135, "s": 180, "sw": 225, "w": 270, "nw": 315}
NEAR_MM = 1200                                   # nearer than this to a place = "at" it

_lock = threading.RLock()
_robots, _loader, _alive, _seen_at = {}, None, False, 0.0
turn = lambda a: (a + math.pi) % (2 * math.pi) - math.pi


class Problem(Exception):
    """A reason fit to show as it is."""


def charge(mv, cells=3):
    """A lithium pack's charge, roughly, from its voltage alone (percent)."""
    pts = ((3300, 0), (3500, 4), (3600, 12), (3700, 26), (3800, 42), (3900, 58), (4000, 75), (4100, 88), (4200, 100))
    v = mv / max(1, cells)
    if v <= pts[0][0]:
        return 0
    for (a, p), (b, q) in zip(pts, pts[1:]):
        if v <= b:
            return round(p + (q - p) * (v - a) / (b - a))
    return 100


class Robot:
    def __init__(self, did, port):
        self.id, self.port, self.label, self.host, self.spec, self.top = did, port, did, "", {}, 0.25
        self.on, self.proc, self.sock, self.thread = False, None, None, None
        self.out, self.cv = threading.Lock(), threading.Condition()
        self.subs, self.watch_at, self.goal_n, self.nav_n = [], 0.0, 0, 0
        self.greeted = False                     # the bridge has been asked for its places and map since this line opened
        self.key = None                          # its drive link key, as its device's connection holds it (learn_key); None = not asked yet
        self.goal_name = ""                      # what the running go-to is called, for the page and for "where"
        self.move_n, self.move_end = 0, {}       # small moves asked of the bridge (move): our number for each -> (state, why) once it ended
        self.s = self.blank()

    @staticmethod
    def blank():
        return {"up": False, "car": False, "locked": False, "killed": False, "why": "", "driver": "", "pad": None, "placed": False, "pose": None,
                "fit": 0.0, "batt": 0, "nav2": False, "nav": None, "path": [], "pins": [], "north": None, "map_v": 0, "body": "", "mapping": False, "look": None, "learn": None, "move": "", "goto": "none"}

    @property
    def dir(self):
        return paths.user("robotics", self.id)

    # ---- what it is
    def adopt(self, row, part, spec):
        """Take the device's and the add-on's word for what this robot is. A changed address restarts a running navigator."""
        cfg = part.get("config") or {}
        host = str(cfg.get("host") or "").strip()
        try:
            top = float(cfg.get("top_mps") or spec.get("top") or 0.25)
        except (TypeError, ValueError):
            top = 0.25
        was = (self.host, self.top, json.dumps(self.spec, sort_keys=True))
        self.label, self.host, self.spec, self.top = row.get("label") or self.id, host, dict(spec), max(0.05, min(top, 1.0))
        if self.on and was != (self.host, self.top, json.dumps(self.spec, sort_keys=True)):
            logger.info(f"[ROBOTICS] {self.id}: its settings changed, the navigator starts again")
            self._stop_proc()
            self._start_proc()

    # ---- on and off
    def power(self, on):
        with _lock:
            if on == self.on:
                return
            if on:
                self._start_proc()
                self.on = True
                self.thread = acting.house(target=self._line, name=f"robotics-line-{self.id}")     # the house's own line: nobody is acting on it
                self.thread.start()
            else:
                self.on = False
                self._stop_proc()
                self._close()
        self._tell()

    def _start_proc(self):
        from core import plugin_envs
        from core.process_manager import ProcessManager
        if not self.host:
            raise Problem(f"{self.label} has no address: open it in System > Devices and give its drive connection one.")
        manifest = (_loader.get_plugin_info(NAME) or {}).get("manifest") or {}
        state = plugin_envs.env_status(NAME, manifest.get("environment") or {})
        py = plugin_envs.env_python(NAME)
        if state not in ("ready", "stale") or not py:
            raise Problem("Robotics has its own environment (ROS 2 and Nav2) and it is not built yet: "
                          "Settings > Plugins > Robotics > Build. It is under two gigabytes, once.")
        self.dir.mkdir(parents=True, exist_ok=True)
        run = HERE / "nav" / "run.py"
        cmd = [str(py), "-B", str(run), "--body", f"{self.host}:{int(self.spec.get('link_port') or 8765)}", "--dir", str(self.dir),
               "--port", str(self.port), "--top", str(self.top), "--radius", str(self.spec.get("radius") or 0.25), "--ahead", str(self.spec.get("lidar_ahead") or 0),
               "--back", str(self.spec.get("back") if self.spec.get("back") is not None else 0.6), "--domain", str(42 + self.port - PORT0),
               "--span", str(self.spec.get("wheel_span") or 0)]
        conda = plugin_envs.find_conda()
        if conda:
            cmd += ["--conda", conda]
        if self.key is None:                     # its device's connection holds the key, and only its driver is handed it: ask the device how it is
            try:
                from core.devices import engine
                engine.status(self.id, fresh=True)
            except Exception as e:
                logger.warning(f"[ROBOTICS] {self.id}: could not ask its device for the drive link key: {e}")
        import os
        self.proc = ProcessManager(script_path=run, log_name=f"robotics-{self.id}", base_dir=PROJECT_ROOT, command_args=cmd,
                                   env_callback=lambda: dict(os.environ, **({"ROBOTICS_LINK_KEY": self.key} if self.key else {})))
        if not self.proc.start():
            self.proc = None
            raise Problem(f"The navigator for {self.label} did not start: see user/logs/robotics-{self.id}.log")
        self.proc.monitor_and_restart(check_interval=10)
        logger.info(f"[ROBOTICS] {self.id}: navigator started (hub port {self.port})")

    def _stop_proc(self):
        proc, self.proc = self.proc, None
        if proc:
            try:
                proc.stop()
            except Exception as e:
                logger.warning(f"[ROBOTICS] {self.id}: stopping its navigator: {e}")

    def _close(self):
        sock, self.sock = self.sock, None
        if sock:
            try:
                sock.close()
            except OSError:
                pass

    # ---- the line to its hub
    def _line(self):
        while self.on and _alive:
            try:
                sock = socket.create_connection(("127.0.0.1", self.port), timeout=2)
                sock.settimeout(1.0)
                sock.sendall(b'i am page\n')
            except OSError:
                time.sleep(1)
                continue
            self.sock, buf, self.greeted = sock, b"", False
            self._set(up=True)
            try:
                while self.on and _alive:
                    if self.subs and time.time() > self.watch_at:
                        self.watch_at = time.time() + 2
                        self.send({"type": "watch"})
                    try:
                        data = sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    *lines, buf = (buf + data).split(b"\n")
                    for line in lines:
                        if line.startswith(b"{"):
                            try:
                                self._heard(json.loads(line))
                            except ValueError:
                                pass
            except OSError:
                pass
            self._close()
            self.s = {**self.blank(), "pins": self.s["pins"], "north": self.s["north"], "map_v": self.s["map_v"]}
            self._tell()
            time.sleep(1)

    def send(self, m):
        sock = self.sock
        if not sock:
            return False
        try:
            with self.out:
                sock.sendall((json.dumps(m) + "\n").encode() if isinstance(m, dict) else m.encode() + b"\n")
            return True
        except OSError:
            return False

    def _heard(self, m):
        kind, s = m.get("type"), self.s
        if kind == "look":
            state = m.get("state")
            self._set(look=None if state in ("off", "found") else {"state": state, "done": m.get("done") or 0, "why": m.get("why") or ""})
        elif kind == "pose":
            if m.get("placed") and s["look"]:
                s["look"] = None
            if not self.greeted:                 # the bridge is there (it attaches to the hub after this line does): now it can be asked
                self.greeted = self.send({"type": "watch", "all": True})
            was = (s["placed"], s["nav2"], s["goto"])
            s["placed"], s["fit"], s["batt"] = bool(m.get("placed")), m.get("fit", 0.0), m.get("batt") or s["batt"]
            s["nav2"], s["goto"] = bool(m.get("nav2")), str(m.get("goto") or "none")
            s["pose"] = [m["x"], m["y"], m["th"]] if m.get("placed") else None
            self._say({"t": "pose", "placed": s["placed"], "pose": s["pose"], "fit": s["fit"], "batt": s["batt"], "nav2": s["nav2"],
                       "pts": m.get("pts")})
            if was != (s["placed"], s["nav2"], s["goto"]):  # found or lost, or go-to came up: the bar's words change with it
                with self.cv:
                    self.cv.notify_all()
                self._tell()
        elif kind == "hub":
            self._set(car=bool(m.get("car")), locked=bool(m.get("locked")), killed=bool(m.get("killed")), why=m.get("why") or "", driver=m.get("driver") or "", pad=m.get("pad"))
        elif kind == "hello":
            self._set(body=str(m.get("name") or ""))
        elif kind == "pins":
            self._set(pins=m.get("pins") or [], north=m.get("north"), mapping=bool(m.get("mapping")), learn=m.get("learn"))
        elif kind == "map":
            self._set(map_v=int(m.get("v") or 0))
        elif kind == "nav":
            with self.cv:
                self.nav_n += 1
                s["nav"] = {"state": m.get("state"), "why": m.get("why") or "", "left": m.get("left"), "x": m.get("x"), "y": m.get("y"),
                            "name": self.goal_name, "n": self.nav_n}
                if m.get("state") != "going":
                    s["path"] = []
                self.cv.notify_all()
            self._tell()
        elif kind == "nav_path":
            s["path"] = m.get("pts") or []
            self._say({"t": "path", "pts": s["path"]})
        elif kind == "note":
            self._say({"t": "note", "text": str(m.get("text") or "")[:200]})
        elif kind == "move":
            state, why = m.get("state"), str(m.get("why") or "")
            if state != "doing":
                with self.cv:
                    self.move_end[m.get("n")] = (state, why)
                    for old in sorted(k for k in self.move_end if isinstance(k, int))[:-8]:
                        self.move_end.pop(old)
                    self.cv.notify_all()
                if state in ("refused", "failed"):
                    self._say({"t": "note", "text": (f"{self.label} did not do that: " if state == "refused" else f"{self.label} broke that off: ") + why})
            self._set(move=str(m.get("name") or "") if state == "doing" else "")

    def _set(self, **fields):
        with self.cv:
            self.s.update(fields)
            self.cv.notify_all()
        self._tell()

    def _tell(self):
        self._say({"t": "state", **public(self)})

    def _say(self, m):
        m = {"robot": self.id, **m}
        for fn in list(self.subs):
            try:
                fn(m)
            except Exception:
                pass


# ---- the fleet
def bodies():
    """driver id -> what its add-on's manifest says about the body."""
    out = {}
    for info in (_loader.get_all_plugin_info() if _loader else []):
        if not info or not info.get("loaded"):
            continue
        for b in ((info.get("manifest") or {}).get("robotics") or {}).get("bodies") or []:
            if isinstance(b, dict) and b.get("driver"):
                out[str(b["driver"])] = {**b, "plugin": info["name"]}
    return out


def refresh(force=False):
    """Match the fleet to the device list. Cheap, and asked often: once every two seconds at most."""
    global _seen_at
    if not _loader or (not force and time.time() - _seen_at < 2):
        return
    _seen_at = time.time()
    from core.devices import engine
    known, seen = bodies(), {}
    for did, row in engine.rows().items():
        if row.get("enabled", True):
            part = next((p for p in row.get("parts", []) if p.get("driver") in known), None)
            if part:
                seen[did] = (row, part, known[part["driver"]])
    with _lock:
        state = _loader.get_plugin_state(NAME)
        ports = dict(state.get("ports") or {})
        for did in [d for d in _robots if d not in seen]:
            _robots.pop(did).power(False)
        for did, (row, part, spec) in seen.items():
            if did not in _robots:
                if did not in ports:
                    ports[did] = next(p for p in range(PORT0, PORT0 + 200) if p not in ports.values())
                    state.save("ports", ports)
                _robots[did] = Robot(did, ports[did])
            try:
                _robots[did].adopt(row, part, spec)
            except Problem as e:
                logger.warning(f"[ROBOTICS] {did}: {e}")


def robots():
    refresh()
    with _lock:
        return sorted(_robots.values(), key=lambda r: r.label.lower())


def find(name=""):
    """A robot by its device id or its label; with no name, the only one there is."""
    every, name = robots(), " ".join(str(name or "").split()).lower()
    if not every:
        raise Problem("There is no robot yet. A robot is a device: System > Devices > add one with a robot's drive connection.")
    for r in every:
        if name in (r.id.lower(), r.label.lower()):
            return r
    if not name and len(every) == 1:
        return every[0]
    raise Problem(("There is no robot named '%s'. " % name if name else "Which robot? ") + "Robots: " + ", ".join(r.label for r in every) + ".")


def power(r, on):
    r.power(bool(on))
    state = _loader.get_plugin_state(NAME)
    want = set(state.get("on") or [])
    (want.add if on else want.discard)(r.id)
    state.save("on", sorted(want))


def public(r):
    """A robot as the page and the tools see it."""
    s = r.s
    return {"id": r.id, "label": r.label, "on": r.on, "top": r.top, "tabs": r.spec.get("tabs") or ["map"], "words": words(r), "camera": bool(r.spec.get("camera")),
            "gestures": sorted(gestures(r)),
            "pct": charge(s["batt"], int(r.spec.get("battery_cells") or 3)) if s["batt"] else None,
            **{k: s[k] for k in ("up", "car", "locked", "killed", "why", "driver", "pad", "placed", "pose", "fit", "batt", "nav2", "nav", "pins", "north", "map_v", "body", "mapping", "look", "learn", "move")}}


def words(r):
    """One line on how it is, for a status bar and for her."""
    s = r.s
    if not r.on:
        return "navigator off"
    if not s["up"]:
        return "navigator starting"
    if s["locked"]:
        return ("its drive link is locked and wants the body's key: System > Devices > " + r.label + " > its wheels' connection > Drive link key "
                "(the body's own guide says where to read it), then Navigator off and on")
    if not s["car"]:
        return f"no answer from the body at {r.host}"
    if s["killed"]:
        return "stopped: " + (s["why"] or "a person must free it")
    if not s["placed"]:
        look = s["look"] or {}
        if look.get("state") == "turning":
            return f"turning on the spot to see the whole room and find itself ({round(100 * (look.get('done') or 0))}%)"
        if look.get("state") == "sliding":
            return "sliding aside for a second look at the room"
        if look.get("state") == "failed":
            return "cannot tell where it is on its map: " + (look.get("why") or "drive it to a more open spot")
        return "looking for itself on the map" if s["pins"] or s["map_v"] else "making a new map"
    if s["learn"]:
        if not s["learn"].get("auto"):
            return "learning while you drive: what its lidar sees is drawn into the map (slowly is better)"
        return "learning the house by itself: " + (s["learn"].get("note") or "looking for an open edge")
    if s["move"]:
        return "turning where it stands" if s["move"] == "turn" else f"doing its '{s['move']}'"
    nav = s["nav"] or {}
    if nav.get("state") == "going":
        left = f", {nav['left']:.1f} m to go" if isinstance(nav.get("left"), (int, float)) else ""
        return f"on its way to {nav.get('name') or 'a spot on the map'}{left}"
    if s["nav2"]:
        return "ready"
    return ("ready to drive by hand; its go-to is starting (a few seconds)" if s["goto"] == "starting"
            else "ready to drive by hand (no go-to: the navigator has no map to plan on yet)")


def facing(r, word):
    """A compass word or a bearing in degrees -> a heading on this robot's map (rad)."""
    word = str(word or "").strip().lower().replace("-", "").replace(" ", "")
    if not word:
        return None
    if word in COMPASS:
        bearing = COMPASS[word]
    else:
        try:
            bearing = float(word.rstrip("°").replace("degrees", "").replace("deg", ""))
        except ValueError:
            raise Problem(f"'{word}' is not a direction. Use north, south, east, west (or northeast and so on), or degrees from north.")
    if r.s["north"] is None:
        raise Problem(f"{r.label}'s map has no compass yet: nobody has told it which way is south (Robotics app, Compass). "
                      "Send it without a facing: it then stands as the place was marked.")
    return turn(r.s["north"] - math.radians(bearing))            # the map turns left for +, a compass turns right


def heading_word(r, th):
    if r.s["north"] is None or th is None:
        return ""
    bearing = math.degrees(r.s["north"] - th) % 360
    return ("north", "northeast", "east", "southeast", "south", "southwest", "west", "northwest")[int((bearing + 22.5) // 45) % 8]


_SMALL = {"the", "of", "a", "an", "in", "at", "to", "my", "our", "its"}
_SAME = {"center": "middle", "centre": "middle"}


def _words(name):
    return [_SAME.get(w, w) for w in "".join(c if c.isalnum() else " " for c in str(name or "").lower()).split() if w not in _SMALL]


def match(r, name):
    """A place by what she called it: (the place or None, the names it could have been when more than one fits).
    Its exact name first. Else by its words, whatever their order and whatever small words stand between
    ("middle of the living room" is 'Living Room Middle', "the bedroom" is 'Bedroom Center', "hall" is
    'Hallway End'): the place sharing the most with it, a word that few places have counting for more, when ONE
    place does. "The door" with two doors is nobody's."""
    pins, plain = r.s["pins"], " ".join(str(name or "").split()).lower()
    exact = next((p for p in pins if p[3].lower() == plain), None)
    said = _words(name)
    if exact or not said:
        return exact, []
    alike = lambda a, b: a == b or (min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)))
    own = [_words(p[3]) for p in pins]
    rare = lambda o: 1 / sum(any(alike(o, w) for w in ws) for ws in own)      # a word one place has says more than a word four have
    scores = [round(sum(rare(o) for o in ws if any(alike(o, w) for w in said)), 6) for ws in own]
    best = max(scores, default=0)
    top = [p for p, k in zip(pins, scores) if k == best] if best else []
    return (top[0], []) if len(top) == 1 else (None, [p[3] for p in top])


def pin(r, name):
    return match(r, name)[0]


def no_place(r, name):
    """The sentence for a place name that fits none of its places, or more than one."""
    _, could = match(r, name)
    have = ", ".join(q[3] for q in r.s["pins"]) or "none yet"
    if could:
        return f"'{name}' could be " + " or ".join(f"'{c}'" for c in could) + f" on {r.label}'s map: say which. Nothing was sent."
    return f"{r.label} knows no place '{name}', and nothing was sent. Its places: {have}."


def nearest(r):
    """(place name, metres) for the place nearest to where it stands, or None."""
    pose, pins = r.s["pose"], r.s["pins"]
    if not pose or not pins:
        return None
    p = min(pins, key=lambda p: math.hypot(p[0] - pose[0], p[1] - pose[1]))
    return p[3], math.hypot(p[0] - pose[0], p[1] - pose[1]) / 1000


def where(r):
    """Where it is and how it is, in words."""
    s, out = r.s, [f"{r.label}: {words(r)}."]
    near = nearest(r)
    if near:
        name, d = near
        way = heading_word(r, s["pose"][2])
        out.append((f"It stands at '{name}'" if d * 1000 <= NEAR_MM else f"It stands {d:.1f} m from '{name}', its nearest place") + (f", facing {way}." if way else "."))
    elif s["pose"]:
        out.append("It knows where it is on its map, and no place is marked on it yet.")
    if s["batt"]:
        out.append(f"Battery {s['batt'] / 1000:.1f} V (about {charge(s['batt'], int(r.spec.get('battery_cells') or 3))}%).")
    return " ".join(out)


def places(r):
    pins = r.s["pins"]
    if not r.on:
        return f"{r.label}'s navigator is off, so its places are not loaded. Send it somewhere, or turn it on in the Robotics app. " + where(r)
    if not pins:
        return f"No place is marked on {r.label}'s map yet. Places are marked in the Robotics app (drive it there, Mark). " + where(r)
    lines = [f"  {p[3]}" + (f" (marked facing {heading_word(r, p[2])})" if p[2] is not None and heading_word(r, p[2]) else "") for p in pins]
    return f"{r.label} knows {len(pins)} place{'s' if len(pins) != 1 else ''}:\n" + "\n".join(lines) + "\n" + where(r)


def ready(r):
    s = r.s
    return r.on and s["up"] and s["car"] and s["placed"] and s["nav2"]


def wait_ready(r, timeout=150, cancelled=lambda: False):
    """Turn its navigator on if it is off, and wait until it can be sent. Returns '' or the reason it cannot."""
    if not r.on:
        power(r, True)
    until = time.time() + timeout
    with r.cv:
        while not ready(r):
            if cancelled():
                return "called off"
            if r.on and r.s["up"] and r.s["car"] and r.s["killed"]:
                return "it is stopped: " + (r.s["why"] or "a person must free it")
            if time.time() > until:
                return words(r)
            r.cv.wait(1.0)
    return ""


def go(r, place="", face="", x=None, y=None, th=None):
    """Send it. A place by name, or a spot (mm on its map); a facing by compass word, by heading, or as the place
    was marked. Returns (the goal's name, the nav_n its news will be newer than: see wait_nav). Raises Problem."""
    s = r.s
    if not ready(r):
        raise Problem(f"{r.label} cannot be sent now: {words(r)}.")
    if s["killed"]:
        raise Problem(f"{r.label} is stopped: {s['why'] or 'a person must free it'}.")
    name = " ".join(str(place or "").split())
    if name:
        p = pin(r, name)
        if not p:
            raise Problem(no_place(r, name))
        x, y, name = p[0], p[1], p[3]
        th = facing(r, face) if face else p[2]
    elif x is None or y is None:
        if not face:
            raise Problem("Say where: a place's name, or a facing to turn to where it stands.")
        x, y, th, name = s["pose"][0], s["pose"][1], facing(r, face), "where it stands"
    elif face:
        th = facing(r, face)
    r.goal_n += 1
    r.goal_name, after = f"'{name}'" if place else name or "a spot on the map", r.nav_n      # the place's own name, whatever she called it
    goal = {"type": "goal", "x": round(float(x)), "y": round(float(y))}
    if th is not None:
        goal["th"] = round(float(th), 4)
    if not r.send(goal):
        raise Problem(f"The line to {r.label}'s navigator dropped: try again in a moment.")
    return r.goal_name, after


def wait_nav(r, after, timeout=1.0):
    """The newest word on a go-to once it is newer than `after` (a nav_n), else None after `timeout`."""
    with r.cv:
        if r.nav_n <= after:
            r.cv.wait(timeout)
        return dict(r.s["nav"]) if r.nav_n > after and r.s["nav"] else None


def stop(r):
    """Call off a go-to or a move and stand still. Not a latch: it can be sent again at once."""
    r.goal_n += 1
    return r.send({"type": "goal", "cancel": True}) and r.send({"type": "move", "stop": True}) and r.send("stop")


# ---- small moves where it stands: a turn, a facing, a gesture (nav/moves.py; the bridge plays them)
def gestures(r):
    """name -> what it looks like, for this robot's body."""
    moves = importlib.import_module("plugins.robotics.nav.moves")
    return moves.offered(sideways=bool(r.spec.get("wheel_span")))


def wait_placed(r, timeout=90):
    """Turn its navigator on if it is off, and wait until it knows where it stands. Returns '' or the reason it does not."""
    if not r.on:
        power(r, True)
    until = time.time() + timeout
    with r.cv:
        while not (r.on and r.s["up"] and r.s["car"] and r.s["placed"]):
            if r.on and r.s["up"] and r.s["car"] and r.s["killed"]:
                return "it is stopped: " + (r.s["why"] or "a person must free it")
            if time.time() > until:
                return words(r)
            r.cv.wait(1.0)
    return ""


def ask_move(r, **m):
    """Ask for a small move: turn=degrees (+ is left), face=a heading on its map (rad), or name=a gesture.
    Returns our number for it (see wait_move). The page asks and does not wait: a refusal comes to it as a note."""
    with r.cv:
        r.move_n += 1
        n = r.move_n
    if not r.send({"type": "move", "n": n, **m}):
        raise Problem(f"The line to {r.label}'s navigator is down (is its navigator on?).")
    return n


def wait_move(r, n, timeout=40):
    """How move `n` ended: ('done' | 'refused' | 'failed' | 'stopped', why). ('failed', ...) when no word came in time."""
    until = time.time() + timeout
    with r.cv:
        while n not in r.move_end:
            if time.time() > until:
                return "failed", "no word came back from its navigator"
            r.cv.wait(1.0)
        return r.move_end[n]


def do_move(r, what, **m):
    """A small move, waited for (`what`: one word for it, "turn" or the gesture's name). Raises Problem with the
    reason when it did not happen or was broken off."""
    why = wait_placed(r)
    if why:
        raise Problem(f"{r.label} cannot do that now: {why}.")
    state, why = wait_move(r, ask_move(r, **m))
    if state != "done":
        raise Problem(f"{r.label} " + (f"did not {what}" if state == "refused" else f"broke off its {what}") + f": {why or state}.")
    time.sleep(0.3)                              # its next position, so that what is said of its facing is where it stands now


def kill(r, why="STOP was pressed"):
    return r.send("kill " + " ".join(str(why).split())[:100])


def free(r):
    return r.send("unkill")


def drive(r, x, y, w):
    most = 0.5 if r.s["mapping"] else 1.0        # half speed while the map is being drawn on: a slipped position would be drawn in as walls
    clamp = lambda v: max(-most, min(most, float(v)))
    return r.send(f"v {clamp(x):.3f} {clamp(y):.3f} {clamp(w):.3f}")


def mark(r, **m):
    return r.send({"type": "pin", **m})


def learn(r, on, auto=False):
    """A learning session: what the lidar sees is drawn into the map, while a person drives or (auto) while the
    robot goes to the map's open edges by itself. Off, the map is finished again. A person's switch."""
    return r.send({"type": "learn", "on": bool(on), "auto": bool(auto)})


def unlearn(r):
    """Put the map back to how it was when the newest learning session began."""
    return r.send({"type": "unlearn"})


def erase(r, x0, y0, x1, y1):
    """A box of its map (mm) becomes clear floor: for a wall that was never there."""
    return r.send({"type": "erase", "x0": float(x0), "y0": float(y0), "x1": float(x1), "y1": float(y1)})


def here(r, x, y, th):
    """A person says where it stands and which way it faces (mm and rad on its map, roughly)."""
    return r.send({"type": "here", "x": float(x), "y": float(y), "th": float(th)})


def find_again(r):
    """Where it thinks it is is wrong: forget it and look again (it may turn once on the spot)."""
    return r.send({"type": "find"})


def learn_key(device_id, key):
    """A robot's drive link key, told by its device driver each time core hands it the device's secrets."""
    with _lock:
        r = _robots.get(device_id)
    if r:
        r.key = str(key or "")


def listen(r, fn):
    r.subs.append(fn)
    return lambda: fn in r.subs and r.subs.remove(fn)


# ---- the daemon's two calls
def start(plugin_loader):
    global _loader, _alive
    _loader, _alive = plugin_loader, True
    logger.info("[ROBOTICS] the fleet's keeper starts")
    acting.house(target=_keeper, name="robotics-keeper").start()


def _keeper():
    """Add-ons load after this plugin, and devices come and go: look again every few seconds, and bring back
    the robots that were on."""
    while _alive:
        try:
            refresh(force=True)
            want = set(_loader.get_plugin_state(NAME).get("on") or [])
            for r in robots():
                if r.id in want and not r.on:
                    try:
                        r.power(True)
                    except Problem as e:
                        logger.warning(f"[ROBOTICS] {r.id} stays off: {e}")
                        want.discard(r.id)
                        _loader.get_plugin_state(NAME).save("on", sorted(want))
        except Exception as e:
            logger.error(f"[ROBOTICS] keeper: {type(e).__name__}: {e}", exc_info=True)
        for _ in range(10):
            if not _alive:
                return
            time.sleep(0.5)


def shutdown():
    global _alive
    _alive = False
    logger.info(f"[ROBOTICS] shutting down, {sum(r.on for r in _robots.values())} navigator(s) running")
    with _lock:
        for r in list(_robots.values()):
            was, r.on = r.on, False              # off for now; the plugin's state still says it was on
            if was:
                r._stop_proc()
                r._close()
        _robots.clear()
