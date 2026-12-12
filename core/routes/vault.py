# core/routes/vault.py — prompt-vault lifecycle routes.
"""POST setup / unlock / lock. Vault state rides /api/status (chat.py) as a
top-level `vault: {exists, unlocked}` key — the same poll channel that syncs
private_chat.

Wrong key = 403, NEVER 401 — the shared fetch.js redirects any 401 to
/login, so a passphrase typo would log the user out (recon finding 5). 401
is transport-layer in this app; wrong-key is application. A constant delay
on every failed unlock blunts guessing. The passphrase is read from the
JSON body and never logged or echoed.
"""
import asyncio
import logging

from fastapi import APIRouter, Request, Depends, HTTPException

from core.auth import require_login, require_browser
from core import prompt_vault

logger = logging.getLogger(__name__)
# The person at the vault's own controls reads it (the reader rule).
router = APIRouter(dependencies=[Depends(prompt_vault.editor_reader)])

_FAIL_DELAY_S = 0.75


def _managed_guard():
    """Managed mode hides the eyeball and 403s private chats — the vault
    inherits unavailability. Locking stays allowed (safe direction)."""
    from core.settings_manager import settings as sm_settings
    if sm_settings.is_managed():
        raise HTTPException(status_code=403,
                            detail="The vault is disabled in managed mode")


@router.post("/api/vault/setup")
async def vault_setup(request: Request, _=Depends(require_browser)):
    """Create the vault and unlock it. 409 if one already exists."""
    _managed_guard()
    data = await request.json()
    ok, code = prompt_vault.setup(data.get('key') or '')
    if ok:
        return {"status": "success", "vault": prompt_vault.vault_status()}
    if code == 'exists':
        raise HTTPException(status_code=409, detail="A vault already exists")
    if code == 'bad_passphrase':
        raise HTTPException(status_code=400, detail="Passphrase must not be empty")
    raise HTTPException(status_code=500, detail=f"Vault setup failed ({code})")


@router.post("/api/vault/unlock")
async def vault_unlock(request: Request, _=Depends(require_browser)):
    """Unlock with the passphrase. Idempotent while unlocked."""
    _managed_guard()
    data = await request.json()
    ok, code = prompt_vault.unlock(data.get('key') or '')
    if ok:
        return {"status": "success", "vault": prompt_vault.vault_status()}
    if code == 'sealing':
        raise HTTPException(status_code=409,
                            detail="The vault is locking right now: a private reply is being stopped first. "
                                   "Try again in a few seconds.")
    await asyncio.sleep(_FAIL_DELAY_S)   # constant failure delay
    if code == 'no_vault':
        raise HTTPException(status_code=404,
                            detail="No vault exists — set one up first")
    if code == 'newer':
        raise HTTPException(status_code=409,
                            detail="This vault was written by a newer Sapphire than this one, so it can't be "
                                   "opened here. It was not touched. Update Sapphire, or restore a backup "
                                   "made by this version.")
    if code == 'corrupt':
        raise HTTPException(status_code=500,
                            detail="Vault file was corrupt — quarantined as "
                                   ".bad-<stamp> beside it. Restore from a backup.")
    # wrong_key
    raise HTTPException(status_code=403, detail="Wrong passphrase")


@router.post("/api/vault/rekey")
async def vault_rekey(request: Request, _=Depends(require_browser)):
    """Change the vault passphrase. Requires the CURRENT passphrase even
    while unlocked (an open session is not proof of key knowledge). Lock
    state is preserved. Same failure posture as unlock: 403 never 401,
    constant delay on every failure."""
    _managed_guard()
    data = await request.json()
    ok, code = prompt_vault.rekey(data.get('current') or '', data.get('new') or '')
    if ok:
        return {"status": "success", "vault": prompt_vault.vault_status()}
    await asyncio.sleep(_FAIL_DELAY_S)   # constant failure delay
    if code == 'no_vault':
        raise HTTPException(status_code=404,
                            detail="No vault exists — set one up first")
    if code == 'bad_passphrase':
        raise HTTPException(status_code=400,
                            detail="New passphrase must not be empty")
    if code == 'newer':
        raise HTTPException(status_code=409,
                            detail="This vault was written by a newer Sapphire than this one, so it can't be "
                                   "opened here. It was not touched. Update Sapphire, or restore a backup "
                                   "made by this version.")
    if code == 'corrupt':
        raise HTTPException(status_code=500,
                            detail="Vault file is corrupt — restore from a "
                                   "backup before changing the key.")
    if code == 'wrong_key':
        raise HTTPException(status_code=403, detail="Wrong current passphrase")
    raise HTTPException(status_code=500, detail=f"Rekey failed ({code})")


