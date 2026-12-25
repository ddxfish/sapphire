"""One body's link, spoken as ROS 2, and the keeper of its map. Runs in the plugin's own env (run.py starts it).

    python bridge.py --map DIR/house.npz [--port 8767] [--ahead 0.095] [--radius 0.24] [--span 0.2]     the body, through the hub (hub.py)

--ahead: how far the lidar sits ahead of the body's own centre, in metres. Our map and its places are kept
by where the LIDAR is; ROS is told where the body's CENTRE is (base_link), because that is the point a body
turns about and the middle of the circle Nav2 takes it for. With the lidar at a car's front and base_link
left on it, the circle had to be 0.30 m to cover the tail, and a 0.28 m wide car was refused every gap
under 0.60 m (2026-12-24). --radius: the circle around that centre that covers the body (m). --span: half of
(wheelbase + track) on a body with sideways wheels (m), the lever it turns itself by; 0 = it cannot slide.

The map file is this program's. A map that exists is FINISHED: the body is found and followed on it and
nothing the lidar sees is drawn into it, so a mistake about where the body is can never turn into a wall
(on 2026-12-24 a map that was drawn on while driving grew a second front door a metre off and 12 degrees
round, and the body then believed that one). Drawing is a switch a person turns on to add rooms or mend
the map ({"type":"mapping","on":true}); with no map file a new one is drawn from the start. The file is
saved when a place changes, once a minute while drawing, and at the end. A copy as it was at the start
is kept beside it (house.before.npz). Beside the map it writes map.png and map.json, the picture a page draws.

What goes out as ROS:
  /scan   sensor_msgs/LaserScan, frame "laser": one lidar turn, straightened by the gyro, 500 even steps.
  /odom   nav_msgs/Odometry and odom -> base_link. The odometry is our own scan mapper following the scans;
          its position IS the position on the map, so map -> odom is sent as "no offset".
  The body's position is sent 50 times a second (carried on between lidar turns by its last speed).
What comes in as ROS:
  /cmd_vel  geometry_msgs/Twist -> the body's "v" command, by the full-scale speeds its hello states
          ("drive"). No message for 0.3 s = stop, and the body has its own stop reflex behind that.

What it says to the other programs on the hub (lines of JSON):
  {"type":"pose","placed":true,"x","y","th","fit","batt","nav2":bool[,"pts":[x,y,x,y,...]]}   each lidar turn
          (mm, rad, on the map; pts = what the lidar sees now, on the map, while someone watches)
  {"type":"pose","placed":false,"fit","other"}       still looking for the body on the saved map
  {"type":"pins","pins":[[x,y,th|null,name],...],"north":rad|null,"mapping":bool}   the places and whether the map is
          being drawn on, whenever one changes
  {"type":"map","v":N}                                map.png was written again
  {"type":"nav","state":"going|arrived|failed|cancelled","x","y","left":metres,"why"}   and
  {"type":"nav_path","pts":[[x,y],...]}               how a go-to is doing
What it takes from them:
  {"type":"goal","x":MM,"y":MM[,"th":RAD]}  or  {"type":"goal","cancel":true}      handed to Nav2
  {"type":"pin","op":"mark","name"}         the spot the body stands on, facing as it faces (same name = moved)
  {"type":"pin","op":"add","name","x","y"[,"th"]}    a spot picked on the map
  {"type":"pin","op":"rename","was","name"} | {"op":"delete","name"} | {"op":"face","name","th":RAD|null}
  {"type":"pin","op":"south"}               the body faces south right now: the map's compass
  {"type":"mapping","on":bool}              draw what the lidar sees into the map from now on, or stop
  {"type":"erase","x0","y0","x1","y1"}      a wall that is not there (a reflection drawn in as one): everything in this box
                                            of the map (mm, at most 4 m a side) becomes clear floor. Nav2 gets the new map at once
  {"type":"here","x","y","th"}              a person says where it stands and which way it faces (mm, rad; a click and a
                                            drag on the page, so roughly): the next scan is laid on the map near there
                                            (within 0.7 m and 35 degrees) and, if it lies well, that is where it is
  {"type":"find"}                           where it thinks it is is wrong: forget it and look again (it may turn on the spot)
  {"type":"watch"}                          send "pts" for the next 3 s, and say pins and map once more
  {"type":"move","n":N, "turn":DEG | "face":RAD | "name":"wag"}   a small move where it stands (MOVES below); {"type":"move","stop":true}

LOOKING AROUND. One lidar turn is not enough to say where the body is when its lidar sees half a circle:
two rooms can look alike, and on the house map a made-up 190 degree lidar was confidently wrong from one
spot in fourteen, where a whole turn was right fourteen times (2026-12-24). So on a body whose lidar sees
less than 270 degrees, one look is believed only when it puts the body where it was last known to be (the
usual case: Sapphire started again and the body has not moved). Anywhere else, and whenever it has not
been found after a few seconds, and nothing forbids driving (not stopped, no person at the sticks, a body that says its speeds and has a gyro),
this program turns it once on the spot, lays everything it saw together into one view of the whole room,
and looks for that on the map. If that is still not clear it slides a little to its left and turns once
more: a second viewpoint. After two tries it stands still and says so. A person stops it like any drive
(STOP), and {"type":"find"} makes it forget where it thinks it is and look again from scratch. What it
says meanwhile: {"type":"look","state":"turning|sliding|found|failed|off","done":0..1,"why"}.

LEARNING. {"type":"learn","on":true} turns drawing on for a session: the map as it is goes into a copy first
(house.learn-DATE.npz, the last five are kept; {"type":"unlearn"} puts the newest back), Nav2 is held to half
its speed, and the picture is drawn again every few seconds. With "auto":true the body also goes looking by
itself: explore.py names the nearest open edge of the map it can reach, it is sent there, and so on until no
edge is left; Nav2 gets the grown map before each trip. A person at the sticks comes first (it waits). Every
stop still stops it (the body's nose, stuck, jolt and tilt, "not moving" and "lost" here, STOP): a stop ends
the looking, and it waits for a person. {"type":"learn","on":false} ends the session: the map is finished again.
It says how it goes in the "pins" line: "learn": {"auto": bool, "left": edges, "note": words} or null.

MOVES. A turn where it stands, by so many degrees (+ is left) or to a heading on the map, and the gestures of moves.py
(a wag, a nod, a spin). This program plays them itself, by the body's gyro: Nav2 is not asked. It refuses one when the
body is stopped, a person is at the sticks, it is on a trip, it does not know where it is, or there is not the room:
the body's circle plus what the move wants must be clear of the map's walls, of floor never seen, and of what the
lidar sees now. A gesture ends facing the way it began. Any stop ends a move, and so does a person's hand on a stick.
It says {"type":"move","state":"doing|done|failed|stopped|refused","name","why","n":N} (n: the asker's own number, sent back).

NAV2'S START. Nav2's nodes are launched idle (nav.launch.py) and this program brings them up, when the body has
been found on the map and not before: Nav2 waits one minute for the body's position at its start and then gives
up for good. Every two seconds it asks Nav2's manager whether all of it is up ("nav2" in the pose line is that
answer, and a go-to is refused until it is yes). Found and not up: it says "start"; after a start that failed, or
when Nav2 has fallen, "reset" and then "start". Three starts that fail are said to the person once, and it then
tries once a minute: driving by hand never waits on any of this.

Two reasons this program stops the body itself (a KILL on the hub, which a person releases):
  NOT MOVING  ROS has asked it to travel for 3 s and it has gone under 5 cm (time in which the body's own
          nose reflex held it back does not count).
  LOST    the scans have not fitted the map for 15 turns running while ROS drove.
Lost while a person drives is not a stop: it looks for the body on the map again. Lost is 15 scans running that
do not lie on the map at all, or, on a finished map, WEAK_SCANS scans that on average lie on it poorly (under WEAK):
a body followed in the wrong room fits a little everywhere and never badly enough for the first rule.
"""
import json, math, os, queue, shutil, socket, struct, subprocess, sys, threading, time, zlib
import numpy as np
import rclpy
from rclpy.action import ActionClient
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy, HistoryPolicy
from builtin_interfaces.msg import Time
from geometry_msgs.msg import TransformStamped, Twist
from nav_msgs.msg import Odometry, Path
from sensor_msgs.msg import LaserScan
from tf2_ros import StaticTransformBroadcaster, TransformBroadcaster

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mapper as mp
from mapper import Mapper, SURE
import explore as ex
import moves as mv
try:
    from nav2_msgs.action import NavigateToPose
    from nav2_msgs.msg import SpeedLimit
    from nav2_msgs.srv import LoadMap, ManageLifecycleNodes
    from std_srvs.srv import Trigger
