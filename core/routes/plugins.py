# core/routes/plugins.py - Plugin management, plugin-specific settings, plugin route dispatcher
import asyncio
import json
import os
import re
import tempfile
import threading
import time
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request, Depends, HTTPException, UploadFile, File, Form, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response

import config
from core.http_words import server_error
from core import acting, plugin_settings
from core.auth import require_login, require_browser, token_caller, token_may_plugin, check_endpoint_rate, arrived
from core.api_fastapi import get_system
from core.fs_utils import replace_with_retry
from core.settings_manager import _fsync_file, _fsync_dir
from core import paths

logger = logging.getLogger(__name__)

router = APIRouter()

# Per-plugin toggle locks to prevent double-click races
_toggle_locks: dict[str, threading.Lock] = {}
_toggle_locks_guard = threading.Lock()

# Module-level mutex for the read-modify-write of user/webui/plugins.json.
# Per-plugin locks above don't help when concurrent toggles target DIFFERENT
# plugins — both reads see the same disk snapshot, both writes replace the
# file, the second writer's payload was computed from pre-first-write state,
# so the first toggle vanishes from disk silently. This guards the disk file
# itself across plugin names. Witch-hunt 2026-04-21 finding H10. One lock,
# shared with the loader's own writers and the install doors.
from core.plugin_loader import PLUGINS_JSON_LOCK as _user_plugins_file_mutex

PROJECT_ROOT = Path(__file__).parent.parent.parent

_install_lock = threading.Lock()


def _move_dir(src, dst):
    """Directory move for the install swap: rename when possible, copy-move
    only when user/ spans filesystems (symlinked setups). On Windows a rename
    fails while anything inside is open (a log, a .pyd, Defender scanning):
    retried, and never answered with copy-then-delete, whose delete hits the
    same lock halfway and leaves the live plugin mutilated (windows scout
    2026-10-27). A rename that can't happen raises with both trees whole."""
    import errno
    import time as _time
    for attempt in range(6):
        try:
            os.rename(src, dst)
            return
        except OSError as e:
            cross = e.errno == errno.EXDEV or getattr(e, 'winerror', 0) == 17   # ERROR_NOT_SAME_DEVICE
            if cross:
                break
            if attempt == 5:
                raise
            _time.sleep(0.5)
    import shutil
    shutil.move(str(src), str(dst))


def _staging_signature_gate(staging_dir):
    """(ok, message) — would this plugin tree be allowed to LOAD?

    Mirrors the loader's gate (plugin_loader.py _load_plugin): failed
    signature always blocks; unsigned blocks unless ALLOW_UNSIGNED_PLUGINS,
    except managed mode which strict-validates the code instead. Run against
    the staged replacement BEFORE the working copy is touched (C2, 2026-08-06
    hunt) — the old flow deleted first and let rescan discover the corpse:
    "Updated ✓" toast, plugin silently dark, old copy gone.
    """
    from core.plugin_verify import verify_plugin
    verified, verify_msg, _meta = verify_plugin(staging_dir)
    if verified:
        return True, "verified"
    if verify_msg != "unsigned":
        return False, f"signature verification failed ({verify_msg})"
    try:
        allow_unsigned = bool(config.ALLOW_UNSIGNED_PLUGINS)
    except Exception:
        allow_unsigned = False
    if allow_unsigned:
        return True, "unsigned (sideloading enabled)"
    from core.settings_manager import settings
    if settings.is_managed():
        from core.code_validator import validate_plugin_files
        ok, err = validate_plugin_files(staging_dir, strictness='strict')
        if ok:
            return True, "unsigned but passed strict validation"
        return False, f"failed code validation ({err})"
    return False, ("unsigned and sideloading is disabled — the plugin would be "
                   "blocked at load (sign it, or enable ALLOW_UNSIGNED_PLUGINS)")


def _sync_toolset_after_change(action):
    """Tell the pages to read the open chat's tools again after a plugin
    install/uninstall/revert/toggle. Nothing is re-applied: a turn resolves
    its tools from the registry when it runs (core/brain.py). Best-effort.
    """
    try:
        system = get_system()
        if not (system and system.llm_chat):
            return
        from core.api_fastapi import tools_changed
        tools_changed(system, action)
    except Exception:
        pass


def _safe_emoji_icon(icon):
    """Sanitize a plugin manifest 'icon' field for safe rendering.

    Pre-fix, `manifest.get("icon")` shipped raw to UI for every discovered
    plugin (signed or not). Multiple frontend sinks then injected it into
    innerHTML — `<div>${icon}</div>` — which made a malicious manifest
    `"icon": "<img src=x onerror=fetch('/api/credentials/list')...>"` fire
    XSS in the admin context the moment the user opened Settings → Plugins.
    Defense-in-depth: server-side strip non-renderable input AND the client
    `_esc()` calls (added separately). Day-ruiner scout 2026-05-07 #A.

    We allow common emoji characters and a small set of plain ASCII
    fallbacks (alphanumerics + space + dash + underscore + .). Anything
    else (including all `<`, `>`, `&`, `"`, `'`, `script`, etc.) is
    stripped. If the result is empty, return empty string and the UI
    will fall back to its default placeholder.
    """
    if not icon or not isinstance(icon, str):
        return ""
    # Truncate first — manifest fields are user-supplied; bound the input
    # so a 1MB icon can't even reach the regex.
    icon = icon[:32]
    out = []
    for ch in icon:
        cp = ord(ch)
        # Allowed: emoji range, common pictographs, ASCII alphanumeric +
        # space/dash/underscore/period. NO `<`, `>`, `&`, `"`, `'`, etc.
        if (
            (0x1F000 <= cp <= 0x1FFFF) or  # Emoji & symbols
            (0x2600 <= cp <= 0x27BF) or    # Misc symbols + dingbats
            (0x2300 <= cp <= 0x23FF) or    # Misc tech (⏰ etc)
            (0x2000 <= cp <= 0x206F) or    # General punctuation (zero-width joiner etc)
            (0xFE00 <= cp <= 0xFE0F) or    # Variation selectors (emoji presentation)
            ch.isalnum() or
            ch in ' -_.'
        ):
            out.append(ch)
    return ''.join(out).strip()


def _safe_http_url(url):
    """Validate a manifest URL is http(s)://, else return empty.

    Pre-fix, `manifest.get("url")` shipped raw and the plugins UI rendered
    it into an `<a href>` for the kebab "Open website" link. A manifest
    `"url": "javascript:fetch('/api/credentials/list')..."` fired JS in
    admin context on click. Server-side scheme allowlist closes this.
    Day-ruiner scout 2026-05-07 #E.
    """
    if not url or not isinstance(url, str):
        return ""
    url = url.strip()
    # Allow http and https only. Reject javascript:, data:, file:, vbscript:,
    # protocol-relative `//attacker.com`, and anything with whitespace
    # (which can smuggle past lazy parsers).
    if not (url.startswith('https://') or url.startswith('http://')):
        return ""
    if any(c in url for c in '\r\n\t '):
        return ""
    return url[:512]  # Bound length too


# Plugin settings paths
USER_WEBUI_DIR = paths.user('webui')
USER_PLUGINS_JSON = USER_WEBUI_DIR / 'plugins.json'
USER_PLUGIN_SETTINGS_DIR = USER_WEBUI_DIR / 'plugins'
LOCKED_PLUGINS = []


def _enforce_locked(result):
    """Ensure LOCKED_PLUGINS are always in the enabled list."""
    for locked in LOCKED_PLUGINS:
        if locked not in result["enabled"]:
            result["enabled"].append(locked)
    return result


def _get_merged_plugins():
    """The plugin enable state the UI consumes: {"enabled": [...], "plugins": {}}.

    `enabled` is what is ACTUALLY RUNNING, not just the user file: a backend
    with `default_enabled: true` and no explicit toggle is live via scan()
    semantics but absent from the file until the user clicks — /api/init's
    `plugins_config.enabled` drives scope-dropdown visibility (scope-dropdowns.js),
    so missing them ghosted the Mind dropdowns. TODO L132 — 2026-04-21.
    `plugins` is empty since the core-UI class retired (2026-10-25): every
    plugin is the loader's; the key stays for the shape's consumers.
    """
    merged = {"enabled": [], "plugins": {}}
    if USER_PLUGINS_JSON.exists():
        try:
            with open(USER_PLUGINS_JSON, encoding='utf-8-sig') as f:
                merged["enabled"] = list(json.load(f).get("enabled", []))
        except Exception:
            pass

    # Augment with runtime-enabled plugins the user file doesn't yet list
    # (default_enabled semantics). The plugin_loader is the source of truth
    # for what's actually active; merge its view into the returned dict so
    # frontend and backend agree.
    #
    # Snapshot under `_lock` and iterate the snapshot — concurrent
    # rescan/uninstall pop entries under the same lock, so iterating the live
    # dict can raise `RuntimeError: dictionary changed size during iteration`,
    # which the outer except would swallow into a half-populated `enabled`
    # list and frontend's `enabledPlugins` Set would silently hide scopes.
    # Witch-hunt 2026-04-21 finding H7.
    try:
        from core.plugin_loader import plugin_loader
        with plugin_loader._lock:
            snapshot = list(plugin_loader._plugins.items())
        disk = set(merged["enabled"])
        for name, info in snapshot:
            if info.get("loaded") and info.get("enabled") and name not in disk:
                merged["enabled"].append(name)
    except Exception:
        # plugin_loader may not be initialized during very early boot — in
        # that case the disk state is what we've got; ship it.
        pass

    return _enforce_locked(merged)


def _is_core_essential(name: str) -> bool:
    """True when a plugin declares essential: true (boolean). Those are core
    plugins: hidden from the manager UI and refused by the toggle route.
    A group-STRING essential (alternates like memory/mindpalace) is not core —
    the pair must stay user-switchable."""
    try:
        from core.plugin_loader import plugin_loader
        info = plugin_loader.get_plugin_info(name)
        return bool(info and info.get("manifest", {}).get("essential") is True)
    except Exception:
        return False


def _group_partner_on(name: str):
    """The ENABLED plugin sharing this one's group-string `essential`
    (memory / mindpalace are alternate engines with the same tool names),
    or None. Turning the second one on used to write it enabled, THEN fail
    the load on the tool collision — and the next boot's engine pin read
    the stale 'enabled' as the user's choice and pinned the palace off
    with a false 'holds your data' notice (fresh-install scout, 2026-10-31)."""
    try:
        from core.plugin_loader import plugin_loader
        info = plugin_loader.get_plugin_info(name)
        group = ((info or {}).get("manifest") or {}).get("essential")
        if not isinstance(group, str) or not group:
            return None
        for other in plugin_loader.get_all_plugin_info():
            if (other and other.get("name") != name and other.get("enabled")
                    and (other.get("manifest") or {}).get("essential") == group):
                return other["name"]
    except Exception:
        return None
    return None


def _engine_title(name: str) -> str:
    """A plugin's display title for words a person reads, never its id."""
    try:
        from core.plugin_loader import plugin_loader
        info = plugin_loader.get_plugin_info(name) or {}
        return _plugin_display_title(info.get("manifest") or {}, name)
    except Exception:
        return name


def _cap_title(s: str, n: int = 40) -> str:
    s = (s or "").strip()
    return (s[:n].rstrip() + "…") if len(s) > n else s


def _plugin_display_title(fields: dict, name: str) -> str:
    """Resolve a plugin's SHORT display title — never a paragraph.

    Precedence: short_display_name → display_name → short_name → title →
    (description's first clause, TRUNCATED) → name. The truncation is the safety
    net: a legacy/third-party plugin that only set a long `description` gets a
    clipped, readable title instead of a screen-eating run-on. New authors set
    `short_display_name` — the single documented field. 2026-06-21."""
    for key in ("short_display_name", "display_name", "short_name", "title"):
        v = (fields.get(key) or "").strip()
        if v:
            return _cap_title(v)
    desc = (fields.get("description") or "").strip()
    if desc:
        return _cap_title(desc.split("—")[0])
    return name


@router.get("/api/webui/plugins")
async def list_plugins(request: Request, _=Depends(require_login)):
    """List the plugins the loader knows: every plugin is the loader's since the
    core-UI class retired (2026-10-25). A LOCKED_PLUGINS name reads on and locked."""
    enabled_set = set(_get_merged_plugins().get("enabled", []))
    result = []
    try:
        from core.plugin_loader import plugin_loader, PLUGIN_PREV_DIR
        for info in plugin_loader.get_all_plugin_info():
            manifest = info.get("manifest", {})
            plugin_dir = info.get("path", "")
            has_web = (Path(plugin_dir) / "web" / "index.js").exists() if plugin_dir else False
            has_script = (Path(plugin_dir) / "web" / "main.js").exists() if plugin_dir else False
            settings_schema = manifest.get("capabilities", {}).get("settings")
            # Respect manifest settingsUI — null means no separate settings page
            manifest_ui = manifest.get("settingsUI", "auto")
            if manifest_ui is None or manifest_ui == "none":
                settings_ui = None
            elif manifest_ui in ("plugin", "manifest", "core"):
                settings_ui = manifest_ui
            elif has_web:
                settings_ui = "plugin"
            elif settings_schema:
                settings_ui = "manifest"
            else:
                settings_ui = None
            result.append({
                "name": info["name"],
                "enabled": bool(info.get("enabled", info["name"] in enabled_set)) or info["name"] in LOCKED_PLUGINS,
                "locked": info["name"] in LOCKED_PLUGINS,
                "title": _plugin_display_title(manifest, info["name"]),
                "showInSidebar": False,
                "collapsible": True,
                "settingsUI": settings_ui,
                "settings_schema": settings_schema,
                "verified": info.get("verified"),
                "verify_msg": info.get("verify_msg"),
                "verify_tier": info.get("verify_tier", "unsigned"),
                "verified_author": info.get("verified_author"),
                "url": _safe_http_url(manifest.get("url")),
                "version": manifest.get("version"),
                "author": manifest.get("author"),
                "description": (manifest.get("description") or ""),
                "icon": _safe_emoji_icon(manifest.get("icon")),
                "band": info.get("band"),
                "has_script": has_script,
                "sidebar_accordion": manifest.get("capabilities", {}).get("sidebar_accordion"),
                # plugin surfaces (2026-08-23): manifest default + the
                # effective list (user override wins); None = everywhere
                "surfaces": manifest.get("surfaces") if isinstance(manifest.get("surfaces"), list) else None,
                "surfaces_active": plugin_loader.effective_surfaces(info["name"], manifest),
                "missing_deps": info.get("missing_deps", []),
                "needs_core": info.get("needs_core") or "",      # the Sapphire version it needs: switched on, not loaded
                "extra": _plugin_extra(info["name"]),
                "essential": manifest.get("essential", False),
                "env": info.get("env"),
                "has_prev": (info.get("band") == "user"
                             and (PLUGIN_PREV_DIR / info["name"] / "plugin.json").exists()),
            })
    except Exception as e:
        # A throw mid-loop truncates the listing — if that ever happens the
        # user must at least see why in the log.
        logger.warning(f"[PLUGINS] Backend plugin listing failed mid-loop: {e}", exc_info=True)

    from core.hooks import SURFACES
    return {"plugins": result, "locked": LOCKED_PLUGINS,
            "surfaces": [{"id": s, "label": l} for s, l in SURFACES]}


