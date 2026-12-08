# core/routes/rooms.py - the chat room door (core/rooms.py, 2026-10-11)
#
# A room is a chat with several speakers. These routes make and shape one
# (purpose, seats), take the person's line, and run or stop the rounds.
# Nothing here runs a turn itself: a line goes through the room's inbox and
# the runner puts each seat turn there in order.
import asyncio
import logging

from fastapi import APIRouter, Request, Depends, HTTPException

from core.auth import require_login, kept_from_token, token_caller, token_lacks
from core.chat.request_keys import from_a_request
from core import rooms

logger = logging.getLogger(__name__)
router = APIRouter()


async def _json(request):
    try:
        body = await request.json()
    except Exception:
        body = {}
    return body if isinstance(body, dict) else {}


async def _call(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except rooms.RoomError as e:
        raise HTTPException(status_code=400, detail=str(e))


async def _room_or_404(chat):
    if not await asyncio.to_thread(rooms.is_room, chat):
        raise HTTPException(status_code=404, detail=f"There is no room named '{chat}'.")


@router.get("/api/rooms")
async def list_rooms(request: Request, _=Depends(require_login)):
    return {"rooms": [r for r in await _call(rooms.list_rooms) if not kept_from_token(request, r.get('chat'))]}


@router.post("/api/rooms")
async def create_room(request: Request, _=Depends(require_login)):
    body = await _json(request)
    chat = await _call(rooms.create, body.get('name'), body.get('purpose') or '')
    return await _call(rooms.describe, chat)


@router.get("/api/rooms/{chat}")
async def describe_room(chat: str, _=Depends(require_login)):
    await _room_or_404(chat)
    return await _call(rooms.describe, chat)


@router.put("/api/rooms/{chat}")
async def update_room(chat: str, request: Request, _=Depends(require_login)):
    """The purpose and the rules (human_every, pause_s, max_rounds, bots_enabled, shuffle)."""
    await _room_or_404(chat)
    await _call(rooms.update_room, chat, await _json(request))
    return await _call(rooms.describe, chat)


@router.post("/api/rooms/{chat}/seats")
async def add_seat(chat: str, request: Request, _=Depends(require_login)):
    """{persona, name?} seats a persona; with door: true she sits AT the MCP
    door, answered by whoever holds an API key that speaks as her. {device,
    name?, instructions?} invites another Sapphire (a device) and waits for her
    decision - minutes; the answer is {joined, said, seat?}."""
    await _room_or_404(chat)
    body = await _json(request)
    if body.get('device'):
        if token_lacks(request, 'outside'):
            # the route's class is `shape`; inviting another Sapphire sends the room out to her box
            raise HTTPException(status_code=403, detail="Inviting another Sapphire needs the permission \"Accounts and the outside "
                                                        "world\", which this API key does not have.")
        return await _call(rooms.invite_sapphire, chat, body.get('device'), body.get('name'), body.get('instructions') or '')
    return await _call(rooms.add_seat, chat, body.get('persona'), body.get('name'), door=bool(body.get('door')))


@router.put("/api/rooms/{chat}/seats/{seat_id}")
async def update_seat(chat: str, seat_id: str, request: Request, _=Depends(require_login)):
    await _room_or_404(chat)
    patch = await _json(request)
    if isinstance(patch, dict) and isinstance(patch.get('settings'), dict):
        patch = {**patch, 'settings': from_a_request(patch['settings'])}    # a seat's settings become its chat's
    return await _call(rooms.update_seat, chat, seat_id, patch)


@router.delete("/api/rooms/{chat}/seats/{seat_id}")
async def remove_seat(chat: str, seat_id: str, _=Depends(require_login)):
    await _room_or_404(chat)
    await _call(rooms.remove_seat, chat, seat_id)
    return {"ok": True}


@router.post("/api/rooms/{chat}/say")
async def say(chat: str, request: Request, _=Depends(require_login)):
    """The person's line. It lands between seat turns and wakes the room."""
    await _room_or_404(chat)
    try:
        # the person talking in a room IS the person being here: the seats'
        # turns are machine turns, so half an hour of room talk used to count
        # as walking away (timing scout, 2026-11-26)
        from core import prompt_vault
        if prompt_vault.person_reads(request) and prompt_vault.vault_unlocked():
            prompt_vault.touch()
    except Exception:
        pass
    body = await _json(request)
    images = body.get('images')
    if images is not None and not (isinstance(images, list) and len(images) <= 8 and all(
            isinstance(i, dict) and isinstance(i.get('data'), str) and len(i['data']) <= 14_000_000 for i in images)):
        raise HTTPException(status_code=400, detail='images: up to 8 of {data, media_type}, 10 MB each')
    try:
        ticket = await asyncio.to_thread(rooms.say, chat, body.get('text'), images=images)
    except rooms.RoomError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:                     # the inbox's own refusal (sealed, full)
        raise HTTPException(status_code=409, detail=str(e))
    return {"ticket": ticket, "state": rooms.state(chat)}


@router.post("/api/rooms/{chat}/clear")
async def clear(chat: str, _=Depends(require_login)):
    """Wipe the transcript; seats, rules and purpose stay."""
    await _room_or_404(chat)
    return await _call(rooms.clear, chat)


@router.post("/api/rooms/{chat}/import")
async def import_room(chat: str, request: Request, _=Depends(require_login)):
    """{messages?, room?} - a chat export's messages and settings.room."""
    await _room_or_404(chat)
    data = await _json(request)
    room = data.get('room') if isinstance(data, dict) else None
    if isinstance(room, dict) and isinstance(room.get('seats'), list):
        seats = [{**s, 'settings': from_a_request(s['settings'])} if isinstance(s, dict) and isinstance(s.get('settings'), dict) else s
                 for s in room['seats']]
        if token_caller(request):
            # A person's own export keeps its guests (a room travels whole). An API token's file
            # does not seat another Sapphire or a persona at the door: imported as written, a guest
            # seat aimed the room's lines at any Another-Sapphire device with no invitation and no
            # yes from her (4T-0).
            seats = [s for s in seats if not (isinstance(s, dict) and s.get('kind') in (rooms.GUEST, rooms.DOOR))]
        data = {**data, 'room': {**room, 'seats': seats}}
    return await _call(rooms.import_room, chat, data)


@router.post("/api/rooms/{chat}/start")
async def start(chat: str, request: Request, _=Depends(require_login)):
    """Go: a waiting room runs one more round; `rounds` = N rounds before the human rule asks again."""
    await _room_or_404(chat)
    body = await _json(request)
    rounds = body.get('rounds')
    try:
        rounds = None if rounds is None else max(0, int(rounds))
    except (TypeError, ValueError):
        rounds = None
    return await _call(rooms.start, chat, rounds, True)      # by_key: the seats run for whoever pressed Go


@router.post("/api/rooms/{chat}/stop")
async def stop(chat: str, _=Depends(require_login)):
    return await _call(rooms.stop, chat)


@router.get("/api/rooms/{chat}/state")
async def room_state(chat: str, _=Depends(require_login)):
    return rooms.state(chat)


@router.post("/api/rooms/{chat}/voice")
async def room_voice(chat: str, request: Request, _=Depends(require_login)):
    """The open room tab's heartbeat (every 20 s): it renews where voice lands.
    The rounds never wait on the reading (Krem 2026-11-08)."""
    await _room_or_404(chat)
    touch = getattr(rooms._sm(), 'touch_landing', None)
    if callable(touch):
        touch(chat)
    return {'ok': True}