except ImportError:                              # no Nav2 in this env: everything but "go there" still works
    NavigateToPose = LoadMap = SpeedLimit = ManageLifecycleNodes = Trigger = None

STEPS = 500                                      # points in a LaserScan turn
NEAR, FAR = 0.15, 12.0                           # metres: nearer is the body itself
LIDAR_UP = 0.12                                  # metres above the floor (only for looks)
LOOK_AFTER, LOOK_TURN, LOOK_SLIDE = 25, 0.5, 0.5     # scans without an answer (about 3 s) before it turns to look; the turn and the slide, as shares of full speed
SWING_SLOWS = 120.0                              # deg/s2: how fast a body is taken to stop a swing (the JetAuto's wheel ramp gives 143); a gesture's
                                                 # swing is ended that much early, and a tenth of a second for the gyro's news. To be tuned on a floor.
LOOK_STILL = 10                                  # and it must have stood still that many scans: a body being carried is not set spinning in someone's hands
WEAK, WEAK_SCANS = 0.30, 30                      # see "Lost" above. Right places fit 0.6 to 0.98 standing, and 0.45 to 0.6 driving through a room the
                                                 # map no longer matches well (a living room, under a desk): 0.35 over 20 scans called that lost (2026-12-24)
nan = float("nan")
turn = lambda a: (a + math.pi) % (2 * math.pi) - math.pi
bare = lambda v: None if v is None or v != v else round(float(v), 4)      # nan has no place in JSON


def stamp(t):
    return Time(sec=int(t), nanosec=int((t - int(t)) * 1e9))