@router.put("/api/plugins/{plugin_name}/surfaces")
async def set_plugin_surfaces(plugin_name: str, request: Request, _=Depends(require_login)):
    """Where this plugin's presence injections show up (Plugins page
    'Show in' strip). Body {"surfaces": [...]} stores a per-plugin override;
    {"surfaces": null} returns to the manifest default. Only plugins that
    declare `surfaces` in their manifest have anything to override."""
    from core.hooks import SURFACES
    from core.plugin_loader import plugin_loader
    info = plugin_loader._plugins.get(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail="Plugin not found")
    if not isinstance((info.get("manifest") or {}).get("surfaces"), list):
        raise HTTPException(status_code=400, detail="Plugin does not declare surfaces")
    body = await request.json()
    chosen = body.get("surfaces")
    if chosen is not None:
        if not isinstance(chosen, list):
            raise HTTPException(status_code=400, detail="surfaces must be a list or null")
        known = {s for s, _ in SURFACES}
        chosen = [s for s in chosen if isinstance(s, str) and s in known]
    eff = plugin_loader.set_surfaces_override(plugin_name, chosen)
    return {"success": True, "surfaces_active": eff}


def _reopen_palace_import():
    """Mind Palace has just taken over from the classic engine, by the import
    click or by its switch in Settings or the setup wizard. Whatever "done
    with Import" said before was said about an older state of the old
    databases, so the palace's own reminder and its Import tab speak again
    while anything in them is still to come. Without this, an install that
    had tried the palace, pressed done and gone back to classic came up on
    its old trial palace with no row, no tab and no word.

    And when the palace is EMPTY while the old engine kept rows, the import
    starts by itself (Krem, 2026-12-06): switching Mind Palace on by hand over
    waiting memories left her awake with none of them until someone found the
    second button. A palace that already holds anything is not filled behind
    the person's back; the reminder asks. A count that could not be read
    starts nothing."""
    try:
        import config
        from plugins.mindpalace.tools import import_tools
        import_tools.reopen(config)
    except Exception as e:
        logger.warning(f"[PLUGINS] the palace's import reminder was not reopened: {e}")
        return
    try:
        from core import plugin_loader as _pl
        user_dir = _pl.USER_PLUGINS_JSON.parent.parent      # the root the loader counts at (its own note on the layout move)
        old, new = _pl.classic_memory_rows(user_dir), _pl.palace_memory_rows(user_dir)
        if old and new == 0:
            msg, ok = import_tools.start(config)
            if ok:
                from core import memory_waiting, notify
                notify.forget(memory_waiting.KEY)       # the "waiting" row would go on offering what is under way
            logger.info(f"[PLUGINS] Mind Palace came on empty over {old} old memory rows: "
                        f"{'the import was started' if ok else 'the import did not start (' + msg + ')'}")
    except Exception as e:
        logger.warning(f"[PLUGINS] the import was not started with the switch: {e}")


@router.get("/api/memory-engine")
def memory_engine(_=Depends(require_login)):
    """What her memory is right now: the engine that runs, 'classic-waiting'
    (her memories wait for an import, with how many rows) or 'none'. The Mind
    page asks this when Mind Palace does not answer."""
    from core.plugin_loader import plugin_loader
    from core import memory_waiting
    w = memory_waiting.waiting()
    return {"state": plugin_loader.engine_state(), "waiting": w,
            "title": memory_waiting.TITLE if w else None,
            "words": memory_waiting.words(w.get("rows")) if w else None,
            "label": memory_waiting.LABEL if w else None}


@router.post("/api/memory-engine/import")
def memory_engine_import(_=Depends(require_browser)):
    """The one click, from the Mind page: Mind Palace on, then its import
    started. The same function as the notification row's button."""
    from core import memory_waiting
    try:
        words = memory_waiting.bring_across()
    except RuntimeError as e:
        raise HTTPException(status_code=409, detail=str(e))
    try:        # the row's own button marks it Repaired; clicked from here, the row would go on offering what is done
        from core import notify
        notify.forget(memory_waiting.KEY)
    except Exception as e:
        logger.debug(f"memory offer row not cleared: {e}")
    return {"status": "success", "words": words}


@router.put("/api/webui/plugins/toggle/{plugin_name}")
def toggle_plugin(plugin_name: str, request: Request, _=Depends(require_browser)):
    # Plain def on purpose — FastAPI runs sync handlers in its threadpool.
    # This route was skipped by the 2026-08-06 C3 fix (which covered
    # install/revert) and stalled chat/voice/SSE for up to 5s per toggle
    # (daemon thread.join, full module exec, re-hash, key fetch) — negspace
    # N8, 2026-08-31.
    """Toggle a plugin."""
    if plugin_name in LOCKED_PLUGINS:
        raise HTTPException(status_code=403, detail=f"Cannot disable locked plugin: {plugin_name}")

    # essential: true (boolean, not a group string) = core plugin — hidden
    # from the manager UI. Refuse only the OFF direction: a core plugin that
    # ended up disabled (e.g. unsigned-policy auto-disable) must stay
    # re-enable-able or it's UI-unrecoverable. Group-string essential
    # (e.g. "memory" on the memory/mindpalace alternates) stays toggleable.
    if _is_core_essential(plugin_name):
        currently_on = True  # unknown state → keep the old refuse-everything behavior
        try:
            from core.plugin_loader import plugin_loader as _pl_ess
            _info_ess = _pl_ess.get_plugin_info(plugin_name)
            if _info_ess is not None:
                currently_on = bool(_info_ess.get("enabled"))
        except Exception:
            pass
        if currently_on:
            raise HTTPException(status_code=403, detail=f"Cannot disable core plugin: {plugin_name}")

    # Per-plugin lock prevents double-click races
    with _toggle_locks_guard:
        if plugin_name not in _toggle_locks:
            _toggle_locks[plugin_name] = threading.Lock()
        lock = _toggle_locks[plugin_name]
    if not lock.acquire(blocking=False):
        return {"status": "success", "plugin": plugin_name, "enabled": None, "reload_required": False, "note": "toggle already in progress"}

    try:
        known = set()
        try:
            from core.plugin_loader import plugin_loader
            known.update(info["name"] for info in plugin_loader.get_all_plugin_info())
        except Exception:
            pass
        if plugin_name not in known:
            raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")

        # Read-modify-write of the user plugins.json must be atomic across
        # plugin names — concurrent toggles of TWO different plugins both
        # read the same disk snapshot and the second writer's payload was
        # computed before the first writer's change landed, silently losing
        # one toggle. Module-level `_user_plugins_file_mutex` guards the
        # whole RMW. Witch-hunt 2026-04-21 finding H10.
        USER_WEBUI_DIR.mkdir(parents=True, exist_ok=True)
        with _user_plugins_file_mutex:
            user_data = {}
            if USER_PLUGINS_JSON.exists():
                try:
                    with open(USER_PLUGINS_JSON, encoding='utf-8-sig') as f:
                        user_data = json.load(f)
                except Exception as e:
                    # Writing back from {} would wipe every other plugin's state.
                    logger.error(f"plugins.json unreadable, toggle refused: {e}")
                    raise HTTPException(status_code=500, detail="plugins.json is unreadable; fix or remove it, then retry")
            enabled = list(user_data.get("enabled", []))
            disabled = list(user_data.get("disabled", []))

            # Determine current state from plugin_loader (handles default_enabled
            # plugins that aren't in the persisted enabled list).
            currently_enabled = plugin_name in enabled
            try:
                from core.plugin_loader import plugin_loader as _pl
                info = _pl.get_plugin_info(plugin_name)
                if info:
                    currently_enabled = info["enabled"]
            except Exception:
                pass

            if not currently_enabled:
                partner = _group_partner_on(plugin_name)
                if partner:
                    raise HTTPException(
                        status_code=409,
                        detail=(f"Turn off {_engine_title(partner)} first: it and "
                                f"{_engine_title(plugin_name)} take turns, so only one "
                                f"runs at a time."))
            if currently_enabled:
                if plugin_name in enabled:
                    enabled.remove(plugin_name)
                # Record explicit disable so default_enabled plugins stay off across reboots
                if plugin_name not in disabled:
                    disabled.append(plugin_name)
                new_state = False
            else:
                if plugin_name not in enabled:
                    enabled.append(plugin_name)
                if plugin_name in disabled:
                    disabled.remove(plugin_name)
                new_state = True

            user_data["enabled"] = enabled
            user_data["disabled"] = disabled
            tmp_path = USER_PLUGINS_JSON.with_suffix('.tmp')
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(user_data, f, indent=2)
                # fsync like settings/credentials got 2026-05-07: a power cut
                # between rename and pagecache flush zeroes this file — every
                # plugin then reverts to default_enabled on next boot.
                _fsync_file(f)
            replace_with_retry(tmp_path, USER_PLUGINS_JSON)
            _fsync_dir(USER_PLUGINS_JSON.parent)

        # Live load/unload — no restart needed for backend plugins
        reload_required = True
        try:
            from core.plugin_loader import plugin_loader
            if plugin_name in plugin_loader._plugins:
                # Acquire reload lock to serialize against file watcher / reload API
                with plugin_loader._get_reload_lock(plugin_name):
                    if new_state:
                        with plugin_loader._lock:
                            plugin_loader._plugins[plugin_name]["enabled"] = True
                        # The record brought up to date with the folder, as a reload
                        # does: the signature checked again (files may have changed
                        # since the scan) and the manifest re-read (a route or setting
                        # added while it was disabled came up missing, 2026-11-04).
                        try:
                            plugin_loader.refresh_from_disk(plugin_name)
                        except Exception as _verr:
                            logger.warning(f"[PLUGINS] toggle refresh failed for {plugin_name}: {_verr}")
                        loaded = plugin_loader._load_plugin(plugin_name)
                        if loaded:
                            # Manifest-only registration just replaced whatever
                            # the plugin had rendered at runtime — let it
                            # re-assert (Sapph-not-Rose toggle leg, 2026-08-05).
                            plugin_loader._fire_plugins_ready("toggle", plugin=plugin_name)
                        if not loaded:
                            # Load failed (verification/deps). Leave plugins.json
                            # alone — user intent (enabled) survives so a fix +
                            # restart reactivates automatically. In-memory state
                            # reflects reality so UI shows plugin as off.
                            with plugin_loader._lock:
                                plugin_loader._plugins[plugin_name]["enabled"] = False
                                verify_msg = plugin_loader._plugins[plugin_name].get("verify_msg", "unknown")
                            if "unsigned" in verify_msg:
                                detail = ("This plugin isn't signed, so it's blocked for safety. To run it anyway, "
                                          "allow unsigned plugins with the switch at the top of Settings › Plugins.")
                            elif "hash mismatch" in verify_msg or "tamper" in verify_msg.lower():
                                detail = ("This plugin's files changed after it was signed (its signature no longer matches), so it's blocked for safety. "
                                          "Reinstall it, or ask its author for a fresh copy.")
                            else:
                                # A VERIFIED plugin refused at load (tool-name
                                # collision, deps) used to report "Plugin
                                # blocked: verified" — the real reason went to
                                # the bus, not the 403 the user is staring at.
                                # This is the memory<->mindpalace swap flow.
                                # (negspace N15, 2026-08-31)
                                _errs = [le for le in plugin_loader._load_errors
                                         if le.get("plugin") == plugin_name]
                                if _errs:
                                    detail = _errs[-1].get("error") or f"Plugin blocked: {verify_msg}"
                                    if _errs[-1].get("hint"):
                                        detail += f" — {_errs[-1]['hint']}"
                                else:
                                    detail = f"Plugin blocked: {verify_msg}"
                            raise HTTPException(status_code=403, detail=detail)
                    else:
                        plugin_loader.unload_plugin(plugin_name, forget=True)
                        with plugin_loader._lock:
                            plugin_loader._plugins[plugin_name]["enabled"] = False
                reload_required = False

                # the pages read the open chat's tools again (nothing to re-apply)
                _sync_toolset_after_change("plugin_toggle")
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Live plugin toggle failed for {plugin_name}: {e}")

        # A group member (the memory engines) turned off while its partner is
        # off too leaves Sapphire with no engine, and nothing said so: the
        # next boot's pin takes the silence as a choice (hunt 2026-11-01, B5).
        warning = None
        try:
            from core.plugin_loader import plugin_loader as _pl2
            group = ((_pl2.get_plugin_info(plugin_name) or {}).get("manifest") or {}).get("essential")
            if isinstance(group, str) and group:
                from core import notify
                if group == "memory":
                    # The verdict's durable home (hunt of the hunt H8): the
                    # loader makes the lists agree with it at every boot.
                    from_classic = _pl2.read_engine() == "memory" or bool(_pl2._classic_waiting)
                    try:
                        _pl2.write_engine(plugin_name if new_state else (_group_partner_on(plugin_name) or "none"),
                                          "toggle")
                        notify.forget("memory-engine-unsaved")
                    except Exception as _werr:
                        # The lists moved and the verdict did not: the next boot
                        # puts the lists back where the old verdict says. This
                        # was a debug line; on the import click it meant "no
                        # memory" again after a restart, with nothing said.
                        logger.error(f"[PLUGINS] the memory engine choice was not saved: {_werr}")
                        notify.notify("The memory engine choice was not saved", level="warning", source="plugins",
                                      key="memory-engine-unsaved", go={'view': 'settings', 'tab': 'plugins'},
                                      body=f"{_engine_title(plugin_name)} was switched {'on' if new_state else 'off'}, but "
                                           f"that could not be written down ({_werr}). After a restart the old choice "
                                           f"comes back: switch it again then.")
                    if new_state:
                        # An engine runs: nothing "waits" in this process any more
                        # (turned off again later it is 'none', as the file says).
                        _pl2._classic_waiting = None
                        if from_classic and plugin_name == "mindpalace":
                            _reopen_palace_import()
                    try:                         # toolsets still naming the other engine's tools
                        from core.toolsets import engine_drift
                        engine_drift.register()
                        engine_drift.check()
                    except Exception as _derr:
                        logger.warning(f"[PLUGINS] toolset engine check failed: {_derr}")
                if new_state:
                    notify.forget(f"{group}-engine-off")
                elif not _group_partner_on(plugin_name):
                    others = [p["name"] for p in _pl2.get_all_plugin_info()
                              if p and p.get("name") != plugin_name
                              and (p.get("manifest") or {}).get("essential") == group]
                    warning = (f"{_engine_title(plugin_name)} is off and "
                               f"{' / '.join(_engine_title(o) for o in others) or 'no alternate'} is not on, "
                               f"so Sapphire has no {group} now. Turn one on; only one runs at a time.")
                    notify.notify(f"No {group} engine is on", level="warning", body=warning, source="plugins",
                                  key=f"{group}-engine-off", go={'view': 'settings', 'tab': 'plugins'})
        except Exception as e:
            logger.debug(f"engine-off notice skipped: {e}")

        # Check for missing deps + env status after toggle-on
        missing_deps = []
        env_info = None
        if new_state:
            try:
                from core.plugin_loader import plugin_loader
                p_info = plugin_loader.get_plugin_info(plugin_name)
                if p_info:
                    missing_deps = p_info.get("missing_deps", [])
                    env_info = p_info.get("env")
            except Exception:
                pass

        return {"status": "success", "plugin": plugin_name, "enabled": new_state,
                "reload_required": reload_required, "missing_deps": missing_deps,
                "env": env_info, "warning": warning}
    finally:
        lock.release()


