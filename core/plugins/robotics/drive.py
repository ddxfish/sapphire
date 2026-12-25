"""The "drive" capability, written once for every robot. A robot add-on's device driver hands its
describe / status / run straight to these (see the HiWonder JetAuto add-on, device_driver.py):

    import importlib
    drive = importlib.import_module("plugins.robotics.drive")
    describe, status, run = drive.describe, drive.status, drive.run

What Sapphire gets: places, go, where, stop, and what it does where it stands: face, turn, gesture, panorama.
"go" returns at once and starts an errand agent (agent_kind.py) in the chat she asked from; its report is how
she hears the robot got there, or why not. The others are short and answer when they are done.
Freeing a stopped robot and its navigator's switch are the person's (the Devices page and the Robotics app).
"""
import base64, importlib, io, math, re, time

fleet = importlib.import_module("plugins.robotics.fleet")
FACING = re.compile(r"^(.*?)[\s,]*(?:\band\s+)?\bfac(?:e|ing)\s+(.+)$", re.I)


def describe(device, config):
    try:
        pins = fleet.find(device["id"]).s["pins"]
    except fleet.Problem:
        pins = []
    return {"drive": {
        "label": "Drive",
        "help": "send it to a named place in the house (it tells you in this chat when it has arrived), turn it where it stands, "
                "have it make a gesture, or see all around it",
        "actions": {
            "places": {"help": "the places it knows by name, and where it is now", "example": ""},
            "go": {"help": "set off for a place by its name, or near enough (and optionally face a compass direction there). Answers at once; "
                           "an agent reports in this chat when it arrives or why it could not",
                   "values": "<place> [facing <north|south|east|west>]", "example": pins[0][3] if pins else "home"},
            "where": {"help": "where it stands, what it is doing, its battery", "example": ""},
            "face": {"help": "turn where it stands to face a compass direction", "values": "<north|south|east|west|northeast|...>", "example": "south"},
            "turn": {"help": "turn where it stands; 90 degrees when no number is given, 'around' is 180",
                     "values": "<left|right|around> [degrees]", "example": "right 90"},
            "gesture": {"help": "a small movement where it stands, to show a feeling. No value lists them", "values": "[name]", "example": "wag"},
            "panorama": {"help": "see all around it: it turns once round taking six pictures, and you get them as one picture, "
                                 "each view marked with the way it looks. About half a minute", "example": ""},
            "stop": {"help": "call off its trip or its move; it stands still where it is", "example": ""},
            "free": {"help": "let it drive again after it was stopped (by a reflex, the STOP button or a voice)", "example": "", "owner": True},
            "on": {"help": "start its navigator", "example": "", "owner": True},
            "off": {"help": "stop its navigator", "example": "", "owner": True},
        },
    }}


def status(device, config, secrets):
    try:
        r = fleet.find(device["id"])
    except fleet.Problem as e:
        return {"online": False, "detail": str(e)}
    fleet.learn_key(device["id"], secrets.get("link_key"))       # the body's drive link key lives with its device; the navigator's hub needs it
    s, said = r.s, fleet.words(r)
    if r.on and s["up"] and (s["locked"] or not s["car"]):
        return {"online": False, "detail": said}
    readings = {}
    if s["batt"]:
        readings["battery"] = f"{s['batt'] / 1000:.1f} V (about {fleet.public(r)['pct']}%)"
    near = fleet.nearest(r)
    if near:
        readings["nearest place"] = f"{near[0]} ({near[1]:.1f} m)"
    return {"online": True, "detail": said, "readings": readings}


def _chat():
    try:
        from core.api_fastapi import get_system
        return get_system().llm_chat.session_manager._effective_chat_name() or ''
    except Exception:
        return ''


def _agents():
    try:
        from core.api_fastapi import get_system
        return getattr(get_system(), 'agent_manager', None)
    except Exception:
        return None


def _faces(r):
    way = fleet.heading_word(r, (r.s["pose"] or [0, 0, None])[2])
    return f" It now faces {way}." if way else ""


def _turn(r, value):
    words = value.lower().replace("degrees", "").replace("deg", "").replace("°", "").split()
    side = next((w for w in words if w in ("left", "right", "around", "back")), "")
    num = next((w for w in words if w.replace(".", "", 1).isdigit()), "")
    if not side:
        return "turn takes left, right or around, and degrees if not 90: turn right 90", False
    deg = float(num) if num else (180.0 if side in ("around", "back") else 90.0)
    if not 1 <= deg <= 360:
        return "A turn is 1 to 360 degrees.", False
    fleet.do_move(r, "turn", turn=-deg if side == "right" else deg)
    return f"{r.label} turned {deg:g} degrees" + (" around" if side in ("around", "back") else f" to its {side}") + "." + _faces(r), True


def _gesture(r, value):
    known = fleet.gestures(r)
    name = value.lower().strip(" .'\"")
    if not name:
        return f"{r.label}'s gestures:\n" + "\n".join(f"  {n}: {says}" for n, says in known.items()), True
    if name not in known:
        return f"{r.label} has no gesture '{name}'. It has: {', '.join(known)}.", False
    fleet.do_move(r, name, name=name)
    return f"{r.label} did its {name}: it {known[name].split(' (')[0]}.", True


