# core/routes/notifications.py - the notification center's door (core/notify.py)
#
# GET    /api/notifications            rows (active first, newest first) + counts
# POST   /api/notifications            a row from a tab (it painted the toast already)
# POST   /api/notifications/read       everything read (opening the page)
# POST   /api/notifications/{id}/read  one row read (a toast or sidebar row clicked)
# POST   /api/notifications/{id}/repair the row's one-click fix (notify.register_repair)
# DELETE /api/notifications/{id}       one row gone; 409 while it is active
# DELETE /api/notifications            every row that is not active
import asyncio
import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request

from core import notify
from core.auth import require_browser, require_login, token_caller
from core.request_context import session_origin

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/api/notifications")
async def list_notifications(request: Request, level: str = '', source: str = '', unread: Optional[bool] = None,
                             limit: int = notify.RING, _=Depends(require_login)):      # the bell counts the whole ring
    stranger = token_caller(request)        # an API token: no row about a private task (notify.py `kept`)
    return {"rows": notify.rows(level=level or None, source=source or None, unread=unread,
                                limit=max(1, min(int(limit), notify.RING)), stranger=stranger),
            "counts": notify.counts(stranger=stranger)}


@router.post("/api/notifications")
async def post_notification(request: Request, _=Depends(require_login)):
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="a JSON object is required")
    title = str(body.get('title') or '').strip()
    if not title:
        raise HTTPException(status_code=400, detail="title is required")
    from core import acting
    rid = notify.notify(title, level=str(body.get('level') or 'info'), body=body.get('body') or '',
                        source=str(body.get('source') or 'web'), go=body.get('go'),
                        key=body.get('key'), origin=session_origin.get(),
                        owner=acting.person())              # a toast this person's own tab painted: their row
    return {"id": rid, "row": notify.get(rid), "counts": notify.counts(stranger=token_caller(request))}


@router.post("/api/notifications/read")
async def read_all(request: Request, _=Depends(require_login)):
    stranger = token_caller(request)
    return {"read": notify.mark_all_read(origin=session_origin.get(), stranger=stranger),
            "counts": notify.counts(stranger=stranger)}


@router.post("/api/notifications/{rid}/read")
async def read_one(rid: str, request: Request, _=Depends(require_login)):
    stranger = token_caller(request)
    if not notify.mark_read(rid, origin=session_origin.get(), stranger=stranger):
        raise HTTPException(status_code=404, detail="no such notification")
    return {"counts": notify.counts(stranger=stranger)}


@router.post("/api/notifications/{rid}/repair")
async def repair_one(rid: str, request: Request, _=Depends(require_browser)):
    # A row's fix is whatever was registered for it: installing a plugin's packages and switching
    # it on, turning Mind Palace on and starting an import. Each of those is browser-only at its own
    # route, and through this button a key of class `shape` did them, on a private row too.
    origin = session_origin.get()
    try:
        ok, words = await asyncio.to_thread(notify.repair, rid, origin)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"ok": ok, "message": words, "row": notify.get(rid), "counts": notify.counts(stranger=token_caller(request))}


@router.delete("/api/notifications/{rid}")
async def dismiss_one(rid: str, request: Request, _=Depends(require_login)):
    stranger = token_caller(request)
    try:
        gone = notify.dismiss(rid, origin=session_origin.get(), stranger=stranger)
    except ValueError:
        raise HTTPException(status_code=409, detail="still active: it goes when its work ends")
    if not gone:
        raise HTTPException(status_code=404, detail="no such notification")
    return {"counts": notify.counts(stranger=stranger)}


@router.delete("/api/notifications")
async def clear_all(request: Request, _=Depends(require_login)):
    stranger = token_caller(request)
    return {"cleared": notify.clear(origin=session_origin.get(), stranger=stranger),
            "counts": notify.counts(stranger=stranger)}