# The Apps menu (the rail's Apps flyout, 2026-11-02): the person pins apps
# to it from the Apps page. A SHIPPED plugin may start pinned with
# `nav: "apps"`; a user-band plugin saying the same lands on the grid like any
# other, or the menu would fill with every install. The file holds only the
# person's own choices, name -> pinned, so a shipped default still applies to
# an app they never touched.
APPS_PINS_FILE = USER_WEBUI_DIR / 'apps_pins.json'


def _read_pins():
    try:
        with open(APPS_PINS_FILE, encoding='utf-8') as f:
            raw = json.load(f)
        return {k: bool(v) for k, v in raw.items() if isinstance(k, str)} if isinstance(raw, dict) else {}
    except Exception:
        return {}


def _write_pins(pins):
    APPS_PINS_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = APPS_PINS_FILE.with_suffix('.tmp')
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(pins, f, indent=2)
    replace_with_retry(tmp, APPS_PINS_FILE)


def _list_apps():
    from core.plugin_loader import plugin_loader
    pins = _read_pins()
    apps = []
    for name, info in list(plugin_loader._plugins.items()):
        if not info.get("loaded"):
            continue
        manifest = info.get("manifest", {})
        app_config = manifest.get("capabilities", {}).get("app")
        if not app_config:
            # Also check for app/ dir even without manifest declaration
            app_dir = Path(info["path"]) / "app"
            if not app_dir.exists():
                continue
            app_config = {}
        nav = app_config.get("nav", False)
        wants_menu = nav == "apps"
        if wants_menu:
            nav = False            # the menu is reached through `pinned`, never the flyout path
        default_pin = wants_menu and info.get("band") == "system"
        apps.append({
            "name": name,
            "label": app_config.get("label", manifest.get("display_name", name)),
            "icon": _safe_emoji_icon(app_config.get("icon", manifest.get("emoji", ""))),
            "description": app_config.get("description", manifest.get("description", "")),
            "nav": nav,
            # Where the app may appear: the Apps page and/or the Chat page's
            # stage, beside the conversation (surface/stage.js, 2026-10-25).
            "places": _app_places(app_config),
            # In the Apps menu? An app with a nav home of its own is never pinned.
            "pinned": (not nav) and pins.get(name, default_pin),
        })
    return apps


@router.get("/api/apps")
async def list_apps(_=Depends(require_login)):
    """List available plugin apps (plugins with an app/ directory)."""
    return {"apps": _list_apps()}


@router.put("/api/apps/pins")
async def set_app_pin(request: Request, _=Depends(require_login)):
    """Pin or unpin one app on the Apps menu: {"name": ..., "pinned": bool}.
    Answers like GET /api/apps so the page repaints from one truth."""
    body = await request.json()
    name = body.get("name") if isinstance(body, dict) else None
    app = next((a for a in _list_apps() if a["name"] == name), None)
    if not app:
        raise HTTPException(status_code=404, detail=f"No app named {name!r}")
    if app["nav"]:
        raise HTTPException(status_code=400, detail=f"{app['label']} already has a place in the rail")
    pins = _read_pins()
    pins[name] = bool(body.get("pinned"))
    _write_pins(pins)
    return {"apps": _list_apps()}


def _app_places(app_config):
    places = app_config.get("places")
    if not isinstance(places, list):
        return ["apps"]
    return [p for p in places if p in ("apps", "stage")] or ["apps"]


@router.get("/api/games")
async def list_registered_games(_=Depends(require_login)):
    """List games registered via capabilities.games (see core/games_registry).
    Consumed by game HOST plugins (game-room library tiles); empty when no
    game plugins are enabled — core stays game-agnostic."""
    from core.games_registry import list_games, generation
    return {"games": list_games(), "generation": generation()}


# ── Themes v2 (plan: tmp/themes-v2-plan.md) ────────────────────────────────
# The validation floor: manifest JSON (themes.json AND third-party plugin
# manifests) is never trusted as core-authored data. Every field is shape-
# checked here so one malformed entry degrades to a skip-and-log, never a 500
# (chaos hunt T5), and hostile values never reach client sinks (T1/T3/T4).

_THEME_ID_RE = re.compile(r'^[a-z0-9_-]{1,50}$')
_COLOR_VALUE_RE = re.compile(r'^(#[0-9a-fA-F]{3,8}|rgba?\([\d\s.,%]+\))$')
_ALLOWED_SETTING_TYPES = {'select', 'boolean', 'checkbox', 'range', 'text'}


def _clean_preview(p):
    """Keep only string color values matching a strict color shape (T4)."""
    if not isinstance(p, dict):
        return {}
    return {k: v.strip() for k, v in p.items()
            if isinstance(k, str) and isinstance(v, str) and _COLOR_VALUE_RE.match(v.strip())}


def _clean_settings(defs):
    """Normalize theme setting declarations (T6/T7): valid key shape, reserved
    sapphire* namespace refused, type whitelisted, options coerced to a list."""
    out = []
    if not isinstance(defs, list):
        return out
    for s in defs:
        if not isinstance(s, dict):
            continue
        key = s.get('key')
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', key):
            continue
        if key.lower().startswith('sapphire'):
            logger.warning(f"theme setting key {key!r} uses reserved namespace, skipped")
            continue
        stype = s.get('type') if s.get('type') in _ALLOWED_SETTING_TYPES else 'text'
        entry = {'key': key, 'type': stype,
                 'label': str(s.get('label', key)), 'help': str(s.get('help', '')),
                 'default': s.get('default', '')}
        if stype == 'select':
            opts = s.get('options')
            entry['options'] = [o for o in opts if isinstance(o, (str, dict))] if isinstance(opts, list) else []
        if stype == 'range':
            for k in ('min', 'max', 'step'):
                if k in s:
                    entry[k] = s[k]
        out.append(entry)
    return out


def _safe_rel_path(p):
    """Relative plugin-web path: no absolute, no traversal segments."""
    return (isinstance(p, str) and p and not p.startswith('/')
            and '..' not in p.split('/') and not p.startswith('\\'))


@router.get("/api/themes")
async def list_themes(_=Depends(require_login)):
    """List all available themes — core + plugin manifest themes."""
    from core.api_fastapi import BOOT_VERSION  # lazy: avoid circular import
    themes = []
    default_theme = 'dark'

    # 1. Core themes (static/themes/themes.json — v2 object entries; bare
    #    strings stay legal and get preview regex-extracted as before)
    themes_dir = PROJECT_ROOT / "interfaces" / "web" / "static" / "themes"
    themes_json = themes_dir / "themes.json"
    core_entries = []
    if themes_json.exists():
        try:
            data = json.loads(themes_json.read_text(encoding='utf-8'))
            core_entries = data.get("themes", [])
            if isinstance(data.get("default"), str) and _THEME_ID_RE.match(data["default"]):
                default_theme = data["default"]
        except Exception:
            pass

    for entry in core_entries if isinstance(core_entries, list) else []:
        if isinstance(entry, str):
            entry = {"id": entry}
        if not isinstance(entry, dict):
            logger.warning(f"themes.json: skipping malformed theme entry {entry!r}")
            continue
        tid = entry.get("id")
        if not isinstance(tid, str) or not _THEME_ID_RE.match(tid):
            logger.warning(f"themes.json: skipping theme with bad id {tid!r}")
            continue
        css_path = themes_dir / f"{tid}.css"
        preview = _clean_preview(entry.get("preview"))
        if not preview and css_path.exists():
            preview = _extract_css_preview(css_path)
        themes.append({
            "id": tid,
            "name": str(entry.get("name") or tid.replace('-', ' ').replace('_', ' ').title()),
            "description": str(entry.get("description", "")),
            "source": "core",
            # Versioned URL — the live-switch path used to serve unversioned
            # CSS and eat hour-stale edits (lifecycle #6 / chaos T10).
            "css": f"/static/themes/{tid}.css?v={BOOT_VERSION}",
            "scripts": [],
            "preview": preview,
            "font": entry.get("font") if isinstance(entry.get("font"), str) else None,
            # Version local bg assets like the CSS — unversioned URLs served
            # the stale cached texture after regeneration (same class as T10).
            "bg": (f"{entry['bg']}?v={BOOT_VERSION}"
                   if isinstance(entry.get("bg"), str) and entry["bg"].startswith("/static/")
                   else (entry.get("bg") if isinstance(entry.get("bg"), str) else None)),
            "motion": entry.get("motion") if isinstance(entry.get("motion"), str) else None,
            "settings": _clean_settings(entry.get("settings")),
        })

    # 2. Plugin manifest themes (capabilities.themes)
    from core.plugin_loader import plugin_loader
    # list() snapshot: rescan/uninstall mutate _plugins mid-iteration
    # (RuntimeError → 500 → the frontend registry silently stays empty).
    for pname, info in list(plugin_loader._plugins.items()):
        if not info.get("loaded") or not info.get("enabled"):
            continue
        manifest = info.get("manifest", {})
        capabilities = manifest.get("capabilities", {})
        theme_defs = capabilities.get("themes", []) if isinstance(capabilities, dict) else []
        if not isinstance(theme_defs, list):
            logger.warning(f"Plugin '{pname}': capabilities.themes is not a list, skipping")
            theme_defs = []
        for td in theme_defs:
            if not isinstance(td, dict):
                logger.warning(f"Plugin '{pname}': skipping non-dict theme entry {td!r}")
                continue
            tid = td.get("id", "")
            if not isinstance(tid, str) or not _THEME_ID_RE.match(tid):
                continue
            css_path = td.get("css", "")
            scripts = td.get("scripts", [])
            if not isinstance(scripts, list):
                scripts = []
            css_url = f"/plugin-web/{pname}/{css_path}" if _safe_rel_path(css_path) else ""
            script_urls = [f"/plugin-web/{pname}/{s}" for s in scripts if _safe_rel_path(s)]
            bg = td.get("bg")
            bg_url = f"/plugin-web/{pname}/{bg}?v={BOOT_VERSION}" if _safe_rel_path(bg) else None
            motion = td.get("motion") if isinstance(td.get("motion"), str) else None
            # A bare id naming a motion THIS plugin ships resolves to its
            # namespaced mint; anything else passes through (core motion ids).
            if motion:
                own_motions = capabilities.get("motions", []) if isinstance(capabilities, dict) else []
                if isinstance(own_motions, list) and any(
                        isinstance(m, dict) and m.get("id") == motion for m in own_motions):
                    motion = f"plugin:{pname}:{motion}"
            themes.append({
                # `:` separator — the old plugin-{name}-{id} mint collided
                # (foo/bar-baz == foo-bar/baz, chaos T11) and `:` can't appear
                # in either part. Zero shipped plugin themes = free rename.
                "id": f"plugin:{pname}:{tid}",
                "name": str(td.get("name", tid.title())),
                # Same sanitizer as /api/plugins — /api/themes missed the
                # 2026-05-07 day-ruiner sweep (chaos hunt T1 2026-08-16).
                "icon": _safe_emoji_icon(td.get("icon", "")),
                "description": str(td.get("description", "")),
                "source": "plugin",
                "plugin": pname,
                "css": f"{css_url}?v={BOOT_VERSION}" if css_url else "",
                "scripts": script_urls,
                "preview": _clean_preview(td.get("preview")),
                "font": td.get("font") if isinstance(td.get("font"), str) else None,
                "bg": bg_url,
                "motion": motion,
                "settings": _clean_settings(td.get("settings")),
            })

    return {"themes": themes, "default": default_theme}


def collect_motions():
    """Ambient motion registry (themes-v2 P3) — core motions + plugin
    capabilities.motions. Same validation floor as /api/themes: registry and
    manifest JSON are never trusted; bad entries skip-and-log, never 500.
    Shared by /api/motions and the set_motion tool (functions/meta.py)."""
    from core.api_fastapi import BOOT_VERSION  # lazy: avoid circular import
    motions = []

    motions_dir = PROJECT_ROOT / "interfaces" / "web" / "static" / "motions"
    entries = []
    motions_json = motions_dir / "motions.json"
    if motions_json.exists():
        try:
            entries = json.loads(motions_json.read_text(encoding='utf-8')).get("motions", [])
        except Exception:
            pass
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            logger.warning(f"motions.json: skipping malformed entry {entry!r}")
            continue
        mid = entry.get("id")
        if not isinstance(mid, str) or not _THEME_ID_RE.match(mid):
            logger.warning(f"motions.json: skipping motion with bad id {mid!r}")
            continue
        if not (motions_dir / mid / "motion.js").exists():
            logger.warning(f"motions.json: '{mid}' has no motion.js, skipped")
            continue
        motions.append({
            "id": mid,
            "name": str(entry.get("name") or mid.replace('-', ' ').title()),
            "description": str(entry.get("description", "")),
            "source": "core",
            "script": f"/static/motions/{mid}/motion.js?v={BOOT_VERSION}",
            # Declared per-motion settings ride to mount() — motions.js
            # spreads entry.settings; without this the key never existed.
            **({"settings": entry["settings"]}
               if isinstance(entry.get("settings"), dict) else {}),
        })

    from core.plugin_loader import plugin_loader
    # list() snapshot: this also runs on LLM worker threads now (set_motion),
    # racing rescan/uninstall mid-iteration.
    for pname, info in list(plugin_loader._plugins.items()):
        if not info.get("loaded") or not info.get("enabled"):
            continue
        capabilities = info.get("manifest", {}).get("capabilities", {})
        motion_defs = capabilities.get("motions", []) if isinstance(capabilities, dict) else []
        if not isinstance(motion_defs, list):
            logger.warning(f"Plugin '{pname}': capabilities.motions is not a list, skipping")
            continue
        for md in motion_defs:
            if not isinstance(md, dict):
                logger.warning(f"Plugin '{pname}': skipping non-dict motion entry {md!r}")
                continue
            mid = md.get("id", "")
            script = md.get("script", "")
            if not isinstance(mid, str) or not _THEME_ID_RE.match(mid) or not _safe_rel_path(script):
                logger.warning(f"Plugin '{pname}': skipping invalid motion entry {md!r}")
                continue
            motions.append({
                "id": f"plugin:{pname}:{mid}",  # same collision-proof mint as themes
                "name": str(md.get("name", mid.title())),
                "description": str(md.get("description", "")),
                "source": "plugin",
                "plugin": pname,
                "script": f"/plugin-web/{pname}/{script}?v={BOOT_VERSION}",
                **({"settings": md["settings"]}
                   if isinstance(md.get("settings"), dict) else {}),
            })

    return motions


@router.get("/api/motions")
async def list_motions(_=Depends(require_login)):
    return {"motions": collect_motions()}


def _extract_css_preview(css_path):
    """Parse key CSS variables from a theme file for preview swatches."""
    try:
        text = css_path.read_text(encoding='utf-8')
        import re
        colors = {}
        for var, key in [('--bg:', 'bg'), ('--bg-secondary:', 'bg2'),
                         ('--text:', 'text'), ('--trim:', 'trim'),
                         ('--accent:', 'accent'), ('--border:', 'border')]:
            m = re.search(rf'{re.escape(var)}\s*(#[0-9a-fA-F]{{3,8}}|rgba?\([^)]+\))', text)
            if m:
                colors[key] = m.group(1).strip().rstrip(';')
        # Fallback accent to trim if not found
        if 'trim' in colors and 'accent' not in colors:
            colors['accent'] = colors['trim']
        return colors
    except Exception:
        return {}