def _panorama(r, device):
    """Six looks, 60 degrees apart, turning to its right; one picture of the six with the way each looks written on it."""
    from PIL import Image
    from core.devices import engine
    why = fleet.wait_placed(r)
    if why:
        return f"{r.label} cannot look around now: {why}.", False
    views = []
    for k in range(6):
        if k:
            fleet.do_move(r, "turn", turn=-60)
        time.sleep(0.5)                          # standing still: a sharp picture
        th = (r.s["pose"] or [0, 0, None])[2]
        way = fleet.heading_word(r, th)
        said = f"{way} ({round(math.degrees(r.s['north'] - th)) % 360} degrees)" if way else ("straight ahead" if not k else f"{60 * k} degrees to its right")
        shot, ok = engine.run(device["id"], "camera", "look", "")
        if not ok or not isinstance(shot, dict) or not shot.get("images"):
            return f"{r.label}'s camera gave no picture ({engine.text_of(shot)[:120]}). It turned {60 * k} degrees to its right and stands there.", False
        views.append((said, Image.open(io.BytesIO(base64.b64decode(shot["images"][0]["data"]))).convert("RGB")))
    fleet.do_move(r, "turn", turn=-60)           # the sixth turn brings it round to where it began
    near = fleet.nearest(r)
    at = f" from '{near[0]}'" if near and near[1] * 1000 <= fleet.NEAR_MM else (f" {near[1]:.1f} m from '{near[0]}'" if near else "")
    return {"text": f"All around {r.label}{at}: six views in one picture, turning to its right from the top left, each marked with the way it looks: "
                    + "; ".join(f"{k + 1} {said}" for k, (said, _) in enumerate(views)) + ". It stands as it stood before.",
            "images": [{"data": base64.b64encode(_sheet(views)).decode(), "media_type": "image/jpeg"}]}, True


def _sheet(views):
    """Six (words, picture) as one JPEG: three across, two down, the words in a bar over each."""
    from PIL import Image, ImageDraw, ImageFont
    w, h, bar = 512, 384, 30
    sheet = Image.new("RGB", (3 * w, 2 * (h + bar)), (16, 16, 20))
    pen = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=22)
    except TypeError:                            # an older Pillow: its one small font
        font = ImageFont.load_default()
    for k, (said, img) in enumerate(views):
        x, y = (k % 3) * w, (k // 3) * (h + bar)
        sheet.paste(img.resize((w, h)), (x, y + bar))
        pen.text((x + 8, y + 3), f"{k + 1}. {said}", fill=(235, 235, 240), font=font)
    out = io.BytesIO()
    sheet.save(out, "JPEG", quality=82)
    return out.getvalue()


def run(device, capability, action, value, config, secrets, call_tool):
    value = " ".join(str(value or "").split())
    try:
        r = fleet.find(device["id"])
        if action == "places":
            return fleet.places(r), True
        if action == "where":
            return fleet.where(r), True
        if action == "stop":
            if not r.on:
                return f"{r.label}'s navigator is off: it is not going anywhere.", True
            return (f"{r.label} was told to stand still. " + fleet.where(r), True) if fleet.stop(r) else (f"The line to {r.label} is down.", False)
        if action == "face":
            if not value:
                return "face takes a compass direction: face south", False
            fleet.do_move(r, "turn", face=fleet.facing(r, value))
            return f"{r.label} turned where it stands." + _faces(r), True
        if action == "turn":
            return _turn(r, value)
        if action == "gesture":
            return _gesture(r, value)
        if action == "panorama":
            return _panorama(r, device)
        if action == "free":
            return (f"{r.label} may drive again.", True) if fleet.free(r) else (f"The line to {r.label} is down (is its navigator on?).", False)
        if action in ("on", "off"):
            fleet.power(r, action == "on")
            return f"{r.label}'s navigator is {'starting' if action == 'on' else 'off'}.", True
        if action == "go":
            m = FACING.match(value)
            place, face = (m.group(1).strip(" ,"), m.group(2).strip()) if m else (value, "")
            if not place and not face:
                return "go takes a place: " + fleet.places(r), False
            if r.on and r.s["placed"]:           # what can be refused now is refused now, not in a report a minute later
                if place:
                    p = fleet.pin(r, place)
                    if not p:
                        return fleet.no_place(r, place), False
                    place = p[3]                 # its own name from here on, whatever she called it
                if face:
                    fleet.facing(r, face)
            chat, agents = _chat(), _agents()
            if not agents:
                return "Agents are not running here, and a trip reports through one.", False
            to = (f"'{place}'" if place else "where it stands") + (f", facing {face}" if face else "")
            made = agents.spawn("robot_errand", f"{r.label} to {to}", chat=chat, options={"robot": r.id, "place": place, "face": face})
            if made.get("error"):
                return made["error"], False
            return (f"{r.label} is setting off for {to}. You do not need to wait or check: agent {made['name']} reports in this chat "
                    f"when it has arrived, or why it could not. To call it off: device_action('{device['id']}', 'drive', 'stop')."), True
    except fleet.Problem as e:
        return str(e), False
    return f"{device.get('label') or 'It'} has no {capability} / {action}.", False
