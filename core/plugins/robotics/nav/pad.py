"""A game controller through Linux's joystick device. Standard library only. Used by the hub and the cockpit.

Sticks: stick("lx" | "ly" | "rx"), -1..1 with a dead middle. Buttons arrive in .pressed by NAME
("a", "b", "x", "y", "start", "back", ...), read from the controller's own layout table, so the
same button means the same thing whichever driver the controller came up under.
"""
import fcntl, glob, math, os, re, struct, time

NAMES = {0x130: "a", 0x131: "b", 0x133: "x", 0x134: "y", 0x136: "lb", 0x137: "rb", 0x13a: "back", 0x13b: "start", 0x13c: "guide"}


class Pad:
    def __init__(self):
        self.fd, self.name, self.axis, self.role, self.button, self.pressed = None, "", {}, {}, {}, []
        self.heard = 0.0                         # when the controller last said anything at all

    def find(self):
        for path in sorted(glob.glob("/dev/input/js*")):
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                name = fcntl.ioctl(fd, 0x80006A13 | (128 << 16), bytes(128)).split(b"\0")[0].decode(errors="replace")
                if re.search("keyboard|keychron|mouse", name, re.I):       # some keyboards pose as joysticks
                    os.close(fd)
                    continue
                n = fcntl.ioctl(fd, 0x80016A11, b"\0")[0]
                codes = list(fcntl.ioctl(fd, 0x80406A32, bytes(64))[:n])   # which stick each axis number is
                turn = 3 if 3 in codes and 4 in codes else 2               # right stick: its own pair, or "Z"
                self.role = {codes.index(c): r for c, r in ((0, "lx"), (1, "ly"), (turn, "rx")) if c in codes}
                nb = fcntl.ioctl(fd, 0x80016A12, b"\0")[0]
                raw = fcntl.ioctl(fd, 0x80006A34 | (1024 << 16), bytes(1024))
                self.button = {i: NAMES.get(int.from_bytes(raw[2 * i:2 * i + 2], "little"), f"button{i}") for i in range(nb)}
                self.fd, self.name, self.axis, self.heard = fd, name, {}, time.time()
                return
            except OSError:
                continue

    def poll(self):
        if self.fd is None:
            return
        try:
            while True:
                data = os.read(self.fd, 8 * 32)
                self.heard = time.time()
                for i in range(0, len(data) - 7, 8):
                    _, value, kind, number = struct.unpack_from("IhBB", data, i)
                    # A stick counts only once a real event has shown it near its centre. A controller
                    # that has just connected reports every stick hard over until it is first touched.
                    if kind == 0x02 and number in self.role:
                        role, v = self.role[number], value / 32767.0
                        if role in self.axis or abs(v) < 0.3:
                            self.axis[role] = v
                    elif kind == 0x01 and value:
                        self.pressed.append(self.button.get(number, f"button{number}"))
        except BlockingIOError:
            pass
        except OSError:                                                    # unplugged, or dropped off Bluetooth
            os.close(self.fd)
            self.fd, self.name, self.axis = None, "", {}

    def stick(self, role):
        v = self.axis.get(role, 0.0)
        return 0.0 if abs(v) < 0.15 else math.copysign((abs(v) - 0.15) / 0.85, v)