@router.post("/api/plugins/rescan")
def rescan_plugins(_=Depends(require_browser)):
    # Plain def — blocking work in threadpool, off the event loop (C3/N8 2026-08-31).
    """Scan for new/removed plugin folders without restart."""
    try:
        from core.plugin_loader import plugin_loader
        result = plugin_loader.rescan()
        return {"status": "ok", "added": result["added"], "removed": result["removed"]}
    except Exception as e:
        raise server_error("rescan plugins", e)


@router.post("/api/plugins/{plugin_name}/reload")
def reload_plugin(plugin_name: str, _=Depends(require_browser)):
    # Plain def — blocking work in threadpool, off the event loop (C3/N8 2026-08-31).
    """Hot-reload a plugin (unload + load). For development."""
    from core.plugin_loader import plugin_loader
    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    if not info["enabled"]:
        raise HTTPException(status_code=400, detail=f"Plugin '{plugin_name}' is not enabled")
    try:
        plugin_loader.reload_plugin(plugin_name)
        return {"status": "ok", "plugin": plugin_name}
    except Exception as e:
        raise server_error("reload that plugin", e)


@router.post("/api/plugins/install")
def install_plugin(
    request: Request,
    url: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    force: bool = Form(False),
    source: Optional[str] = Form(None),
    store_slug: Optional[str] = Form(None),
    expected_name: Optional[str] = Form(None),
    _=Depends(require_browser),
):
    """Install a plugin from GitHub URL or zip upload.

    Plain `def` on purpose — download + extract + copy + rescan is seconds of
    blocking work; FastAPI runs sync handlers in its threadpool so the event
    loop (chat/voice WS) stays live (2026-08-06 hunt, C3).

    Optional store-provenance fields (used by the in-app Plugin Store):
    - source: free-form origin tag, e.g. "store"
    - store_slug: catalog slug for cross-reference on update checks
    Both are persisted to plugin_state when provided; absence is fine.

    expected_name: update flows pass the plugin they think they're updating —
    409 if the downloaded manifest names a different plugin (C4: a renamed
    repo manifest used to install as a NEW plugin under the update toast).
    """
    from core.settings_manager import settings
    # Block zip uploads in managed mode (GitHub installs OK — signing gate handles security)
    if settings.is_managed() and file:
        raise HTTPException(status_code=403, detail="Zip upload is disabled in managed mode")
    import shutil
    import zipfile
    import re

    MAX_ZIP_SIZE = 50 * 1024 * 1024  # 50MB
    MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB single file
    MAX_EXTRACTED_SIZE = 100 * 1024 * 1024  # 100MB total

    if not url and not file:
        raise HTTPException(status_code=400, detail="Provide a GitHub URL or zip file")

    from core.plugin_loader import plugin_loader, USER_PLUGINS_DIR

    tmp_zip = None
    tmp_dir = None
    # One row in the notification center from the download to the rescan
    # (core/notify.py). The installing tab flashes its own words and skips the
    # end's echo (origin); every other tab hears it.
    from core import notify as _notify
    from core.request_context import session_origin
    _origin = session_origin.get()
    nid = _notify.begin(f"Installing a plugin from {'an upload' if file else (url or '').strip()[:80]}",
                        go={'view': 'settings', 'tab': 'plugins'})
    try:
        # ── Download or receive zip ──
        url_install_method = None  # 'github_url' | 'gitlab_url' | 'zip_url' (set below)
        if url:
            import requests as req
            from core import net
            from urllib.parse import urlparse
            clean_url = url.strip()
            # Parse once and reuse. The path-only checks below let URLs with
            # query strings / fragments work — e.g. signed S3 URLs ending
            # `.zip?token=…` or GitHub/GitLab URLs pasted with tracking params.
            # We still send the FULL URL (clean_url) on the actual request so
            # signed-URL tokens reach the server. 2026-04-26 enhancement.
            _parsed = urlparse(clean_url)
            _path_lower = (_parsed.path or '').lower()

            # Repo URL (GitHub/GitLab, optionally pinned to a branch) first, so
            # a GitHub branch-zip link gets the codeload redirect allowance
            # instead of the redirect-refusing direct-zip path. Parsing lives
            # in core/repo_url.py, shared with check-update and the store.
            from core import repo_url
            src = repo_url.parse(clean_url)
            if src:
                url_install_method = f"{src['host']}_url"
                r = repo_url.open_archive(src)
                if r.status_code != 200:
                    raise HTTPException(status_code=400, detail=f"Failed to download from {src['label']} (HTTP {r.status_code})")
            # Direct .zip URL — undocumented fallback for plugin authors without
            # a reachable GitHub. Downstream validation (zip structure, manifest,
            # signing gate) catches bad content. Two guards here against SSRF:
            # require https:// (no plain http) and reject obvious localhost
            # variants. Doesn't catch DNS rebinding or redirect-to-localhost,
            # but the realistic attack surface for a single-user app is small.
            elif _path_lower.endswith('.zip') and clean_url.startswith('https://'):
                _lower = clean_url.lower()
                if any(bad in _lower for bad in (
                    '://localhost', '://127.', '://0.0.0.0', '://169.254.',
                    '://[::1]', '://10.', '://192.168.', '://172.16.', '://172.17.',
                    '://172.18.', '://172.19.', '://172.20.', '://172.21.',
                    '://172.22.', '://172.23.', '://172.24.', '://172.25.',
                    '://172.26.', '://172.27.', '://172.28.', '://172.29.',
                    '://172.30.', '://172.31.',
                )):
                    raise HTTPException(status_code=400, detail="Plugins can only be installed from a public web address, "
                                                                "not this computer or your local network.")
                zip_url = clean_url
                url_install_method = 'zip_url'
                # allow_redirects=False — a 302 from an attacker's https URL to an
                # internal http://127.0.0.1:... would otherwise bypass the localhost
                # and https-only SSRF guards above.
                r = net.get(zip_url, stream=True, timeout=30, allow_redirects=False)
                if r.status_code != 200:
                    raise HTTPException(status_code=400, detail=f"Failed to download zip (HTTP {r.status_code})")
            else:
                raise HTTPException(status_code=400, detail="Invalid URL format. Supported: github.com/<owner>/<repo>, gitlab.com/<path>/<repo> (either with /tree/<branch>), or a direct https:// .zip URL")
            try:
                content_length = int(r.headers.get("Content-Length", 0))
            except (TypeError, ValueError):
                content_length = 0  # garbage header — the streamed cap below still guards
            if content_length > MAX_ZIP_SIZE:
                raise HTTPException(status_code=400, detail=f"Zip too large ({content_length // 1024 // 1024}MB, max 50MB)")
            fd, tmp_path = tempfile.mkstemp(suffix=".zip")
            tmp_zip = Path(tmp_path)
            downloaded = 0
            with os.fdopen(fd, "wb") as f:
                for chunk in r.iter_content(8192):
                    downloaded += len(chunk)
                    if downloaded > MAX_ZIP_SIZE:
                        raise HTTPException(status_code=400, detail="Zip exceeds 50MB limit")
                    f.write(chunk)
                    _notify.tick(nid, done=downloaded, total=content_length or None)
        else:
            # File upload — streamed in chunks with a running cap. The old
            # `await file.read()` pulled the ENTIRE upload into one bytes
            # object before the size check: a fat-fingered 4GB zip = OOM
            # (2026-08-06 hunt, H9).
            fd, tmp_path = tempfile.mkstemp(suffix=".zip")
            tmp_zip = Path(tmp_path)
            written = 0
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = file.file.read(1024 * 1024)
                    if not chunk:
                        break
                    written += len(chunk)
                    if written > MAX_ZIP_SIZE:
                        raise HTTPException(status_code=400,
                                            detail="Zip too large (max 50MB)")
                    out.write(chunk)

        # ── Extract ──
        if not zipfile.is_zipfile(tmp_zip):
            raise HTTPException(status_code=400, detail="Not a valid zip file")

        tmp_dir = Path(tempfile.mkdtemp())
        with zipfile.ZipFile(tmp_zip, 'r') as zf:
            # Check uncompressed sizes before extracting (zip bomb protection)
            total_uncompressed = 0
            for info in zf.infolist():
                # Reject symlinks (path traversal vector)
                if (info.external_attr >> 16) & 0o120000 == 0o120000:
                    raise HTTPException(status_code=400, detail=f"Zip contains symlink: {info.filename}")
                # Reject path traversal via ..
                if '..' in info.filename or info.filename.startswith('/'):
                    raise HTTPException(status_code=400, detail=f"Zip contains unsafe path: {info.filename}")
                if info.file_size > MAX_FILE_SIZE:
                    raise HTTPException(status_code=400, detail=f"File too large in zip: {info.filename} ({info.file_size // 1024 // 1024}MB)")
                total_uncompressed += info.file_size
            if total_uncompressed > MAX_EXTRACTED_SIZE:
                raise HTTPException(status_code=400, detail=f"Zip uncompressed size too large ({total_uncompressed // 1024 // 1024}MB, max 100MB)")
            zf.extractall(tmp_dir)

        # ── Find plugin.json (root or one level deep) ──
        plugin_root = None
        if (tmp_dir / "plugin.json").exists():
            plugin_root = tmp_dir
        else:
            for child in tmp_dir.iterdir():
                if child.is_dir() and (child / "plugin.json").exists():
                    plugin_root = child
                    break

        if not plugin_root:
            raise HTTPException(status_code=400, detail="That zip isn't a Sapphire plugin (it has no plugin.json).")

        # ── Validate manifest ──
        try:
            manifest = json.loads((plugin_root / "plugin.json").read_text(encoding="utf-8"))
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"That plugin is broken: its plugin.json can't be read ({e}). "
                                                        f"Ask its author for a fixed version.")

        name = manifest.get("name")
        version = manifest.get("version")
        description = manifest.get("description")
        author = manifest.get("author", "unknown")
        if not name or not version or not description:
            raise HTTPException(status_code=400, detail="plugin.json must have name, version, and description")
        # Written for a newer Sapphire than this one: not installed (the same
        # rule the loader keeps, core_too_old). Before anything is copied.
        from core.plugin_loader import core_too_old, core_too_old_words
        _needs = core_too_old(manifest)
        if _needs:
            raise HTTPException(status_code=400, detail=core_too_old_words(str(name)[:60], _needs))

        # Sanitize name — block path traversal
        import re
        if not re.match(r'^[a-zA-Z0-9_-]+$', name):
            raise HTTPException(status_code=400, detail=f"Invalid plugin name: '{name}'. Only alphanumeric, dash, underscore allowed.")

        # ── Name collision checks: one rule for every install door ──
        from core.plugin_loader import core_name_collision
        why = core_name_collision(name)
        if why:
            raise HTTPException(status_code=409, detail=why)

        # ── Size checks on extracted content ──
        total_size = 0
        for f in plugin_root.rglob("*"):
            if f.is_file():
                sz = f.stat().st_size
                if sz > MAX_FILE_SIZE:
                    raise HTTPException(status_code=400, detail=f"File too large: {f.name} ({sz // 1024 // 1024}MB, max 10MB)")
                total_size += sz
        if total_size > MAX_EXTRACTED_SIZE:
            raise HTTPException(status_code=400, detail=f"Extracted content too large ({total_size // 1024 // 1024}MB, max 100MB)")

        # ── C4: refuse a bait-and-switch manifest ──
        if expected_name and name != expected_name:
            raise HTTPException(status_code=409, detail=(
                f"Repository now contains plugin '{name}' but this update targeted "
                f"'{expected_name}'. Nothing was changed — reinstall deliberately "
                "if the rename is intentional."))

        # ── Check for existing plugin (replace flow) ──
        # Lock prevents two concurrent installs from corrupting the same plugin
        with _install_lock:
            from core.plugin_loader import PLUGIN_PREV_DIR, _rmtree_robust
            dest = USER_PLUGINS_DIR / name
            is_update = dest.exists()
            old_version = None
            old_author = None

            if is_update:
                # Read existing manifest for comparison
                existing_manifest_path = dest / "plugin.json"
                if existing_manifest_path.exists():
                    try:
                        existing = json.loads(existing_manifest_path.read_text(encoding="utf-8"))
                        old_version = existing.get("version")
                        old_author = existing.get("author")
                    except Exception:
                        pass

                if not force:
                    return JSONResponse(status_code=409, content={
                        "detail": "Plugin already exists",
                        "name": name,
                        "version": version,
                        "author": author,
                        "existing_version": old_version,
                        "existing_author": old_author,
                    })

            # ── C2: stage + verify BEFORE the working copy is touched ──
            # Stage under user/ (same filesystem as user/plugins, outside the
            # scanner's reach) so activation is a rename, then gate the staged
            # tree exactly as the loader would at load time.
            PLUGIN_PREV_DIR.mkdir(parents=True, exist_ok=True)
            staging = PLUGIN_PREV_DIR / f".staging-{name}"
            if staging.exists():
                _rmtree_robust(staging)
            shutil.copytree(plugin_root, staging, symlinks=False)

            gate_ok, gate_msg = _staging_signature_gate(staging)
            if not gate_ok:
                _rmtree_robust(staging)
                raise HTTPException(status_code=400, detail=(
                    f"Refusing to {'update' if is_update else 'install'} {name}: {gate_msg}."
                    + (" The existing version was left untouched." if is_update else "")))

            prev = PLUGIN_PREV_DIR / name
            if is_update:
                # Unload before replacing
                info = plugin_loader.get_plugin_info(name)
                if info:
                    plugin_loader.unload_plugin(name)     # "loaded" or not (hunt 21)

                # Drop stale cache entry so rescan re-reads the new manifest
                with plugin_loader._lock:
                    plugin_loader._plugins.pop(name, None)

                # Swap: live → plugin_prev/<name> (one generation retained =
                # per-plugin Revert), staging → live. The working copy is
                # never deleted before its verified replacement is in place.
                if prev.exists():
                    _rmtree_robust(prev)
                if prev.exists():                  # a locked file kept it: moving into it would nest
                    raise RuntimeError(f"couldn't clear the previous copy of {name} (a file in it is in use); "
                                       f"the installed version is untouched")
                _move_dir(dest, prev)
                try:
                    _move_dir(staging, dest)
                except Exception:
                    _move_dir(prev, dest)  # restore the working copy
                    raise
            else:
                # ── Install ──
                USER_PLUGINS_DIR.mkdir(parents=True, exist_ok=True)
                _move_dir(staging, dest)

        # ── Write install metadata to plugin state ──
        from datetime import datetime
        state = plugin_loader.get_plugin_state(name)
        if url:
            state.save("installed_from", url.strip())
            state.save("install_method", url_install_method or "github_url")
        else:
            state.save("install_method", "zip_upload")
        state.save("installed_at", datetime.utcnow().isoformat() + "Z")
        # Optional store-provenance fields. Sanitize light — they land in
        # the user's own plugin_state file, not a multi-tenant surface.
        if source:
            state.save("source", str(source)[:64])
        if store_slug:
            # Match bazaar's slug regex so we don't accept garbage that
            # would fail any later catalog lookup.
            import re as _re
            cleaned_slug = _re.sub(r'[^a-z0-9\-_]', '', str(store_slug).lower())[:120]
            if cleaned_slug:
                state.save("store_slug", cleaned_slug)

        # ── Rescan to discover the new plugin ──
        plugin_loader.rescan()

        # ── Sync active toolset so new tools are immediately available ──
        _sync_toolset_after_change("plugin_install")

        _notify.finish(nid, title=f"Plugin '{name}' {'updated' if is_update else 'installed'} (v{version})",
                       origin=_origin)

        return {
            "status": "ok",
            "plugin_name": name,
            "version": version,
            "author": author,
            "is_update": is_update,
            "old_version": old_version,
            "prev_kept": is_update,
        }

    except HTTPException as e:
        _notify.finish(nid, failed=True, title='Plugin install failed', body=str(e.detail), origin=_origin)
        raise
    except Exception as e:
        logger.error(f"[PLUGINS] Install failed: {e}", exc_info=True)
        _notify.finish(nid, failed=True, title='Plugin install failed', body=str(e), origin=_origin)
        raise server_error("install the plugin", e)
    finally:
        # Cleanup temp files
        import shutil
        if tmp_zip and tmp_zip.exists():
            tmp_zip.unlink(missing_ok=True)
        if tmp_dir and tmp_dir.exists():
            shutil.rmtree(tmp_dir, ignore_errors=True)


