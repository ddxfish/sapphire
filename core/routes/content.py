# core/routes/content.py - Prompts, toolsets, spices, personas, and spice set routes
import json
import re
import logging
from pathlib import Path

from fastapi import APIRouter, Request, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, Response

import config
from core.auth import require_login, require_browser, open_chat_kept, token_caller
from core.api_fastapi import get_system, _apply_chat_settings, PROJECT_ROOT, reapply_if_active
from core.event_bus import publish, Events
from core import acting, prompts, prompt_vault
from core import paths

logger = logging.getLogger(__name__)

# The editor's routes: the person at the screen reads the vault while it is
# unlocked (the reader rule, core/prompt_vault.py). What the open CHAT is sent
# is built for that chat's own reader, whoever asks (core/brain.py).
router = APIRouter(dependencies=[Depends(prompt_vault.editor_reader)])


def _build_spice_response(system=None, kept=False):
    """Build standardized spice response dict. `enabled`: the category is in
    the spice set of the chat on screen (what that chat draws from)."""
    spices_raw = prompts.prompt_manager.spices
    meta = prompts.prompt_manager.spice_meta
    in_set = None
    try:
        from core.chat import turn_spice
        if not kept:                # an API token while a private chat is open: not that chat's set
            in_set = turn_spice.categories((system or get_system()).llm_chat.session_manager.get_chat_settings())
    except Exception:
        pass
    categories = {}
    for cat_name, spice_list in spices_raw.items():
        cat_meta = meta.get(cat_name, {})
        categories[cat_name] = {
            'spices': spice_list,
            'count': len(spice_list),
            'enabled': in_set is None or cat_name in in_set,
            'emoji': cat_meta.get('emoji', ''),
            'description': cat_meta.get('description', '')
        }
    return {
        "categories": categories,
        "category_count": len(categories),
        "total_spices": sum(c['count'] for c in categories.values())
    }


# =============================================================================
# PROMPTS ROUTES
# =============================================================================

@router.get("/api/prompts")
async def list_prompts(request: Request, _=Depends(require_login)):
    """List all prompts."""
    from core.chat.history import count_tokens
    from core import prompt_packs
    prompt_names = prompts.list_prompts()
    # Pack names shadowed by user entries carry NO source (the user copy wins)
    pack_sources = prompt_packs.get_sources()
    user_names = set(prompts.prompt_manager._monoliths) | set(prompts.prompt_manager._scenario_presets)
    prompt_list = []
    token = token_caller(request)
    for name in prompt_names:
        pdata = _prompt_for(name, token)
        if not pdata:
            continue                # kept from this caller
        content = pdata.get('content', '') if isinstance(pdata, dict) else str(pdata)
        prompt_list.append({
            'name': name,
            'type': pdata.get('type', 'unknown') if isinstance(pdata, dict) else 'monolith',
            'char_count': len(content),
            'token_count': count_tokens(content),
            'privacy_required': pdata.get('privacy_required', False) if isinstance(pdata, dict) else False,
            'source': pack_sources.get(name) if name not in user_names else None,
            # Vault marker (only ever true while unlocked, by construction) —
            # drives the 🗝 badge AND the editor's origin stamp (finding 6:
            # a stale editor must send origin='vault' so the server can
            # refuse the save after an idle-lock).
            'vault': prompts.is_vault_prompt(name)
        })
    from core import prompt_vault
    # "current": the prompt the chat on screen wears (its own setting; `default`
    # when the one it names is not there), as its turn builds it
    current = 'default'
    try:
        from core import brain
        # an API token is never told what an open private chat wears: the name
        # of a vault prompt went out here while the vault was open (Blue hunt)
        if not open_chat_kept(request):
            current = brain.prompt_shown(brain.open_brain(get_system().llm_chat))["name"]
    except Exception:
        pass
    return {"prompts": prompt_list, "current": current,
            "vault_state": prompt_vault.vault_status(),
            "vault_refs": prompt_vault.refs_names(),
            # Hidden pack prompts ({name: kind}) — not in the list, but a
            # chat may still point at one (story costume); dropdown
            # synthesizers use this to label the value instead of showing
            # a bare mystery name.
            "hidden": _hidden_for(token),
            "stock": _stock_prompt_names()}


_STOCK_PROMPT_NAMES = None


def _stock_prompt_names():
    """Names of prompts that ship with Sapphire (core/prompt_defaults) —
    drives the roster's 'Core' bulk selector. Cached; the files are static
    at runtime."""
    global _STOCK_PROMPT_NAMES
    if _STOCK_PROMPT_NAMES is None:
        names = set()
        base = Path(PROJECT_ROOT) / 'core' / 'prompt_defaults'
        for fn, key in (('prompt_pieces.json', 'scenario_presets'),
                        ('prompt_monoliths.json', None)):
            try:
                d = json.loads((base / fn).read_text(encoding='utf-8'))
                src = d.get(key, {}) if key else d
                names |= {k for k in src if isinstance(k, str)
                          and not k.startswith('_')}
            except Exception as e:
                logger.warning(f"stock prompt names: {fn} unreadable ({e})")
        _STOCK_PROMPT_NAMES = sorted(names)
    return _STOCK_PROMPT_NAMES


_STOCK_PIECE_KEYS = None


def _stock_piece_keys():
    """{type: [keys]} of pieces that ship with Sapphire (core/prompt_defaults/
    prompt_pieces.json `components`). Shipped pieces are merged INTO the user
    store at boot, so nothing at runtime can tell them from user-authored
    ones — this is the only source. Drives the modals' 'Custom' quick-select
    (same name-based rule as the roster's Core/Custom: an edited shipped
    piece still counts as shipped). Cached; the file is static at runtime."""
    global _STOCK_PIECE_KEYS
    if _STOCK_PIECE_KEYS is None:
        out = {}
        path = Path(PROJECT_ROOT) / 'core' / 'prompt_defaults' / 'prompt_pieces.json'
        try:
            comps = json.loads(path.read_text(encoding='utf-8')).get('components', {}) or {}
            for ctype, entries in comps.items():
                if isinstance(ctype, str) and isinstance(entries, dict):
                    keys = sorted(k for k in entries if isinstance(k, str) and not k.startswith('_'))
                    if keys:
                        out[ctype] = keys
        except Exception as e:
            logger.warning(f"stock piece keys: prompt_pieces.json unreadable ({e})")
        _STOCK_PIECE_KEYS = out
    return _STOCK_PIECE_KEYS


@router.post("/api/prompts/reload")
async def reload_prompts(request: Request, _=Depends(require_login)):
    """Reload prompts from disk."""
    prompts.prompt_manager.reload()
    return {"status": "success"}


@router.get("/api/prompts/components")
async def get_prompt_components(request: Request, _=Depends(require_login)):
    """Get prompt components (merged view) + plugin sources for pack pieces.
    A user piece shadowing a pack key carries no source (the user copy wins)."""
    from core import prompt_packs, prompt_vault
    user_components = prompts.prompt_manager._components
    # Visible view: hidden pack pieces (kind != 'user', unshadowed) are
    # dropped — engine scaffolding never reaches the piece accordions. The
    # renderer keeps reading the full prompt_manager.components merge.
    visible = prompts.visible_components()
    sources = {
        ctype: {k: v for k, v in entries.items()
                if k not in user_components.get(ctype, {})
                and k in visible.get(ctype, {})}
        for ctype, entries in prompt_packs.component_sources().items()
    }
    # Vault piece markers (unlocked only, unshadowed only) — 🗝 badge lane +
    # the piece editor's origin stamp (finding 6).
    # An API token gets the locked-vault view: no vault piece's key. This read
    # the vault's own full list, whoever asked (Blue hunt).
    vault_pieces = {} if token_caller(request) else {
        ctype: [k for k in entries if k not in user_components.get(ctype, {})]
        for ctype, entries in prompt_vault.overlay_components().items()
    }
    # Hidden piece NAMES (no text) — membership checks only. A user prompt
    # referencing engine scaffolding still renders (the merge is intact), so
    # the ⚠ missing-ref badge must not flag it as dangling.
    merged = prompts.prompt_manager.components
    hidden_keys = {
        ctype: [k for k in entries if k not in visible.get(ctype, {})]
        for ctype, entries in merged.items()
    }
    return {"components": visible,
            "sources": {k: v for k, v in sources.items() if v},
            "vault_pieces": {k: v for k, v in vault_pieces.items() if v},
            "hidden_keys": {k: v for k, v in hidden_keys.items() if v},
            # Shipped piece keys — the modals' 'Custom' selector (2026-09-08).
            "stock_pieces": _stock_piece_keys()}


# Registered BEFORE /api/prompts/{name} — the path-param route swallows any
# single-segment path defined after it (same reason /components sits above).

