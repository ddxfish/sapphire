# core/routes/worker_door.py - who may use this computer's shared workers
"""The clients of a shared worker door (core/worker_door.py): list, add (which
answers the pairing string to paste on the client, once), remove. A door is
`kokoro`, or a loaded plugin that declares a client mode (manifest
environment.client): its server opens user/worker_door/<plugin>/."""
from fastapi import APIRouter, Depends, HTTPException, Request

import config
from core import worker_door
from core.auth import require_login, require_browser
from core.paths import PROJECT_ROOT
from core import paths

router = APIRouter()
DOORS = paths.user("worker_door")


def _folder(door):
    if door == "kokoro":
        return DOORS / "kokoro"
    from core.plugin_loader import plugin_loader
    manifest = (plugin_loader.get_plugin_info(door) or {}).get("manifest") or {}
    if (manifest.get("environment") or {}).get("client"):
        return DOORS / door
    raise HTTPException(status_code=404, detail=f"No shared door named {door!r}")


def _port(door):
    if door == "kokoro":
        return int(getattr(config, "TTS_SHARE_PORT", 5013) or 5013)
    from core.plugin_loader import plugin_loader
    return int(plugin_loader.get_plugin_settings(door).get("share_port") or 0) or None


def _address(door):
    """host:port as another computer on this network reaches it (a guess)."""
    return f"{worker_door.guess_host()}:{_port(door)}"


@router.get("/api/worker-door/{door}")
def list_clients(door: str, _=Depends(require_login)):
    folder = _folder(door)
    return {"clients": sorted(worker_door.clients(folder)), "seen": worker_door.seen(folder), "address": _address(door)}


@router.post("/api/worker-door/{door}")
async def add_client(door: str, request: Request, _=Depends(require_browser)):
    folder = _folder(door)
    body = await request.json()
    try:
        name = worker_door.slug(body.get("name"))
        try:
            worker_door.add_client(folder, name)
        except worker_door.Held as e:
            raise HTTPException(status_code=503, detail=f"The list of computers let in could not be read, so no key was made over it: {e}")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    address = str(body.get("address") or "").strip() or _address(door)
    return {"name": name, "pairing": worker_door.pairing(folder, name, address)}


@router.delete("/api/worker-door/{door}/{name}")
def remove_client(door: str, name: str, _=Depends(require_login)):
    try:
        worker_door.remove_client(_folder(door), name)
    except worker_door.Held as e:
        raise HTTPException(status_code=503, detail=f"The list of computers let in could not be read, so nothing was removed from it: {e}")
    return {"ok": True}