@router.delete("/api/plugins/{plugin_name}/uninstall")
def uninstall_plugin_endpoint(plugin_name: str, _=Depends(require_browser)):
    # Plain def — rmtree + unload in threadpool, off the event loop (C3/N8 2026-08-31).
    """Uninstall a user plugin — remove all files, settings, and state."""
    from core.plugin_loader import plugin_loader
    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    if info.get("band") != "user":
        raise HTTPException(status_code=403, detail="Cannot uninstall system plugins")
    from core import plugin_envs
    if plugin_envs.build_state(plugin_name).get("state") == "building":
        raise HTTPException(status_code=409,
                            detail="Environment build in progress — wait for it to finish before uninstalling")
    try:
        plugin_loader.uninstall_plugin(plugin_name)
        _sync_toolset_after_change("plugin_uninstall")
        return {"status": "ok", "plugin": plugin_name}
    except Exception as e:
        raise server_error("uninstall that plugin", e)


@router.post("/api/plugins/{plugin_name}/purge")
def purge_plugin_data_endpoint(plugin_name: str, _=Depends(require_browser)):
    """Delete everything a plugin stores about the user — plugin_state file
    + siblings + its plugin_chat_data rows — leaving it installed and
    configured. Any band: system plugins (game-room) hold user data too.
    Sealed chats' rows are skipped and counted (unlock, purge again)."""
    from core.plugin_loader import plugin_loader
    if not plugin_loader.get_plugin_info(plugin_name):
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    try:
        return {"status": "ok", "plugin": plugin_name,
                **plugin_loader.purge_plugin_data(plugin_name)}
    except Exception as e:
        raise server_error("delete that plugin's data", e)


@router.post("/api/plugins/{plugin_name}/revert")
def revert_plugin_update(plugin_name: str, _=Depends(require_browser)):
    """Swap a plugin back to the version retained by its last update.

    Updates keep one generation in user/plugin_prev/<name> (C2, 2026-08-06
    hunt). Revert swaps live and retained copies, so reverting again toggles
    back — nothing is destroyed either way.
    """
    from core.plugin_loader import (plugin_loader, USER_PLUGINS_DIR,
                                    PLUGIN_PREV_DIR, _rmtree_robust)
    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    if info.get("band") != "user":
        raise HTTPException(status_code=403, detail="Only user plugins can be reverted")
    prev = PLUGIN_PREV_DIR / plugin_name
    if not (prev / "plugin.json").exists():
        raise HTTPException(status_code=404, detail="No previous version retained for this plugin")

    dest = USER_PLUGINS_DIR / plugin_name
    with _install_lock:
        plugin_loader.unload_plugin(plugin_name)          # "loaded" or not (hunt 21)
        with plugin_loader._lock:
            plugin_loader._plugins.pop(plugin_name, None)

        if not dest.exists():
            # Live copy missing (mangled by something outside us) — restore is
            # a plain move, nothing to park.
            _move_dir(prev, dest)
        else:
            parked = PLUGIN_PREV_DIR / f".reverting-{plugin_name}"
            if parked.exists():
                _rmtree_robust(parked)
            _move_dir(dest, parked)
            try:
                _move_dir(prev, dest)
            except Exception:
                _move_dir(parked, dest)  # put the live copy back
                raise HTTPException(status_code=500,
                                    detail="Revert failed — current version restored")
            _move_dir(parked, prev)  # live copy becomes the new retained one

        plugin_loader.rescan()
        _sync_toolset_after_change("plugin_revert")

    new_info = plugin_loader.get_plugin_info(plugin_name)
    version = (new_info or {}).get("manifest", {}).get("version")
    return {"status": "ok", "plugin": plugin_name, "version": version}


@router.get("/api/plugins/{plugin_name}/check-update")
def check_plugin_update(plugin_name: str, _=Depends(require_login)):
    """Check if a newer version is available on GitHub or GitLab.

    Plain `def` — up to four sequential 10s network fetches; threadpool keeps
    the event loop live (C3)."""
    from core.plugin_loader import plugin_loader

    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")

    state = plugin_loader.get_plugin_state(plugin_name)
    source_url = state.get("installed_from")
    if not source_url:
        return {"update_available": False, "reason": "no_source"}
    from core import repo_url
    src = repo_url.parse(source_url)
    current_version = info.get("manifest", {}).get("version", "0.0.0")
    if not src:
        return {"update_available": False, "reason": "unsupported_source"}

    # Root plugin.json on the pinned branch, or main then master.
    remote_manifest = None
    text = repo_url.fetch_file(src, "plugin.json")
    if text is not None:
        try:
            remote_manifest = json.loads(text)
        except Exception:
            remote_manifest = None

    if not isinstance(remote_manifest, dict):
        remote_manifest = None
    if not remote_manifest:
        return {"update_available": False, "reason": "fetch_failed",
                "current_version": current_version}

    from core.versions import parse_version, is_newer
    remote_version = str(remote_manifest.get("version", "") or "")
    remote_author = remote_manifest.get("author", "unknown")

    if parse_version(remote_version) is None or parse_version(current_version) is None:
        # Never guess from garbage — report it instead of "Up to date".
        return {
            "update_available": False,
            "reason": "version_unparseable",
            "current_version": current_version,
            "remote_version": remote_version,
            "remote_author": remote_author,
            "source_url": source_url,
        }

    from core.plugin_loader import core_too_old
    needs = core_too_old(remote_manifest)       # the installer would refuse it: never offered as an update
    return {
        "update_available": is_newer(remote_version, current_version) and not needs,
        **({"reason": "needs_sapphire", "needs_sapphire": needs} if needs else {}),
        "current_version": current_version,
        "remote_version": remote_version,
        "remote_author": remote_author,
        "source_url": source_url,
    }


def _conda_env_name():
    """Name of the conda env this interpreter lives in, or None. CONDA_DEFAULT_ENV
    only exists after `conda activate`; a launcher that runs the env's python.exe
    directly has no such var, so the old check called a conda env "system Python"
    and refused auto-install. conda envs always carry a conda-meta/ dir."""
    import sys
    name = os.environ.get("CONDA_DEFAULT_ENV")
    if name:
        return name
    if os.path.isdir(os.path.join(sys.prefix, "conda-meta")):
        return os.path.basename(sys.prefix)
    return None


@router.get("/api/plugins/{plugin_name}/check-deps")
async def check_plugin_deps(plugin_name: str, _=Depends(require_login)):
    """Check dependency status for a plugin."""
    import sys
    from core.plugin_loader import plugin_loader

    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")

    manifest = info.get("manifest", {})
    deps = manifest.get("pip_dependencies", [])
    missing = plugin_loader._check_dependencies(manifest)

    # Detect environment type
    conda_env = _conda_env_name()
    in_venv = sys.prefix != sys.base_prefix
    if conda_env:
        env_type, env_name = "conda", conda_env
    elif in_venv:
        env_type, env_name = "venv", os.path.basename(sys.prefix)
    else:
        env_type, env_name = "system", "system"

    can_auto = env_type in ("conda", "venv")
    command = plugin_loader.pip_hint(missing) if missing else None

    return {
        "deps": deps, "missing": missing, "installed": [d for d in deps if d not in missing],
        "env_type": env_type, "env_name": env_name,
        "can_auto_install": can_auto, "command": command,
    }


def _plugin_extra(plugin_name):
    """The plugin's package set for its card (core/extras.py), or None."""
    try:
        from core import extras
        return extras.plugin_extra(plugin_name)
    except Exception:
        return None


def _refuse_unverified(plugin_name: str, info: dict):
    """Packages are installed only for a plugin that is allowed to load. Its
    manifest names what pip fetches and runs (setup scripts included), so a
    plugin the loader blocks must not get there through this door."""
    if info.get("verified"):
        return
    if info.get("verify_tier") == "unsigned" and getattr(config, "ALLOW_UNSIGNED_PLUGINS", False):
        return
    raise HTTPException(status_code=403, detail=(
        f"{plugin_name} is not verified ({info.get('verify_msg') or 'unsigned'}), so Sapphire won't "
        f"install packages for it. Settings > Plugins shows how to allow or fix it."))


@router.post("/api/plugins/{plugin_name}/install-deps")
def install_plugin_deps(plugin_name: str, _=Depends(require_browser)):
    """Install a plugin's packages - its hard `pip_dependencies` and its
    optional `extra` alike - through the ONE pip engine (core/extras.py): in
    the background, logged, hosted installs refused, the plugin reloaded when
    pip is done. The old body ran pip inline with a 120 s timeout, which a
    large set (the Claude Agent SDK, 250 MB) could never meet. Returns the
    job state; the page polls /api/system/extras/plugin:<name>.

    Only runs inside conda or venv — refuses on bare system Python."""
    import sys
    from core import extras
    from core.plugin_loader import plugin_loader

    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    _refuse_unverified(plugin_name, info)
    name = extras.PLUGIN_PREFIX + plugin_name
    if not extras.known(name):
        return {"status": "ok", "message": "This plugin declares no packages", "state": "done"}
    if extras.installed(name):
        return {"status": "ok", "message": "All dependencies already installed", "state": "done"}

    # Environment safety gate
    conda_env = _conda_env_name()
    in_venv = sys.prefix != sys.base_prefix
    if not conda_env and not in_venv:
        raise HTTPException(status_code=400, detail=(
            "Sapphire is running in system Python — auto-install disabled for safety. "
            f"Run manually: {plugin_loader.pip_hint(extras._spec(name)['specs'])}"
        ))
    try:
        job = extras.start(name)
    except extras.ExtraError as e:
        raise HTTPException(status_code=400, detail=str(e))
    logger.info(f"[PLUGINS] installing packages for {plugin_name} (extras job)")
    return {"status": "started" if job.get("state") == "running" else job.get("state"), **job}


# ── Per-plugin conda environments (core/plugin_envs.py) ──

@router.post("/api/plugins/{plugin_name}/build-env")
async def build_plugin_env(plugin_name: str, _=Depends(require_browser)):
    """Build (or rebuild) a plugin's dedicated conda env in the background."""
    from core.plugin_loader import plugin_loader
    from core import plugin_envs

    info = plugin_loader.get_plugin_info(plugin_name)
    if not info:
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    _refuse_unverified(plugin_name, info)
    env_spec = info.get("manifest", {}).get("environment")
    if not env_spec:
        raise HTTPException(status_code=400, detail=f"{plugin_name} declares no environment")
    why = plugin_envs.platform_refusal(info.get("manifest", {}))
    if why:
        raise HTTPException(status_code=400, detail=why)
    if not plugin_envs.find_conda():
        raise HTTPException(status_code=400, detail=(
            "conda not found — install Miniconda to build plugin environments"))

    def _on_done(ok: bool):
        if ok:
            try:
                plugin_loader.reload_plugin(plugin_name)
            except Exception as e:
                logger.warning(f"[PLUGINS] Env built but reload failed for {plugin_name}: {e}")

    if not plugin_envs.start_build(plugin_name, env_spec, on_done=_on_done):
        raise HTTPException(status_code=409, detail="Build already in progress")
    return {"status": "building", "env_name": plugin_envs.env_name(plugin_name)}


@router.get("/api/plugins/{plugin_name}/env-status")
async def plugin_env_status(plugin_name: str, _=Depends(require_login)):
    """Env build/readiness status + build log tail (polled by the UI)."""
    from core.plugin_loader import plugin_loader
    from core import plugin_envs

    if not plugin_loader.get_plugin_info(plugin_name):
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    status = plugin_loader.get_env_status(plugin_name)
    status["log_tail"] = plugin_envs.tail_log(plugin_name, lines=15)
    return status


@router.delete("/api/plugins/{plugin_name}/env")     # browser only, like build-env beside it
async def remove_plugin_env(plugin_name: str, _=Depends(require_browser)):
    """Remove a plugin's conda env (its services stop; rebuild any time)."""
    from core.plugin_loader import plugin_loader
    from core import plugin_envs

    if not plugin_loader.get_plugin_info(plugin_name):
        raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")
    if plugin_envs.build_state(plugin_name).get("state") == "building":
        raise HTTPException(status_code=409, detail="Build in progress")
    # conda env remove can run tens of seconds — keep it off the event loop.
    await asyncio.to_thread(plugin_loader._stop_services, plugin_name)
    if not await asyncio.to_thread(plugin_envs.remove_env, plugin_name):
        raise HTTPException(status_code=500, detail="conda env remove failed")
    return {"status": "ok"}


def _require_known_plugin(plugin_name: str):
    """404 if the loader doesn't know the plugin."""
    try:
        from core.plugin_loader import plugin_loader
        if plugin_loader.get_plugin_info(plugin_name):
            return
    except Exception:
        pass
    raise HTTPException(status_code=404, detail=f"Unknown plugin: {plugin_name}")


@router.get("/api/webui/plugins/{plugin_name}/settings")
async def get_plugin_settings(plugin_name: str, request: Request, _=Depends(require_browser)):
    """Get plugin settings, merged with manifest defaults."""
    _require_known_plugin(plugin_name)
    try:
        from core.plugin_loader import plugin_loader
        settings = plugin_loader.get_plugin_settings(plugin_name)
    except Exception:
        # Fallback: read file directly
        settings_file = USER_PLUGIN_SETTINGS_DIR / f"{plugin_name}.json"
        settings = {}
        if settings_file.exists():
            try:
                with open(settings_file, encoding='utf-8') as f:
                    settings = json.load(f)
            except Exception:
                pass
    return {"plugin": plugin_name, "settings": settings}


def _get_settings_lock(plugin_name: str) -> threading.Lock:
    """Per-plugin file lock for atomic settings RMW (core/plugin_settings.py
    holds it: the boot-time move of a secret out of the file takes it too)."""
    return plugin_settings.lock(plugin_name)