@router.get("/api/prompts/piece-usage")
async def get_piece_usage(request: Request, _=Depends(require_login)):
    """Usage index for the delete/cleanup tools: which prompts use each piece.
    While the vault is LOCKED its prompts are invisible to the index, so
    `vault_referenced` carries the salted-hash answer per plaintext piece —
    present only when locked AND the sidecar has piece-refs data."""
    from core import prompt_crud, prompt_vault
    status = prompt_vault.vault_status()
    refs_ok = prompt_vault.piece_refs_available()
    usage, danglers = prompt_crud.piece_usage(), prompt_crud.dangling_refs()
    if token_caller(request):
        # The index is the full view (the delete tools need "unused" to be true
        # for every reader), so it carries vault prompt names and vault piece
        # keys: an API token gets neither, the locked-vault view.
        vault_prompts = set(prompt_vault.overlay_presets()) | set(prompt_vault.overlay_monoliths())
        vault_keys = prompt_vault.overlay_components()
        mine = prompts.prompt_manager._components
        usage = {ctype: {k: [n for n in names if n not in vault_prompts] for k, names in entries.items()
                         if k not in vault_keys.get(ctype, {}) or k in mine.get(ctype, {})}
                 for ctype, entries in usage.items()}
        usage = {ctype: {k: names for k, names in entries.items() if names} for ctype, entries in usage.items()}
        usage = {ctype: entries for ctype, entries in usage.items() if entries}
        danglers = {n: v for n, v in danglers.items() if n not in vault_prompts}
    resp = {"usage": usage,
            "danglers": danglers,
            "vault": {**status, "piece_refs_available": refs_ok}}
    if status.get('exists') and not status.get('unlocked') and refs_ok:
        flagged = {}
        for ctype, entries in prompts.prompt_manager._components.items():
            hits = [k for k in entries
                    if prompt_vault.piece_vault_referenced(ctype, k)]
            if hits:
                flagged[ctype] = hits
        resp["vault_referenced"] = flagged
    return resp


def _piece_items(data, with_store=False):
    raw = data.get('items') if isinstance(data, dict) else None
    if not isinstance(raw, list) or not raw:
        raise HTTPException(status_code=400,
                            detail="items must be a non-empty list of {type, key}")
    items = []
    for it in raw:
        if not isinstance(it, dict) or not it.get('type') or not it.get('key'):
            raise HTTPException(status_code=400,
                                detail="each item needs type and key")
        if with_store:
            items.append((str(it['type']), str(it['key']),
                          str(it.get('store') or 'plain')))
        else:
            items.append((str(it['type']), str(it['key'])))
    return items


@router.get("/api/prompts/pieces/trash")
async def get_piece_trash(request: Request, _=Depends(require_login)):
    from core import prompt_crud
    return {"items": prompt_crud.list_trash()}


@router.post("/api/prompts/pieces/trash")
async def trash_prompt_pieces(request: Request, _=Depends(require_login)):
    """Soft-delete plaintext pieces into the trash store. Body: {items:
    [{type, key}]}. Vault/pack pieces are skipped here by design."""
    from core import prompt_crud
    trashed, skipped = prompt_crud.trash_pieces(_piece_items(await request.json()))
    return {"trashed": trashed, "skipped": skipped}


@router.post("/api/prompts/pieces/trash/restore")
async def restore_prompt_pieces(request: Request, _=Depends(require_login)):
    """Restore trashed pieces (store 'vault' rides the vault's own trash).
    Never overwrites a live key."""
    from core import prompt_crud
    restored, skipped = prompt_crud.restore_pieces(
        _piece_items(await request.json(), with_store=True))
    return {"restored": restored, "skipped": skipped}


@router.post("/api/prompts/pieces/trash/purge")
async def purge_prompt_pieces_trash(request: Request, _=Depends(require_browser)):
    """Empty the piece trash (final)."""
    from core import prompt_crud
    return {"purged": prompt_crud.purge_trash()}


@router.post("/api/prompts/pieces/rename")
async def rename_prompt_piece(request: Request, _=Depends(require_login)):
    """Safe rename: moves the piece in its own store and repoints every
    reference (user presets, unlocked vault, assembled state)."""
    from core import prompt_crud
    data = await request.json()
    ctype, old, new = (data.get('type') or '', data.get('old') or '',
                       data.get('new') or '')
    if not ctype or not old:
        raise HTTPException(status_code=400, detail="type and old are required")
    ok, msg = prompt_crud.rename_piece(ctype, old, new)
    if not ok:
        raise _refuse(msg)
    return {"status": "success", "message": msg}


@router.post("/api/prompts/pieces/strip-danglers")
async def strip_dangling_refs(request: Request, _=Depends(require_login)):
    """Strip every reference to a missing piece. Recomputed server-side at
    call time (idempotent). REFUSED while a vault exists and is locked —
    sealed pieces look missing, and stripping would destroy valid refs."""
    from core import prompt_crud, prompt_vault
    status = prompt_vault.vault_status()
    if status.get('exists') and not status.get('unlocked'):
        raise HTTPException(status_code=409,
                            detail="Vault is locked — sealed pieces look "
                                   "missing. Unlock it before stripping.")
    d = prompt_crud.dangling_refs()
    pairs = {(r['type'], r['key']) for refs in d.values() for r in refs}
    # A piece sitting in the TRASH is restorable — stripping its refs would
    # bring the text back unwired on restore (2026-08-21 hunt). Skip those;
    # only refs to pieces that exist NOWHERE strip.
    in_trash = {(it.get('type'), it.get('key')) for it in prompt_crud.list_trash()}
    skipped = sorted(pairs & in_trash)
    pairs -= in_trash
    stripped = []
    for ctype, key in sorted(pairs):
        res = prompt_crud.rewrite_piece_refs(ctype, key, None,
                                             reason="strip dangling refs")
        stripped.append({'type': ctype, 'key': key,
                         'prompts': res['changed'] + res['vault_changed']})
    return {"stripped": stripped, "count": len(pairs),
            "skipped_in_trash": [{'type': t, 'key': k} for t, k in skipped]}


def _prompt_for(name, token: bool):
    """A prompt as this caller reads it: an API token's read of `default` and
    of a private playthrough's costume is not the person's (prompts.for_token)."""
    return prompts.for_token(name) if token else prompts.get_prompt(name)


def _hidden_for(token: bool) -> dict:
    """The hidden pack prompts ({name: kind}) a caller is told of: for an API
    token, none that is a private chat's costume (its name holds the chat's)."""
    hidden = prompts.hidden_prompt_kinds()
    return {n: k for n, k in hidden.items() if not prompts.costume_kept(n)} if token else hidden


@router.get("/api/prompts/{name}")
async def get_prompt(name: str, request: Request, _=Depends(require_login)):
    """Get a specific prompt."""
    from core.chat.history import count_tokens
    pdata = _prompt_for(name, token_caller(request))
    if not pdata:
        raise HTTPException(status_code=404, detail=f"Prompt '{name}' not found")
    content = pdata.get('content', '') if isinstance(pdata, dict) else str(pdata)
    pdata['char_count'] = len(content)
    pdata['token_count'] = count_tokens(content)
    return {"name": name, "data": pdata}


def _refuse(problem, status=400):
    """A refusal as an HTTPException. A name check's Problem picks its own
    status (taken/asleep → 409) and its code rides X-Problem, so neither the
    server nor the client parses the wording (ultrareview 2026-11-08). A
    plain message keeps `status`."""
    code = getattr(problem, 'code', None)
    return HTTPException(status_code=problem.status if code else status,
                         detail=str(problem),
                         headers={'X-Problem': code} if code else None)