@router.post("/api/vault/move")
async def vault_move(request: Request, _=Depends(require_browser)):
    """v1.1 store toggle: move a prompt or piece between the vault and the
    regular store. direction 'in' = encrypt, 'out' = plaintext (the client
    confirms 'out' — it writes decrypted content to disk)."""
    _managed_guard()
    data = await request.json()
    direction = data.get('direction')
    kind = data.get('kind')
    if direction not in ('in', 'out'):
        raise HTTPException(status_code=400, detail="direction must be 'in' or 'out'")
    from core import prompt_crud
    if kind == 'prompt':
        fn = (prompt_crud.move_prompt_to_vault if direction == 'in'
              else prompt_crud.move_prompt_from_vault)
        ok, msg = fn(data.get('name') or '')
    elif kind == 'piece':
        fn = (prompt_crud.move_piece_to_vault if direction == 'in'
              else prompt_crud.move_piece_from_vault)
        ok, msg = fn(data.get('comp_type') or '', data.get('key') or '')
    else:
        raise HTTPException(status_code=400, detail="kind must be 'prompt' or 'piece'")
    if ok:
        return {"status": "success", "message": msg}
    if msg == prompt_crud.VAULT_LOCKED_MSG:
        raise HTTPException(status_code=409, detail=msg)
    raise HTTPException(status_code=400, detail=msg)


@router.post("/api/vault/move-batch")
async def vault_move_batch(request: Request, _=Depends(require_browser)):
    """Bulk store toggle: {direction, items:[{kind:'piece',comp_type,key} |
    {kind:'prompt',name}]} → per-item receipts, ONE change event at the end.
    Runs in the threadpool — a 150-item batch rewrites the vault per item
    and must not hold the event loop (2026-09-08)."""
    _managed_guard()
    data = await request.json()
    direction = data.get('direction')
    items = data.get('items')
    if direction not in ('in', 'out'):
        raise HTTPException(status_code=400, detail="direction must be 'in' or 'out'")
    if not isinstance(items, list) or not items or len(items) > 2000:
        raise HTTPException(status_code=400, detail="items must be a non-empty list (max 2000)")
    if not all(isinstance(it, dict) and it.get('kind') in ('prompt', 'piece') for it in items):
        raise HTTPException(status_code=400, detail="each item needs kind 'prompt' or 'piece'")
    from starlette.concurrency import run_in_threadpool
    from core import prompt_crud
    result = await run_in_threadpool(prompt_crud.move_batch, direction, items)
    if result.get('locked'):
        raise HTTPException(status_code=409, detail=prompt_crud.VAULT_LOCKED_MSG)
    return result


@router.post("/api/vault/delete")
async def vault_delete(request: Request, _=Depends(require_browser)):
    """Delete the vault AND every private chat it encrypts — the forgotten-
    passphrase exit. The client asks twice; the body must carry the typed
    words too, so no stray POST can do this."""
    _managed_guard()
    data = await request.json()
    if (data.get('confirm') or '').strip().upper() != 'I UNDERSTAND':
        raise HTTPException(status_code=400, detail="Type I UNDERSTAND to delete the vault")
    from starlette.concurrency import run_in_threadpool
    ok, code = await run_in_threadpool(prompt_vault.destroy)
    if ok:
        return {"status": "success", "vault": prompt_vault.vault_status()}
    if code == 'no_vault':
        raise HTTPException(status_code=404, detail="There is no vault to delete")
    if code == 'busy':
        raise HTTPException(status_code=409,
                            detail="A private chat is still answering — try again when it finishes")
    raise HTTPException(status_code=500, detail=f"Vault delete failed ({code})")


@router.post("/api/vault/touch")
async def vault_touch(request: Request, _=Depends(require_login)):
    """The person is here: they are typing. Resets the idle clock while the
    vault is open; nothing otherwise. Until this existed only SENDING counted,
    so the vault locked under someone composing a long private message and
    their draft was cleared with it, though the docs said typing counts
    (timing scout, 2026-11-26). The page calls it at most every 20 s while
    keys are being pressed. A logged-in browser only: an API token is not the
    person and cannot hold the vault open."""
    if prompt_vault.person_reads(request) and prompt_vault.vault_unlocked():
        prompt_vault.touch()
    return {"status": "success"}


@router.post("/api/vault/lock")
async def vault_lock(_=Depends(require_login)):
    """Lock NOW. Synchronous by contract (phase 0b): active-preset handoff
    and the vault_changed event complete inside lock(), BEFORE this returns
    200 — the eyeball client's follow-up `PUT private_chat:false` must see
    the locked world. Idempotent. A private turn in flight is stopped first
    (prompt_vault's leases), which can take a few seconds: off the event
    loop, so the turn's own end is never waiting on this request."""
    from starlette.concurrency import run_in_threadpool
    await run_in_threadpool(prompt_vault.lock, "user")
    return {"status": "success", "vault": prompt_vault.vault_status()}