def _settings_schema(plugin_name: str) -> list:
    """The plugin's `capabilities.settings` from its manifest ([] when unknown)."""
    try:
        from core.plugin_loader import plugin_loader
        info = plugin_loader.get_plugin_info(plugin_name) or {}
        schema = ((info.get("manifest") or {}).get("capabilities") or {}).get("settings") or []
        return schema if isinstance(schema, list) else []
    except Exception as e:
        logger.warning(f"[PLUGINS] settings schema of '{plugin_name}' could not be read: {e}")
        return []


def _browser_only_settings(plugin_name: str) -> list:
    """The plugin's settings an API token may not change (its manifest's
    `capabilities.browser_only_settings`)."""
    try:
        from core.plugin_loader import plugin_loader
        info = plugin_loader.get_plugin_info(plugin_name) or {}
        keys = ((info.get("manifest") or {}).get("capabilities") or {}).get("browser_only_settings") or []
        return [k for k in keys if isinstance(k, str)]
    except Exception as e:
        logger.warning(f"[PLUGINS] browser-only settings of '{plugin_name}' could not be read: {e}")
        return []


def _closed_to_tokens(names, settings) -> list:
    """The browser-only settings a sent object touches. A name is dotted
    (`safety.allow_direct_messages`) and a plugin reads it flat OR as a branch
    (`{"safety": {"allow_direct_messages": true}}`), and a branch sent whole
    replaces every name under it. Comparing top-level keys only let an API
    token set Discord's four door settings through the branch (hunt, v3 rung
    4). So: every path the object sets, and a name is touched by its own path,
    by a path above it, or by one below it."""
    sent = set()

    def walk(obj, prefix):
        for k, v in obj.items():
            path = f"{prefix}{k}"
            sent.add(path)
            if isinstance(v, dict):
                walk(v, path + '.')
    if isinstance(settings, dict):
        walk(settings, '')
    return sorted(n for n in set(names)
                  if any(p == n or n.startswith(p + '.') or p.startswith(n + '.') for p in sent))


@router.put("/api/webui/plugins/{plugin_name}/settings")
async def update_plugin_settings(plugin_name: str, request: Request, _=Depends(require_login)):
    """Update plugin settings.

    Holds a per-plugin lock across the read-merge-write so two concurrent PUTs
    don't lose each other's keys (sibling of the MCP save-destroys-servers
    bug). Unique tmp suffix prevents shared-.tmp truncation between writers.
    """
    _require_known_plugin(plugin_name)
    data = await request.json()
    settings = data.get("settings", data) if isinstance(data, dict) else None
    if not isinstance(settings, dict):
        raise HTTPException(status_code=400, detail="Settings are sent as an object of key: value.")

    # A setting that names a program to run, lifts a sandbox or opens a door is
    # changed from a signed-in browser only (the manifest lists them): written
    # by an API token, the Status plugin's custom commands were a shell and
    # the MCP client's `servers` a process to launch (bug hunt 2026-12-02).
    if token_caller(request):
        closed = _closed_to_tokens(_browser_only_settings(plugin_name), settings)
        if closed:
            raise HTTPException(status_code=403, detail=(
                f"These settings can be changed from a signed-in browser only, not with an API token: {', '.join(closed)}"))

    try:
        merged = patch_plugin_settings(plugin_name, settings)
    except (plugin_settings.SecretNotStored, plugin_settings.Unreadable) as e:
        # a key the encrypted store refused, or a settings file that cannot be
        # read: nothing was written (a key is never "saved" into the plain
        # file instead, an unreadable file never rewritten as only this save)
        raise HTTPException(status_code=409, detail=str(e))
    if token_caller(request):
        # The answer used to be the WHOLE stored file: a token sent `{}` and read every
        # key a plugin keeps there (an API key, a bot's hash), though the GET beside this
        # is closed to it (4T-0). It gets back what it sent, as stored.
        merged = {k: merged[k] for k in (settings if isinstance(settings, dict) else ()) if k in merged}
    return {"status": "success", "plugin": plugin_name, "settings": merged}


def patch_plugin_settings(plugin_name: str, patch: dict) -> dict:
    """Write `patch` over a plugin's stored settings and tell the plugin.
    The save route's own write, callable by the app itself (the palace
    reopening its Import tab when the engine changes). Returns what is stored.

    A setting the manifest marks as a secret is not written to the file: it
    goes to the credential store (core/plugin_settings.py), and a plain copy
    of it still in the file leaves with this save. What is returned, and what
    the plugin is told, has it all the same. Raises
    plugin_settings.SecretNotStored when the store refuses, and
    plugin_settings.Unreadable when the file is there and cannot be read:
    nothing is written."""
    USER_PLUGIN_SETTINGS_DIR.mkdir(parents=True, exist_ok=True)
    settings_file = USER_PLUGIN_SETTINGS_DIR / f"{plugin_name}.json"
    schema = _settings_schema(plugin_name)

    # Shallow-merge over existing so side-channel keys (e.g. MCP's `servers`)
    # and partial patches (e.g. email's single-field updates) don't clobber
    # unrelated state. Full resets go through DELETE.
    with _get_settings_lock(plugin_name):
        existing = plugin_settings.read_for_write(settings_file, plugin_name)     # raises Unreadable: never written over
        taken = plugin_settings.take_secrets(plugin_name, schema, patch)
        merged = {**existing, **patch}
        for key in taken:
            merged.pop(key, None)

        # Unique tmp suffix per call so concurrent writers can't truncate each
        # other's tmp file before rename.
        tmp_path = settings_file.with_suffix(f'.tmp.{os.getpid()}.{id(merged):x}')
        try:
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(merged, f, indent=2)
            replace_with_retry(tmp_path, settings_file)
        finally:
            if tmp_path.exists():
                try: tmp_path.unlink()
                except Exception: pass

    merged = plugin_settings.with_secrets(plugin_name, schema, dict(merged), merged)
    _propagate_settings_change(plugin_name, merged)
    return merged


def _propagate_settings_change(plugin_name: str, effective: dict):
    """Push a just-changed settings state to every live consumer, without a
    restart. Shared by save (PUT) and reset (DELETE) — a reset that skipped
    this would leave stale tool schemas/schedules live until reboot."""
    # Rebuild any settings-aware tool schemas (e.g. dynamic tool descriptions)
    # so the plugin's tools reflect the change immediately, without a reload.
    # No-op for plugins whose tool modules don't define get_tools().
    try:
        system = get_system()
        if system and getattr(system, 'llm_chat', None):
            system.llm_chat.function_manager.refresh_plugin_tools(plugin_name)
    except Exception as e:
        logger.warning(f"Tool schema refresh failed for '{plugin_name}': {e}")

    # Re-resolve settings-linked schedule tasks (time_setting/enabled_setting)
    # so a changed nightly time or toggle applies without a restart.
    try:
        from core.plugin_loader import plugin_loader
        plugin_loader.resync_plugin_schedules(plugin_name)
    except Exception as e:
        logger.warning(f"Schedule resync failed for '{plugin_name}': {e}")

    # Settings-saved hook: notify the active provider(s) so a plugin can react to
    # its own settings change (e.g. pre-download a newly selected model off the
    # request path). Opt-in + generic — only providers that define
    # on_settings_saved(plugin_name, settings) react; all others are a no-op.
    # Runs AFTER the atomic write/unlink and is fully isolated, so a provider
    # bug can never lose the just-persisted settings. (Added 2026-06-16.)
    try:
        system = get_system()
        # The three swappable providers are NOT addressed the same way:
        #   tts: a client that wraps .provider
        #   stt: whisper_client IS the provider (no .provider)
        #   embedder: a module singleton — read it WITHOUT creating one (get_embedder
        #             is lazy-create; calling it here would force-load a model per save)
        targets = []
        _tts = getattr(system, "tts", None)
        if _tts is not None:
            targets.append(getattr(_tts, "provider", None))
        targets.append(getattr(system, "whisper_client", None))
        try:
            import core.embeddings as _emb_mod
            targets.append(getattr(_emb_mod, "_embedder", None))  # active singleton or None
        except Exception:
            pass
        for prov in targets:
            if prov is not None and hasattr(prov, "on_settings_saved"):
                try:
                    # dict(effective) — a provider can't mutate the caller's dict.
                    prov.on_settings_saved(plugin_name, dict(effective))
                except Exception as e:
                    logger.warning(f"[{plugin_name}] provider on_settings_saved failed: {e}")
    except Exception as e:
        logger.debug(f"settings-saved provider notify skipped: {e}")

    # Client mode (manifest environment.client) is a setting: a save that
    # flips it stops or starts the plugin's services. Off the request: a
    # stop can take seconds.
    try:
        from core.plugin_loader import plugin_loader as _pl
        if ((_pl.get_plugin_info(plugin_name) or {}).get("manifest", {})
                .get("environment", {}) or {}).get("client"):
            acting.house(target=_pl.sync_client_mode, args=(plugin_name,),
                             daemon=True, name=f"client-mode-{plugin_name}").start()
    except Exception as e:
        logger.warning(f"[{plugin_name}] client mode sync failed: {e}")

    # Daemon plugins were never told their settings changed — a value read at
    # construct time stayed frozen until restart (Discord hunt 2.13.0, row 80).
    # Opt-in, same shape as the provider hook: daemon.on_settings_saved(settings).
    try:
        from core.plugin_loader import plugin_loader as _pl
        # The live entry: get_plugin_info() is a clean copy without the module,
        # so this hook never fired for anyone until 2026-10-26.
        _daemon = (_pl._plugins.get(plugin_name) or {}).get("daemon_module")
        if _daemon is not None and hasattr(_daemon, "on_settings_saved"):
            _daemon.on_settings_saved(dict(effective))
    except Exception as e:
        logger.warning(f"[{plugin_name}] daemon on_settings_saved failed: {e}")


@router.delete("/api/webui/plugins/{plugin_name}/settings")
async def reset_plugin_settings(plugin_name: str, request: Request, _=Depends(require_browser)):
    """Reset plugin settings to manifest defaults (delete the stored file)."""
    _require_known_plugin(plugin_name)
    from core.plugin_loader import plugin_loader
    info = plugin_loader.get_plugin_info(plugin_name) or {}
    scoped = (info.get("manifest", {}).get("capabilities") or {}).get("scoped_accounts")
    settings_file = USER_PLUGIN_SETTINGS_DIR / f"{plugin_name}.json"
    # Same lock as PUT — otherwise a concurrent save can resurrect the file
    # mid-reset and the reset silently loses.
    with _get_settings_lock(plugin_name):
        # A reset key is gone from the credential store too, and FIRST: a
        # reset that removed the file and left the key would say "reset" while
        # the plugin went on being answered the old key.
        if not plugin_settings.forget(plugin_name, _settings_schema(plugin_name)):
            from core.credentials_manager import credentials as _creds
            why = _creds.corrupt_error or (plugin_settings.NO_HOME if not plugin_settings.home() else "the store could not be written")
            raise HTTPException(status_code=409, detail=(
                f"The plugin's keys could not be removed from the encrypted store ({why}). Nothing was reset."))
        if scoped and not plugin_settings.forget_accounts(plugin_name):
            raise HTTPException(status_code=409, detail="Could not clear this installation’s plugin accounts.")
        if settings_file.exists():
            settings_file.unlink()
    try:
        from core.plugin_loader import plugin_loader
        effective = plugin_loader.get_plugin_settings(plugin_name)
    except Exception:
        effective = {}
    if scoped:
        # Disconnecting live transports can wait for their shutdown handshakes.
        import asyncio
        await asyncio.to_thread(_propagate_settings_change, plugin_name, effective)
    else:
        _propagate_settings_change(plugin_name, effective)
    return {"status": "success", "plugin": plugin_name, "message": "Settings reset"}


@router.get("/api/webui/plugins/config")
async def get_plugins_config(request: Request, _=Depends(require_login)):
    """Get full plugins config."""
    return _get_merged_plugins()


# =============================================================================
# EMAIL PLUGIN ROUTES
# =============================================================================

@router.get("/api/webui/plugins/email/credentials")
async def get_email_credentials_status(request: Request, _=Depends(require_login)):
    """Check if email credentials exist (never returns password)."""
    from core.credentials_manager import credentials
    creds = credentials.get_email_credentials()
    return {
        "has_credentials": credentials.has_email_credentials(),
        "address": creds['address'],
        "imap_server": creds['imap_server'],
        "smtp_server": creds['smtp_server'],
    }


@router.put("/api/webui/plugins/email/credentials")
async def set_email_credentials(request: Request, _=Depends(require_browser)):
    """Store email credentials (app password is scrambled)."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    address = data.get('address', '').strip()
    app_password = data.get('app_password', '').strip()
    imap_server = data.get('imap_server', 'imap.gmail.com').strip()
    smtp_server = data.get('smtp_server', 'smtp.gmail.com').strip()

    if not address:
        raise HTTPException(status_code=400, detail="Email address is required")

    # If no new password provided, keep existing: for the server it was saved for
    if not app_password:
        existing = credentials.get_email_credentials()
        app_password = existing.get('app_password', '')
        if app_password and _another_server(existing, imap_server=imap_server, smtp_server=smtp_server):
            raise HTTPException(
                status_code=400,
                detail="The mail server changed, so the saved password was not carried over to it. "
                       "Enter the password for this server and save again.")

    if credentials.set_email_credentials(address, app_password, imap_server, smtp_server):
        return {"success": True}
    raise HTTPException(status_code=500, detail="Failed to save email credentials")


@router.delete("/api/webui/plugins/email/credentials")
async def clear_email_credentials(request: Request, _=Depends(require_login)):
    """Clear email credentials."""
    from core.credentials_manager import credentials
    if credentials.clear_email_credentials():
        _release_users_of('email', 'default')
        return {"success": True}
    raise HTTPException(status_code=500, detail="Failed to clear email credentials")


@router.post("/api/webui/plugins/email/test")
async def test_email_connection(request: Request, _=Depends(require_browser)):
    """Test IMAP connection with provided or stored credentials."""
    import imaplib
    import socket
    import ssl
    from core.credentials_manager import credentials

    data = await request.json() or {}
    address = data.get('address', '').strip()
    app_password = data.get('app_password', '').strip()
    imap_server = data.get('imap_server', '').strip()
    imap_port = data.get('imap_port', 0)

    # Fall back to stored credentials for missing fields
    if not address or not app_password:
        stored = credentials.get_email_credentials()
        if not app_password and stored.get('app_password') and \
                _another_server(stored, imap_server=imap_server, imap_port=imap_port):
            return {"success": False,
                    "error": "This is not the server the saved password belongs to. Enter the password to test it."}
        address = address or stored['address']
        app_password = app_password or stored['app_password']
        imap_server = imap_server or stored['imap_server']
        imap_port = imap_port or stored.get('imap_port', 993)

    if not address or not app_password:
        missing = []
        if not address: missing.append("email address")
        if not app_password: missing.append("password")
        return {"success": False, "error": f"Missing {' and '.join(missing)}"}

    if not imap_server:
        return {"success": False, "error": "IMAP server address is required"}
    imap_port = int(imap_port) or 993
    target = f"{imap_server}:{imap_port}"

    try:
        imap = imaplib.IMAP4_SSL(imap_server, imap_port, timeout=10)
        imap.login(address, app_password)
        _, data_resp = imap.select('INBOX', readonly=True)
        msg_count = int(data_resp[0])
        imap.logout()
        return {"success": True, "message_count": msg_count, "server": target}
    except imaplib.IMAP4.error as e:
        return {"success": False, "error": f"Login failed for {address} — check password", "detail": str(e), "server": target}
    except socket.timeout:
        return {"success": False, "error": f"Connection timed out to {target}", "detail": "Server didn't respond within 10s — check server address and port"}
    except ConnectionRefusedError:
        return {"success": False, "error": f"Connection refused by {target}", "detail": "Server rejected the connection — wrong port or server not running"}
    except socket.gaierror as e:
        return {"success": False, "error": f"DNS lookup failed for {imap_server}", "detail": "Hostname could not be resolved — check server address"}
    except ssl.SSLError as e:
        return {"success": False, "error": f"SSL error connecting to {target}", "detail": f"{e} — port may not support SSL/TLS"}
    except OSError as e:
        return {"success": False, "error": f"Network error connecting to {target}", "detail": str(e)}


# =============================================================================
# EMAIL ACCOUNTS (multi-account CRUD)
# =============================================================================

@router.get("/api/email/accounts")
async def list_email_accounts(request: Request, _=Depends(require_login)):
    """List all email accounts (no passwords)."""
    from core.credentials_manager import credentials
    return {"accounts": credentials.list_email_accounts()}


MAIL_PORTS = {'imap': 993, 'smtp': 465}


def _release_users_of(kind: str, name: str) -> None:
    """An account, wallet or calendar was deleted: every chat, persona and
    task that named it lets go (core/chat/scope_cleanup). Left pointing at
    the name, they were bound again to the NEXT account given that name: a
    chat that had mail access to the old "work" got the new one's, and one
    left on a deleted wallet's name would spend from its successor. kind:
    the scope's key in the registry ('email', 'bitcoin')."""
    try:
        from core.chat.function_manager import SCOPE_REGISTRY
        from core.chat.scope_cleanup import sweep_orphaned_scope_ref
        key = (SCOPE_REGISTRY.get(kind) or {}).get('setting') or f'{kind}_scope'
        sweep_orphaned_scope_ref(key, name)
    except Exception as e:
        logger.warning(f"[PLUGINS] {kind} '{name}' deleted, its users not released: {type(e).__name__}")