def png(path, img):
    """A grey picture (rows of bytes) as a PNG file, written whole or not at all."""
    h, w = img.shape
    rows = np.hstack([np.zeros((h, 1), np.uint8), img]).tobytes()            # each row starts with its filter byte: none
    chunk = lambda kind, data: struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    with open(path + ".part", "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))
    os.replace(path + ".part", path)


class Bridge(Node):
    def __init__(self, host, port, path, ahead=0.0, radius=0.24, span=0.0):
        super().__init__("body_bridge")
        self.path, self.ahead = path, ahead * 1000       # mm from the body's centre forward to its lidar
        self.radius, self.span = radius, span            # m: the body's circle; the lever its sideways wheels turn it by (0 = none)
        self.move, self.spun, self.yaw_last, self.yaw_t = None, 0.0, None, 0.0     # a move under way; degrees turned since the start, by the gyro
        self.rate = 0.0                                  # deg/s it is turning at, by the gyro's last two readings
        self.pose, self.vel, self.pose_t, self.tries, self.lost = None, (0.0, 0.0, 0.0), 0.0, 0, 0
        keep_all = QoSProfile(reliability=ReliabilityPolicy.RELIABLE, history=HistoryPolicy.KEEP_LAST, depth=100)
        self.scan_pub = self.create_publisher(LaserScan, "scan", keep_all)
        self.odom_pub = self.create_publisher(Odometry, "odom", 20)
        self.tf, self.fixed = TransformBroadcaster(self), StaticTransformBroadcaster(self)
        self.mapper = Mapper(near_mm=NEAR * 1000, far_mm=FAR * 1000)
        if os.path.exists(path):
            self.mapper.load(path)
            self.mapper.frozen = True                                        # see the top of this file
            shutil.copyfile(path, path.replace(".npz", ".before.npz"))       # the map as it was, in case this run spoils it
            self.get_logger().info(f"saved map loaded, {len(self.mapper.pins)} places; looking for the body on it")
        else:
            self.get_logger().info("no map yet: a new one starts where the body stands")
        a, b = TransformStamped(), TransformStamped()
        a.header.frame_id, a.child_frame_id, a.transform.rotation.w = "map", "odom", 1.0
        b.header.frame_id, b.child_frame_id = "base_link", "laser"
        b.transform.translation.x, b.transform.translation.z, b.transform.rotation.w = ahead, LIDAR_UP, 1.0
        self.fixed.sendTransform([a, b])
        self.last_cmd, self.full = 0.0, None     # full: the body's own full-scale speeds (m/s, m/s, rad/s), from its hello
        self.hub, self.asked, self.pushed, self.misfits = {}, 0.0, [], 0      # what the hub last said; m/s asked for now; (time, x, y, asked) while pushing
        self.watched, self.changed, self.kept, self.drawn, self.map_v, self.drawn_at = 0.0, 1, time.time(), 0.0, 0, 0     # changed: scans laid into the map so far
        self.fits, self.fit_log, self.fit_said = [], [], time.time()     # the last 20 fits (for "lost"); fits since the last log line
        self.learn = None                        # a learning session: {"auto", "tried": [(x, y)], "goal", "sent", "left", "note", "handed"}
        self.hint = None                         # a person's word on where it stands (x, y, th), to be tried on the next scan
        self.look_gave_up = 0.0                  # when two tries last failed
        self.look, self.looked = None, 0         # a look-around under way (see look_start); how many have failed since it was last found
        self.still, self.yaw_seen = 0, None      # scans in a row in which its heading has not changed (while it is not found)
        self.see = math.pi                       # how far to either side of its nose its lidar sees (rad), from its hello
        self.narrow = False                      # its lidar sees less than 270 degrees (from its hello): one look is not believed elsewhere
        self.anchor = self.mapper.pose if os.path.exists(path) else None     # where it was last known to be on the map
        self.jobs = queue.Queue()
        self.t0 = None                           # the body's clock against ours
        self.sock = socket.create_connection((host, port), timeout=8)
        self.sock.settimeout(None)
        self.out = threading.Lock()
        self.sock.sendall(b"i am ros\nlidar on\n")
        threading.Thread(target=self.listen, daemon=True).start()
        self.create_subscription(Twist, "cmd_vel", self.drive, 10)
        self.goal, self.going, self.serial, self.told, self.planned = None, None, 0, 0.0, 0.0
        self.nav_up, self.nav_busy, self.nav_tries, self.nav_at = False, False, 0, 0.0     # Nav2: all of it is up; a start or reset is under way; starts asked for since it was last up; when the last was
        if NavigateToPose:
            self.nav = ActionClient(self, NavigateToPose, "navigate_to_pose")
            self.nav_active = self.create_client(Trigger, "lifecycle_manager_navigation/is_active")
            self.nav_manage = self.create_client(ManageLifecycleNodes, "lifecycle_manager_navigation/manage_nodes")
            self.map_door = self.create_client(LoadMap, "map_server/load_map")
            self.limit = self.create_publisher(SpeedLimit, "speed_limit", 1)
            self.create_subscription(Path, "plan", self.plan, 5)
        self.create_timer(0.02, self.pump)
        self.create_timer(0.02, self.now_pose)
        self.create_timer(0.1, self.watchdog)
        self.create_timer(0.05, self.move_step)
        self.create_timer(2.0, self.housekeeping)

    def say(self, m):
        with self.out:
            self.sock.sendall((json.dumps(m) + "\n").encode() if isinstance(m, dict) else m)

    # ---- in from the hub
    def listen(self):
        for line in self.sock.makefile("r"):
            if line.startswith("{"):
                try:
                    self.jobs.put(json.loads(line))
                except ValueError:
                    pass
        self.jobs.put({"type": "gone"})

    def pump(self):
        while not self.jobs.empty():
            m = self.jobs.get()
            kind = m.get("type")
            if kind == "gone":
                self.get_logger().error("the hub is gone: leaving")
                raise SystemExit
            if kind == "hub":
                if m.get("killed") and not self.hub.get("killed") and self.going:
                    self.going.cancel_goal_async()      # stopped by a person or a reflex: the goal is dropped with it
                self.hub = m
            elif kind == "hello":
                d = m.get("drive") or {}
                self.full = (d["fwd_mps"], d["side_mps"], math.radians(d["turn_dps"])) if {"fwd_mps", "side_mps", "turn_dps"} <= set(d) else None
                self.narrow = float((m.get("lidar") or {}).get("fov_deg") or 360) < 270
                self.see = math.radians(float((m.get("lidar") or {}).get("fov_deg") or 360) / 2)
                self.get_logger().info(f"body {m.get('name')}: " + ("full scale " + str(d) if self.full else "states no speeds of its own: ROS may not drive it")
                                       + (", its lidar sees part of a circle: it turns to be sure where it is" if self.narrow else ""))
            elif kind == "goal" and NavigateToPose:
                self.go(m)
            elif kind == "pin":
                try:
                    self.pin(m)
                except (KeyError, TypeError, ValueError) as e:
                    self.get_logger().warning(f"a place message that could not be read: {e}")
            elif kind in ("learn", "mapping"):   # "mapping" is the first name the page gave it
                self.learning(bool(m.get("on")), bool(m.get("auto")))
            elif kind == "unlearn":
                self.unlearn()
            elif kind == "erase":
                try:
                    self.erase(*(float(m[k]) for k in ("x0", "y0", "x1", "y1")))
                except (KeyError, TypeError, ValueError) as e:
                    self.get_logger().warning(f"an erase that could not be read: {e}")
            elif kind == "here":
                try:
                    self.hint = (float(m["x"]), float(m["y"]), float(m["th"]))
                except (KeyError, TypeError, ValueError):
                    continue
                self.look_end("off")
                self.tries, self.pose, self.vel, self.fits = 0, None, (0.0, 0.0, 0.0), []
                self.mapper.placed = False
            elif kind == "find":
                self.get_logger().warning("asked to forget where it is and look again")
                self.look_end("off")
                self.looked, self.tries, self.pose, self.vel, self.fits = 0, LOOK_AFTER, None, (0.0, 0.0, 0.0), []
                self.mapper.placed, self.anchor = False, None    # a person says it is NOT where it thinks: nowhere is "where it was left" now
            elif kind == "move":
                try:
                    self.move_start(m)
                except (KeyError, TypeError, ValueError) as e:
                    self.get_logger().warning(f"a move that could not be read: {e}")
            elif kind == "watch":
                self.watched = time.time() + 3
                if m.get("all"):
                    self.tell_pins()
                    self.say({"type": "map", "v": self.map_v})
            elif kind == "scan":
                now = self.get_clock().now().nanoseconds / 1e9
                if self.t0 is None or now - (self.t0 + m["t"]) > 0.5:
                    self.t0 = now - m["t"]       # body clock -> ours, by the first scan (or after a long stall)
                if m.get("yaw") is not None:
                    if self.yaw_last is not None:
                        step = (m["yaw"] - self.yaw_last + 180) % 360 - 180
                        self.spun, self.rate = self.spun + step, step / max(time.time() - self.yaw_t, 0.02)
                    self.yaw_last, self.yaw_t = m["yaw"], time.time()
                self.scan(m, self.t0 + m["t"])

    # ---- one lidar turn out
    def place(self, when, x, y, th):
        """Send the body's position as the odom -> base_link transform; returns it for the odometry message.
        x, y (mm) and th (rad) are the LIDAR's, as our map keeps them; base_link is the body's centre behind it."""
        x, y = x - self.ahead * math.cos(th), y - self.ahead * math.sin(th)
        tf = TransformStamped()
        tf.header.stamp, tf.header.frame_id, tf.child_frame_id = when, "odom", "base_link"
        tf.transform.translation.x, tf.transform.translation.y = x / 1000, y / 1000
        tf.transform.rotation.z, tf.transform.rotation.w = math.sin(th / 2), math.cos(th / 2)
        self.tf.sendTransform(tf)
        return tf

    def now_pose(self):
        if self.pose is None:
            return
        now = self.get_clock().now()
        dt = min(max(now.nanoseconds / 1e9 - self.pose_t, 0.0), 0.25)
        self.place(now.to_msg(), *(p + v * dt for p, v in zip(self.pose, self.vel)))

    def scan(self, m, t):
        mapper = self.mapper
        if not mapper.placed:                    # a saved map: nothing to say until the body is found on it
            if self.hint:                        # a person said where it stands: does this scan lie on the map near there?
                (hx, hy, hth), self.hint = self.hint, None
                p, fit = mapper.settle(m, (hx, hy, hth), floor=0.4, reach=700, swing=35)
                self.get_logger().info(f"a person placed it at {hx:.0f}, {hy:.0f} mm: " + (f"taken, fit {fit:.2f} at {p[0]:.0f}, {p[1]:.0f}" if mapper.placed else f"what it sees does not lie on the map there (fit {fit:.2f})"))
                self.say({"type": "note", "text": f"Placed (it lies {round(fit * 100)}% on the map there)." if mapper.placed else
                          f"What its lidar sees does not lie on the map there ({round(fit * 100)}%): try nearer the real spot, or turn the arrow."})
                if mapper.placed:
                    self.looked, self.anchor = 0, mapper.pose
                return
            if self.look:
                return self.look_step(m)
            yaw = m.get("yaw")
            self.still = self.still + 1 if yaw is not None and self.yaw_seen is not None and abs((yaw - self.yaw_seen + 180) % 360 - 180) < 0.5 else 0
            self.yaw_seen = yaw
            self.tries += 1
            if self.tries % 5 == 1:
                was, (p, fit, other) = self.anchor, mapper.locate(m)
                home = bool(mapper.placed and was and math.hypot(p[0] - was[0], p[1] - was[1]) < 400 and abs(turn(p[2] - was[2])) < math.radians(20))
                if mapper.placed and self.narrow and not home:   # a clear answer somewhere else, from half a circle: not believed (see LOOKING AROUND)
                    mapper.placed, self.tries = False, max(self.tries, LOOK_AFTER)
                    if was:
                        mapper.laid = was
                self.get_logger().info(f"on the saved map: {'found where it was left' if mapper.placed and home else 'found' if mapper.placed else 'one look says somewhere else: it must turn to be sure' if p is not None and fit - other >= 0.15 and fit >= 0.55 else 'not sure yet'} (fit {fit:.2f}, next best {other:.2f})")
                if mapper.placed:
                    self.looked = 0
                else:
                    self.say({"type": "pose", "placed": False, "fit": round(fit, 2), "other": round(other, 2), "batt": m.get("batt", 0)})
            if not mapper.placed and self.tries >= LOOK_AFTER and self.still >= LOOK_STILL:
                self.look_start(m)
            return
        before = mapper.pose
        x, y, th = mapper.add(m)
        self.changed += bool(mapper.fresh)
        px, py = mapper.points                   # mm, the body's frame, straightened to the end of the turn
        when = stamp(t)
        if self.pose is not None and t > self.pose_t:
            dt = t - self.pose_t
            self.vel = ((x - before[0]) / dt, (y - before[1]) / dt, turn(th - before[2]) / dt)
        self.pose, self.pose_t = (x, y, th), t
        tf = self.place(when, x, y, th)
        od = Odometry()
        od.header, od.child_frame_id = tf.header, "base_link"
        od.pose.pose.position.x, od.pose.pose.position.y = tf.transform.translation.x, tf.transform.translation.y
        od.pose.pose.orientation = tf.transform.rotation
        c, s_ = math.cos(th), math.sin(th)       # speeds in the body's own frame, as Nav2 expects
        od.twist.twist.linear.x = (c * self.vel[0] + s_ * self.vel[1]) / 1000
        od.twist.twist.linear.y = (-s_ * self.vel[0] + c * self.vel[1] - self.vel[2] * self.ahead) / 1000    # the lidar swings sideways when the body turns; its centre does not
        od.twist.twist.angular.z = self.vel[2]
        self.odom_pub.publish(od)
        s = LaserScan()
        s.header.stamp, s.header.frame_id = when, "laser"
        s.angle_min, s.angle_increment = -math.pi, 2 * math.pi / STEPS
        s.angle_max = s.angle_min + s.angle_increment * (STEPS - 1)
        s.scan_time, s.time_increment = 0.1, 0.0                 # straightened: every ray as from one moment
        s.range_min, s.range_max = NEAR, FAR
        ranges = np.full(STEPS, np.inf, np.float32)
        r = np.hypot(px, py) / 1000
        k = ((np.arctan2(py, px) + math.pi) / s.angle_increment).astype(int) % STEPS
        np.minimum.at(ranges, k, r)
        # "inf" = this beam looked and met nothing: Nav2 clears along it (inf_is_valid in nav2.yaml), so a mark left by a
        # glint or by someone who walked on does not stay. Where the lidar cannot look at all it says "nan": no word either way.
        ranges[np.abs(s.angle_min + s.angle_increment * np.arange(STEPS)) > self.see] = np.nan
        s.ranges = ranges.tolist()
        self.scan_pub.publish(s)
        fit = mapper.fit[-1] if mapper.fit else 1.0
        said = {"type": "pose", "placed": True, "x": round(x), "y": round(y), "th": round(th, 4), "fit": round(float(fit), 2),
                "batt": m.get("batt", 0), "nav2": self.nav_up, "goto": "up" if self.nav_up else "starting" if NavigateToPose and self.nav_manage.service_is_ready() else "none"}
        if time.time() < self.watched and len(px):
            wx, wy = mp.world((x, y, th), px, py)
            step = max(1, len(px) // 250)
            said["pts"] = np.stack([wx[::step], wy[::step]], 1).round().astype(int).ravel().tolist()
        self.say(said)
        self.watch(m, t, x, y)
        self.lost = self.lost + 1 if fit < SURE else 0
        if fit >= 0.5:
            self.anchor = (x, y, th)             # followed well here: the place it is known to be
        self.fits = (self.fits + [float(fit)])[-WEAK_SCANS:]
        self.fit_log.append(float(fit))
        weak = mapper.frozen and len(self.fits) == WEAK_SCANS and sum(self.fits) / WEAK_SCANS < WEAK
        if self.lost >= 15 or weak:              # the scans do not lie on the map: look for the body again
            self.get_logger().warning(f"lost the body's place on the map (last {len(self.fits)} fits average {sum(self.fits) / len(self.fits):.2f}): looking for it again")
            self.lost, self.tries, self.pose, self.vel, self.fits = 0, 0, None, (0.0, 0.0, 0.0), []
            mapper.placed = False

    # ---- looking around to find itself (see the top of the file)
    def look_start(self, m):
        hub, person = self.hub, self.hub.get("driver") not in ("", "ros", None)
        if person:
            self.looked = 0                      # a person is moving it: afterwards it is somewhere new, and may look again
        if self.looked >= 2 and time.time() - self.look_gave_up > 120:
            self.looked = 0                      # two minutes on, the room may have changed (a door, people): it may try again
        if self.looked >= 2 or person or hub.get("killed") or not hub.get("car") or not self.full or m.get("yaw") is None:
            return
        self.look = {"ref": m["yaw"], "last": m["yaw"], "turned": 0.0, "scans": [], "t0": time.time(), "slide": 1.5 if self.looked else 0.0}
        self.get_logger().info("not sure where it is: " + ("sliding aside and turning once more" if self.looked else "turning once to see the whole room"))

    def look_end(self, state, why=""):
        if self.look:
            self.say(b"stop\n")
        if self.look or state != "off":
            self.say({"type": "look", "state": state, "why": why})
        self.look, self.last_cmd, self.asked = None, 0.0, 0.0
        if why:
            self.get_logger().warning("looking around: " + why)

    def look_step(self, m):
        k, yaw = self.look, m.get("yaw")
        person = self.hub.get("driver") not in ("", "ros", None)
        if self.hub.get("killed") or person or yaw is None:
            self.tries = 0                       # stopped, or a person took the sticks: not a failed try. It asks again later
            return self.look_end("off", "stopped" if self.hub.get("killed") else "a person is driving")
        if k["slide"] > 0:                       # a second viewpoint: a little to its left first (its own nose reflex guards the way)
            if time.time() - k["t0"] < k["slide"]:
                self.say(f"v 0 {LOOK_SLIDE} 0\n".encode())
                return self.say({"type": "look", "state": "sliding", "done": 0.0})
            k.update(slide=0.0, ref=yaw, last=yaw, turned=0.0, scans=[], t0=time.time())
        k["turned"] += (yaw - k["last"] + 180) % 360 - 180
        k["last"] = yaw
        k["scans"].append((yaw, m["a"], m["d"]))
        if time.time() - k["t0"] > 4 and abs(k["turned"]) < 10:
            self.looked, self.look_gave_up = 2, float("inf")     # on a stand or held: it does not try again by itself (wheels spinning
            return self.look_end("failed", "it was told to turn and did not (lifted, blocked or switched off?)")   # every two minutes while it charges); a person driving it, or Find itself again, lets it
        if time.time() - k["t0"] > 45:
            self.looked += 1
            return self.look_end("failed", "the turn took too long")
        if abs(k["turned"]) < 365:
            self.say(f"v 0 0 {LOOK_TURN}\n".encode())
            return self.say({"type": "look", "state": "turning", "done": round(min(1.0, abs(k["turned"]) / 365), 2)})
        self.say(b"stop\n")
        k["rest"] = k.get("rest", 0) + 1
        if k["rest"] < 5:                        # let it come to rest: the look that settles where it is must be a sharp one
            return
        whole = mp.join(k["scans"], NEAR * 1000, FAR * 1000)     # as seen from the heading the turn began at
        # The whole room says WHICH place, by its lead over the next one (its own fit is low: the lidar swings round the
        # body's centre during the turn and blurs the view: 0.42 against 0.21 on the JetAuto, 2026-12-24). The scan in
        # hand then says exactly where, and must lie well there.
        pose, fit, other = self.mapper.locate(whole, floor=9.0)              # floor 9: never settled by this call itself
        single = 0.0
        # Its lead: well ahead of the next place in plain terms AND by proportion. Right answers on the floor so far:
        # 0.42/0.21, 0.43/0.23, 0.41/0.19, 0.37/0.17 and, in a room the map no longer matches well, 0.37/0.24, which a
        # flat 0.15 turned away. An unsure whole turn in the simulation was 0.66/0.60.
        if pose is not None and fit >= 0.30 and fit - other >= 0.10 and fit >= 1.4 * other:
            _, single = self.mapper.settle(m, (pose[0], pose[1], pose[2] + math.radians(yaw - k["scans"][0][0])))
        self.get_logger().info(f"the whole room, {len(whole['d'])} points from {len(k['scans'])} scans: fit {fit:.2f}, next best place {other:.2f}"
                               + (f"; one look there fits {single:.2f}: {'found' if self.mapper.placed else 'not well enough'}" if single else ": no clear lead")
                               + (f" at {pose[0]:.0f}, {pose[1]:.0f} mm" if pose is not None else ""))
        if not self.mapper.placed:
            self.looked += 1
            self.look_gave_up = time.time()
            self.tries = 0                       # a pause of single looks, then the second try (a slide and a turn), then it stands
            return self.look_end("failed" if self.looked >= 2 else "off", "two turns and it still cannot tell where it is: drive it to a more open spot" if self.looked >= 2 else "")
        self.looked = 0
        self.look_end("found")

    def watch(self, m, t, x, y):
        """The two reasons this program stops the body (see the top of the file). Once a lidar turn."""
        ours = self.hub.get("driver") == "ros" and not self.hub.get("killed") and not self.move    # a gesture is not travel: neither rule is for it
        self.misfits = self.misfits + 1 if ours and self.mapper.fit and self.mapper.fit[-1] < SURE else 0
        if self.misfits >= 15:
            self.misfits = 0
            self.say(b"kill lost on the map: the walls have not fitted for 15 scans\n")
        if not ours or self.asked < 0.08 or "nose" in m:
            self.pushed = []
            return
        self.pushed.append((t, x, y, self.asked))
        if t - self.pushed[0][0] >= 3.0:
            t0, x0, y0, _ = self.pushed[0]
            meant = sum(p[3] for p in self.pushed) / len(self.pushed) * (t - t0)
            moved = math.hypot(x - x0, y - y0) / 1000
            self.pushed = self.pushed[1:]
            if meant >= 0.3 and moved < 0.05:
                self.pushed = []
                self.say(f"kill not moving: asked to go {meant:.1f} m in 3 s and went {moved * 100:.0f} cm\n".encode())

    # ---- the map and its places
    def keep(self):
        m = self.mapper
        if m.placed and m.n > 10:
            m.save(self.path.replace(".npz", ".part.npz"))
            os.replace(self.path.replace(".npz", ".part.npz"), self.path)
        self.kept = time.time()

    def picture(self):
        m = self.mapper
        seen = m.seen.copy()
        seen[[0, -1], :] = seen[:, [0, -1]] = False                          # far beams pile up on the grid's own edge: not part of the picture
        ii, jj = np.nonzero(seen)
        if not len(ii):
            return
        i0, i1, j0, j1 = max(ii.min() - 8, 0), min(ii.max() + 8, mp.SIZE - 1), max(jj.min() - 8, 0), min(jj.max() + 8, mp.SIZE - 1)
        img = np.zeros((i1 - i0 + 1, j1 - j0 + 1), np.uint8)                 # 0 = never seen
        img[m.seen[i0:i1 + 1, j0:j1 + 1]] = 128                              # floor
        img[mp.walls(m.L)[i0:i1 + 1, j0:j1 + 1]] = 255                       # wall (without the dots: mapper.walls)
        here = os.path.dirname(self.path)
        png(os.path.join(here, "map.png"), img)
        self.map_v += 1
        # a pixel (column, row) is the spot x = (org - i0 - row) * res, y = (org - j0 - column) * res, in mm: ahead is up, left is left
        with open(os.path.join(here, "map.json.part"), "w") as f:
            json.dump({"v": self.map_v, "i0": int(i0), "j0": int(j0), "w": int(img.shape[1]), "h": int(img.shape[0]), "res": mp.RES, "org": mp.ORG}, f)
        os.replace(os.path.join(here, "map.json.part"), os.path.join(here, "map.json"))
        self.say({"type": "map", "v": self.map_v})

    def erase(self, x0, y0, x1, y1):
        """A box of the map (mm) becomes clear floor: for walls that were never there."""
        if abs(x1 - x0) > 4000 or abs(y1 - y0) > 4000:
            return self.say({"type": "note", "text": "That box is larger than 4 m a side: erase a smaller piece at a time."})
        m = self.mapper
        (i0, i1), (j0, j1) = sorted((int(mp.cell(x0)), int(mp.cell(x1)))), sorted((int(mp.cell(y0)), int(mp.cell(y1))))
        gone = int((m.L[i0:i1 + 1, j0:j1 + 1] >= mp.WALL).sum())
        m.L[i0:i1 + 1, j0:j1 + 1] = np.minimum(m.L[i0:i1 + 1, j0:j1 + 1], -1.2)
        m.seen[i0:i1 + 1, j0:j1 + 1] = True
        m.fields = m._fields()                   # what it follows itself by, made again without those walls
        self.get_logger().warning(f"erased {gone} wall cells in a box of {abs(x1 - x0) / 1000:.2f} x {abs(y1 - y0) / 1000:.2f} m")
        self.keep()
        self.picture()
        self.to_nav2()
        self.say({"type": "note", "text": f"Erased {gone * 2.5:.0f} cm of wall marks. The map from before this start is kept as house.before.npz."})

    # ---- learning the house (see LEARNING at the top of the file)
    def learning(self, on, auto=False, why=""):
        here = os.path.dirname(self.path)
        if on and not self.learn and os.path.exists(self.path):
            self.keep()
            shutil.copyfile(self.path, os.path.join(here, time.strftime("house.learn-%Y%m%d-%H%M%S.npz")))
            for old in sorted(f for f in os.listdir(here) if f.startswith("house.learn-"))[:-5]:
                os.remove(os.path.join(here, old))
        if on:
            was = self.learn or {}
            self.learn = {"auto": auto, "tried": was.get("tried", []), "goal": None, "sent": 0.0, "left": None, "handed": -1,
                          "note": "looking for an open edge" if auto else ""}
            if was.get("auto") and not auto and self.going:
                self.going.cancel_goal_async()   # from "by itself" to "while I drive": the trip under way is dropped
        else:
            if self.learn and self.learn["auto"] and self.going:
                self.going.cancel_goal_async()
            self.learn = None
        self.mapper.frozen = not on
        self.get_logger().warning("learning: " + (("by itself" if auto else "while a person drives") if on else "over") + (f" ({why})" if why else ""))
        self.slow()
        self.keep()
        self.picture()
        if not on:
            self.to_nav2()                       # what was learned is what Nav2 plans on from now
        self.tell_pins()
        if why:
            self.say({"type": "note", "text": "Learning ended: " + why})

    def slow(self):
        """Nav2 at half speed while the map is being drawn on (0 = its own top speed again)."""
        if SpeedLimit:
            self.limit.publish(SpeedLimit(percentage=True, speed_limit=50.0 if self.learn else 0.0))

    def unlearn(self):
        """Put back the map as it was when the newest learning session began. Places and the compass stay."""
        here = os.path.dirname(self.path)
        kept = sorted(f for f in os.listdir(here) if f.startswith("house.learn-"))
        if not kept:
            return self.say({"type": "note", "text": "There is no learning session to undo."})
        if self.learn:
            self.learning(False)
        z, m = np.load(os.path.join(here, kept[-1])), self.mapper
        m.L, m.seen = z["L"].astype(np.float32), np.unpackbits(z["seen"]).astype(bool).reshape(mp.SIZE, mp.SIZE)
        m.fields = m._fields()
        os.remove(os.path.join(here, kept[-1]))
        self.get_logger().warning(f"the map was put back to {kept[-1]}")
        self.keep()
        self.picture()
        self.to_nav2()
        self.say({"type": "note", "text": "The map is as it was before that learning session (" + kept[-1][12:-4] + ")."})

    def explore(self):
        """One look at where to go next, every two seconds while it learns by itself."""
        k, hub = self.learn, self.hub
        if hub.get("killed"):
            return self.learning(False, why="it was stopped: " + (hub.get("why") or "no reason given") + ". Free it, look at the map, and start again if it is right.")
        if hub.get("driver") not in ("", "ros", None) or self.pose is None or not self.mapper.placed or self.look:
            return                               # a person has the sticks, or it is finding itself: it waits
        if not self.nav_up:
            k["note"] = "waiting for the navigator (learning by itself needs a map to start from)"
            return self.tell_pins()
        if k["goal"]:
            if time.time() - k["sent"] > 150:    # a trip that neither ends nor fails: dropped, and not tried again
                self.going and self.going.cancel_goal_async()
                k["tried"].append(k["goal"])
                k["goal"] = None
            return
        if k["handed"] != self.changed:          # the map has grown since Nav2 last had it
            k["handed"] = self.changed
            self.to_nav2()
        goal, left = ex.pick(self.mapper.L, self.mapper.seen, self.pose[:2], k["tried"])
        if goal is None:
            return self.learning(False, why="no open edge is left that it can reach. The house is learned as far as it can get.")
        k.update(goal=goal, sent=time.time(), left=left, note=f"going to an open edge, {left} left")
        self.get_logger().info(f"learning: to the edge at {goal[0]:.0f}, {goal[1]:.0f} mm, {left} to choose from")
        self.go({"x": goal[0], "y": goal[1]})
        self.tell_pins()

    def to_nav2(self):
        """Give Nav2 the map as it is now (its own copy was made when the navigator started)."""
        if not LoadMap or not os.path.exists(self.path):
            return
        here = os.path.dirname(self.path)
        made = subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "map2ros.py"), self.path,
                               os.path.join(here, "nav-house")], capture_output=True, text=True)
        if made.returncode or not self.map_door.service_is_ready():
            return self.get_logger().warning("Nav2 was not given the new map: " + (made.stderr.strip()[-200:] or "its map server is not up (go-to plans on it after the next start)"))
        self.map_door.call_async(LoadMap.Request(map_url=os.path.join(here, "nav-house.yaml")))
        self.get_logger().info("Nav2 was handed the map as it is now")

    def nav_tend(self):
        """See NAV2'S START at the top of the file. Every two seconds."""
        if not NavigateToPose or not self.nav_manage.service_is_ready() or not self.nav_active.service_is_ready():
            return
        self.nav_active.call_async(Trigger.Request()).add_done_callback(self.nav_heard)
        if self.nav_up or self.nav_busy or self.pose is None or time.time() - self.nav_at < (5 if self.nav_tries < 3 else 60):
            return
        self.nav_busy, self.nav_at, again = True, time.time(), self.nav_tries > 0
        self.nav_tries += 1
        self.get_logger().info("Nav2: " + ("reset, then start" if again else "start") + f" (try {self.nav_tries})")
        if self.nav_tries == 4:
            self.say({"type": "note", "text": "Its go-to has not come up after three tries: driving by hand works; the navigator's log says why."})
        start = lambda *_: self.nav_manage.call_async(ManageLifecycleNodes.Request(command=ManageLifecycleNodes.Request.STARTUP)).add_done_callback(self.nav_started)
        if again:
            self.nav_manage.call_async(ManageLifecycleNodes.Request(command=ManageLifecycleNodes.Request.RESET)).add_done_callback(start)
        else:
            start()

    def nav_started(self, future):
        ok = bool(future.result() and future.result().success)
        self.get_logger().info("Nav2: " + ("all of it is up" if ok else "the start failed; it is tried again"))
        self.nav_busy = False

    def nav_heard(self, future):
        up = bool(future.result() and future.result().success)
        if up != self.nav_up:
            self.get_logger().info("Nav2 is up: go-to works" if up else "Nav2 is no longer up")
        self.nav_up = up
        if up:
            self.nav_tries = 0

    def housekeeping(self):
        self.nav_tend()
        if self.learn:
            self.slow()                          # said again and again: Nav2 keeps the last word, and a start of its own would forget it
            if self.learn["auto"]:
                self.explore()
        if self.fit_log and time.time() - self.fit_said > 10:       # how well it has been lying on the map: what WEAK is tuned from
            f = self.fit_log
            self.get_logger().info(f"fit over {len(f)} scans: average {sum(f) / len(f):.2f}, lowest {min(f):.2f}" + (", driven by " + self.hub["driver"] if self.hub.get("driver") else ""))
            self.fit_log, self.fit_said = [], time.time()
        if self.changed != self.drawn_at and time.time() - self.drawn > (3 if self.learn else 10):
            self.drawn_at, self.drawn = self.changed, time.time()
            self.picture()
        if not self.mapper.frozen and time.time() - self.kept > 60:
            self.keep()

    def tell_pins(self):
        self.say({"type": "pins", "pins": [[round(p[0]), round(p[1]), bare(p[2]), p[3]] for p in self.mapper.pins], "north": bare(self.mapper.north), "mapping": not self.mapper.frozen,
                  "learn": {k: self.learn[k] for k in ("auto", "left", "note")} if self.learn else None})

    def pin(self, m):
        pins, op = self.mapper.pins, m.get("op")
        name = " ".join(str(m.get("name") or "").split())[:40]
        find = lambda n: next((p for p in pins if p[3].lower() == " ".join(str(n or "").split()).lower()), None)
        if op in ("mark", "south") and self.pose is None:
            return self.say({"type": "note", "text": "the body has not been found on the map yet"})
        if op in ("mark", "add"):
            x, y, th = self.pose if op == "mark" else (float(m["x"]), float(m["y"]), nan if m.get("th") is None else float(m["th"]))
            name = name or next(f"place {k}" for k in range(len(pins) + 1, 999) if not find(f"place {k}"))
            was = find(name)
            if was:                              # a name that exists: the place moves here
                was[:3] = [x, y, th]
            else:
                pins.append([x, y, th, name])
        elif op == "rename":
            was = find(m.get("was"))
            if was and name and (not find(name) or find(name) is was):
                was[3] = name
        elif op == "delete":
            if find(name):
                pins.remove(find(name))
        elif op == "face":
            if find(name):
                find(name)[2] = nan if m.get("th") is None else float(m["th"])
        elif op == "south":
            self.mapper.north = turn(self.pose[2] + math.pi)     # it faces south: north is straight behind it
        else:
            return
        self.keep()
        self.tell_pins()

    # ---- go there
    def tell(self, state, why="", left=None):
        if state != "going" and self.learn and self.learn.get("goal"):       # a learning trip ended, however: that edge is not gone for again
            self.learn["tried"].append(self.learn["goal"])
            self.learn["goal"] = None
        m = {"type": "nav", "state": state, "why": why}
        if self.goal:
            m["x"], m["y"] = self.goal
        if left is not None:
            m["left"] = round(left, 2)
        self.say(m)

    def go(self, m):
        if m.get("cancel"):
            if self.going:
                self.going.cancel_goal_async()
            return
        self.goal = (float(m["x"]), float(m["y"]))
        self.move_end("stopped", "it was sent somewhere")
        if self.pose is None:
            return self.tell("failed", "the body has not been found on the map yet")
        if not self.full:
            return self.tell("failed", "this body does not state its speeds, so the navigator may not drive it")
        if not self.nav_up:
            return self.tell("failed", "its go-to is not up yet (it starts when the body has been found on its map; with no map there is none)")
        if self.hub.get("killed"):
            return self.tell("failed", "the body is stopped: " + (self.hub.get("why") or "a person must free it"))
        g = NavigateToPose.Goal()
        g.pose.header.frame_id = "map"
        yaw = m.get("th")
        if yaw is None:
            yaw = math.atan2(self.goal[1] - self.pose[1], self.goal[0] - self.pose[0])   # no facing asked for: arrive facing the way it came
        # the goal is where the LIDAR should come to stand (a place is marked by it): the body's centre goes behind that
        g.pose.pose.position.x = (self.goal[0] - self.ahead * math.cos(yaw)) / 1000
        g.pose.pose.position.y = (self.goal[1] - self.ahead * math.sin(yaw)) / 1000
        g.pose.pose.orientation.z, g.pose.pose.orientation.w = math.sin(yaw / 2), math.cos(yaw / 2)
        self.serial += 1
        serial = self.serial
        self.tell("going")
        self.nav.send_goal_async(g, feedback_callback=self.progress).add_done_callback(lambda f: self.accepted(f, serial))

    def accepted(self, future, serial):
        handle = future.result()
        if serial != self.serial:
            return                               # a newer goal has taken its place
        if not handle.accepted:
            return self.tell("failed", "Nav2 would not take that goal")
        self.going = handle
        handle.get_result_async().add_done_callback(lambda f: self.arrived(f, serial))

    def arrived(self, future, serial):
        if serial != self.serial:
            return
        self.going = None
        status = future.result().status          # 4 succeeded, 5 cancelled, 6 aborted
        self.tell({4: "arrived", 5: "cancelled"}.get(status, "failed"), "" if status in (4, 5) else "the navigator gave up on the way")

    def progress(self, fb):
        if time.time() - self.told > 0.5:
            self.told = time.time()
            self.tell("going", left=fb.feedback.distance_remaining)

    def plan(self, msg):
        if time.time() - self.planned > 1.0 and msg.poses:
            self.planned = time.time()
            step = max(1, len(msg.poses) // 60)
            pts = [[round(p.pose.position.x * 1000), round(p.pose.position.y * 1000)] for p in msg.poses[::step]]
            self.say({"type": "nav_path", "pts": pts})

    # ---- small moves where it stands (see MOVES at the top of the file, and moves.py)
    def room(self):
        """Metres from the body's centre to the nearest thing: a wall of its map, floor it has never seen, or what its lidar sees now."""
        x, y, th = self.pose
        cx, cy = x - self.ahead * math.cos(th), y - self.ahead * math.sin(th)
        i, j, r = int(mp.cell(cx)), int(mp.cell(cy)), 60
        i0, j0 = max(i - r, 0), max(j - r, 0)
        shut = (mp.walls(self.mapper.L) | ~self.mapper.seen)[i0:i + r + 1, j0:j + r + 1]
        ii, jj = np.nonzero(shut)
        near = [r * mp.RES / 1000]
        if len(ii):
            near.append(float(np.hypot(ii + i0 - i, jj + j0 - j).min()) * mp.RES / 1000)
        px, py = self.mapper.points
        if len(px):
            near.append(float(np.hypot(px + self.ahead, py).min()) / 1000)
        return min(near)

    def move_start(self, m):
        if m.get("stop"):
            return self.move_end("stopped", "called off")
        n, name, hub = m.get("n"), str(m.get("name") or ""), self.hub
        no = lambda why: self.say({"type": "move", "state": "refused", "name": name, "why": why, "n": n})
        if name and name not in mv.MOVES:
            return no(f"it knows no move '{name}'")
        if hub.get("killed"):
            return no("it is stopped: " + (hub.get("why") or "a person must free it"))
        if hub.get("driver") not in ("", "ros", None):
            return no("a person is driving it")
        if not hub.get("car") or not self.full or time.time() - self.yaw_t > 1.0:
            return no("its body does not answer (or has no gyro to turn by)")
        if self.look or self.pose is None or not self.mapper.placed:
            return no("it does not know where it is on its map yet")
        if self.going or (self.learn and self.learn["auto"]):
            return no("it is on a trip: stop that first")
        if self.move:
            return no(f"it is in the middle of its '{self.move['name']}'")
        k = {"n": n, "name": name or "turn", "i": 0, "t0": None, "spun0": self.spun, "home": bool(name), "face": None, "fixes": 0, "sharp": 0}
        if name:
            spec = mv.MOVES[name]
            if spec.get("sideways") and not (self.full[1] and self.span):
                return no("this body cannot slide sideways")
            k["steps"], want = list(spec["steps"]), spec["room"]
            k["sharp"] = len(k["steps"])             # a gesture's turns are swings: no slowing into them
        else:
            if m.get("face") is not None:
                k["face"] = float(m["face"])
                deg = math.degrees(turn(k["face"] - self.pose[2]))
            else:
                deg = max(-360.0, min(360.0, float(m["turn"])))
            k["steps"], want = [("turn", deg, 45), ("wait", 0.4)], mv.TURN_ROOM
        have = self.room()
        if have < self.radius + want:
            return no(f"there is not the room here: the nearest thing is {have:.2f} m from its middle, and this wants {self.radius + want:.2f} m clear")
        self.move = k
        self.get_logger().info(f"move: {k['name']}" + (f" ({k['steps'][0][1]:+.0f} degrees)" if not name else "") + f", {have:.2f} m of room")
        self.say({"type": "move", "state": "doing", "name": k["name"], "n": n})

    def move_end(self, state, why=""):
        k, self.move = self.move, None
        if not k:
            return
        self.say(b"stop\n")
        self.say({"type": "move", "state": state, "name": k["name"], "why": why, "n": k["n"]})
        self.get_logger().info(f"move: {k['name']} {state}" + (f" ({why})" if why else ""))

    def move_step(self):
        """Twenty times a second while a move is under way: the step in hand, as one "v" to the body."""
        k, hub, now = self.move, self.hub, time.time()
        if not k:
            return
        if hub.get("killed") or hub.get("driver") not in ("", "ros", None):
            return self.move_end("stopped", ("it was stopped: " + (hub.get("why") or "")) if hub.get("killed") else "a person took the sticks")
        if now - self.yaw_t > 1.0 or not self.mapper.placed or self.pose is None:
            return self.move_end("failed", "its lidar went quiet" if now - self.yaw_t > 1.0 else "it lost its place on the map")
        if k["i"] >= len(k["steps"]):
            off = math.degrees(turn(k["face"] - self.pose[2])) if k["face"] is not None else 0.0
            if abs(off) > 3 and k["fixes"] < 2:       # the gyro's turn, checked against the map: one or two small ones to finish
                k["fixes"] += 1
                k["steps"] += [("turn", off, 30), ("wait", 0.4)]
            elif k["home"] and abs((k["spun0"] - self.spun + 180) % 360 - 180) > 2:
                k["home"] = False                     # a gesture ends facing the way it began (a whole spin is already there)
                k["steps"].append(("turn", (k["spun0"] - self.spun + 180) % 360 - 180, 45))
            else:
                return self.move_end("done")
        step = k["steps"][k["i"]]
        if k["t0"] is None:
            k["t0"], k["from"] = now, self.spun
            if step[0] == "wait":
                self.say(b"stop\n")
        spent = now - k["t0"]
        if step[0] == "turn":
            deg, rate, pivot = step[1], (step[2] if len(step) > 2 else 45), (step[3] if len(step) > 3 else 0)
            done, sharp = self.spun - k["from"], k["i"] < k["sharp"]
            left = deg - done
            early = abs(self.rate) * 0.1 + self.rate ** 2 / (2 * SWING_SLOWS) if sharp else 0.0     # a swing is let go where its own way carries it there
            if abs(left) <= (3 + early if sharp else 1.5) or left * deg <= 0:
                k["i"], k["t0"] = k["i"] + 1, None
                return
            if spent > 2.5 and abs(done) < 3 and abs(deg) >= 8:
                return self.move_end("failed", "it was told to turn and did not (lifted, blocked or switched off?)")
            if spent > abs(deg) / rate * 3 + 4:
                return self.move_end("failed", "the turn took too long")
            w = math.copysign(math.radians(rate if sharp else min(rate, max(10.0, abs(left) * 2.5))), left)    # rad/s; a plain turn slows over its last degrees
            y = -pivot * w * self.span               # about its front wheels: the centre goes sideways just as fast as the turn swings it the other way
            self.say(f"v 0 {max(-1.0, min(1.0, y / self.full[1])) if y else 0:.3f} {max(-1.0, min(1.0, w / self.full[2])):.3f}\n".encode())
        elif step[0] == "slide":
            if spent >= min(float(step[3]), 1.5):
                k["i"], k["t0"] = k["i"] + 1, None
                return self.say(b"stop\n")
            x, y = (max(-1.0, min(1.0, v / f)) if f else 0.0 for v, f in zip(step[1:3], self.full[:2]))
            self.say(f"v {x:.3f} {y:.3f} 0\n".encode())
        elif spent >= float(step[1]):                # wait
            k["i"], k["t0"] = k["i"] + 1, None

    # ---- velocity in
    def drive(self, msg):
        if not self.full or self.move:
            return
        self.last_cmd = time.time()
        self.asked = math.hypot(msg.linear.x, msg.linear.y)
        x, y, w = (max(-1.0, min(1.0, v / f)) for v, f in zip((msg.linear.x, msg.linear.y, msg.angular.z), self.full))
        self.say(f"v {x:.3f} {y:.3f} {w:.3f}\n".encode())

    def watchdog(self):
        if self.last_cmd and time.time() - self.last_cmd > 0.3:
            self.last_cmd, self.asked = 0.0, 0.0
            self.say(b"stop\n")


def main():
    args = sys.argv[1:]
    opt = lambda name, default=None: args[args.index(name) + 1] if name in args else default
    rclpy.init()
    node = Bridge(opt("--host", "127.0.0.1"), int(opt("--port", 8767)), opt("--map"), float(opt("--ahead", 0)),
                  float(opt("--radius", 0.24)), float(opt("--span", 0)))
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, SystemExit, rclpy.executors.ExternalShutdownException):
        pass
    except Exception:
        if rclpy.ok():                           # Ctrl-C can also surface as an error from inside ROS; anything else is real
            raise
    finally:
        try:
            node.keep()
            node.say(b"stop\nlidar off\n")
        except OSError:
            pass


if __name__ == "__main__":
    main()
