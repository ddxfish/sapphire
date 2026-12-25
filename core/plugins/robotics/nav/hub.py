"""The hub: one program holds the car, and the cockpit, ROS and anything else attach to the hub.

    python3 hub.py [--car robot.local:8765] [--port 8765] [--unattended]     (standard library only)

The car takes one connection. The hub takes it, and listens on this machine (127.0.0.1) for as
many programs as like. Everything the car says goes to all of them. What they say goes to the
car, with three rules about driving:

  KILL     The controller's red B button, or any program sending "kill" (or "kill WHY ...", to
           give its reason), stops the car and the hub then refuses every drive command from
           every program, until START (the menu button) on the controller or a program sending
           "unkill". The hub reads the controller itself, so this works whichever program is
           driving, or if none is. A car that halts ITSELF (tipped over, cannot turn, a jolt:
           its own reflexes) is a KILL too, with the car's reason; the release frees the car
           as well ("go").
  WHO DRIVES  A program says who it is in its first line: "i am cockpit" or "i am ros" (or any
           name). A person outranks a program: while the cockpit sends a real (non-zero) drive
           command, and for one second after, nobody else's reaches the car. So: touch a stick to
           take over, let go and the program carries on a second later.
  NO PAD, NO SELF-DRIVING  If a program other than the cockpit is driving and the controller is
           not there (never found, or dropped off Bluetooth), that is a KILL: there is no way to
           stop the car from the chair, so it does not move.

           (--unattended switches this one rule off: the fake car, and a car Sapphire sends on errands, which
           has its own stop by voice.)

Also: the lidar runs while any program wants it ("lidar on"), "stop" always goes through, and
"ota" is refused (push.py talks to the car directly: stop the hub first).
Programs talk to each other through the hub too: a line that is JSON ({...}) goes to every other
program and never to the car. The cockpit's "go there" reaches the navigator this way
({"type":"goal",...}) and the navigator's progress comes back ({"type":"nav",...}).
The hub tells its programs what is going on in lines like
  {"type":"hub","killed":false,"why":"","driver":"ros","pad":"Xbox Wireless Controller","car":true}

No login for the programs: this machine only (127.0.0.1). The CAR's link is locked: its hello carries a number, and the hub
answers with a keyed hash of it (the car's key comes in the environment as ROBOTICS_LINK_KEY, never on the command
line). Without the right key the car does nothing it is told, and the hub says so ("locked" in its status line).
"""
import hmac, json, os, select, socket, sys, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pad import Pad

args = sys.argv[1:]
opt = lambda name, default: args[args.index(name) + 1] if name in args else default
car_host, _, car_port = opt("--car", "robot.local:8765").partition(":")
PORT = int(opt("--port", 8765))
UNATTENDED = "--unattended" in args
KEY = os.environ.pop("ROBOTICS_LINK_KEY", "").strip().encode()      # the car's drive link key; taken out of the environment at once
HUMANS = ("cockpit", "page")                     # names that outrank the rest and may drive without the kill switch in reach
                                                 # ("page" is Sapphire's Robotics page: a person at its sticks or keys)


class Client:
    def __init__(self, sock):
        self.sock, self.buf, self.name, self.lidar, self.drove, self.dead = sock, b"", "", False, 0.0, False
        sock.settimeout(0.2)                     # a program that stops reading must not hold the hub (and its kill switch) up

    def send(self, data):
        if not self.dead:
            try:
                self.sock.sendall(data)
            except OSError:                      # gone, or too slow to keep up: it is dropped
                self.dead = True


srv = socket.create_server(("127.0.0.1", PORT))
clients, car, car_buf, car_try, hello = [], None, b"", 0.0, None
car_heard = 0.0                                  # when the car last said anything
car_open, locked = False, False                  # the car has let us in (its lock answered, or it has none); it wants a key we do not have
pad, pad_try = Pad(), 0.0
killed, why, driver, lidar_on, told = False, "", "", False, None


def to_car(line, opening=False):
    global car
    if car and (car_open or opening):            # a locked car is told nothing but the answer to its lock
        try:
            car.sendall(line + b"\n")
        except OSError:
            car.close()
            car = None


def kill(reason):
    global killed, why
    if not killed:
        print(time.strftime("%H:%M:%S"), "KILL:", reason, flush=True)
    killed, why = True, reason
    to_car(b"stop")


def release(who):
    global killed, why
    if killed:
        print(time.strftime("%H:%M:%S"), "released by", who, flush=True)
    killed, why = False, ""
    to_car(b"go")                                # a car that halted itself waits for this


def status():
    global told
    now = {"type": "hub", "killed": killed, "why": why, "driver": driver, "pad": pad.name or None, "car": car is not None and car_open,
           "locked": locked}
    if now != told:
        told = now
        for c in clients:
            c.send(json.dumps(now).encode() + b"\n")