def _another_server(stored: dict, **given) -> bool:
    """Does this request name a mail server other than the one the stored
    password was saved for? given: imap_server, imap_port, smtp_server,
    smtp_port (a blank host is no server: nothing is sent to it).
    A stored password only ever goes to the server it was saved for: a form
    with the password left blank and a new host in it sent the account's
    password to that host (the plugin's own Test refused this; Save and
    core's Test did not)."""
    def host(v):
        return str(v or '').strip().lower().rstrip('.')

    def port(v, default):
        try:
            return int(v) or default
        except (TypeError, ValueError):
            return default
    for kind, default in MAIL_PORTS.items():
        new = host(given.get(f'{kind}_server'))
        if not new:
            continue
        if new != host(stored.get(f'{kind}_server')) or \
                port(given.get(f'{kind}_port'), default) != port(stored.get(f'{kind}_port'), default):
            return True
    return False


@router.put("/api/email/accounts/{scope}")
async def set_email_account(scope: str, request: Request, _=Depends(require_browser)):
    """Create or update an email account for a scope."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    address = data.get('address', '').strip()
    app_password = data.get('app_password', '').strip()
    imap_server = data.get('imap_server', '').strip()
    smtp_server = data.get('smtp_server', '').strip()
    imap_port = int(data.get('imap_port', 993))
    smtp_port = int(data.get('smtp_port', 465))

    if not address:
        raise HTTPException(status_code=400, detail="Email address is required")

    # Don't overwrite an OAuth account with password-based save
    existing = credentials.get_email_account(scope)
    if existing.get('auth_type') == 'oauth2':
        raise HTTPException(status_code=400, detail="This is an OAuth account managed by the O365 plugin. Disconnect it there first.")

    # If no new password provided, keep existing — but verify the existing
    # encrypted field actually decrypts. Pre-fix, _unscramble silently
    # returned '' on decrypt failure (e.g. salt file missing after backup
    # restore from another machine), and this branch then committed that
    # empty value back through the encrypt path → app_password permanently
    # gone. With the strict check, we refuse the save and ask the user to
    # re-enter the password. Day-ruiner scout 2026-05-07 #C.
    if not app_password:
        from core.credentials_manager import DecryptionError
        try:
            # `existing` was already unscrambled by get_email_account —
            # check the underlying stored value via a strict decrypt to
            # distinguish "user has no password set" from "decrypt failed".
            credentials.check_stored('email_accounts', scope, 'app_password')
        except DecryptionError:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Cannot read existing app password (encryption salt may have changed "
                    "after a backup restore). Re-enter the password to save."
                ),
            )
        app_password = existing.get('app_password', '')
        if app_password and _another_server(existing, imap_server=imap_server, imap_port=imap_port,
                                            smtp_server=smtp_server, smtp_port=smtp_port):
            raise HTTPException(
                status_code=400,
                detail="The mail server or port changed, so the saved password was not carried over to it. "
                       "Enter the password for this server and save again.")

    if credentials.set_email_account(scope, address, app_password, imap_server, smtp_server, imap_port, smtp_port):
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "email", "action": "saved", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=500, detail="Failed to save email account")


@router.delete("/api/email/accounts/{scope}")
async def delete_email_account(scope: str, request: Request, _=Depends(require_login)):
    """Delete an email account."""
    from core.credentials_manager import credentials
    if credentials.delete_email_account(scope):
        _release_users_of('email', scope)
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "email", "action": "deleted", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=404, detail=f"Email account '{scope}' not found")


@router.post("/api/email/accounts/{scope}/test")
async def test_email_account(scope: str, request: Request, _=Depends(require_browser)):
    """Test IMAP connection for a specific email account."""
    import imaplib
    import socket
    import ssl
    from core.credentials_manager import credentials

    data = await request.json() or {}
    address = data.get('address', '').strip()
    app_password = data.get('app_password', '').strip()
    imap_server = data.get('imap_server', '').strip()
    imap_port = data.get('imap_port', 0)

    # Fall back to stored credentials for missing fields
    if not address or not app_password:
        stored = credentials.get_email_account(scope)
        if not app_password and stored.get('app_password') and \
                _another_server(stored, imap_server=imap_server, imap_port=imap_port):
            # the stored password is never tried against a server it was not saved for
            return {"success": False,
                    "error": "This is not the server the saved password belongs to. Enter the password to test it."}
        address = address or stored['address']
        app_password = app_password or stored['app_password']
        imap_server = imap_server or stored['imap_server']
        imap_port = imap_port or stored.get('imap_port', 993)

    if not address or not app_password:
        missing = []
        if not address: missing.append("email address")
        if not app_password: missing.append("password")
        return {"success": False, "error": f"Missing {' and '.join(missing)}"}

    if not imap_server:
        return {"success": False, "error": "IMAP server address is required"}
    imap_port = int(imap_port) or 993
    target = f"{imap_server}:{imap_port}"

    try:
        imap = imaplib.IMAP4_SSL(imap_server, imap_port, timeout=10)
        imap.login(address, app_password)
        _, data_resp = imap.select('INBOX', readonly=True)
        msg_count = int(data_resp[0])
        imap.logout()
        return {"success": True, "message_count": msg_count, "server": target}
    except imaplib.IMAP4.error as e:
        return {"success": False, "error": f"Login failed for {address} — check password", "detail": str(e), "server": target}
    except socket.timeout:
        return {"success": False, "error": f"Connection timed out to {target}", "detail": "Server didn't respond within 10s — check server address and port"}
    except ConnectionRefusedError:
        return {"success": False, "error": f"Connection refused by {target}", "detail": "Server rejected the connection — wrong port or server not running"}
    except socket.gaierror as e:
        return {"success": False, "error": f"DNS lookup failed for {imap_server}", "detail": "Hostname could not be resolved — check server address"}
    except ssl.SSLError as e:
        return {"success": False, "error": f"SSL error connecting to {target}", "detail": f"{e} — port may not support SSL/TLS"}
    except OSError as e:
        return {"success": False, "error": f"Network error connecting to {target}", "detail": str(e)}


# =============================================================================
# BITCOIN WALLET ROUTES
# =============================================================================

@router.get("/api/bitcoin/wallets")
async def list_bitcoin_wallets(request: Request, _=Depends(require_login)):
    """List all bitcoin wallets (no private keys)."""
    from core.credentials_manager import credentials
    return {"wallets": credentials.list_bitcoin_wallets()}


@router.put("/api/bitcoin/wallets/{scope}")
async def set_bitcoin_wallet(scope: str, request: Request, _=Depends(require_browser)):
    """Make a bitcoin wallet for a scope, or rename one. A key already there is
    never replaced here: a replaced key is money gone for good, and this route
    cannot ask which key it is replacing. The Bitcoin plugin's own route can
    (/api/plugin/bitcoin/wallet/{scope}, core/plugins/bitcoin/wallets.py)."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    wif = str(data.get('wif') or '').strip()
    label = str(data.get('label') or '').strip()
    generate = data.get('generate', False)

    stored = credentials.get_bitcoin_wallet(scope).get('wif', '')
    # listed with no readable key: the key is in the file, this machine cannot decrypt it
    exists = bool(stored) or any(w.get('scope') == scope for w in credentials.list_bitcoin_wallets())

    if generate:
        if exists:
            raise HTTPException(status_code=409, detail=f"A wallet named '{scope}' already exists. "
                                                        "Generate never replaces a key.")
        try:
            from bit import Key
            wif = Key().to_wif()
        except ImportError:
            raise HTTPException(status_code=500, detail="bit library not installed")

    # If no new WIF provided, keep existing (label-only update)
    wif = wif or stored
    if not wif:
        raise HTTPException(status_code=400, detail="WIF key is required (or set generate=true)")

    try:
        from bit import Key
        address = Key(wif).address
    except ImportError:
        raise HTTPException(status_code=500, detail="bit library not installed")
    except Exception:
        # no detail: bit's error quotes what was typed, and that may be most of a real key
        raise HTTPException(status_code=400, detail="That is not a valid private key (WIF).")

    if exists and wif != stored:
        try:
            same = bool(stored) and Key(stored).address == address
        except Exception:
            same = False
        if not same:
            raise HTTPException(status_code=409, detail=f"The wallet '{scope}' already has a key, and this route "
                                                        "never replaces one. Replace it in Settings > Plugins > Bitcoin.")

    if credentials.set_bitcoin_wallet(scope, wif, label):
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "bitcoin", "action": "saved", "name": scope})
        return {"success": True, "address": address}
    raise HTTPException(status_code=500, detail="Failed to save bitcoin wallet")


@router.delete("/api/bitcoin/wallets/{scope}")
async def delete_bitcoin_wallet(scope: str, request: Request, _=Depends(require_browser)):
    """Delete a bitcoin wallet."""
    from core.credentials_manager import credentials
    if credentials.delete_bitcoin_wallet(scope):
        _release_users_of('bitcoin', scope)
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "bitcoin", "action": "deleted", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=404, detail=f"Bitcoin wallet '{scope}' not found")


@router.post("/api/bitcoin/wallets/{scope}/check")
async def check_bitcoin_wallet(scope: str, request: Request, _=Depends(require_login)):
    """Check balance for a bitcoin wallet."""
    from core.credentials_manager import credentials

    wallet = credentials.get_bitcoin_wallet(scope)
    if not wallet['wif']:
        return {"success": False, "error": "No wallet configured for this scope"}

    try:
        from bit import Key
        key = Key(wallet['wif'])
        balance_sat = key.get_balance()
        balance_btc = f"{int(balance_sat) / 1e8:.8f}"
        return {
            "success": True,
            "address": key.address,
            "balance_btc": balance_btc,
            "balance_sat": int(balance_sat),
        }
    except ImportError:
        return {"success": False, "error": "bit library not installed"}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.get("/api/bitcoin/wallets/{scope}/export")
async def export_bitcoin_wallet(scope: str, request: Request, _=Depends(require_browser)):
    """Export a bitcoin wallet (includes WIF for backup)."""
    from core.credentials_manager import credentials

    wallet = credentials.get_bitcoin_wallet(scope)
    if not wallet['wif']:
        raise HTTPException(status_code=404, detail=f"No wallet for scope '{scope}'")

    try:
        from bit import Key
        address = Key(wallet['wif']).address
    except Exception:
        address = ''

    return {
        "scope": scope,
        "label": wallet['label'],
        "wif": wallet['wif'],
        "address": address,
    }


# =============================================================================
# GOOGLE CALENDAR ACCOUNT ROUTES
# =============================================================================

@router.get("/api/gcal/accounts")
async def list_gcal_accounts(request: Request, _=Depends(require_login)):
    """List all Google Calendar accounts (no secrets).
    Auto-migrates from legacy plugin_state + plugin_settings if needed."""
    from core.credentials_manager import credentials
    accounts = credentials.list_gcal_accounts()

    # One-time migration: if no accounts but old plugin_state/settings exist, migrate
    if not accounts:
        try:
            from core.plugin_loader import plugin_loader
            import json
            from pathlib import Path
            ps = plugin_loader.get_plugin_settings('google-calendar') or {}
            state_path = paths.user('plugin_state', 'google-calendar.json')
            state = json.loads(state_path.read_text(encoding='utf-8')) if state_path.exists() else {}

            client_id = ps.get('GCAL_CLIENT_ID', '').strip()
            client_secret = ps.get('GCAL_CLIENT_SECRET', '').strip()
            if client_id:
                credentials.set_gcal_account(
                    'default', client_id, client_secret,
                    ps.get('GCAL_CALENDAR_ID', 'primary').strip() or 'primary',
                    state.get('refresh_token', ''), 'default'
                )
                # Carry over cached access token
                if state.get('access_token'):
                    credentials.update_gcal_tokens(
                        'default', state.get('refresh_token', ''),
                        state['access_token'], state.get('expires_at', 0)
                    )
                accounts = credentials.list_gcal_accounts()
                logger.info("[GCAL] Migrated legacy settings to credentials manager")
        except Exception as e:
            logger.debug(f"[GCAL] Migration check: {e}")

    return {"accounts": accounts}


