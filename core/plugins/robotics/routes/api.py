"""The Robotics page's plain requests: the list of robots, a robot's map picture, its navigator's switch.
Everything live (positions, driving, places) goes over the socket in live.py."""
import importlib, json, re

fleet = importlib.import_module("plugins.robotics.fleet")
SAFE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def _env():
    try:
        from core import plugin_envs
        loader = fleet._loader
        manifest = (loader.get_plugin_info(fleet.NAME) or {}).get("manifest") or {}
        return plugin_envs.env_status(fleet.NAME, manifest.get("environment") or {})
    except Exception:
        return "unknown"


def robots(**_):
    return {"robots": [fleet.public(r) for r in fleet.robots()], "env": _env(),
            "bodies": sorted(fleet.bodies())}


def _dir(robot):
    if not SAFE.match(str(robot or "")):
        return None
    try:
        return fleet.find(robot).dir
    except fleet.Problem:
        return None


def map_picture(robot, **_):
    from fastapi.responses import FileResponse
    d = _dir(robot)
    if not d or not (d / "map.png").exists():
        return {"error": "no map picture yet"}, 404
    return FileResponse(str(d / "map.png"), media_type="image/png", headers={"Cache-Control": "no-store"})


def map_info(robot, **_):
    d = _dir(robot)
    try:
        return json.loads((d / "map.json").read_text())
    except (OSError, ValueError, TypeError, AttributeError):
        return {"error": "no map picture yet"}, 404


def power(body=None, **_):
    try:
        r = fleet.find((body or {}).get("robot"))
        fleet.power(r, bool((body or {}).get("on")))
        return {"ok": True, "on": r.on}
    except fleet.Problem as e:
        return {"ok": False, "error": str(e)}, 409