def from_client(c, line):
    global killed, why, driver
    word = line.split()[0] if line.split() else b""
    if line.startswith(b"{"):                      # program to program
        for o in clients:
            if o is not c:
                o.send(line + b"\n")
    elif line.startswith(b"i am "):
        c.name = line[5:].decode(errors="replace").strip()[:20]
    elif word == b"kill":
        said = line[4:].decode(errors="replace").strip()[:120]
        kill(f"{c.name or 'a program'}: {said}" if said else f"asked by {c.name or 'a program'}")
    elif word == b"unkill":
        release(c.name or "a program")
    elif word == b"v":
        try:
            moving = any(abs(float(v)) > 1e-6 for v in line.split()[1:4])
        except ValueError:
            return
        now, human = time.time(), c.name in HUMANS
        if moving:
            c.drove = now
        if killed:
            return
        if not human:
            if any(o.name in HUMANS and now - o.drove < 1.0 for o in clients):
                return                           # a person has the wheel
            if moving and pad.fd is None and not UNATTENDED:
                kill("a program is driving and there is no controller to stop it with")
                return
        if moving:
            driver = c.name or "a program"
        elif driver not in ("", c.name or "a program"):
            return                               # someone else is driving: this one's "stand still" must not stop them
        to_car(line)
    elif word == b"lidar" and line.split()[1:2] in ([b"on"], [b"off"]):
        c.lidar = line.split()[1] == b"on"
    elif word == b"ota":
        c.send(b"the hub does not pass a new program on to the car: stop the hub and use push.py\n")
    elif word:
        to_car(line)                             # stop, gyro, hold, trim, ...: straight through


print(f"hub: car at {car_host}:{car_port}, programs attach at 127.0.0.1:{PORT}", flush=True)
while True:
    now = time.time()
    if car is None and now - car_try > 2:
        car_try = now
        try:
            car = socket.create_connection((car_host, int(car_port)), timeout=1.5)
            car.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            car.settimeout(0.3)
            car_buf, lidar_on, car_heard, car_open = b"", False, now, False
            print(time.strftime("%H:%M:%S"), "car connected", flush=True)
        except OSError:
            car = None
    if car and lidar_on and now - car_heard > 5:  # scans were asked for and nothing has come: the link is dead
        car.close()                              # (a car switched off and on again never closes its old link)
        car = None
        print(time.strftime("%H:%M:%S"), "car silent for 5 s: dialling it again", flush=True)
    if pad.fd is None and now - pad_try > 2:
        pad_try = now
        pad.find()
    pad.poll()
    for button in pad.pressed:
        if button == "b":
            kill("the controller's B button")
        elif button == "start" and killed:
            release("the controller's START button")
    pad.pressed.clear()
    if driver and driver not in HUMANS and pad.fd is None and not killed and not UNATTENDED and any(now - c.drove < 0.5 for c in clients if c.name not in HUMANS):
        kill("the controller went away while a program was driving")
    if driver and not any(now - c.drove < 1.0 for c in clients):
        driver = ""
    want = any(c.lidar for c in clients)
    if car and car_open and want != lidar_on:
        lidar_on, car_heard = want, now
        to_car(b"lidar on" if want else b"lidar off")
    for c in [c for c in clients if c.dead]:     # dropped for not keeping up
        clients.remove(c)
        c.sock.close()
        if (c.name or "a program") == driver:
            driver = ""
            to_car(b"stop")
    status()
    ready, _, _ = select.select([srv] + ([car] if car else []) + [c.sock for c in clients], [], [], 0.01)
    for s in ready:
        if s is srv:
            sock, _ = srv.accept()
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = Client(sock)
            clients.append(c)
            if hello:
                c.send(hello + b"\n")
            c.send(json.dumps(told).encode() + b"\n")
        elif s is car:
            try:
                data = car.recv(65536)
            except OSError:
                data = b""
            if not data:
                car.close()
                car = None
                print(time.strftime("%H:%M:%S"), "car gone", flush=True)
                continue
            car_heard = now
            *lines, car_buf = (car_buf + data).split(b"\n")
            for line in lines:
                if line.startswith(b'{"type":"hello"') or line.startswith(b'{"type":"halt"') or line.startswith(b'{"type":"freed"'):
                    try:
                        m = json.loads(line)
                    except ValueError:
                        m = {}
                    if m.get("type") == "hello":
                        hello = line
                        if not m.get("lock"):
                            car_open, locked = True, False
                        elif KEY:
                            to_car(b"auth " + hmac.new(KEY, str(m["lock"]).encode(), "sha256").hexdigest().encode(), opening=True)
                        elif not locked:
                            locked = True
                            print(time.strftime("%H:%M:%S"), "the car's drive link is locked and no key was given", flush=True)
                    if m.get("type") == "freed":                         # freed on the car itself (its voice switch): a person's word, like START
                        release("the car: " + str(m.get("why") or "freed"))
                    elif m.get("why") or m.get("halted"):                # the car's own reflex stopped it
                        kill("the car halted itself: " + (m.get("why") or m.get("halted")))
                if line == b"unlocked":
                    car_open, locked, car_heard = True, False, now
                    print(time.strftime("%H:%M:%S"), "the car's lock opened", flush=True)
                elif line.startswith(b"locked:") and not locked:
                    locked = True
                    print(time.strftime("%H:%M:%S"), "the car refused the key", flush=True)
                for c in clients:
                    if c.lidar or not line.startswith(b'{"type":"scan"'):
                        c.send(line + b"\n")
        else:
            c = next(c for c in clients if c.sock is s)
            try:
                data = b"" if c.dead else s.recv(4096)
            except OSError:
                data = b""
            if not data:
                clients.remove(c)
                s.close()
                if (c.name or "a program") == driver:
                    driver = ""
                    to_car(b"stop")
                continue
            *lines, c.buf = (c.buf + data).split(b"\n")
            for line in lines:
                from_client(c, line.strip())