@router.put("/api/gcal/accounts/{scope}")
async def set_gcal_account(scope: str, request: Request, _=Depends(require_login)):
    """Create or update a Google Calendar account for a scope."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    client_id = data.get('client_id', '').strip()
    client_secret = data.get('client_secret', '').strip()
    calendar_id = data.get('calendar_id', 'primary').strip()
    label = data.get('label', '').strip()

    # If no new secret provided, keep existing — but strict-decrypt the
    # existing stored value to confirm we have a real value, not '' from
    # a swallowed decryption failure. Without this, a salt-file mismatch
    # (e.g. backup restore from another machine) would silently empty the
    # client_secret on a routine edit. Day-ruiner scout 2026-05-07 #C.
    from core.credentials_manager import DecryptionError
    if not client_secret:
        try:
            credentials.check_stored('gcal_accounts', scope, 'client_secret')
        except DecryptionError:
            raise HTTPException(
                status_code=500,
                detail=(
                    "Cannot read existing client_secret (encryption salt may have "
                    "changed after a backup restore). Re-enter the secret to save."
                ),
            )
        existing = credentials.get_gcal_account(scope)
        client_secret = existing.get('client_secret', '')

    # Empty client_id is legal since easy connect (2026-07-30): a credential-
    # less row is "use the relay" intent — the Connect button's easy path
    # creates the relay account at claim time.

    # Preserve existing refresh token if present — strict-decrypt to detect
    # the same wipe scenario as above. Refresh tokens are EVEN more painful
    # to lose because Google only issues one per `prompt=consent` flow.
    try:
        credentials.check_stored('gcal_accounts', scope, 'refresh_token')
    except DecryptionError:
        raise HTTPException(
            status_code=500,
            detail=(
                "Cannot read existing refresh_token (encryption salt may have "
                "changed). Disconnect this account from the gcal plugin and "
                "re-authorize via OAuth to recover."
            ),
        )
    existing = credentials.get_gcal_account(scope)
    refresh_token = existing.get('refresh_token', '')
    # Preserve easy-connect (relay) accounts across routine edits (e.g. the
    # user changing calendar_id) — otherwise the default would silently
    # demote them to 'byo' and refreshes would break. Entering a client_id
    # IS an explicit switch to byo.
    auth_mode = 'byo' if client_id else existing.get('auth_mode', 'byo')
    relay_url = '' if client_id else existing.get('relay_url', '')

    if credentials.set_gcal_account(scope, client_id, client_secret, calendar_id, refresh_token, label,
                                    auth_mode=auth_mode, relay_url=relay_url):
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "gcal", "action": "saved", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=500, detail="Failed to save gcal account")


@router.delete("/api/gcal/accounts/{scope}")
async def delete_gcal_account(scope: str, request: Request, _=Depends(require_login)):
    """Delete a Google Calendar account."""
    from core.credentials_manager import credentials
    if credentials.delete_gcal_account(scope):
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "gcal", "action": "deleted", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=404, detail=f"Google Calendar account '{scope}' not found")


# =============================================================================
# GITHUB ACCOUNT ROUTES
# =============================================================================

@router.get("/api/github/accounts")
async def list_github_accounts(request: Request, _=Depends(require_login)):
    """List all GitHub accounts (no PATs)."""
    from core.credentials_manager import credentials
    return {"accounts": credentials.list_github_accounts()}


@router.put("/api/github/accounts/{scope}")
async def set_github_account(scope: str, request: Request, _=Depends(require_login)):
    """Create or update a GitHub account for a scope.
    If pat is empty in the payload, the existing stored PAT is preserved
    (so editing the label doesn't require re-pasting the token)."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    username = data.get('username', '').strip()
    pat = data.get('pat', '').strip()
    label = data.get('label', '').strip()

    if not username:
        raise HTTPException(status_code=400, detail="Username is required")

    # On first creation, a PAT is required. On edit, blank means "keep existing."
    existing = credentials.get_github_account(scope)
    if not pat and not existing.get('pat'):
        raise HTTPException(status_code=400, detail="Personal access token is required")

    if credentials.set_github_account(scope, username, pat, label):
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "github", "action": "saved", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=500, detail="Failed to save github account")


@router.delete("/api/github/accounts/{scope}")
async def delete_github_account(scope: str, request: Request, _=Depends(require_login)):
    """Delete a GitHub account."""
    from core.credentials_manager import credentials
    if credentials.delete_github_account(scope):
        _release_users_of('github', scope)
        from core.event_bus import publish, Events
        publish(Events.SCOPE_CHANGED, {"kind": "github", "action": "deleted", "name": scope})
        return {"success": True}
    raise HTTPException(status_code=404, detail=f"GitHub account '{scope}' not found")


# =============================================================================
# SSH PLUGIN ROUTES
# =============================================================================

@router.get("/api/webui/plugins/ssh/servers")
async def get_ssh_servers(request: Request, _=Depends(require_browser)):
    """Get configured SSH servers."""
    from core.credentials_manager import credentials
    return {"servers": credentials.get_ssh_servers()}


@router.put("/api/webui/plugins/ssh/servers")
async def set_ssh_servers(request: Request, _=Depends(require_browser)):
    """Replace the SSH servers list."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    servers = data.get('servers', [])
    # Validate each server has required fields, and that none of them would
    # be read by ssh as an option instead of a place (core/ssh_target.py).
    from core import ssh_target
    for s in servers:
        if not isinstance(s, dict) or not s.get('name') or not s.get('host') or not s.get('user'):
            raise HTTPException(status_code=400, detail="Each server needs name, host, and user")
        bad = ssh_target.problem(s.get('user'), s.get('host'), s.get('port', 22))
        if bad:
            raise HTTPException(status_code=400, detail=f"{s.get('name')}: {bad}")
    if credentials.set_ssh_servers(servers):
        return {"success": True, "count": len(servers)}
    raise HTTPException(status_code=500, detail="Failed to save SSH servers")


@router.post("/api/webui/plugins/ssh/test")
async def test_ssh_connection(request: Request, _=Depends(require_browser)):
    """Test SSH connection to a server."""
    import subprocess
    from pathlib import Path

    data = await request.json() or {}
    host = str(data.get('host') or '').strip()
    user = str(data.get('user') or '').strip()
    port = str(data.get('port') or 22).strip()
    key_path = str(data.get('key_path') or '').strip()

    if not host or not user:
        return {"success": False, "error": "Host and user required"}
    from core import ssh_target
    bad = ssh_target.problem(user, host, port)
    if bad:
        return {"success": False, "error": bad}

    ssh_cmd = [
        'ssh',
        '-o', 'StrictHostKeyChecking=accept-new',
        '-o', 'ConnectTimeout=5',
        '-o', 'BatchMode=yes',
        '-p', port,
    ]
    if key_path:
        ssh_cmd.extend(['-i', str(Path(key_path).expanduser())])
    ssh_cmd.extend(['--', f'{user}@{host}', 'echo ok'])     # `--`: nothing after it is an option

    try:
        result = subprocess.run(
            ssh_cmd, capture_output=True, text=True, timeout=10,
            encoding='utf-8', errors='replace',
        )
        if result.returncode == 0:
            return {"success": True}
        return {"success": False, "error": result.stderr.strip() or f"Exit code {result.returncode}"}
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Connection timed out"}
    except FileNotFoundError:
        return {"success": False, "error": "SSH client not found"}
    except Exception as e:
        return {"success": False, "error": str(e)}


# =============================================================================
# PLUGIN ROUTE DISPATCHER
# =============================================================================

def _check_plugin_bearer(plugin_name: str, request: Request) -> bool:
    """Check if request Authorization header has a valid bearer token registered
    by the plugin. Plugins register bearer tokens by writing to
    `user/plugin_state/{plugin_name}_mcp_key.json` with shape `{"key": "..."}`.
    Used by MCP endpoints where the caller is a tool (e.g. Claude Code) with
    its own credentials rather than a browser session. Returns False if no
    token file, or if header doesn't match."""
    import json
    import secrets
    from pathlib import Path
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return False
    token = auth[len('Bearer '):].strip()
    if not token:
        return False
    key_file = paths.user('plugin_state', f'{plugin_name}_mcp_key.json')
    if not key_file.exists():
        return False
    try:
        expected = json.loads(key_file.read_text(encoding='utf-8')).get('key', '')
    except Exception:
        return False
    if not expected:
        return False
    return secrets.compare_digest(token, expected)


SOCKETS_PER_PLUGIN = 8     # open WebSockets one plugin may hold at once


@router.websocket("/ws/plugin/{plugin_name}/{path:path}")
async def plugin_socket(websocket: WebSocket, plugin_name: str, path: str):
    """A plugin's own WebSocket (manifest `capabilities.sockets`). Core does the
    door the way /ws/conversation does - session cookie + Origin == Host, no
    bearer - then hands the accepted socket to `await handler(websocket,
    settings)`. The handler runs as its own task so unloading the plugin can
    cancel it (plugin_loader._unregister_sockets). Close codes: 4401 not
    logged in, 4404 no such socket, 4429 the plugin's sockets are full,
    4410 the plugin went away mid-socket.

    A socket the plugin marked "door": "device" is opened by a paired device
    instead: no session, a proof made with that device's key, checked before
    anything is read from the caller (core/devices/door.py). Its handler also
    gets `device=<id>`. Every refusal there is the same 4401, and its reason
    carries this machine's clock so an honest device can correct its own.
    While such a socket is open its device is looked at again every few
    seconds: switched off, removed or given a new key, the socket closes 4401."""
    from core.auth import require_login_ws
    from core.plugin_loader import plugin_loader

    extra, chosen, proven = {}, None, None
    came_by = plugin_loader.get_socket_door(plugin_name, path)
    if came_by == 'device':
        from core.auth import get_client_ip
        from core.devices import door
        offered = websocket.scope.get('subprotocols') or []
        chosen = door.NAME if door.NAME in offered else None
        proven = await asyncio.to_thread(door.prove, plugin_name, path, offered, get_client_ip(websocket))
        if not proven:
            await websocket.accept(subprotocol=chosen)
            await websocket.close(code=4401, reason=f"t={int(time.time())}")
            return
        extra['device'] = proven[0]
        arrived(websocket, acting.device_owner(proven[0]), 'device')
    elif not await require_login_ws(websocket):
        return                                           # closed 4401 inside
    handler, door_now = plugin_loader.get_socket(plugin_name, path)
    await websocket.accept(subprotocol=chosen)
    if handler is None or door_now != came_by:           # gone, or the plugin reloaded with another door mid-handshake
        await websocket.close(code=4404)
        return
    loop = asyncio.get_running_loop()
    task = loop.create_task(handler(websocket, settings=plugin_loader.get_plugin_settings(plugin_name), **extra))
    if not plugin_loader.socket_opened(plugin_name, task, loop, SOCKETS_PER_PLUGIN):
        task.cancel()
        await websocket.close(code=4429)
        return
    code = 1000
    unpaired = []

    async def still_paired():                            # an open device socket ends with its device's welcome
        while await asyncio.to_thread(door.still, plugin_name, *proven):
            await asyncio.sleep(door.RECHECK)
        unpaired.append(True)
        task.cancel()
    watch = loop.create_task(still_paired()) if proven else None
    try:
        await task
    except asyncio.CancelledError:
        if not task.cancelled():
            raise                                        # the server itself is stopping
        code = 4401 if unpaired else 4410
    except WebSocketDisconnect:
        pass
    except Exception as e:
        logger.warning(f"[PLUGINS] {plugin_name} socket '{path}' failed: {e!r}")
        code = 1011
    finally:
        plugin_loader.socket_closed(plugin_name, task)
        if watch:
            watch.cancel()
        if not task.done():
            task.cancel()
    try:
        await websocket.close(code=code)
    except Exception:
        pass                                             # already closed by the peer or the handler


@router.api_route("/api/plugin/{plugin_name}/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def plugin_route_dispatch(plugin_name: str, path: str, request: Request):
    """Dispatch requests to plugin-registered HTTP routes.

    Auth: session by default (require_login). A plugin may ALSO accept bearer
    tokens by dropping a key file at `user/plugin_state/{plugin}_mcp_key.json`.
    If the `Authorization: Bearer ...` header matches the plugin's registered
    key, session login is bypassed. Tools without a bearer fall through to
    session auth as before. Plugins cannot weaken session CSRF; they can
    only add an additional bearer-token auth path."""
    from core.plugin_loader import plugin_loader
    from core.auth import check_endpoint_rate
    import hashlib

    # Bearer-token bypass for plugins that registered a key file. Falls
    # through to require_login if no bearer or bearer invalid.
    bearer_ok = _check_plugin_bearer(plugin_name, request)
    if bearer_ok:
        arrived(request, acting.token_owner(), 'plugin-key')     # the plugin's own key: no token record behind it
    else:
        await require_login(request)

    # Rate limit: 30 requests per 60s. For bearer-authenticated requests,
    # identify by hash of the bearer token instead of IP — otherwise every
    # MCP client on localhost collapses into one bucket (initialize +
    # tools/list + first tools/call burns 3 of the 30 at session start).
    # Scout finding #13 — 2026-04-20.
    identity = None
    if bearer_ok:
        auth = request.headers.get('Authorization', '')
        token = auth[len('Bearer '):].strip() if auth.startswith('Bearer ') else ''
        if token:
            identity = f"bearer:{hashlib.sha256(token.encode()).hexdigest()[:16]}"
    result = plugin_loader.get_route_handler(plugin_name, request.method, path)
    if not result:
        raise HTTPException(status_code=404, detail="Route not found")

    handler, path_params, opts = result
    if opts.get('browser') and token_caller(request):      # an API token, or the plugin's own bearer key
        raise HTTPException(status_code=403, detail="This needs a signed-in browser, not an API token.")
    token_may_plugin(request, plugin_name, opts.get('class'))       # 403 when this route's class is not ticked for the key

    # Verb-split rate limits — read-only GETs get more headroom for live
    # polling UIs (Trinity pane viewer, Status dashboard, etc.) while
    # state-changing verbs stay tight at 30/min. Originally a single bucket
    # at 30 caught Trinity's pane-poll burst plus session-list polling and
    # showed "rate limited — backing off" mid-watch. 2026-04-30.
    # A route declared `media: true` is a file door for a <video>, <audio>
    # or <img>: a seeking player fires Range requests in bursts and a
    # thumbnail grid is one GET per tile, so its GETs are not metered (core's
    # own file lanes never were). Its other verbs stay metered. 2026-10-10.
    # `live`: a viewer's feed or its status poll, unmetered for GET the same way.
    if not ((opts.get('media') or opts.get('live')) and request.method == 'GET'):
        max_calls = 60 if request.method == 'GET' else 30
        check_endpoint_rate(request, f"plugin_route:{plugin_name}:{request.method}",
                            max_calls=max_calls, identity=identity)

    # Parse request body for POST/PUT/DELETE (skip for multipart — handler
    # reads form directly). DELETE included 2026-07-19: confirm tokens ride
    # DELETE bodies (scope-api.js sends {confirm:'DELETE'}) and were being
    # silently dropped here — handlers could never check them.
    body = {}
    content_type = request.headers.get("content-type", "")
    if request.method in ("POST", "PUT", "DELETE") and "multipart" not in content_type:
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            # A JSON list/string/number body would 500 every handler's
            # body.get() — normalize to empty dict (fixer-scout, 2026-07-19).
            body = {}

    # Build handler kwargs: path params + body + settings + credentials + query params + request
    settings = plugin_loader.get_plugin_settings(plugin_name)
    credentials = plugin_loader.get_credentials()
    query_params = dict(request.query_params)
    kwargs = {**path_params, "body": body, "settings": settings, "credentials": credentials, "query": query_params, "request": request}

    # Call handler (may be sync — run in threadpool)
    import asyncio
    if asyncio.iscoroutinefunction(handler):
        response_data = await handler(**kwargs)
    else:
        response_data = await asyncio.to_thread(handler, **kwargs)

    if isinstance(response_data, Response):
        return response_data
    # Tuple convention — handler returns (body_dict, status_code). Without
    # this unpack, FastAPI serialized as a JSON array with HTTP 200; every
    # plugin route returning (error_dict, 4xx) silently looked like success
    # to the frontend. 2026-05-13.
    if (isinstance(response_data, tuple) and len(response_data) == 2
            and isinstance(response_data[1], int)):
        body, status_code = response_data
        return JSONResponse(content=body, status_code=status_code)
    return response_data
