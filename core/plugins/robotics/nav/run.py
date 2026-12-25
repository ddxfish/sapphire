"""The navigator for ONE body: starts its hub, its bridge and Nav2, and ends them together.

    ENV_PYTHON run.py --body HOST:PORT --dir DATA_DIR [--port 8767] [--top 0.25] [--radius 0.24] [--ahead 0.095]
                      [--span 0] [--back 0] [--domain 42] [--conda /path/to/conda]

Started by the plugin's daemon (fleet.py) with the python of the plugin's own env. That python comes
without the env's shell activation, and ROS's own tools need it (AMENT_PREFIX_PATH and the rest): so the
activated environment is asked for once, from a shell, and handed to every program started here.

  hub.py     holds the body's one link; listens on 127.0.0.1:PORT for the bridge and for Sapphire
  bridge.py  the body as ROS, and the keeper of DATA_DIR/house.npz (the map and its places)
  Nav2       only when there is a map to plan on (a new map is driven by hand first; start again after)

--top is the fastest Nav2 drives (m/s), --radius the circle around the body's CENTRE that covers it (m),
--ahead how far its lidar sits ahead of that centre (m; bridge.py says why it matters),
--back its reverse as a share of top (0 = never backs up: a body that is blind behind),
--span half of (wheelbase + track) on a body with sideways wheels (m; 0 = it cannot slide: bridge.py, MOVES).
ROS traffic stays on this machine, and each body has its own ROS domain. Any program ending ends all:
the daemon starts the navigator again.
"""
import os, shutil, signal, socket, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
args = sys.argv[1:]
opt = lambda name, default=None: args[args.index(name) + 1] if name in args else default
BODY, DIR, PORT = opt("--body"), opt("--dir"), int(opt("--port", 8767))
TOP, RADIUS, BACK, AHEAD = float(opt("--top", 0.25)), opt("--radius", "0.24"), float(opt("--back", 0)), opt("--ahead", "0")
if not BODY or not DIR:
    sys.exit(__doc__)
os.makedirs(DIR, exist_ok=True)
say = lambda *a: print(time.strftime("%H:%M:%S"), "navigator:", *a, flush=True)


def activated():
    """The environment of this env once activated, as a dict."""
    prefix = sys.prefix
    conda = opt("--conda") or os.environ.get("CONDA_EXE") or shutil.which("conda")
    for root in (os.path.dirname(os.path.dirname(prefix)), prefix):          # <base>/envs/<name>, or the base env itself
        for c in (os.path.join(root, "condabin", "conda"), os.path.join(root, "bin", "conda")):
            conda = conda or (c if os.path.exists(c) else None)
    if not conda:
        sys.exit("navigator: conda was not found, and ROS needs this env activated")
    clean = {k: v for k, v in os.environ.items() if k in ("HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "XDG_RUNTIME_DIR")}
    clean["PATH"] = "/usr/local/bin:/usr/bin:/bin"
    out = subprocess.run(["bash", "-c", 'eval "$("$1" shell.posix activate "$2")" && env -0', "bash", conda, prefix],
                         capture_output=True, env=clean, timeout=60)
    env = dict(kv.split("=", 1) for kv in out.stdout.decode(errors="replace").split("\0") if "=" in kv)
    if not env.get("AMENT_PREFIX_PATH"):
        sys.exit("navigator: activating the env did not bring ROS (no AMENT_PREFIX_PATH): " + out.stderr.decode(errors="replace")[-300:])
    return env


env = activated()
env.update(ROS_AUTOMATIC_DISCOVERY_RANGE="LOCALHOST", ROS_DOMAIN_ID=str(opt("--domain", 42)), ROS_HOME=os.path.join(DIR, "ros"),
           PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
for k in ("SAPPHIRE_PLUGIN_SETTINGS",):
    env.pop(k, None)
procs = []


def start(name, cmd):
    procs.append((name, subprocess.Popen(cmd, env=env, cwd=DIR)))
    say("started", name)


def end(*_):
    for name, p in procs[::-1]:
        if p.poll() is None:
            p.send_signal(signal.SIGINT)             # ROS programs save and leave on this one
    until = time.time() + 6
    for name, p in procs:
        try:
            p.wait(max(0.1, until - time.time()))
        except subprocess.TimeoutExpired:
            p.kill()
    sys.exit(0)


signal.signal(signal.SIGTERM, end)
signal.signal(signal.SIGINT, end)
py = sys.executable
key = os.environ.pop("ROBOTICS_LINK_KEY", "")     # the body's drive link key: to the hub alone, in its environment, never on a command line
env_all, env = env, dict(env, **({"ROBOTICS_LINK_KEY": key} if key else {}))
start("hub", [py, os.path.join(HERE, "hub.py"), "--car", BODY, "--port", str(PORT), "--unattended"])
env = env_all
for _ in range(50):                                  # the bridge dials the hub: wait until it listens
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.3).close()
        break
    except OSError:
        time.sleep(0.2)
else:
    say("the hub did not come up on port", PORT)
    end()

house = os.path.join(DIR, "house.npz")
have_map = os.path.exists(house)
if have_map:                                         # Nav2's own copy of the map, and its settings for this body
    subprocess.run([py, os.path.join(HERE, "map2ros.py"), house, os.path.join(DIR, "nav-house")], env=env, check=True)
    s = open(os.path.join(HERE, "nav2.yaml")).read()
    turn = min(2.0, max(0.8, TOP * 4))               # rad/s
    back = -TOP * BACK
    tree = "    # 'default_nav_through_poses_bt_xml' and 'default_nav_to_pose_bt_xml' are use defaults:"
    for old, new, n in ((tree, "    default_nav_to_pose_bt_xml: " + os.path.join(HERE, "go_to.xml"), 1),      # see go_to.xml for what it leaves out
                        ("robot_radius: 0.16", "robot_radius: " + RADIUS, 2), ("vx_max: 0.5", f"vx_max: {TOP}", 1),
                        ("vx_min: -0.35", f"vx_min: {back:.2f}", 1), ("wz_max: 1.9", f"wz_max: {turn}", 1),
                        ("max_velocity: [0.5, 0.0, 2.0]", f"max_velocity: [{TOP}, 0.0, {turn}]", 1),
                        ("min_velocity: [-0.5, 0.0, -2.0]", f"min_velocity: [{back / 0.6 if BACK < 0.6 else -TOP:.2f}, 0.0, {-turn}]", 1)):
        if s.count(old) != n:
            sys.exit(f"navigator: nav2.yaml has changed under run.py ({old!r} is there {s.count(old)} times, not {n})")
        s = s.replace(old, new)
    open(os.path.join(DIR, "nav2-body.yaml"), "w").write(s)
start("bridge", [py, os.path.join(HERE, "bridge.py"), "--map", house, "--port", str(PORT), "--ahead", AHEAD, "--radius", RADIUS,
                 "--span", opt("--span", "0")])
if have_map:
    start("nav2", ["ros2", "launch", os.path.join(HERE, "nav.launch.py"), "map:=" + os.path.join(DIR, "nav-house.yaml"),
                   "params:=" + os.path.join(DIR, "nav2-body.yaml")])
else:
    say("no map yet: drive it by hand to make one, then start the navigator again for go-to")

while True:
    for name, p in procs:
        if p.poll() is not None:
            say(name, "ended with", p.returncode, ": ending the rest")
            end()
    time.sleep(0.5)