@router.put("/api/prompts/{name}")
async def save_prompt(name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Save a prompt. Optional 'reason' in the body rides the prompt ledger
    (the mutation layer emits the audit event — prompt_manager saver diffs)."""
    data = await request.json()
    reason = (data.pop('reason', None) or '').strip() or None
    origin = (data.pop('origin', None) or '').strip() or None
    # The client states intent — this PUT is both the create and the edit
    # path (hunt 2026-11-08): create = must be a NEW usable name (409/400);
    # update = must still exist (404) — a late debounced save used to
    # resurrect a prompt deleted or renamed elsewhere.
    create = bool(data.pop('create', False))
    update = bool(data.pop('update', False))
    if create:
        bad = prompts.prompt_name_problem(name)
        if bad:
            raise _refuse(bad)
    elif update and not prompts.get_prompt(name):
        if origin == 'vault':
            raise HTTPException(status_code=409, detail=prompts.VAULT_LOCKED_MSG)
        raise HTTPException(status_code=404, detail=f"Prompt '{name}' no longer exists "
                                                   f"(deleted or renamed elsewhere)")
    success, msg = prompts.save_prompt(name, data, allow_overwrite=not create,
                                       reason=reason, origin=origin)
    if success:
        if prompts.is_vault_prompt(name):
            # Name-free on purpose: every open tab receives it, and a vault
            # name must never ride the bus.
            publish(Events.PROMPT_CHANGED, {"name": "", "action": "vault_changed"})
        else:
            publish(Events.PROMPT_CHANGED, {"name": name, "action": "saved"})
        if reason:
            # Reason-only delivery: with no content diff the saver emits
            # nothing, so a why typed after the last keystroke needs its own
            # event. The sink is idempotent when the diff already carried it.
            try:
                from core.audit import emit
                emit({'kind': 'reason', 'name': name, 'actor': 'user',
                      'reason': reason})
            except Exception:
                pass
        reapply_if_active(system, 'prompt', name)
        return {"status": "success", "name": name}
    else:
        if msg == prompts.VAULT_LOCKED_MSG:
            raise HTTPException(status_code=409, detail=msg)
        raise HTTPException(status_code=400, detail=msg or "Failed to save prompt")


@router.post("/api/prompts/{name}/rename")
async def rename_prompt(name: str, request: Request, _=Depends(require_login),
                        system=Depends(get_system)):
    """Safe rename: moves the prompt in its own store and repoints chats,
    personas and continuity tasks. 409 when the new name is taken."""
    data = await request.json()
    new = (data.get('new_name') or '').strip()
    was_vault = prompts.is_vault_prompt(name)
    ok, msg = prompts.rename_prompt(name, new)
    if not ok:
        raise _refuse(msg)
    publish(Events.PROMPT_DELETED, {"name": "" if was_vault else name})
    publish(Events.PROMPT_CHANGED, {"name": "" if was_vault else new,
                                    "action": "vault_changed" if was_vault else "saved"})
    # The active chat now points at the new name — re-apply so the live
    # prompt and active-preset tracking follow.
    try:
        if (system.llm_chat.session_manager.get_chat_settings() or {}).get('prompt') == new:
            prompts.activate_prompt(new, system)
    except Exception as e:
        logger.warning(f"[PROMPTS] rename re-activate of '{new}' failed: {e}")
    return {"status": "success", "name": new, "message": msg}


@router.delete("/api/prompts/{name}")
async def delete_prompt(name: str, request: Request, _=Depends(require_login),
                        reason: str = None):
    """Delete a prompt. Optional ?reason= lands in the prompt ledger."""
    was_vault = prompts.is_vault_prompt(name)   # membership gone after delete
    if prompts.delete_prompt(name, reason=(reason or '').strip() or None):
        publish(Events.PROMPT_DELETED, {"name": "" if was_vault else name})
        return {"status": "success", "name": name}
    # delete_prompt returns False for pack-shipped prompts (read-only) and
    # for unknown names — surface the real reason instead of a generic 500.
    from core import prompt_packs
    owner = prompt_packs.get_sources().get(name)
    if owner:
        raise HTTPException(status_code=403,
                            detail=f"'{name}' is shipped by plugin '{owner}' — read-only. "
                                   f"Disable the plugin to remove it, or save a user prompt "
                                   f"with the same name to shadow it.")
    raise HTTPException(status_code=404, detail=f"Prompt '{name}' not found")


@router.put("/api/prompts/components/{comp_type}/{key}")
async def save_prompt_component(comp_type: str, key: str, request: Request, _=Depends(require_login)):
    """Save a prompt component.

    Writes the PRIVATE dict — the `.components` property returns a merged
    copy when plugin prompt-packs are registered, so mutating it would be
    silently lost. Saving a key that shadows a pack piece is the intended
    edit path (user wins the merge)."""
    data = await request.json()
    value = data.get('value', '')
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="Component value must be a string")
    reason = (data.get('reason') or '').strip() or None
    origin = (data.get('origin') or '').strip() or None
    # Intent, as for prompts: create = new usable key (editor + New /
    # Duplicate overwrote a same-named piece — + New blanked it); update =
    # must still exist (a late save resurrected a deleted/renamed piece).
    if data.get('create'):
        bad = prompts.piece_key_problem(comp_type, key)
        if bad:
            raise _refuse(bad)
    elif data.get('update') and key not in prompts.prompt_manager.components.get(comp_type, {}):
        if origin == 'vault':
            raise HTTPException(status_code=409, detail=prompts.VAULT_LOCKED_MSG)
        raise HTTPException(status_code=404, detail=f"Piece '{comp_type}/{key}' no longer "
                                                   f"exists (deleted or renamed elsewhere)")
    ok, msg = prompts.save_component(comp_type, key, value, reason=reason,
                                     origin=origin)
    if not ok:
        # a refusal is the caller's to fix, not a server fault: a flagless
        # save under a sealed key answered 500 (live check 2026-11-26)
        if msg in (prompts.VAULT_LOCKED_MSG,
                   prompts.PIECE_ASLEEP_MSG.format(piece=f"{comp_type}/{key}")):
            raise HTTPException(status_code=409, detail=msg)
        raise HTTPException(status_code=500, detail=msg)
    if reason:
        # Reason-only delivery — see save_prompt: no diff means no saver
        # event, and the why must still reach the ledger.
        try:
            from core.audit import emit
            emit({'kind': 'reason', 'comp_type': comp_type, 'key': key,
                  'actor': 'user', 'reason': reason})
        except Exception:
            pass
    # vault flag: tells the editor where the piece landed so it can badge
    # 🗝 immediately (the SSE echo may be deferred while the user is typing).
    return {"status": "success", "vault": msg.endswith("(vault)"),
            "components": prompts.visible_components()}


@router.delete("/api/prompts/components/{comp_type}/{key}")
async def delete_prompt_component(comp_type: str, key: str, request: Request,
                                  _=Depends(require_login), reason: str = None):
    """Delete a prompt component (user entries only — pack pieces are
    read-only; deleting a user shadow makes the pack piece show through).
    Optional ?reason= lands in the prompt ledger."""
    ok, code = prompts.delete_component(comp_type, key,
                                        reason=(reason or '').strip() or None)
    if ok:
        return {"status": "success", "components": prompts.visible_components()}
    if code == 'store_latch':
        raise HTTPException(status_code=500,
                            detail="Delete not persisted — the prompt store failed to "
                                   "load earlier. Fix user/prompts/prompt_pieces.json and reload.")
    if code == 'pack_owned':
        from core import prompt_packs
        owner = prompt_packs.piece_source(comp_type, key)
        raise HTTPException(status_code=403,
                            detail=f"'{comp_type}/{key}' is shipped by plugin '{owner}' — "
                                   f"read-only. Disable the plugin to remove it.")
    raise HTTPException(status_code=404, detail=f"Component '{comp_type}/{key}' not found")


@router.post("/api/prompts/{name}/load")
async def load_prompt(name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Load/activate a prompt. Shared logic lives in prompts.activate_prompt."""
    ok, msg = prompts.activate_prompt(name, system)
    if not ok:
        raise HTTPException(status_code=404, detail=msg)
    return {"status": "success", "name": name}


@router.post("/api/prompts/reset")
async def reset_prompts(request: Request, _=Depends(require_browser)):
    """Reset prompts to factory defaults."""
    if prompts.prompt_manager.reset_to_defaults():
        return {"status": "success"}
    else:
        raise HTTPException(status_code=500, detail="Failed to reset prompts")


@router.post("/api/prompts/merge")
async def merge_prompts(request: Request, _=Depends(require_login)):
    """Merge factory defaults into user prompts."""
    result = prompts.prompt_manager.merge_defaults()
    if result and result.get("error"):
        raise HTTPException(status_code=409, detail=result["error"])
    if result:
        return {"status": "success", **result}
    raise HTTPException(status_code=500, detail="Failed to merge prompts")


@router.post("/api/system/merge-updates")
async def merge_updates(request: Request, _=Depends(require_login)):
    """Unified merge: add missing prompts + personas from app updates."""
    from datetime import datetime
    backup_dir = str(paths.user("backups", datetime.now().strftime("%Y%m%d_%H%M%S")))

    prompt_result = prompts.prompt_manager.merge_defaults(backup_dir)
    if prompt_result and prompt_result.get("error"):
        raise HTTPException(status_code=409, detail=prompt_result["error"])
    if not prompt_result:
        raise HTTPException(status_code=500, detail="Failed to merge prompt defaults")

    from core.personas import persona_manager
    personas_added = persona_manager.merge_defaults(backup_dir)

    added = prompt_result["added"]
    added["personas"] = personas_added

    return {"status": "success", "backup": prompt_result["backup"], "added": added}


@router.post("/api/prompts/reset-chat-defaults")
async def reset_prompts_chat_defaults(request: Request, _=Depends(require_browser)):
    """Reset chat_defaults.json to factory."""
    defaults_path = paths.user("settings", "chat_defaults.json")
    if defaults_path.exists():
        defaults_path.unlink()
    return {"status": "success"}


# =============================================================================
# TOOLSET ROUTES
# =============================================================================

@router.get("/api/toolsets")
async def list_toolsets(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """List all toolsets. Use ?filter=sidebar to exclude module-level entries."""
    from core.toolsets import toolset_manager
    function_manager = system.llm_chat.function_manager
    filter_mode = request.query_params.get("filter", "")
    ts_set = set()
    ts_set.update(function_manager.get_available_toolsets())
    ts_set.update(toolset_manager.get_toolset_names())
    network_functions = set(function_manager.get_network_functions())
    hidden = function_manager.get_hidden_functions()

    toolsets = []
    for name in sorted(ts_set):
        if name == "all":
            func_list = [t['function']['name'] for t in function_manager.all_possible_tools
                         if t['function']['name'] not in hidden]
            ts_type = "builtin"
        elif name == "none":
            func_list = []
            ts_type = "builtin"
        elif name in function_manager.function_modules and not toolset_manager.toolset_exists(name):
            # Pure module (no toolset override) — skip for sidebar
            if filter_mode == "sidebar":
                continue
            func_list = [n for n in function_manager.function_modules[name]['available_functions']
                         if n not in hidden]
            if not func_list:
                # every tool in it is hidden (a call's passphrase tool):
                # nothing to pick, and picking it gave a chat no tools
                continue
            ts_type = "module"
        elif toolset_manager.toolset_exists(name):
            func_list = toolset_manager.get_toolset_functions(name)
            ts_type = toolset_manager.get_toolset_type(name)
        else:
            func_list = []
            ts_type = "unknown"

        toolsets.append({
            "name": name,
            "type": ts_type,
            "function_count": len(func_list),
            "functions": func_list,
            "emoji": toolset_manager.get_toolset_emoji(name) if toolset_manager.toolset_exists(name) else "",
            "has_network_tools": bool(set(func_list) & network_functions)
        })
    return {"toolsets": toolsets}


@router.get("/api/toolsets/current")
async def get_current_toolset(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """The toolset of the chat on screen and the tools its next turn is given."""
    from core import brain
    return brain.tools_shown(system.llm_chat.function_manager, brain.open_brain(system.llm_chat))


@router.post("/api/toolsets/{toolset_name}/activate")
async def activate_toolset(toolset_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Put a toolset on the open chat: saved to the chat, which is all there
    is to it. Its next turn resolves its tools from that (core/brain.py)."""
    sm = system.llm_chat.session_manager
    # R5 intent: if a vault eviction retargets the active chat between this
    # request and the write, the store refuses.
    _active = sm.get_active_chat_name()
    if not sm.update_chat_settings({"toolset": toolset_name},
                                   expected_active=_active):
        raise HTTPException(status_code=409,
                            detail="Active chat changed — toolset not applied")
    publish(Events.TOOLSET_CHANGED, {"name": toolset_name},
            owner=acting.person() or acting.EVERYONE)       # put on THIS person's chat
    return {"status": "success", "toolset": toolset_name}


def _offline_tool_modules():
    from core.plugin_loader import plugin_loader
    info = plugin_loader._plugins.get("mcp_client") or {}
    daemon = info.get("daemon_module")
    if info.get("loaded") and hasattr(daemon, "offline_tool_modules"):
        return daemon.offline_tool_modules()
    return {}


@router.get("/api/functions")
async def list_functions(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """List all available functions."""
    function_manager = system.llm_chat.function_manager
    from core import brain
    enabled = set(brain.tools_shown(function_manager, brain.open_brain(system.llm_chat))["enabled_functions"])
    network = set(function_manager.get_network_functions())
    hidden = function_manager.get_hidden_functions()
    modules = {}
    for module_name, module_info in function_manager.function_modules.items():
        for tool in module_info['tools']:
            func_name = tool['function']['name']
            if func_name in hidden:
                continue
            # One display group per tool CATEGORY (core/chat/function_manager.py,
            # 2026-10-08) - the same words an agent's toolset is made of. A
            # tool without one falls back to its module's GROUP, then the module.
            meta = function_manager.tool_meta(func_name) or {}
            key = meta.get('category') or module_info.get('group') or module_name
            slot = modules.setdefault(key, {"functions": [], "count": 0, "emoji": ""})
            slot["functions"].append({
                "name": func_name,
                "description": tool['function'].get('description', ''),
                "enabled": func_name in enabled,
                "is_network": func_name in network,
                "writes": bool(meta.get('writes')),
            })
            slot["count"] += 1
            slot["emoji"] = slot["emoji"] or module_info.get('emoji', '')
    result = {"modules": modules}
    # Keep offline names separate from callable functions and out of API-key
    # answers. The browser editor alone needs them to edit saved selections.
    if request.query_params.get("include_offline") == "1" and not token_caller(request):
        result["offline_modules"] = _offline_tool_modules()
    return result


@router.post("/api/toolsets/custom")
async def save_custom_toolset(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Save a custom toolset."""
    from core.toolsets import toolset_manager
    data = await request.json()
    name = data.get('name')
    functions = data.get('functions', [])
    if not name or not isinstance(name, str):
        raise HTTPException(status_code=400, detail="Name required")
    if not toolset_manager.toolset_exists(name):
        # '_' names are the file's own keys: dropped at the next load, and one
        # named _migrations would overwrite the once-only ledger.
        if name.startswith('_'):
            raise HTTPException(status_code=400, detail="A toolset name can't start with an underscore")
        _addressable(name, "A toolset name")
    # Names the engine reads as something else: "custom" is its word for an
    # ad-hoc pick, "all"/"none" are built in, and a module's name would hide
    # the module. An existing set keeps its name (it wins the lookup now).
    fm = system.llm_chat.function_manager
    if name in ('all', 'none', 'custom') or (
            name in fm.function_modules and not toolset_manager.toolset_exists(name)):
        raise HTTPException(status_code=400, detail=f"'{name}' is a built-in name - pick another")
    # Don't let a pending edit resurrect a deleted set or an uninstalled
    # server's permissions. Creation and old API clients omit this field.
    expected = data.get("expected_functions")
    if expected is None:
        saved = toolset_manager.save_toolset(name, functions)
    else:
        if not all(isinstance(items, list) and all(isinstance(fn, str) for fn in items)
                   for items in (functions, expected)):
            raise HTTPException(status_code=400, detail="Expected lists of tool names.")
        # An unchecked tool can disappear without changing the saved list.
        # Serialize validation and save with MCP removal. Allow additions from
        # configured offline connections and leave existing hidden names alone.
        from core import plugin_settings
        from contextlib import nullcontext
        added = set(functions).difference(expected)
        with plugin_settings.lock("mcp_client") if added else nullcontext():
            missing = added.difference(fm.execution_map)
            if missing and not token_caller(request):
                for cached in _offline_tool_modules().values():
                    missing.difference_update(cached)
            if missing:
                raise HTTPException(status_code=409, detail="Tools changed. Reload and try again.")
            saved = toolset_manager.save_toolset(name, functions, expected=expected)
    if saved is None:
        raise HTTPException(status_code=409, detail="This toolset changed. Reload and try again.")
    if saved:
        reapply_if_active(system, 'toolset', name)
        # Echo the canonical accepted function list so the UI can re-sync from
        # server-truth rather than trusting its own optimistic checkbox state.
        # function_manager filters out names whose plugins aren't currently
        # loaded — without this echo, UI showed checkboxes checked while the
        # server-side toolset didn't include them. 2026-05-20.
        accepted = toolset_manager.get_toolset_functions(name) or functions
        return {"status": "success", "name": name, "functions": accepted}
    elif toolset_manager.corrupt_error:
        raise HTTPException(status_code=409, detail=toolset_manager.corrupt_error)
    else:
        raise HTTPException(status_code=500, detail="Failed to save toolset")


@router.delete("/api/toolsets/{toolset_name:path}")
async def delete_toolset(toolset_name: str, request: Request, _=Depends(require_login)):
    """Delete a custom toolset. `:path` so a set saved (or imported) before names
    were checked, with a slash in its name, can still be deleted."""
    from core.toolsets import toolset_manager
    if toolset_manager.delete_toolset(toolset_name):
        return {"status": "success", "name": toolset_name}
    else:
        raise HTTPException(status_code=404, detail="Toolset not found or cannot delete")


@router.post("/api/toolsets/{toolset_name}/emoji")
async def set_toolset_emoji(toolset_name: str, request: Request, _=Depends(require_login)):
    """Set custom emoji for a toolset (works on presets and user toolsets)."""
    from core.toolsets import toolset_manager
    data = await request.json()
    emoji = data.get('emoji', '')
    if toolset_manager.set_emoji(toolset_name, emoji):
        return {"status": "success", "name": toolset_name, "emoji": emoji}
    else:
        raise HTTPException(status_code=404, detail="Toolset not found")


# =============================================================================
# SPICES ROUTES
# =============================================================================

def _save_spices():
    """Persist the spice pool, or say it did not happen: the routes used to
    answer "success" while the save was refused (an unreadable file on disk)."""
    if prompts.prompt_manager.save_spices() is False:
        raise HTTPException(status_code=409, detail=(
            "Not saved: your spices file (user/prompts/prompt_spices.json) could not be read, "
            "so Sapphire won't write over it. Fix the file, then Reload."))


def _addressable(name, what="Name"):
    """A NEW name must be one the app's own routes can reach again. These names
    ride in URL paths: a slash made a set that could be saved (typed, or from an
    imported file) and never deleted, since the path no longer matched, and a
    browser folds '.' and '..' out of a path before it is sent. Control
    characters and half an emoji (a lone surrogate, which no JSON reply can
    carry) have no business in a name. Anything else is the person's to pick:
    spaces, punctuation, a backslash, any script, emoji.
    Never run this on a name that already exists: that item must stay editable."""
    if '/' in name:
        raise HTTPException(status_code=400, detail=f"{what} can't contain a slash")
    if name in ('.', '..'):
        raise HTTPException(status_code=400, detail=f"{what} can't be only dots")
    if any(ord(c) < 32 or 0xD800 <= ord(c) <= 0xDFFF for c in name):
        raise HTTPException(status_code=400, detail=f"{what} has a character that can't be used in a name "
                                                    f"(a tab, a line break or a broken emoji)")
    if len(name) > 120:
        raise HTTPException(status_code=400, detail=f"{what} is too long (120 characters at most)")
    return name


def _spice_name(name, what="Name", exists=None):
    """A category or set name that will survive a reload: names starting with
    '_' are the file's own keys (_meta, _comment) and are dropped on load.
    `exists(name)` says the name is already there, and an existing name is
    never refused for its spelling (it must stay editable)."""
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=400, detail=f"{what} required")
    name = name.strip()
    if name.startswith('_'):
        raise HTTPException(status_code=400, detail=f"{what} can't start with an underscore")
    if exists and exists(name):
        return name
    return _addressable(name, what)


@router.get("/api/spices")
async def list_spices(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """List all spices."""
    return _build_spice_response(system, kept=open_chat_kept(request))


# Category routes MUST come before wildcard /api/spices/{category}/{index}
@router.post("/api/spices/category")
async def create_spice_category(request: Request, _=Depends(require_login)):
    """Create a spice category."""
    data = await request.json()
    name = _spice_name(data.get('name'), "A category name")
    spices = prompts.prompt_manager._spices
    if name in spices:
        raise HTTPException(status_code=409, detail=f"Category '{name}' already exists")
    spices[name] = []
    # Store emoji/description if provided
    emoji = data.get('emoji', '')
    description = data.get('description', '')
    if emoji or description:
        prompts.prompt_manager._spice_meta[name] = {'emoji': emoji, 'description': description}
    _save_spices()
    return {"status": "success", "name": name}


@router.delete("/api/spices/category/{name:path}")
async def delete_spice_category(name: str, request: Request, _=Depends(require_login)):
    """Delete a spice category."""
    spices = prompts.prompt_manager._spices
    if name not in spices:
        raise HTTPException(status_code=404, detail=f"Category '{name}' not found")
    del spices[name]
    prompts.prompt_manager._spice_meta.pop(name, None)
    _save_spices()
    return {"status": "success", "name": name}


@router.put("/api/spices/category/{name:path}")
async def rename_spice_category(name: str, request: Request, _=Depends(require_login)):
    """Rename a spice category."""
    data = await request.json()
    spices = prompts.prompt_manager._spices
    new_name = _spice_name(data.get('new_name'), "The new name", exists=lambda n: n == name)
    if name not in spices:
        raise HTTPException(status_code=404, detail=f"Category '{name}' not found")
    if new_name == name:
        return {"status": "success", "old_name": name, "new_name": new_name}
    if new_name in spices:
        # It used to replace that category's spices with this one's.
        raise HTTPException(status_code=409, detail=f"Category '{new_name}' already exists")
    spices[new_name] = spices.pop(name)
    # Transfer meta
    if name in prompts.prompt_manager._spice_meta:
        prompts.prompt_manager._spice_meta[new_name] = prompts.prompt_manager._spice_meta.pop(name)
    _save_spices()
    # The sets that held it follow the new name (they used to lose it).
    from core.spice_sets import spice_set_manager
    spice_set_manager.rename_category(name, new_name)
    return {"status": "success", "old_name": name, "new_name": new_name}


@router.post("/api/spices/category/{name}/emoji")
async def set_spice_category_emoji(name: str, request: Request, _=Depends(require_login)):
    """Set emoji for a spice category."""
    data = await request.json()
    emoji = data.get('emoji', '')
    if name not in prompts.prompt_manager._spices:
        raise HTTPException(status_code=404, detail=f"Category '{name}' not found")
    meta = prompts.prompt_manager._spice_meta.get(name, {})
    meta['emoji'] = emoji
    prompts.prompt_manager._spice_meta[name] = meta
    _save_spices()
    return {"status": "success", "name": name, "emoji": emoji}


@router.post("/api/spices/reload")
async def reload_spices(request: Request, _=Depends(require_login)):
    """Reload spices from disk."""
    prompts.prompt_manager._load_spices()
    return {"status": "success"}


# Individual spice CRUD - wildcard routes AFTER category routes
@router.post("/api/spices")
async def add_spice(request: Request, _=Depends(require_login)):
    """Add a new spice."""
    data = await request.json()
    category = data.get('category')
    content = data.get('content') or data.get('text')
    if not category or not content:
        raise HTTPException(status_code=400, detail="Category and content required")
    if not isinstance(content, str):
        # A non-string body value would persist into prompt_spices.json and
        # detonate later in the ghost-message weave.
        raise HTTPException(status_code=400, detail="Spice content must be a string")
    spices = prompts.prompt_manager._spices
    if category not in spices:
        raise HTTPException(status_code=404, detail=f"Category '{category}' not found")
    spices[category].append(content)
    _save_spices()
    publish(Events.SPICE_CHANGED, {"category": category, "action": "added"})
    return {"status": "success"}


@router.put("/api/spices/{category}/{index}")
async def update_spice(category: str, index: int, request: Request, _=Depends(require_login)):
    """Update a spice."""
    data = await request.json()
    content = data.get('content') or data.get('text')
    if not isinstance(content, str) or not content:
        raise HTTPException(status_code=400, detail="Spice content must be a non-empty string")
    spices = prompts.prompt_manager._spices
    if category not in spices or index < 0 or index >= len(spices[category]):
        raise HTTPException(status_code=404, detail="Spice not found")
    spices[category][index] = content
    _save_spices()
    publish(Events.SPICE_CHANGED, {"category": category, "index": index, "action": "updated"})
    return {"status": "success"}


@router.delete("/api/spices/{category}/{index}")
async def delete_spice(category: str, index: int, request: Request, _=Depends(require_login)):
    """Delete a spice."""
    spices = prompts.prompt_manager._spices
    if category not in spices or index < 0 or index >= len(spices[category]):
        raise HTTPException(status_code=404, detail="Spice not found")
    spices[category].pop(index)
    _save_spices()
    publish(Events.SPICE_CHANGED, {"category": category, "index": index, "action": "deleted"})
    return {"status": "success"}


# =============================================================================
# PERSONA ROUTES
# =============================================================================

@router.get("/api/personas")
async def list_personas(request: Request, _=Depends(require_login)):
    """List all personas with summary info."""
    from core.personas import persona_manager
    return {"personas": persona_manager.get_list(), "default": getattr(config, 'DEFAULT_PERSONA', '') or ''}


@router.post("/api/personas/release-phantom-scopes")
async def release_phantom_scopes(request: Request, _=Depends(require_login)):
    """One-time: account scopes saved as a 'default' that doesn't exist → none.
    Body: {lists: {scope_key: [values]}} from the scope endpoints the editor
    already fetched. Idempotent — a marker makes every later call a no-op."""
    from core.personas import persona_manager
    body = await request.json()
    lists = body.get("lists") if isinstance(body, dict) else None
    if not isinstance(lists, dict):
        raise HTTPException(status_code=400, detail="lists required")
    lists = {str(k): [str(v) for v in vs] for k, vs in lists.items() if isinstance(vs, list)}
    try:
        changed = persona_manager.release_phantom_scopes(lists)
    except Exception as e:
        logger.error(f"Phantom scope release failed: {e}")
        raise HTTPException(status_code=500, detail="Couldn't update personas")
    return {"done": changed is None, "changed": changed or {}}


@router.get("/api/personas/{name}")
async def get_persona(name: str, request: Request, _=Depends(require_login)):
    """Get single persona with full details."""
    from core.personas import persona_manager
    persona = persona_manager.get(name)
    if not persona:
        raise HTTPException(status_code=404, detail="Persona not found")
    return persona


@router.post("/api/personas")
async def create_persona(request: Request, _=Depends(require_login)):
    """Create a new persona."""
    from core.personas import persona_manager
    data = await request.json()
    name = data.get("name")
    if not name:
        raise HTTPException(status_code=400, detail="Name required")
    if not persona_manager.create(name, data):
        raise HTTPException(status_code=409, detail="Persona already exists or invalid name")
    return {"status": "success", "name": persona_manager._sanitize_name(name)}


@router.put("/api/personas/default")
async def set_default_persona(request: Request, _=Depends(require_login)):
    """Set the default persona for new chats."""
    from core.personas import persona_manager
    from core.settings_manager import settings
    data = await request.json()
    name = data.get("name", "")
    if name and not persona_manager.exists(name):
        raise HTTPException(status_code=404, detail="Persona not found")
    settings.set("DEFAULT_PERSONA", name, persist=True)
    return {"status": "success", "default": name}


@router.delete("/api/personas/default")
async def clear_default_persona(request: Request, _=Depends(require_login)):
    """Clear the default persona."""
    from core.settings_manager import settings
    settings.set("DEFAULT_PERSONA", "", persist=True)
    return {"status": "success"}


@router.put("/api/personas/{name}")
async def update_persona(name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Update an existing persona."""
    from core.personas import persona_manager
    if not persona_manager.exists(name):
        raise HTTPException(status_code=404, detail="Persona not found")
    data = await request.json()
    if "name" in data:
        problem = persona_manager.rename_problem(name, data["name"])
        if problem:
            raise _refuse(problem)
    before = (persona_manager.get(name) or {}).get("settings") or {}
    if not persona_manager.update(name, data):
        raise HTTPException(status_code=500, detail="Failed to update persona")
    # On rename, reapply must target the NEW name -- update() moved the
    # record, so the old name resolves to None and the hot-reload silently
    # no-op'd (S3 #1, hunt 2026-08-30).
    final_name = name if persona_manager.exists(name) \
        else persona_manager._sanitize_name(data.get("name", name))
    # What THIS edit changed, and only that, goes to the open chat wearing the
    # persona (a tagline, an avatar or a rename changes nothing in a chat).
    after = (persona_manager.get(final_name) or {}).get("settings") or {}
    changed = {k: v for k, v in after.items() if before.get(k) != v}
    # An API token's edit is saved to the persona and stops there while the
    # open chat is private: this wrote the changed fields (prompt, toolset,
    # model, scopes, voice) INTO that chat's own settings (Blue hunt).
    if not open_chat_kept(request):
        reapply_if_active(system, 'persona', final_name, changed=changed)
    # The server owns the name: the client adopts this, never its own guess.
    return {"status": "success", "name": final_name}


@router.delete("/api/personas/{name}")
async def delete_persona(name: str, request: Request, _=Depends(require_login)):
    """Delete a persona."""
    from core.personas import persona_manager
    if not persona_manager.delete(name):
        raise HTTPException(status_code=404, detail="Persona not found")
    return {"status": "success"}


@router.post("/api/personas/{name}/duplicate")
async def duplicate_persona(name: str, request: Request, _=Depends(require_login)):
    """Duplicate a persona with a new name."""
    from core.personas import persona_manager
    data = await request.json()
    new_name = data.get("name")
    if not new_name:
        raise HTTPException(status_code=400, detail="New name required")
    src_prompt = ((persona_manager.get(name) or {}).get("settings") or {}).get("prompt")
    if not persona_manager.duplicate(name, new_name):
        raise HTTPException(status_code=409, detail="Source not found or target name already exists")
    safe = persona_manager._sanitize_name(new_name)
    prompt = ((persona_manager.get(safe) or {}).get("settings") or {}).get("prompt")
    forked = bool(prompt) and prompt != src_prompt
    if forked:
        from core import prompt_crud
        vault = prompt_crud.is_vault_prompt(prompt)
        publish(Events.PROMPT_CHANGED, {"name": "" if vault else prompt,
                                        "action": "vault_changed" if vault else "saved"})
    return {"status": "success", "name": safe, "prompt": prompt if forked else None}


@router.post("/api/personas/{name}/avatar")
async def upload_persona_avatar(name: str, request: Request, file: UploadFile = File(...), _=Depends(require_login)):
    """Upload avatar image for a persona (max 4MB). Auto-resized to 512x512 webp."""
    from core.personas import persona_manager
    if not persona_manager.exists(name):
        raise HTTPException(status_code=404, detail="Persona not found")

    raw = await file.read()
    if len(raw) > 4 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Avatar too large (max 4MB)")

    # Resize to 512x512 square (center crop) and convert to webp
    data = _process_avatar(raw)
    filename = persona_manager.set_avatar(name, data)
    if not filename:
        raise HTTPException(status_code=500, detail="Failed to save avatar")
    return {"status": "success", "avatar": filename}


def _process_avatar(raw: bytes, size: int = 512) -> bytes:
    """Resize image to square webp. Center-crops to avoid distortion."""
    import io
    from PIL import Image

    # Guard against decompression bombs
    Image.MAX_IMAGE_PIXELS = 4096 * 4096

    img = Image.open(io.BytesIO(raw))
    img = img.convert("RGBA") if img.mode == "RGBA" else img.convert("RGB")

    # Center crop to square
    w, h = img.size
    if w != h:
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side))

    # Resize to target
    if img.size[0] != size:
        img = img.resize((size, size), Image.LANCZOS)

    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=85)
    return buf.getvalue()


def _hex_to_rgb(s):
    s = (s or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return None
    try:
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return None


def _color_from_name(name):
    """Deterministic pleasant color from a name (stable across re-exports)."""
    import colorsys
    h = 0
    for ch in (name or "?"):
        h = (h * 31 + ord(ch)) % 360
    r, g, b = colorsys.hls_to_rgb(h / 360.0, 0.45, 0.55)
    return (int(r * 255), int(g * 255), int(b * 255))


def _render_fallback_avatar(name, trim_color="", size=512):
    """Solid-color 512² card image for personas with no avatar — trim color if
    set, else a deterministic color from the name."""
    from PIL import Image
    color = _hex_to_rgb(trim_color) or _color_from_name(name)
    return Image.new("RGBA", (size, size), color + (255,))


@router.delete("/api/personas/{name}/avatar")
async def delete_persona_avatar(name: str, request: Request, _=Depends(require_login)):
    """Delete avatar for a persona, reverting to fallback."""
    from core.personas import persona_manager
    if not persona_manager.delete_avatar(name):
        raise HTTPException(status_code=404, detail="Persona not found")
    return {"status": "success"}


@router.get("/api/personas/{name}/avatar")
async def serve_persona_avatar(name: str, request: Request, _=Depends(require_login)):
    """Serve persona avatar image."""
    from core.personas import persona_manager
    avatar_path = persona_manager.get_avatar_path(name)
    if not avatar_path:
        raise HTTPException(status_code=404, detail="Avatar not found")
    return FileResponse(str(avatar_path))


@router.post("/api/personas/{name}/load")
async def load_persona(name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Stamp persona settings into the active chat."""
    from core.personas import persona_manager
    persona = persona_manager.get(name)
    if not persona:
        raise HTTPException(status_code=404, detail="Persona not found")

    from core.chat.request_keys import from_a_request
    settings = from_a_request(persona.get("settings", {}).copy())   # a persona is edited through requests: it carries no code-only key onto a chat
    settings["persona"] = name
    # Always stamp the scene explicitly (the persona's, or '' to clear) so activating a
    # persona fully sets the chat's background — no read-time inheritance. 2026-06-15.
    settings.setdefault("background", "")
    # Motion is background's twin (hunt 2026-08-17): without the explicit
    # stamp, update_chat_settings MERGES and the previous persona's motion
    # kept running forever on this chat.
    settings.setdefault("motion", "")
    # Every scope is stamped, or the previous persona's would persist through
    # the dict merge. A scope the persona doesn't name is OFF - the same
    # answer persona_manager.get() gives every reader; this used to stamp
    # 'default' while the editor showed None (scout hunt 2026-11-13).
    from core.chat.function_manager import scope_setting_keys
    for key in scope_setting_keys():
        if key not in settings:
            settings[key] = "none"
    # Privacy belongs to the CHAT, not the persona: carry the chat's current
    # private_chat through the switch (the eyeball is the only thing that
    # flips it). A persona's stored flag is ignored either direction.
    session_manager = system.llm_chat.session_manager
    from core.chat.history import sealed_prompt_name
    if sealed_prompt_name(settings.get('prompt')):
        raise HTTPException(status_code=409,
                            detail="This persona's prompt is asleep in the locked "
                                   "vault — unlock it first")
    # R5 intent: a vault eviction between this request and the write must
    # refuse — a persona payload must never merge into the landing chat.
    _active = session_manager.get_active_chat_name()
    current = session_manager.get_chat_settings() or {}
    settings["private_chat"] = bool(current.get("private_chat", False))
    if not session_manager.update_chat_settings(settings,
                                                expected_active=_active):
        raise HTTPException(status_code=409,
                            detail="Active chat changed — persona not applied")

    # Apply all settings (prompt, toolset, voice, spice set, scopes, state engine)
    _apply_chat_settings(system, settings)

    # chat + nested background/motion let the transcript view repaint the
    # scene live instead of waiting for the next sidebar load.
    publish(Events.CHAT_SETTINGS_CHANGED, {
        "persona": name,
        "chat": session_manager.active_chat_name,
        "settings": {"background": settings.get("background", ""),
                     "motion": settings.get("motion", ""),
                     # The pin rides along so the other tab's send-button
                     # badge and sidebar repaint (V15, 2026-09-21).
                     **{k: settings[k] for k in ("llm_primary", "llm_model") if k in settings}},
    })
    return {"status": "success", "persona": name, "settings": settings}


@router.post("/api/personas/from-chat")
async def create_persona_from_chat(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Create a persona from current active chat settings."""
    from core.personas import persona_manager
    data = await request.json()
    name = data.get("name")
    if not name:
        raise HTTPException(status_code=400, detail="Name required")

    if system.llm_chat.session_manager.pointer_sealed() is True:
        # locked, a reply that would not stop still holding a private chat: its
        # settings are not read into a plaintext persona
        raise HTTPException(status_code=409, detail="This chat is private and the vault is locked. Unlock it first.")
    chat_settings = system.llm_chat.session_manager.get_chat_settings()
    # Personas are one plaintext file, shown in every chat. A private chat's
    # Custom Context is words typed in private: it does not ride along (it
    # used to be copied out with no notice; isolation hunt C7, 2026-11-23).
    # The person can paste it into the persona themselves; the page says so.
    left_out = []
    if chat_settings.get("private_chat") and (chat_settings.get("custom_context") or "").strip():
        chat_settings = {k: v for k, v in chat_settings.items() if k != "custom_context"}
        left_out.append("custom_context")
    if not persona_manager.create_from_settings(name, chat_settings):
        raise HTTPException(status_code=409, detail="Persona already exists or invalid name")
    return {"status": "success", "name": persona_manager._sanitize_name(name),
            "left_out": left_out}


# =============================================================================
# PERSONA IMPORT/EXPORT
# =============================================================================

@router.get("/api/personas/{name}/export.png")
async def export_persona_card(name: str, request: Request, _=Depends(require_login)):
    """Export persona as a PNG character card. The image is the avatar (or a
    generated fallback); the persona bundle (prompt + components + voice + meta,
    minus the avatar — the pixels ARE the avatar) rides in a `sapphire_persona`
    tEXt chunk as base64 JSON."""
    import base64
    import io
    import json
    from datetime import datetime, timezone
    from PIL import Image, PngImagePlugin
    from core.personas import persona_manager
    from core.prompt_crud import get_prompt
    from core.prompt_manager import prompt_manager

    persona = persona_manager.get(name)
    if not persona:
        raise HTTPException(status_code=404, detail="Persona not found")

    settings = persona.get("settings", {})

    # Build the bundle — same schema as before MINUS the avatar field.
    bundle = {
        "sapphire_export": True,
        "type": "persona",
        "version": 1,
        "created": datetime.now(timezone.utc).isoformat(),
        "name": name,
        "tagline": persona.get("tagline", ""),
        "trim_color": settings.get("trim_color", ""),
        "voice": {
            "voice": settings.get("voice", ""),
            "speed": settings.get("speed", 1.0),
            "pitch": settings.get("pitch", 1.0),
        },
    }

    prompt_name = settings.get("prompt", "")
    # 'default' is the live-assembled-state SENTINEL, not a portable prompt:
    # exporting it snapshotted whatever pieces were worn right now (temporary
    # emotions included), and the import kept the receiver's own anyway.
    if prompt_name and prompt_name not in ("__story__", "default"):
        prompt_data = get_prompt(prompt_name)
        if isinstance(prompt_data, dict) and prompt_data.get('privacy_required'):
            # The card embeds the full prompt text — a privacy_required
            # prompt exporting byte-complete into a shareable PNG defeats
            # the flag entirely.
            raise HTTPException(
                status_code=403,
                detail=f"Prompt '{prompt_name}' is marked privacy-required — "
                       f"persona export is blocked to keep it local")
        if prompt_data:
            prompt_export = dict(prompt_data)
            for k in ("content", "compiled", "char_count", "token_count"):
                if prompt_export.get("type") == "assembled" and k == "content":
                    prompt_export.pop(k, None)
                elif k != "content":
                    prompt_export.pop(k, None)
            bundle["prompt"] = {"name": prompt_name, "data": prompt_export}

            if prompt_data.get("type") == "assembled" and prompt_data.get("components"):
                # Vault piece gate (recon finding 8): the prompt-level gate
                # above catches vault PROMPTS (privacy_required by
                # construction), but a public preset can still harvest a
                # VAULT PIECE's text into the shareable PNG. Refuse those.
                from core import prompt_vault

                def _vault_piece(ct, k):
                    return (prompt_vault.vault_has_piece(ct, k)
                            and k not in prompt_manager._components.get(ct, {}))

                used = {}
                for comp_type, comp_key in prompt_data["components"].items():
                    keys = [comp_key] if isinstance(comp_key, str) else \
                        (comp_key if isinstance(comp_key, list) else [])
                    for ck in keys:
                        if not ck:
                            continue
                        if _vault_piece(comp_type, ck):
                            raise HTTPException(
                                status_code=403,
                                detail=f"Piece '{comp_type}/{ck}' lives in the "
                                       f"vault — persona export is blocked to "
                                       f"keep it local")
                        pieces = prompt_manager.components.get(comp_type, {})
                        if ck in pieces:
                            used.setdefault(comp_type, {})[ck] = pieces[ck]
                if used:
                    bundle["components"] = used

    # The card image = the avatar (re-encoded to PNG), or a generated fallback.
    avatar_path = persona_manager.get_avatar_path(name)
    if avatar_path and avatar_path.exists():
        img = Image.open(io.BytesIO(avatar_path.read_bytes())).convert("RGBA")
    else:
        img = _render_fallback_avatar(name, settings.get("trim_color", ""))

    meta = PngImagePlugin.PngInfo()
    meta.add_text("sapphire_persona", base64.b64encode(json.dumps(bundle).encode("utf-8")).decode("ascii"))
    buf = io.BytesIO()
    img.save(buf, format="PNG", pnginfo=meta)
    # Headers are latin-1: a Cyrillic/CJK persona name 500'd here. ASCII
    # fallback + RFC 5987 UTF-8 name (scouts S1/S5, 2026-11-08).
    from urllib.parse import quote
    ascii_name = name.encode('ascii', 'ignore').decode() or 'persona'
    return Response(
        content=buf.getvalue(),
        media_type="image/png",
        headers={"Content-Disposition": f'attachment; filename="{ascii_name}.png"; '
                                        f"filename*=UTF-8''{quote(name)}.png"},
    )


@router.post("/api/personas/import")
async def import_persona(request: Request, _=Depends(require_login)):
    """Import a persona from a portable JSON bundle (legacy format)."""
    data = await request.json()
    return await _import_persona_from_bundle(data)


# ── Import funnel (hunt 2026-11-08) ──
# ONE server path installs a shared prompt + pieces, for the persona import
# (JSON + PNG card + store) and the Prompts view alike. Everything a bundle
# carries is third-party data: validated BEFORE the first write, prompt
# saved before any piece, pieces by key membership, values checked.

def _card_number(v, lo=0.25, hi=4.0):
    """A finite float in range, or None — NaN/Infinity from json.loads made
    every /api/status for the chat 500 (allow_nan=False on the way out)."""
    import math
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) and lo <= f <= hi else None


def _clean_prompt_data(pd) -> dict:
    """Only the fields a prompt has, shape-checked. HTTP 400 otherwise."""
    from core.prompt_crud import PIECE_TYPES
    if not isinstance(pd, dict):
        raise HTTPException(status_code=400, detail="Invalid prompt data")
    kind = pd.get("type") or ("monolith" if "content" in pd and "components" not in pd else "assembled")
    private = bool(pd.get("privacy_required"))
    if kind == "monolith":
        if not isinstance(pd.get("content"), str):
            raise HTTPException(status_code=400, detail="Monolith prompt requires text content")
        return {"type": "monolith", "content": pd["content"], "privacy_required": private}
    if kind != "assembled":
        raise HTTPException(status_code=400, detail=f"Unknown prompt type '{kind}'")
    comps = pd.get("components")
    if not isinstance(comps, dict):
        raise HTTPException(status_code=400, detail="Assembled prompt requires a components dict")
    out = {}
    for t, v in comps.items():
        if t not in PIECE_TYPES:
            continue
        if isinstance(v, str):
            out[t] = v
        elif isinstance(v, list):
            out[t] = [k for k in v if isinstance(k, str)]
    return {"type": "assembled", "components": out, "privacy_required": private}


def _install_prompt_bundle(prompt_name, prompt_data, components, *, overwrite=False,
                           keep=frozenset(), use_existing=False) -> dict:
    """Install a shared prompt (+ its pieces). Validates the name with THE
    name check (reserved, route words, sealed vault names — a locked-vault
    import used to plant a plaintext copy that won after unlock). A taken
    name: overwrite replaces it; use_existing (persona cards) points at the
    local one and writes nothing; otherwise 409. Returns
    {'prompt', 'kept_existing', 'pieces': "Wrote N pieces"}."""
    from core import prompts
    from core.prompt_crud import save_prompt, save_components_batch
    from core.name_problem import TAKEN
    bad = prompts.prompt_name_problem(prompt_name)
    taken = getattr(bad, 'code', None) == TAKEN
    if bad and not taken:
        raise _refuse(bad)
    data = _clean_prompt_data(prompt_data)
    if components is not None and not isinstance(components, dict):
        raise HTTPException(status_code=400, detail="Invalid components format")
    if taken and not overwrite:
        if use_existing:
            logger.info(f"[IMPORT] Prompt '{prompt_name}' exists, keeping existing")
            return {"prompt": prompt_name, "kept_existing": True, "pieces": "Wrote 0 pieces"}
        raise _refuse(bad)
    # Prompt FIRST (DR-8): the door most likely to refuse (cross-type,
    # store latch) refuses before any shared piece is touched.
    # origin='regular': installing shared content never routes by lock state.
    ok, msg = save_prompt(prompt_name, data, allow_overwrite=overwrite, origin='regular')
    if not ok:
        raise HTTPException(status_code=409, detail=f"Prompt import refused: {msg}")
    pieces = "Wrote 0 pieces"
    if components:
        ok, pieces = save_components_batch(components, keep=keep, overwrite=overwrite)
        if not ok:
            raise HTTPException(status_code=409, detail=f"Component save refused: {pieces}")
    if prompt_name == prompts.get_active_preset_name():
        prompts.revalidate_active(reason="import replaced the active prompt")
    logger.info(f"[IMPORT] Saved prompt '{prompt_name}' ({pieces})")
    return {"prompt": prompt_name, "kept_existing": False, "pieces": pieces}


def _keep_set(raw) -> set:
    """keep_components → {(type, key)}. A JSON list (new clients) or the old
    comma string — piece keys may hold commas, which split them in two."""
    if isinstance(raw, str):
        raw = raw.strip()
        if raw.startswith("["):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = []
        else:
            raw = [x for x in raw.split(",") if x]
    out = set()
    for kc in (raw or []):
        if isinstance(kc, str) and "/" in kc:
            out.add(tuple(kc.split("/", 1)))
    return out


@router.post("/api/prompts/import")
async def import_prompt_bundle(request: Request, _=Depends(require_login)):
    """Prompts-view import — the same funnel as persona cards. Body: {name,
    prompt: {type, content|components, privacy_required}, components?,
    overwrite?, keep_components?}. 409 on a taken name unless overwrite —
    the client asks for another name and retries."""
    data = await request.json()
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid import")
    name = data.get("name")
    res = _install_prompt_bundle(name if isinstance(name, str) else "", data.get("prompt"),
                                 data.get("components"),
                                 overwrite=bool(data.get("overwrite")),
                                 keep=_keep_set(data.get("keep_components")))
    publish(Events.PROMPT_CHANGED, {"name": res["prompt"], "action": "saved"})
    return {"status": "success", "name": res["prompt"], "pieces": res["pieces"]}


async def _import_persona_from_bundle(data):
    """Shared persona-import logic (JSON bundle, PNG card, store). `data` is
    the bundle dict; a data-URI `avatar` (if present) becomes the avatar.
    Every refusal happens BEFORE the first write — a card whose name had no
    usable characters used to leave its prompt and pieces behind, then 500."""
    import base64
    from core.personas import persona_manager

    if not isinstance(data, dict) or not data.get("sapphire_export") or data.get("type") != "persona":
        raise HTTPException(status_code=400, detail="Invalid persona export format")

    name = data.get("name") if isinstance(data.get("name"), str) else "imported"
    overwrite_prompt = bool(data.get("overwrite_prompt", False))
    overwrite_avatar = bool(data.get("overwrite_avatar", False))
    overwrite_persona = bool(data.get("overwrite_persona", False))
    keep = _keep_set(data.get("keep_components"))

    safe_name = persona_manager._sanitize_name(name)
    if not safe_name:
        raise HTTPException(status_code=400,
                            detail="This card's name has no usable characters (letters, digits, space, - or _)")
    persona_exists = persona_manager.exists(safe_name)
    if persona_exists and not overwrite_persona:
        from core.name_problem import Problem, PERSONA_TAKEN
        raise _refuse(Problem(f"Persona '{safe_name}' already exists", PERSONA_TAKEN))

    # Persona values — checked, not just keys (hunt 19 + 2026-11-08).
    voice_data = data.get("voice") if isinstance(data.get("voice"), dict) else {}
    persona_settings = {}
    v = voice_data.get("voice")
    if isinstance(v, str) and v and not re.search(r'[<>"\'`&\x00-\x1f]', v):
        persona_settings["voice"] = v
    for k in ("speed", "pitch"):
        if k in voice_data:
            f = _card_number(voice_data[k])
            if f is None:
                raise HTTPException(status_code=400, detail=f"This card's voice {k} isn't a usable number")
            persona_settings[k] = f
    trim = data.get("trim_color")
    if isinstance(trim, str) and re.fullmatch(r"#[0-9a-fA-F]{6}", trim):
        persona_settings["trim_color"] = trim
    tagline = data.get("tagline") if isinstance(data.get("tagline"), str) else ""
    tagline = re.sub(r"[\x00-\x1f\x7f]", " ", tagline).strip()[:300]

    prompt_info = data.get("prompt")
    if prompt_info is not None and not isinstance(prompt_info, dict):
        raise HTTPException(status_code=400, detail="Invalid prompt data format")
    prompt_name = None
    if prompt_info:
        prompt_name = prompt_info.get("name", name)
        if not isinstance(prompt_name, str) or re.search(r'[<>"\'`&\x00-\x1f]', prompt_name):
            raise HTTPException(status_code=400, detail="The prompt's name in this file has characters a name can't hold")
        if prompt_name == "default":
            prompt_name = None     # the live-state sentinel — never a shipped prompt
    if prompt_name:
        _install_prompt_bundle(prompt_name, prompt_info.get("data", {}), data.get("components"),
                               overwrite=overwrite_prompt, keep=keep, use_existing=True)
        persona_settings["prompt"] = prompt_name

    # Overwrite MERGES (persona_manager.update): only the fields a card
    # carries change — toolset, model, scopes, scene stay the receiver's.
    if persona_exists:
        if not persona_manager.update(safe_name, {"tagline": tagline, "settings": persona_settings}):
            raise HTTPException(status_code=500, detail="Failed to overwrite persona")
    elif not persona_manager.create(name, {"tagline": tagline, "settings": persona_settings}):
        raise HTTPException(status_code=500, detail="Failed to create persona")

    warnings = []
    if data.get("avatar") and isinstance(data["avatar"], str) and data["avatar"].startswith("data:"):
        if persona_manager.get_avatar_path(safe_name) and not overwrite_avatar:
            logger.info(f"[IMPORT] Avatar exists for '{safe_name}', keeping existing")
        else:
            try:
                header, b64data = data["avatar"].split(",", 1)
                if len(b64data) > 9 * 1024 * 1024:   # a 6 MB card's base64
                    raise ValueError("avatar image too large")
                mime = header.split(":")[1].split(";")[0]
                if mime not in ('image/webp', 'image/png', 'image/jpeg', 'image/gif'):
                    raise ValueError(f"unsupported image type {mime}")
                avatar_bytes = _process_avatar(base64.b64decode(b64data))
                if not persona_manager.set_avatar(safe_name, avatar_bytes):
                    raise ValueError("avatar could not be saved")
                logger.info(f"[IMPORT] Saved avatar for '{safe_name}' ({len(avatar_bytes)} bytes)")
            except Exception as e:
                logger.warning(f"[IMPORT] Failed to import avatar: {e}")
                warnings.append(f"Avatar not imported: {e}")

    return {"status": "success", "name": safe_name, "warnings": warnings}


async def _import_persona_card_bytes(raw: bytes, overwrite_prompt: bool = False,
                                     overwrite_avatar: bool = False,
                                     overwrite_persona: bool = False,
                                     keep_components: list = None):
    """Import a persona from PNG card bytes — reads the bundle from the
    `sapphire_persona` chunk and uses the PNG's pixels as the avatar. Shared by
    the file-upload endpoint and the persona-store install route."""
    import base64
    import io
    import json
    from PIL import Image

    if len(raw) > 6 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Card too large (max 6MB)")
    # Reading .text decodes the whole image — the bomb guard must hold here
    # too, not only after someone's first avatar upload set it (scout S1).
    Image.MAX_IMAGE_PIXELS = 4096 * 4096
    try:
        img = Image.open(io.BytesIO(raw))
        chunk = (getattr(img, "text", None) or {}).get("sapphire_persona") \
            or (img.info or {}).get("sapphire_persona")
    except Exception:
        raise HTTPException(status_code=400, detail="Not a valid PNG")
    if not chunk:
        raise HTTPException(status_code=400, detail="PNG has no embedded persona data")
    try:
        data = json.loads(base64.b64decode(chunk))
    except Exception:
        raise HTTPException(status_code=400, detail="Corrupt persona data in PNG")
    if not isinstance(data, dict):
        raise HTTPException(status_code=400, detail="Invalid persona data in PNG")

    # The card's pixels ARE the avatar — feed them through the existing import
    # path as a data-URI so they're stored (→ webp).
    data["avatar"] = f"data:image/png;base64,{base64.b64encode(raw).decode('ascii')}"
    data["overwrite_prompt"] = overwrite_prompt
    data["overwrite_avatar"] = overwrite_avatar
    data["overwrite_persona"] = overwrite_persona
    data["keep_components"] = keep_components or []   # list or JSON/comma string — _keep_set
    return await _import_persona_from_bundle(data)


@router.post("/api/personas/import-card")
async def import_persona_card(request: Request, file: UploadFile = File(...),
                              overwrite_prompt: bool = Form(False),
                              overwrite_avatar: bool = Form(False),
                              overwrite_persona: bool = Form(False),
                              keep_components: str = Form(""),
                              _=Depends(require_login)):
    """Import a persona from an uploaded PNG character card."""
    raw = await file.read()
    return await _import_persona_card_bytes(raw, overwrite_prompt, overwrite_avatar, overwrite_persona,
                                            keep_components)


# =============================================================================
# SPICE SET ROUTES
# =============================================================================

def _open_chats_spice_set(system, request=None):
    """The spice set of the chat on screen (its `spice_set` setting, `default`
    when that is missing or gone): what the pages show as "current". An API
    token is not told an open private chat's (it reads `default`)."""
    from core.chat import turn_spice
    if request is not None and open_chat_kept(request):
        return turn_spice.set_name({})
    return turn_spice.set_name(system.llm_chat.session_manager.get_chat_settings())


@router.get("/api/spice-sets")
async def list_spice_sets(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """List all spice sets."""
    from core.spice_sets import spice_set_manager
    sets = []
    for name in spice_set_manager.get_set_names():
        ss = spice_set_manager.get_set(name)
        sets.append({
            "name": name,
            "categories": ss.get('categories', []),
            "category_count": len(ss.get('categories', [])),
            "emoji": ss.get('emoji', '')
        })
    return {"spice_sets": sets, "current": _open_chats_spice_set(system, request)}


@router.get("/api/spice-sets/current")
async def get_current_spice_set(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """The spice set of the chat on screen."""
    from core.spice_sets import spice_set_manager
    name = _open_chats_spice_set(system, request)
    ss = spice_set_manager.get_set(name)
    return {"name": name, "categories": ss.get('categories', []), "emoji": ss.get('emoji', '')}


@router.post("/api/spice-sets/{set_name}/activate")
async def activate_spice_set(set_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Put a spice set on the open chat: saved to the chat, which is all there
    is to it. Its next turn draws its line from that set (core/chat/turn_spice.py)."""
    from core.spice_sets import spice_set_manager
    if not spice_set_manager.set_exists(set_name):
        raise HTTPException(status_code=404, detail="Spice set not found")

    # R5 intent: a write the store refuses (a vault eviction retargeted the
    # active chat mid-request) changes nothing. Captured at entry, not inline
    # — an inline capture makes the guard zero-width (hunt 2026-09-04 S5-12).
    sm = system.llm_chat.session_manager
    _active = sm.get_active_chat_name()
    if not sm.update_chat_settings({"spice_set": set_name},
                                   expected_active=_active):
        raise HTTPException(status_code=409,
                            detail="Active chat changed — spice set not applied")

    publish(Events.SPICE_CHANGED, {"spice_set": set_name},
            owner=acting.person() or acting.EVERYONE)       # put on THIS person's chat
    return {"status": "success", "spice_set": set_name}


@router.post("/api/spice-sets/custom")
async def save_custom_spice_set(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Save a custom spice set."""
    from core.spice_sets import spice_set_manager
    data = await request.json()
    name = _spice_name(data.get('name'), "A spice set name", exists=spice_set_manager.set_exists)
    categories = data.get('categories', [])
    if not isinstance(categories, list) or not all(isinstance(c, str) for c in categories):
        raise HTTPException(status_code=400, detail="categories must be a list of names")
    if not spice_set_manager.save_set(name, categories):
        raise HTTPException(status_code=409, detail=spice_set_manager.corrupt_error
                            or "Spice set could not be saved (see the log)")
    # Editing a set changes what every chat on it draws from at its next turn
    # (the category checkboxes of the Spices page end here: Krem's vote B).
    # The pages are told when it is the open chat's set.
    if name == _open_chats_spice_set(system):
        publish(Events.SPICE_CHANGED, {"spice_set": name})
    return {"status": "success", "name": name}


@router.delete("/api/spice-sets/{set_name:path}")
async def delete_spice_set(set_name: str, request: Request, _=Depends(require_login)):
    """Delete a spice set."""
    from core.spice_sets import spice_set_manager
    if spice_set_manager.delete_set(set_name):
        return {"status": "success"}
    raise HTTPException(status_code=404, detail="Spice set not found")


@router.post("/api/spice-sets/{set_name}/emoji")
async def set_spice_set_emoji(set_name: str, request: Request, _=Depends(require_login)):
    """Set emoji for a spice set."""
    from core.spice_sets import spice_set_manager
    data = await request.json()
    emoji = data.get('emoji', '')
    if spice_set_manager.set_emoji(set_name, emoji):
        return {"status": "success", "name": set_name, "emoji": emoji}
    raise HTTPException(status_code=404, detail="Spice set not found")
