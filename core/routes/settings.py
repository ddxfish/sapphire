# core/routes/settings.py - System status, settings, credentials, privacy, LLM provider routes
import asyncio
import json
import threading
import os
import re
import logging
from pathlib import Path

from fastapi import APIRouter, Request, Depends, HTTPException

import config
from core.http_words import server_error
from core.auth import require_login, require_browser, token_caller
from core.api_fastapi import get_system, _apply_chat_settings, json_object
from core.event_bus import publish, Events
from core import prompts

# The LLM provider maps are read-modify-written whole by every provider
# route (PUT field, add, delete, reorder). Two overlapping PUTs — the UI
# fires one per field change — deep-copied the same map and the second
# write silently reverted the first (scouts S15/F10, 2026-09-20). The lock
# lives with the registry: core writers (core/launcher_llm.py) share it.
from core.chat.llm_providers import PROVIDER_MAP_LOCK as _PROVIDER_MAP_LOCK
from core.fs_utils import replace_with_retry
from core import paths

logger = logging.getLogger(__name__)

router = APIRouter()

PROJECT_ROOT = Path(__file__).parent.parent.parent


# =============================================================================
# SYSTEM STATUS ROUTES
# =============================================================================

@router.get("/api/system/status")
async def get_system_status(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get system status."""
    try:
        # the brain the open chat's next turn builds (core/brain.py): the page is shown that
        from core import brain
        _built = brain.open_brain(system.llm_chat)
        _prompt = brain.prompt_shown(_built)
        prompt_state = _prompt["components"]
        toolset_info = brain.tools_shown(system.llm_chat.function_manager, _built)
        function_names = toolset_info["enabled_functions"]
        has_cloud_tools = toolset_info["has_network_tools"]

        chat_settings = system.llm_chat.session_manager.get_chat_settings()
        spice_enabled = chat_settings.get('spice_enabled', True)
        from core.chat import turn_spice
        _spice = turn_spice.shown(system.llm_chat.session_manager.get_active_chat_name(), chat_settings)
        current_spice, next_spice = _spice['spice'], _spice['next']
        is_assembled = _prompt["mode"] == 'assembled'

        return {
            "prompt": prompt_state,
            "prompt_name": _prompt["name"],
            "prompt_char_count": _prompt["char_count"],
            "functions": function_names,
            "toolset": toolset_info,
            "tts_enabled": config.TTS_ENABLED,
            "has_cloud_tools": has_cloud_tools,
            "spice": {"current": current_spice, "next": next_spice, "enabled": spice_enabled, "available": is_assembled}
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail="Failed to get system status")


@router.get("/api/system/prompt")
async def get_system_prompt(request: Request, prompt_name: str = None, _=Depends(require_login), system=Depends(get_system)):
    """Get system prompt."""
    if prompt_name:
        # the person's own screen reads the vault (core/prompt_vault.py)
        from core import prompt_vault
        with prompt_vault.reading(prompt_vault.person_reads(request)):
            # an API token: not the person's worn outfit, not a private chat's costume
            prompt_data = prompts.for_token(prompt_name) if token_caller(request) else prompts.get_prompt(prompt_name)
        if not prompt_data:
            raise HTTPException(status_code=404, detail=f"Prompt '{prompt_name}' not found.")
        content = prompt_data.get('content') if isinstance(prompt_data, dict) else str(prompt_data)
        return {"prompt": content, "source": f"storage: {prompt_name}"}
    else:
        # The open chat's prompt as its next turn builds it, rendered for THAT
        # chat's reader (an ordinary chat never shows vault text, whoever asks).
        # It was the raw process-wide prompt cache, with no reader check at all.
        prompt_template = system.llm_chat.get_system_prompt_template()
        return {"prompt": prompt_template, "source": "active_memory_template"}


# POST /api/system/prompt (raw transient prompt setter) removed 2026-08-09:
# no frontend or tool caller; it bypassed preset tracking, and in assembled
# mode the next spice rotation silently clobbered the injected text anyway.
# Use /api/prompts (save + activate) instead.


# =============================================================================
# SETTINGS ROUTES
# =============================================================================

_SENSITIVE_SUFFIXES = ('_API_KEY', '_SECRET', '_PASSWORD', '_TOKEN')
_SENSITIVE_KEYS = {'SAPPHIRE_ROUTER_URL', 'SAPPHIRE_ROUTER_TENANT_ID'}

@router.get("/api/settings")
async def get_all_settings(request: Request, _=Depends(require_login)):
    """Get all current settings."""
    from core.settings_manager import settings
    try:
        all_settings = settings.get_all_settings()
        # Mask sensitive values — frontend only needs to know if they're set
        held_back = _TOKEN_NEVER_READS if token_caller(request) else ()
        for key in all_settings:
            if all_settings[key] and (
                any(key.upper().endswith(s) for s in _SENSITIVE_SUFFIXES)
                or key in _SENSITIVE_KEYS or key in held_back
            ):
                all_settings[key] = '••••••••'
        user_overrides = settings.get_user_overrides()
        # Defaults define the canonical type per key — frontend uses them
        # for save-time type coercion. Without this, parseValue would fall
        # back to the currently-stored value's type, which gets corrupted
        # by any bug that writes a wrong type. 2026-05-16.
        defaults = settings.get_defaults()
        # Same masking as settings — never expose stored secrets even via defaults
        for key in list(defaults.keys()):
            if defaults.get(key) and (
                any(key.upper().endswith(s) for s in _SENSITIVE_SUFFIXES)
                or key in _SENSITIVE_KEYS
            ):
                defaults[key] = '••••••••'
        return {
            "settings": all_settings,
            "defaults": defaults,
            "user_overrides": list(user_overrides.keys()),
            "count": len(all_settings),
            "managed": settings.is_managed(),
            "docker": settings.is_docker(),
            "unrestricted": settings.is_unrestricted(),
        }
    except Exception as e:
        raise server_error("load settings", e)


def _writable():
    """Every settings write refuses while user/settings.json is unreadable
    (hunt 21, Krem 4a): it used to "save" in memory and lose it at restart.
    Reset (the fix) stays open."""
    from core.settings_manager import settings
    if getattr(settings, 'corrupt_error', None):
        raise HTTPException(status_code=409, detail=settings.corrupt_error)


def _key_saved(ok):
    """A key that did not reach the disk says so. The setters keep it in
    memory and return False (an unreadable credentials file refuses every
    save); three routes dropped that and answered "saved" - the key worked
    all session and was gone at the next boot (scout hunt 2026-11-13)."""
    if not ok:
        from core.credentials_manager import credentials
        raise HTTPException(status_code=409, detail=getattr(credentials, 'corrupt_error', None)
                            or "The key could not be saved to disk (see the log).")


def _keys_writable():
    """Refuse BEFORE a key is put in memory while the credentials file is unreadable."""
    from core.credentials_manager import credentials
    if getattr(credentials, 'corrupt_error', None):
        raise HTTPException(status_code=409, detail=credentials.corrupt_error)


@router.post("/api/settings/reload")
async def reload_settings(request: Request, _=Depends(require_login)):
    """Reload settings from disk."""
    from core.settings_manager import settings
    settings.reload()
    return {"status": "success", "message": "Settings reloaded"}


@router.post("/api/settings/reset")
async def reset_settings(request: Request, _=Depends(require_browser)):
    """Reset all settings to defaults and re-init providers."""
    from core.settings_manager import settings
    if settings.reset_to_defaults():
        # Re-init providers so runtime matches the reset config
        try:
            system = get_system()
            await asyncio.to_thread(system.toggle_wakeword, False)
            await asyncio.to_thread(system.switch_tts_provider, 'none')
            await asyncio.to_thread(system.switch_stt_provider, 'none')
            await asyncio.to_thread(system.switch_embedding_provider, 'none')
        except Exception as e:
            logger.warning(f"Provider re-init after reset: {e}")
        return {"status": "success", "message": "All settings reset to defaults"}
    else:
        raise HTTPException(status_code=500, detail="Failed to reset settings")


@router.get("/api/settings/tiers")
async def get_tiers(request: Request, _=Depends(require_login)):
    """Get tier classification for all settings."""
    from core.settings_manager import settings
    all_settings = settings.get_all_settings()
    tiers = {'hot': [], 'component': [], 'restart': []}
    for key in all_settings.keys():
        tier = settings.validate_tier(key)
        tiers[tier].append(key)
    return {"tiers": tiers, "counts": {k: len(v) for k, v in tiers.items()}}


# Settings whose VALUE can hold a secret the suffix rule above cannot see, so an
# API token reads a mask in their place (a browser reads them, its pages edit
# them): a provider record's `extra_headers` (a gateway's auth header), and a
# speech server given as a pairing string, which carries its key after `#key=`.
# A token cannot write any of them either (browser_only), so the mask is never
# sent back as a value.
_TOKEN_NEVER_READS = frozenset({'LLM_PROVIDERS', 'LLM_CUSTOM_PROVIDERS', 'TTS_PRIMARY_SERVER', 'TTS_FALLBACK_SERVER'})
_BROWSER_ONLY = None
_KNOWN = frozenset()          # every setting key there is (the homes list), read with the one above


def _refuse_token(request, keys):
    """Some settings are changed from a signed-in browser only: a value that
    lets code run, opens a door, decides what backups exist or lowers a privacy
    guard (the list is `browser_only` in core/settings_homes.json). A token
    could set every backup's keep-count to 1 and rotate the old ones away, or
    switch unsigned plugins on, with one request each (bug hunt 2026-12-02)."""
    global _BROWSER_ONLY, _KNOWN
    if not token_caller(request):
        return
    if _BROWSER_ONLY is None:
        import json as _json
        from pathlib import Path as _Path
        try:
            _homes = _json.loads((_Path(__file__).parent.parent / 'settings_homes.json').read_text(encoding='utf-8'))
            _KNOWN = frozenset(_homes['homes'])
            _BROWSER_ONLY = frozenset(_homes['browser_only'])
        except Exception as e:
            logger.error(f"the browser-only settings list could not be read, so tokens change NO setting: {e}")
            raise HTTPException(status_code=403, detail="Settings can't be changed with an API token right now.")
    closed = sorted(_BROWSER_ONLY & set(keys))
    if closed:
        raise HTTPException(status_code=403, detail=(
            f"These settings can be changed from a signed-in browser only, not with an API token: {', '.join(closed)}"))
    # And only real settings. These doors save ANY key name: `BASE_DIR`, which is
    # no setting, decided at the next boot where backups go and what they hold
    # (v3 rung 4 hunt). A browser keeps that freedom; a token does not.
    unknown = sorted(k for k in keys if k not in _KNOWN)
    if unknown:
        raise HTTPException(status_code=403, detail=(
            f"An API token can change settings Sapphire knows, and these are not among them: {', '.join(unknown[:8])}"))


def _refuse_shape(settings, items):
    """An object under a key the file does not keep whole, or a section's name
    used as a key: refused for every caller. Saved, either one is taken apart
    into settings at the next load, so `{"anything": {"ALLOW_UNSIGNED_PLUGINS":
    true}}` set a closed setting past _refuse_token, which reads key names
    (bug hunt 2026-12-03)."""
    for key, value in items.items():
        why = settings.wrong_shape(key, value)
        if why:
            raise HTTPException(status_code=400, detail=f"{why}.")


@router.put("/api/settings/batch")
async def update_settings_batch(request: Request, _=Depends(require_login)):
    """Update multiple settings at once."""
    _writable()
    from core.settings_manager import settings
    data = await request.json()
    if not data or 'settings' not in data:
        raise HTTPException(status_code=400, detail="Missing 'settings'")
    settings_dict = data['settings']
    if not isinstance(settings_dict, dict):
        raise HTTPException(status_code=400, detail="'settings' is an object of key: value")
    _refuse_token(request, settings_dict)
    if data.get('wake_providers') is True and token_caller(request):
        # the flag makes a provider pick install its packages and switch its plugin on:
        # the same act as the install and toggle routes, which no token reaches
        raise HTTPException(status_code=403, detail="`wake_providers` installs packages and turns a plugin on: "
                                                    "that is done from a signed-in browser only, not with an API token.")
    _refuse_shape(settings, settings_dict)
    persist = data.get('persist', True)
    # Skip masked values sent back by frontend (don't overwrite real secrets with dots)
    settings_dict = {k: v for k, v in settings_dict.items() if v != '••••••••'}
    # Filter out locked keys in managed mode
    if settings.is_managed():
        locked = [k for k in settings_dict if settings.is_locked(k)]
        if locked:
            logger.warning(f"[MANAGED] Batch: filtered locked keys: {locked}")
        settings_dict = {k: v for k, v in settings_dict.items() if not settings.is_locked(k)}
    # Server-side gate for EMBEDDING_PROVIDER swap. The JS shows a count-of-affected
    # confirmation dialog, but that gate is client-side only — a direct curl, a stale
    # browser tab, or a toolmaker-generated plugin could silently swap the provider
    # and leave N memories/knowledge rows invisible to search. Require explicit
    # `confirm_embedding_swap: true` when the swap would invalidate vectors.
    # Scout finding #3 — 2026-04-20.
    # One gate for both doors — the single-key PUT below shares it (M-C9).
    # A wake word model listens at its own threshold (its sidecar in the library, core/wakeword/
    # library.py): a switch from the dropdown takes it along, as the Wakeword Maker's Install does.
    # A threshold the person set in the same save wins. 2026-10-19.
    if 'WAKEWORD_MODEL' in settings_dict and 'WAKEWORD_THRESHOLD' not in settings_dict \
            and str(settings_dict['WAKEWORD_MODEL'] or '') != str(getattr(config, 'WAKEWORD_MODEL', '') or ''):   # a change of model, not a re-save
        try:
            from core.wakeword import library
            own = library.threshold_of(str(settings_dict['WAKEWORD_MODEL'] or ''), 'onnx')
        except Exception as e:
            logger.warning(f"the wake word's own threshold could not be read: {e}")
            own = None
        if own is not None:
            settings_dict['WAKEWORD_THRESHOLD'] = own
    if 'EMBEDDING_PROVIDER' in settings_dict:
        await _guard_embedding_swap(settings, settings_dict['EMBEDDING_PROVIDER'],
                                    bool(data.get('confirm_embedding_swap')))
    results = []
    persisted_keys = {}  # Collect keys for single disk write
    # Provider switches are JOBS (core/provider_switch.py, 2026-10-22): the request
    # returns at once, each switch runs in a thread under a notification row, the
    # provider key lands in config only when the switch succeeded, and
    # settings_changed fires on finish. STT_ENABLED / TTS_ENABLED are the legacy
    # toggles: the same job, by provider key (and skipped when the provider key is
    # in the same save). Both wake word keys in one save: the toggle's cold start
    # reads WAKEWORD_MODEL from config, so the model lands as a plain key here and
    # the toggle job does the rest.
    from core import provider_switch
    # A key already switching to something else refuses the whole save, before a
    # plain key is written (hunt 2026-11-15: the name saved, then "Save failed").
    try:
        provider_switch.check([it for it in (provider_switch.item_for(k, v) for k, v in settings_dict.items()) if it])
    except provider_switch.SwitchInProgress as e:
        raise HTTPException(status_code=409, detail=str(e))
    switch_items, switch_key_of = [], {}
    service_keys_saved = set()
    plain_wakeword_model = 'WAKE_WORD_ENABLED' in settings_dict and 'WAKEWORD_MODEL' in settings_dict
    for key, value in settings_dict.items():
        try:
            # Route service API keys to credentials, not settings.json (one
            # funnel with the single-key PUT — broadsword H11).
            if _store_service_key(key, value):
                results.append({"key": key, "status": "success", "tier": "hot"})
                service_keys_saved.add(key)
                continue
            tier = settings.validate_tier(key)
            if (key == 'STT_ENABLED' and 'STT_PROVIDER' in settings_dict) or \
                    (key == 'TTS_ENABLED' and 'TTS_PROVIDER' in settings_dict):
                results.append({"key": key, "status": "skipped", "tier": tier})
                continue
            item = None if (key == 'WAKEWORD_MODEL' and plain_wakeword_model) else provider_switch.item_for(key, value)
            if item:
                switch_items.append(item)
                switch_key_of[key] = item[0]
                results.append({"key": key, "status": "started", "tier": tier})
                continue
            settings.set(key, value, persist=False)
            if persist:
                persisted_keys[key] = value
            results.append({"key": key, "status": "success", "tier": tier})
            if key == 'ALLOW_UNSIGNED_PLUGINS' and not value:
                try:
                    from core.plugin_loader import plugin_loader
                    disabled = plugin_loader.enforce_unsigned_policy()
                    if disabled:
                        logger.info(f"Unsigned policy enforced, disabled: {disabled}")
                except Exception as e:
                    logger.warning(f"Failed to enforce unsigned policy: {e}")
            # origin lets the writing tab skip its own SSE echo (event-bus
            # self-skip, same as CHAT_SETTINGS_CHANGED) -- without it a
            # favorites drag repainted the strip it had just reordered
            # (S2 #4). The switch jobs publish their own, unstamped, on finish.
            publish(Events.SETTINGS_CHANGED, {"key": key, "value": value, "tier": tier,
                                              "origin": request.headers.get('X-Session-ID')})
        except Exception as e:
            results.append({"key": key, "status": "error", "error": str(e)})
    # SOCKS session cache: the single-key PUT clears it, but this batch route
    # -- the one the Settings page actually uses -- never did, so enabling
    # SOCKS showed green while every web tool kept the cached direct session
    # (traffic exited the real IP) until restart. Found independently by two
    # scouts (negspace N2, 2026-08-31).
    if any(k in settings_dict for k in ('SOCKS_ENABLED', 'SOCKS_HOST', 'SOCKS_PORT', 'SOCKS_TIMEOUT', 'SOCKS_ROUTE_LLM', 'SOCKS_REMOTE_DNS', 'SOCKS_NO_PROXY_EXTRA')):
        from core.socks_proxy import clear_session_cache
        clear_session_cache()
    # Persist the plain keys in ONE disk write, before the switch jobs start: an
    # API key or a model size saved alongside its provider must be in config when
    # the provider's init reads it.
    if persist and persisted_keys:
        settings.persist(persisted_keys)
    _decision_key_saved(service_keys_saved)
    jobs = {}
    if switch_items:
        try:
            # wake_providers: the setup wizard's Easy step, whose page named what gets
            # installed and turned on (core/provider_switch.py, the header)
            jobs = provider_switch.start(switch_items, persist=persist, wake=data.get('wake_providers') is True)
        except provider_switch.SwitchInProgress as e:
            raise HTTPException(status_code=409, detail=str(e))
        for r in results:
            if r.get("status") == "started":
                r["job"] = jobs.get(switch_key_of.get(r["key"]))
    # Vault idle-timeout hot-apply: re-arm the running timer with the new
    # value (a SHRUNK timeout would otherwise apply up to one old-timeout
    # late). No-op while locked or with no vault.
    if 'VAULT_IDLE_MINUTES' in settings_dict:
        try:
            from core import prompt_vault
            prompt_vault.rearm()
        except Exception:
            pass
    return {"status": "success", "results": results, "jobs": jobs}


@router.get("/api/settings/help")
async def get_settings_help(request: Request, _=Depends(require_login)):
    """Get help text for settings."""
    help_path = Path(__file__).parent.parent / "settings_help.json"
    try:
        with open(help_path, encoding='utf-8') as f:
            return {"help": json.load(f)}
    except Exception:
        return {"help": {}}


@router.get("/api/settings/help/{key}")
async def get_setting_help(key: str, request: Request, _=Depends(require_login)):
    """Get help for a specific setting."""
    help_path = Path(__file__).parent.parent / "settings_help.json"
    try:
        with open(help_path, encoding='utf-8') as f:
            all_help = json.load(f)
    except Exception:
        raise HTTPException(status_code=500, detail="Could not load help data")
    help_text = all_help.get(key)
    if not help_text:
        raise HTTPException(status_code=404, detail=f"No help for '{key}'")
    return {"key": key, "help": help_text}


@router.get("/api/settings/tool-settings")
async def get_tool_settings(request: Request, _=Depends(require_login)):
    """Get settings declared by tool modules, grouped by tool name."""
    from core.settings_manager import settings as sm
    return sm.get_tool_settings_meta()


@router.get("/api/settings/chat-defaults")
async def get_chat_defaults(request: Request, _=Depends(require_login)):
    """Get chat defaults."""
    defaults_path = paths.user("settings", "chat_defaults.json")
    if defaults_path.exists():
        with open(defaults_path, 'r', encoding='utf-8') as f:
            return json.load(f)
    return {}


@router.put("/api/settings/chat-defaults")
async def save_chat_defaults(request: Request, _=Depends(require_login)):
    """Save chat defaults."""
    _writable()
    from core.chat.request_keys import from_a_request
    data = from_a_request(await request.json())      # every new chat is born from this file: no key only code writes
    defaults_path = paths.user("settings", "chat_defaults.json")
    defaults_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = defaults_path.with_suffix('.tmp')
    with open(tmp_path, 'w', encoding='utf-8') as f:
        json.dump(data, f, indent=2)
    replace_with_retry(tmp_path, defaults_path)
    return {"status": "success"}


@router.delete("/api/settings/chat-defaults")
async def reset_chat_defaults(request: Request, _=Depends(require_browser)):
    """Reset chat defaults."""
    _writable()
    defaults_path = paths.user("settings", "chat_defaults.json")
    if defaults_path.exists():
        defaults_path.unlink()
    return {"status": "success"}


@router.get("/api/settings/wakeword-models")
async def get_wakeword_models(request: Request, _=Depends(require_login)):
    """Get available wakeword models.

    Delegates to core.wakeword.get_available_models() so the dropdown
    matches what the detector can actually load: OpenWakeWord builtins
    (alexa, hey_mycroft, hey_jarvis, hey_rhasspy, timer, weather) +
    Sapphire-bundled core models + user .onnx/.tflite drops in
    user/wakeword/models/. The earlier hand-rolled scan missed all
    builtins and used the wrong user directory name. 2026-04-27.
    """
    try:
        from core.wakeword import get_available_models
        return get_available_models()
    except Exception as e:
        logger.warning(f"get_wakeword_models fell back: {e}")
        return {"all": ['alexa', 'hey_mycroft', 'hey_jarvis', 'hey_rhasspy', 'timer', 'weather']}


# Parameterized settings routes MUST come after specific ones (FastAPI matches in registration order)
@router.get("/api/settings/{key}")
async def get_setting(key: str, request: Request, _=Depends(require_login)):
    """Get a specific setting."""
    from core.settings_manager import settings
    value = settings.get(key)
    if value is None:
        raise HTTPException(status_code=404, detail=f"Setting '{key}' not found")
    if value and (any(key.upper().endswith(s) for s in _SENSITIVE_SUFFIXES) or key in _SENSITIVE_KEYS
                  or (key in _TOKEN_NEVER_READS and token_caller(request))):
        value = '••••••••'
    tier = settings.validate_tier(key)
    is_user_override = key in settings.get_user_overrides()
    return {"key": key, "value": value, "tier": tier, "user_override": is_user_override}


# Service API keys live in the credentials manager, never settings.json
# (SettingsManager.save blanks them on disk). ONE funnel for the batch route
# AND the single-key PUT — the setup wizard saves through the PUT, which had
# no branch: "✓ Saved", worked for the session, gone after restart, never in
# credentials (broadsword H11).
_SERVICE_CRED_MAP = {
    'STT_FIREWORKS_API_KEY': 'stt_fireworks',
    'TTS_ELEVENLABS_API_KEY': 'tts_elevenlabs',
    'EMBEDDING_API_KEY': 'embedding',
    'DECISION_API_KEY': 'decision',
}


def _store_service_key(key, value) -> bool:
    """True when `key` is a service API key and was stored in credentials."""
    if key in _SERVICE_CRED_MAP and value and isinstance(value, str) and value.strip():
        from core.credentials_manager import credentials
        _keys_writable()
        _key_saved(credentials.set_service_api_key(_SERVICE_CRED_MAP[key], value.strip()))
        return True
    return False


def _decision_key_saved(keys):
    """The Decisions tab's key was saved (one of `keys`): it is tied to the
    server the tab points at once the whole save has landed, and is sent there
    only (core/decisions/wire.py). After the save, not at the key: the address
    can be in the same save, behind it."""
    if 'DECISION_API_KEY' in keys:
        from core.decisions import wire
        wire.key_saved()


async def _guard_embedding_swap(settings, new_provider, confirmed: bool):
    """Server-side gate for an EMBEDDING_PROVIDER swap. The JS shows a
    count-of-affected confirmation dialog, but that gate is client-side only —
    a direct curl, a stale browser tab, or a toolmaker-generated plugin could
    silently swap the provider and leave N memories/knowledge rows invisible
    to search. Require explicit `confirm_embedding_swap: true` when the swap
    would invalidate vectors. Scout finding #3 — 2026-04-20. Shared by the
    batch route and the single-key PUT (broadsword M-C9: the PUT was the hole
    the comment above describes)."""
    current_provider = settings.get('EMBEDDING_PROVIDER')
    if not new_provider or new_provider == current_provider or confirmed:
        return
    try:
        from core.embeddings import integrity_report
        # to_thread — see /api/embedding/integrity for rationale
        # (scout #14). Same 6-select blocking scan.
        report = await asyncio.to_thread(integrity_report)
        tables = report.get('tables', {}) or {}
        def _count(t):
            return (t.get('matching_active') or 0) + (t.get('legacy_unstamped') or 0)
        affected = sum(_count(t) for t in tables.values() if isinstance(t, dict))
        uncounted = [t for t, v in tables.items() if isinstance(v, dict) and v.get('error')]
        if affected > 0 or uncounted:
            raise HTTPException(
                status_code=409,
                detail={
                    "error": "embedding_swap_requires_confirmation",
                    "affected_vectors": affected,
                    "message": (
                        f"Swapping EMBEDDING_PROVIDER would make {affected} stored "
                        "vectors invisible to semantic search until re-embedded"
                        + (f" (and {', '.join(uncounted)} could not be counted)" if uncounted else "")
                        + ". Resubmit with `confirm_embedding_swap: true` to proceed."
                    ),
                },
            )
    except HTTPException:
        raise
    except Exception as e:
        # 2026-04-22 fix C — fail CLOSED, not open. Pre-fix, a transient
        # integrity_report failure (DB busy >10s during re-embed/VACUUM/
        # heavy-search) caused the gate to silently pass, proceeding with
        # a destructive swap the user would have refused if the warning
        # had rendered. The only cases where that's acceptable are ones
        # the caller explicitly opts into via `confirm_embedding_swap`.
        logger.error(f"Embedding swap gate: integrity check failed: {e}")
        raise HTTPException(
            status_code=503,
            detail={
                "error": "embedding_swap_gate_unavailable",
                "reason": str(e),
                "message": (
                    "Cannot verify swap safety — integrity check failed "
                    "(DB may be busy with re-embed, VACUUM, or heavy "
                    "search). Wait for the busy operation to finish, or "
                    "resubmit with `confirm_embedding_swap: true` to "
                    "bypass the gate if you accept the risk of "
                    "invalidating stored vectors."
                ),
            },
        )


@router.put("/api/settings/{key}")
async def update_setting(key: str, request: Request, _=Depends(require_login)):
    """Update a setting."""
    _writable()
    _refuse_token(request, [key])
    from core.settings_manager import settings
    from core.socks_proxy import clear_session_cache
    if settings.is_locked(key):
        raise HTTPException(status_code=403, detail=f"Setting '{key}' is locked in managed mode")
    data = await request.json()
    if data is None or 'value' not in data:
        raise HTTPException(status_code=400, detail="Missing 'value'")
    value = data['value']
    _refuse_shape(settings, {key: value})
    # Don't overwrite real secrets with masked placeholder
    if value == '••••••••':
        return {"status": "success", "key": key, "value": value, "tier": settings.validate_tier(key), "persisted": False}
    # Same two rules the batch route applies (H11 / M-C9): service keys go
    # to credentials, an embedding swap must be confirmed.
    if _store_service_key(key, value):
        _decision_key_saved({key})
        return {"status": "success", "key": key, "value": '••••••••', "tier": "hot", "persisted": True}
    if key == 'EMBEDDING_PROVIDER':
        await _guard_embedding_swap(settings, value, bool(data.get('confirm_embedding_swap')))
    persist = data.get('persist', True)
    tier = settings.validate_tier(key)
    # A provider switch (STT/TTS/EMBEDDING_PROVIDER, the wake word keys, and the
    # legacy STT_/TTS_ENABLED toggles) is a JOB with a notification row
    # (core/provider_switch.py, 2026-10-22): this returns at once, the provider
    # key lands in config only when the switch succeeded, settings_changed fires
    # on finish. The old `?async=true` lane (persist first, fire and forget, no
    # failure report) is gone with it.
    from core import provider_switch
    item = provider_switch.item_for(key, value)
    if item:
        try:
            jobs = provider_switch.start([item], persist=persist)
        except provider_switch.SwitchInProgress as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"status": "started", "key": key, "value": value, "tier": tier,
                "persisted": False, "job": jobs.get(item[0])}
    settings.set(key, value, persist=persist)
    if key in {'SOCKS_ENABLED', 'SOCKS_HOST', 'SOCKS_PORT', 'SOCKS_TIMEOUT', 'SOCKS_ROUTE_LLM', 'SOCKS_REMOTE_DNS', 'SOCKS_NO_PROXY_EXTRA'}:
        clear_session_cache()
    publish(Events.SETTINGS_CHANGED, {"key": key, "value": value, "tier": tier})
    return {"status": "success", "key": key, "value": value, "tier": tier, "persisted": persist}


@router.delete("/api/settings/{key}")
async def delete_setting(key: str, request: Request, _=Depends(require_login)):
    """Remove user override for a setting."""
    _writable()
    _refuse_token(request, [key])
    from core.settings_manager import settings
    if settings.is_locked(key):
        raise HTTPException(status_code=403, detail=f"Setting '{key}' is locked in managed mode")
    _refuse_shape(settings, {key: None})
    if settings.remove_user_override(key):
        default_value = settings.get(key)
        return {"status": "success", "key": key, "reverted_to": default_value}
    else:
        raise HTTPException(status_code=404, detail=f"No user override exists for '{key}'")


# =============================================================================
# CREDENTIALS ROUTES
# =============================================================================

@router.get("/api/credentials")
async def get_credentials(request: Request, _=Depends(require_login)):
    """Get credentials status (not actual values)."""
    from core.credentials_manager import credentials
    return credentials.get_masked_summary()


@router.post("/api/credentials/download")
async def download_credentials(request: Request, _=Depends(require_browser)):
    """Every key and password, readable, as ONE file for the person to keep
    (core/keys_export.py; v3 rung 4-9i): no backup holds them, and the store
    opens on no other computer. A signed-in browser is not enough: the login
    password is typed again, behind the limiter the password change uses, so
    a tab left open does not hand out every account. POST: neither secret may
    ride in an address. Body {"password", "passphrase"}; with a passphrase
    the file is sealed with it. Nothing is written to disk, and no upload
    reads the file back."""
    from fastapi.responses import Response
    from core.auth import check_endpoint_rate, get_client_ip, LOGIN_PASSWORD_TRIES
    from core.setup import get_password_hash, verify_password
    from core import keys_export
    # ONE bucket for every guess at the login password, whoever makes it and
    # through which door (LOGIN_PASSWORD_TRIES): a bucket per session was
    # emptied by asking for a new session.
    check_endpoint_rate(request, 'password', max_calls=5, window=60, identity=LOGIN_PASSWORD_TRIES)
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    password, passphrase = data.get('password'), data.get('passphrase', '')
    passphrase = '' if passphrase is None else passphrase
    if not isinstance(password, str) or not isinstance(passphrase, str):
        raise HTTPException(status_code=400, detail="password and passphrase must be text")
    if passphrase and len(passphrase) < keys_export.MIN_PASSPHRASE:
        raise HTTPException(status_code=400, detail=f"A passphrase needs {keys_export.MIN_PASSPHRASE} characters or more: "
                                                    "a short one can be guessed by whoever holds the file.")
    stored = get_password_hash()
    if not stored:
        raise HTTPException(status_code=409, detail="No password is set — run setup first")
    if not verify_password(password, stored):
        logger.warning(f"Keys download refused: login password wrong (from {get_client_ip(request)})")
        raise HTTPException(status_code=403, detail="Login password is incorrect")

    def _make():
        try:
            sched = getattr(get_system(), 'continuity_scheduler', None)
            names = {t.get('id'): t.get('name') for t in sched.list_tasks()} if sched else {}
        except Exception:
            names = {}                          # the secrets are listed by task id then
        doc, summary = keys_export.build(names)
        return keys_export.as_file(doc, passphrase) + (summary,)
    try:
        blob, filename, summary = await asyncio.to_thread(_make)
    except Exception as e:
        # the kind only: an error's words here could carry a value
        logger.error(f"Keys download failed ({type(e).__name__})")
        raise HTTPException(status_code=500, detail="The keys file could not be made. Nothing was downloaded.")
    logger.warning(f"Keys and passwords were downloaded ({'sealed' if passphrase else 'NOT sealed'}; "
                   f"{summary['values']} entries, {summary['unreadable']} unreadable) from {get_client_ip(request)}")
    if passphrase:
        # the opener beside the backups is the one the page points at: bring it up to date now, not at the next backup
        try:
            from core.backup import backup_manager
            await asyncio.to_thread(backup_manager.ensure_openers)
        except Exception:
            pass
    return Response(content=blob, media_type='application/octet-stream', headers={
        'Content-Disposition': f'attachment; filename="{filename}"',
        'Cache-Control': 'no-store',
        'X-Keys-Unreadable': str(summary['unreadable']),
        'X-Keys-Problems': str(summary['problems']),
    })


@router.put("/api/credentials/llm/{provider}")
async def set_llm_credential(provider: str, request: Request, _=Depends(require_browser)):
    """Set LLM API key for a provider."""
    from core.credentials_manager import credentials
    data = await request.json()
    api_key = data.get('api_key', '')
    if credentials.set_llm_api_key(provider, api_key):
        return {"status": "success", "provider": provider}
    else:
        raise HTTPException(status_code=500, detail="Failed to save credential")


@router.delete("/api/credentials/llm/{provider}")
async def delete_llm_credential(provider: str, request: Request, _=Depends(require_browser)):
    """Delete LLM API key for a provider."""
    from core.credentials_manager import credentials
    if credentials.clear_llm_api_key(provider):
        return {"status": "success", "provider": provider}
    else:
        raise HTTPException(status_code=404, detail="Credential not found")


@router.get("/api/credentials/socks")
async def get_socks_credential(request: Request, _=Depends(require_login)):
    """Get SOCKS credentials (masked)."""
    from core.credentials_manager import credentials
    return {"has_credentials": credentials.has_socks_credentials()}


@router.put("/api/credentials/socks")
async def set_socks_credential(request: Request, _=Depends(require_browser)):
    """Set SOCKS credentials."""
    from core.credentials_manager import credentials
    data = await request.json()
    username = data.get('username', '')
    password = data.get('password', '')
    if credentials.set_socks_credentials(username, password):
        from core.socks_proxy import clear_session_cache
        clear_session_cache()  # old creds are baked into the cached proxy URL (N2)
        return {"status": "success"}
    else:
        raise HTTPException(status_code=500, detail="Failed to save credentials")


@router.delete("/api/credentials/socks")
async def delete_socks_credential(request: Request, _=Depends(require_browser)):
    """Delete SOCKS credentials."""
    from core.credentials_manager import credentials
    if credentials.clear_socks_credentials():
        from core.socks_proxy import clear_session_cache
        clear_session_cache()  # (N2)
        return {"status": "success"}
    else:
        raise HTTPException(status_code=500, detail="Failed to delete credentials")


@router.post("/api/credentials/socks/test")
async def test_socks_connection(request: Request, _=Depends(require_browser)):
    """Test SOCKS proxy connection."""
    if not config.SOCKS_ENABLED:
        return {"status": "error", "error": "SOCKS proxy is disabled"}

    def _test_socks():
        from core.socks_proxy import get_session, SocksAuthError, clear_session_cache
        import requests as req
        clear_session_cache()
        try:
            session = get_session()
            resp = session.get('https://icanhazip.com', timeout=8)
            if resp.ok:
                return {"status": "success", "message": f"Connected via {resp.text.strip()}"}
            return {"status": "error", "error": f"HTTP {resp.status_code}"}
        except SocksAuthError as e:
            return {"status": "error", "error": str(e)}
        except req.exceptions.Timeout:
            return {"status": "error", "error": "Connection timed out"}
        except Exception as e:
            return {"status": "error", "error": f"{type(e).__name__}: {e}"}

    return await asyncio.to_thread(_test_socks)


@router.get("/api/socks/status")
async def get_socks_status(request: Request, _=Depends(require_login)):
    """Trust-strip truth for Settings > Network: what the proxy env actually
    covers right now (SOCKS-for-all, 2026-08-31)."""
    from core.socks_proxy import proxy_status
    return proxy_status()


# =============================================================================
# LLM PROVIDER ROUTES
# =============================================================================

@router.get("/api/llm/providers")
async def get_llm_providers(request: Request, _=Depends(require_login)):
    """Get all providers (core + custom) with metadata."""
    from core.chat.llm_providers import provider_registry, PROVIDER_METADATA
    providers_list = provider_registry.get_all_providers()
    metadata = {k: {
                    'model_options': v.get('model_options'),
                    'is_local': v.get('is_local', False),
                    'required_fields': v.get('required_fields', []),
                    'default_timeout': v.get('default_timeout', 10.0),
                    'supports_reasoning': v.get('supports_reasoning', False),
                    'api_key_env': v.get('api_key_env', ''),
                }
                for k, v in PROVIDER_METADATA.items()}
    return {"providers": providers_list, "metadata": metadata}


def _another_llm_server(provider_key, given_url, typed_key=None) -> str:
    """'' when a saved key may go where this request points. Else the words:
    the request names another server than the one this provider's key was
    saved for, and brings no key of its own. A stored key only ever goes to
    the address it was saved for (as a mail password does, routes/plugins.py
    `_another_server`): a base URL edited or tested with the key field left
    alone sent the provider's saved key to the new address."""
    from urllib.parse import urlsplit
    from core.credentials_manager import credentials

    def server(url):
        url = str(url or '').strip()
        if not url:
            return None
        parts = urlsplit(url if '://' in url else '//' + url)
        try:
            port = parts.port
        except ValueError:
            port = None
        return ((parts.hostname or '').lower().rstrip('.'), port or (80 if parts.scheme == 'http' else 443))
    new = server(given_url)
    if new is None or (isinstance(typed_key, str) and typed_key.strip()):
        return ''
    stored = {**dict(getattr(config, 'LLM_PROVIDERS', {}) or {}), **dict(getattr(config, 'LLM_CUSTOM_PROVIDERS', {}) or {})}
    was = server((stored.get(provider_key) or {}).get('base_url'))
    if new == was or not credentials.get_llm_api_key(provider_key):
        return ''
    return (f"This provider's saved key was saved for {was[0] if was else 'its own address'}, and this is "
            f"{new[0]}. Enter the key for the new address too: a saved key is only sent where it was saved for.")


@router.put("/api/llm/providers/{provider_key}")
async def update_llm_provider(provider_key: str, request: Request, _=Depends(require_browser)):
    """Update LLM provider settings (core or custom)."""
    _writable()
    from core.settings_manager import settings
    from core.chat.llm_providers import provider_registry
    data = await json_object(request)

    # Route API keys to credentials manager
    api_key = data.pop('api_key', None)
    if api_key is not None and not isinstance(api_key, str):
        raise HTTPException(status_code=400, detail="api_key must be text.")
    why = _another_llm_server(provider_key, data.get('base_url'), api_key)
    if why:
        raise HTTPException(status_code=400, detail=why)
    if api_key is not None and api_key.strip():
        from core.credentials_manager import credentials
        _keys_writable()
        _key_saved(credentials.set_llm_api_key(provider_key, api_key.strip()))

    # Determine if core or custom — one lock around each read-modify-write
    with _PROVIDER_MAP_LOCK:
        if provider_registry.is_core_provider(provider_key):
            providers = settings.get('LLM_PROVIDERS', {})
            if provider_key not in providers:
                raise HTTPException(status_code=404, detail=f"Provider '{provider_key}' not found")
            providers[provider_key].update(data)
            for prov in providers.values():
                prov.pop('api_key', None)
            settings.set('LLM_PROVIDERS', providers, persist=True)
        else:
            custom = settings.get('LLM_CUSTOM_PROVIDERS', {})
            if provider_key not in custom:
                raise HTTPException(status_code=404, detail=f"Provider '{provider_key}' not found")
            custom[provider_key].update(data)
            for prov in custom.values():
                prov.pop('api_key', None)
            settings.set('LLM_CUSTOM_PROVIDERS', custom, persist=True)

    # An edited provider (new port, new model) is judged fresh, not on a
    # verdict or a found model from before the edit.
    from core.chat.llm_providers.resolve import clear_health_cache
    from core.chat.llm_providers import openai_compat
    clear_health_cache(provider_key)
    openai_compat._FOUND_MODEL.clear()
    publish(Events.SETTINGS_CHANGED, {"key": "LLM_PROVIDERS", "value": provider_key})
    return {"status": "success", "provider": provider_key}


@router.get("/api/llm/generation-params")
async def llm_generation_params(provider: str = '', model: str = '', _=Depends(require_login)):
    """What a provider card's blank Temperature / Max Tokens / Top P inherit
    for this model: the backend resolver itself (instance params left out),
    so the card's placeholders never re-derive the layering in JS."""
    from core.chat.llm_providers import provider_registry
    gen = provider_registry.get_generation_params(provider, model, {provider: {}})
    return {k: gen.get(k) for k in ('temperature', 'top_p', 'max_tokens')}


@router.put("/api/llm/fallback-order")
async def update_fallback_order(request: Request, _=Depends(require_login)):
    """Update LLM fallback order."""
    _writable()
    from core.settings_manager import settings
    data = await request.json()
    sent = data.get('order', [])
    if not isinstance(sent, list) or not all(isinstance(k, str) for k in sent):
        raise HTTPException(status_code=400, detail="order must be a list of provider keys")
    with _PROVIDER_MAP_LOCK:
        from core.chat.llm_providers import merge_order
        order = merge_order(sent, settings.get('LLM_FALLBACK_ORDER', []) or [],
                            {**settings.get('LLM_PROVIDERS', {}), **settings.get('LLM_CUSTOM_PROVIDERS', {})})
        settings.set('LLM_FALLBACK_ORDER', order, persist=True)
    return {"status": "success", "order": order}



def _probe_budget_note(probe_ok: bool, probe_s: float, configured: float) -> str:
    """Truth strip for Test Connection: Auto and pinned chats decide on
    health_check() with the provider's own timeout, not on the floored
    completion the route runs. Say so when the two disagree."""
    if not probe_ok:
        return (" — but the health probe FAILED (refused key, wrong URL or no /models): "
                "Auto will skip this provider; pin it per chat or fix it")
    if configured and probe_s > configured:
        return (f" — but the health probe took {probe_s:.1f}s and this provider's timeout is "
                f"{configured:g}s: Auto will skip it; raise Health timeout on the card")
    return ""


@router.post("/api/llm/test/{provider_key}")
async def test_llm_provider(provider_key: str, request: Request, _=Depends(require_browser)):
    """Test LLM provider connection via health_check()."""
    from core.chat.llm_providers import get_provider_by_key
    try:
        providers_config = {**dict(getattr(config, 'LLM_PROVIDERS', {})), **dict(getattr(config, 'LLM_CUSTOM_PROVIDERS', {}))}
        if provider_key not in providers_config:
            return {"status": "error", "error": f"Unknown provider: {provider_key}"}

        was_enabled = bool(providers_config[provider_key].get('enabled'))
        test_config = dict(providers_config[provider_key])
        test_config['enabled'] = True

        try:
            body = await request.json()
        except Exception:
            body = {}
        why = _another_llm_server(provider_key, body.get('base_url'), body.get('api_key'))
        if why:
            return {"status": "error", "error": why}
        for field in ('api_key', 'base_url', 'model'):
            if body.get(field):
                # A typed key must beat the stored one (get_api_key priority) —
                # ride the explicit override slot, never the persisted field.
                test_config['api_key_override' if field == 'api_key' else field] = body[field]

        # Probe budget: is_local providers default to a 0.3s health timeout —
        # right for boot fallback scans, wrong for a human-clicked Test against
        # a LAN box with a big model loaded (models.list can take seconds while
        # completions work fine). Floor it at 5s for the test only. 2026-08-06.
        try:
            configured_timeout = float(test_config.get('timeout') or 0)
        except (TypeError, ValueError):
            configured_timeout = 0.0
        test_config['timeout'] = max(configured_timeout, 5.0)

        providers_config[provider_key] = test_config

        def _test_provider():
            # Bounded request timeout — a button press shouldn't hang for the
            # full 240s reply budget on a dead-but-accepting endpoint.
            _t = float(getattr(config, 'LLM_REQUEST_TIMEOUT', 30) or 30)
            provider = get_provider_by_key(provider_key, providers_config, min(30.0, _t))
            if not provider:
                return {"status": "error", "error": f"Could not create provider '{provider_key}' — check API key and settings"}

            health = provider.test_connection()
            disabled_note = "" if was_enabled else " — note: provider is DISABLED in settings, enable it before use"

            # The REAL path (Auto / pinned) gates on health_check() with the
            # card's own timeout, not on this floored completion — measure the
            # probe so Test can't say OK while Auto silently skips (S4/F9, 2026-09-20).
            import time as _time
            _t0 = _time.monotonic()
            try:
                probe_ok = bool(provider.health_check())
            except Exception:
                probe_ok = False
            budget_note = _probe_budget_note(probe_ok, _time.monotonic() - _t0, configured_timeout)

            # Real-path probe: replies never call models.list — they call
            # chat_completion with the reply-path generation params. Test what
            # a reply actually does whenever a model is known; the health probe
            # alone passed boxes that couldn't complete and failed boxes that
            # could (0.3s models.list vs working completions). 2026-08-06.
            model = str(test_config.get('model') or getattr(provider, 'model', '') or '').strip()
            if not model and probe_ok and getattr(provider, 'ensure_model', None) and provider.ensure_model():
                model = provider.model           # what a reply would send: the model its server names
            if model:
                try:
                    from core.chat.llm_providers import get_generation_params
                    gen = get_generation_params(provider_key, model, providers_config)
                    gen['model'] = model
                    provider.chat_completion(
                        [{"role": "user", "content": "Reply with the single word: OK"}],
                        generation_params=gen)
                    return {"status": "success", "response": f"Completion OK ({model}){budget_note}{disabled_note}"}
                except Exception as e:
                    return {"status": "error", "error": f"Completion failed — this is the call replies use: {str(e)[:160]}"}

            if health.get('ok'):
                return {"status": "success", "response": f"Endpoint reachable (no model set — completion untested){disabled_note}"}
            return {"status": "error", "error": health.get("error", "Connection failed")}

        return await asyncio.to_thread(_test_provider)
    except Exception as e:
        logger.error(f"LLM provider test failed for '{provider_key}': {e}")
        return {"status": "error", "error": "Provider test failed — check API key and endpoint configuration"}


# A prompt that reliably provokes reasoning on models that support it — the point
# is to give the model every excuse to think, so a lack of thinking is meaningful.
_THINKING_PROBE = ("Reason through this step by step using your thinking, then give a "
                   "one-line final answer: is 91 a prime number?")


def _clean_llm_error(e) -> str:
    """Pull the useful message out of an LLM/HTTP error (esp. OpenAI-client 400s)."""
    body = getattr(e, 'body', None)
    if isinstance(body, dict):
        inner = body.get('error') if isinstance(body.get('error'), dict) else body
        msg = (inner or {}).get('message')
        if msg:
            return str(msg)[:250]
    return str(e)[:250]


def _analyze_thinking(resp) -> dict:
    """Split an LLMResponse into reasoning vs prose and measure both.
    Reasoning shows up either as a separate `thinking` field (reasoning_content)
    or as inline <think>...</think> tags in the content."""
    content = resp.content or ''
    reasoning = (getattr(resp, 'thinking', None) or '').strip()
    prose = content
    from core import think
    answer, inline = think.split(content)
    if inline:
        reasoning = reasoning or inline
        prose = answer
    usage = getattr(resp, 'usage', None) or {}
    return {
        'had_reasoning': bool(reasoning),
        'reasoning_chars': len(reasoning),
        'prose_chars': len(prose.strip()),
        'completion_tokens': usage.get('completion_tokens'),
    }


@router.post("/api/llm/test-thinking/{provider_key}")
async def test_llm_thinking(provider_key: str, request: Request, _=Depends(require_browser)):
    """Provoke reasoning, then check whether 'disable thinking' actually suppresses it.

    Runs a baseline (no suppression) and — if suppression is configured — the
    configured suppression, and compares. The baseline is what makes the verdict
    honest: it distinguishes 'the switch worked' from 'the model just didn't think'.
    """
    from core.chat.llm_providers import get_provider_by_key
    try:
        providers_config = {**dict(getattr(config, 'LLM_PROVIDERS', {})),
                            **dict(getattr(config, 'LLM_CUSTOM_PROVIDERS', {}))}
        if provider_key not in providers_config:
            return {"status": "error", "error": f"Unknown provider: {provider_key}"}

        try:
            body = await request.json()
        except Exception:
            body = {}

        why = _another_llm_server(provider_key, body.get('base_url'), body.get('api_key'))
        if why:
            return {"status": "error", "error": why}
        base = dict(providers_config[provider_key])
        base['enabled'] = True
        for field in ('api_key', 'base_url', 'model', 'extra_body'):
            if body.get(field) is not None:
                base['api_key_override' if field == 'api_key' else field] = body[field]
        if 'disable_thinking' in body:
            base['disable_thinking'] = bool(body['disable_thinking'])

        suppress_active = bool(base.get('disable_thinking') or base.get('disable_thinking_qwen')
                               or base.get('extra_body'))
        timeout = getattr(config, 'LLM_REQUEST_TIMEOUT', 30)
        probe = [{"role": "user", "content": _THINKING_PROBE}]

        def _run(cfg):
            pc = dict(providers_config)
            pc[provider_key] = cfg
            provider = get_provider_by_key(provider_key, pc, timeout)
            if not provider:
                return {"error": "Could not create provider — check credentials and settings"}
            try:
                resp = provider.chat_completion(probe, generation_params={"max_tokens": 512, "temperature": 0.6})
            except Exception as e:
                return {"error": _clean_llm_error(e)}
            return {"result": _analyze_thinking(resp)}

        def _work():
            b = _run({**base, 'disable_thinking': False,
                      'disable_thinking_qwen': False, 'extra_body': ''})
            if 'error' in b:
                return {"status": "error", "error": f"Baseline call failed: {b['error']}"}
            baseline = b['result']
            if suppress_active:
                d = _run(dict(base))
                if 'error' in d:
                    # The suppression config itself was rejected — this is the useful signal.
                    return {"status": "error", "baseline": baseline,
                            "error": f"Your suppression config was rejected: {d['error']}"}
                disabled = d['result']
            else:
                disabled = baseline

            if not suppress_active:
                verdict = (f"Disable thinking is OFF — the model reasoned ({baseline['reasoning_chars']} chars). "
                           f"Turn it on and re-test." if baseline['had_reasoning']
                           else "Disable thinking is OFF, and the model didn't reason on this prompt.")
                ok = None
            elif not baseline['had_reasoning']:
                verdict = ("Inconclusive — the model didn't reason even unsuppressed "
                           "(it may not support thinking, or chose not to).")
                ok = None
            elif not disabled['had_reasoning']:
                verdict = f"✓ Works — reasoning {baseline['reasoning_chars']} → 0 chars when disabled."
                ok = True
            else:
                verdict = (f"⚠ Not suppressed — still {disabled['reasoning_chars']} chars of reasoning. "
                           f"Try the Extra body escape hatch.")
                ok = False

            return {"status": "success", "ok": ok, "suppress_active": suppress_active,
                    "baseline": baseline, "disabled": disabled, "verdict": verdict}

        return await asyncio.to_thread(_work)
    except Exception as e:
        logger.error(f"LLM thinking test failed for '{provider_key}': {e}")
        return {"status": "error", "error": "Thinking test failed — check the model and connection"}


@router.post("/api/llm/custom-providers")
async def add_custom_provider(request: Request, _=Depends(require_browser)):
    """Create a new custom provider instance."""
    _writable()
    from core.settings_manager import settings
    from core.chat.llm_providers import provider_registry
    data = await request.json()

    name = data.get('name', '').strip()
    if not name:
        raise HTTPException(status_code=400, detail="Provider name required")

    # Sanitize name
    name = "".join(c for c in name if c.isalnum() or c in "-_").lower()
    if not name:
        raise HTTPException(status_code=400, detail="Invalid provider name")

    # Check reserved / duplicate
    if provider_registry.is_core_provider(name):
        raise HTTPException(status_code=400, detail=f"Name '{name}' is reserved for a core provider")

    custom = settings.get('LLM_CUSTOM_PROVIDERS', {})
    if name in custom:
        raise HTTPException(status_code=400, detail=f"Provider '{name}' already exists")

    # Validate BEFORE storing the API key — the old order persisted the key
    # first, so a 400 on template/base_url left an orphaned credential entry.
    template = provider_registry.normalize_template(data.get('template', 'openai'))
    if template not in provider_registry._classes:
        raise HTTPException(status_code=400, detail=f"Unknown provider template '{template}'")
    base_url = (data.get('base_url') or '').strip()
    if not base_url and 'base_url' in provider_registry.template_required_fields(template):
        raise HTTPException(status_code=400, detail="A base URL is required for a custom provider")

    # Route API key to credentials
    api_key = data.pop('api_key', None)
    if api_key and api_key.strip():
        from core.credentials_manager import credentials
        _keys_writable()
        _key_saved(credentials.set_llm_api_key(name, api_key.strip()))
    provider_config = {
        'template': template,
        'display_name': data.get('display_name', name),
        'base_url': base_url,
        'model': data.get('model', ''),
        'enabled': data.get('enabled', True),
        'use_as_fallback': data.get('use_as_fallback', True),
        'is_local': data.get('is_local', False),
        'timeout': data.get('timeout', 0.3 if data.get('is_local') else 10.0),
    }
    # Optional fields
    for field in ('api_key_env', 'generation_params', 'auto_discover_models',
                  'strip_penalties', 'suggested_models',
                  'thinking_enabled', 'thinking_budget', 'reasoning_effort',
                  'supports_images', 'disable_thinking', 'extra_body', 'extra_headers'):
        if field in data:
            provider_config[field] = data[field]

    with _PROVIDER_MAP_LOCK:
        custom = settings.get('LLM_CUSTOM_PROVIDERS', {})   # re-read under the lock
        custom[name] = provider_config
        settings.set('LLM_CUSTOM_PROVIDERS', custom, persist=True)

        # Add to fallback order
        order = settings.get('LLM_FALLBACK_ORDER', [])
        if name not in order:
            order.append(name)
            settings.set('LLM_FALLBACK_ORDER', order, persist=True)

    publish(Events.SETTINGS_CHANGED, {"key": "LLM_CUSTOM_PROVIDERS", "value": name})
    return {"status": "success", "name": name, "config": provider_config}


@router.post("/api/llm/launcher/check")
async def launcher_llm_check(request: Request, _=Depends(require_login)):
    """The wizard's Brain step: add the Sapphire Launcher's LLM if it came up
    after boot (core/launcher_llm.py, once only), then say how it stands."""
    _writable()
    from core import launcher_llm

    def _work():
        added = launcher_llm.adopt()
        return {**launcher_llm.status(), 'added_now': bool(added)}
    return await asyncio.to_thread(_work)


@router.delete("/api/llm/custom-providers/{provider_key}")
async def delete_custom_provider(provider_key: str, request: Request, _=Depends(require_browser)):
    """Remove a custom provider instance."""
    _writable()
    from core.settings_manager import settings
    from core.chat.llm_providers import provider_registry

    if provider_registry.is_core_provider(provider_key):
        raise HTTPException(status_code=400, detail="Cannot delete core providers")

    with _PROVIDER_MAP_LOCK:
        custom = settings.get('LLM_CUSTOM_PROVIDERS', {})
        if provider_key not in custom:
            raise HTTPException(status_code=404, detail=f"Provider '{provider_key}' not found")

        custom.pop(provider_key)
        settings.set('LLM_CUSTOM_PROVIDERS', custom, persist=True)

        # Remove from fallback order
        order = settings.get('LLM_FALLBACK_ORDER', [])
        if provider_key in order:
            order.remove(provider_key)
            settings.set('LLM_FALLBACK_ORDER', order, persist=True)

    # Clean up credentials
    try:
        from core.credentials_manager import credentials
        credentials.clear_llm_api_key(provider_key)
    except Exception as e:
        logger.warning(f"Failed to clear credentials for deleted provider '{provider_key}': {e}")

    swept = _sweep_llm_pin(provider_key)
    publish(Events.SETTINGS_CHANGED, {"key": "LLM_CUSTOM_PROVIDERS", "value": provider_key})
    return {"status": "success", "name": provider_key, "swept": swept}


def _sweep_llm_pin(dead_key: str) -> dict:
    """A deleted provider leaves no pin behind (V8/S13, 2026-09-21): chats,
    continuity tasks and personas pinned to it go back to 'auto' (model
    cleared with them). Before this a pinned chat raised on every turn, a
    task failed every run and a persona re-stamped the dead key. Best
    effort per store; counts are for the log and the toast."""
    swept = {"chats": 0, "tasks": 0, "personas": 0}
    try:
        sm = get_system().llm_chat.session_manager
        swept["chats"] = len(sm.reset_chat_scope_ref('llm_primary', dead_key, reset_to='auto') or [])
    except Exception as e:
        logger.warning(f"provider sweep (chats) failed for '{dead_key}': {e}")
    try:
        sched = getattr(get_system(), 'continuity_scheduler', None)
        for t in (sched.list_tasks() if sched else []):
            if str(t.get('provider') or '') == dead_key:
                sched.update_task(t['id'], {"provider": "auto", "model": ""}, upkeep=True)
                swept["tasks"] += 1
    except Exception as e:
        logger.warning(f"provider sweep (tasks) failed for '{dead_key}': {e}")
    try:
        from core.personas import persona_manager
        for name, persona in list((persona_manager.get_all() or {}).items()):
            st = dict(persona.get('settings') or {})
            if str(st.get('llm_primary') or '') == dead_key:
                st.update({'llm_primary': 'auto', 'llm_model': ''})
                if persona_manager.update(name, {"settings": st}):
                    swept["personas"] += 1
    except Exception as e:
        logger.warning(f"provider sweep (personas) failed for '{dead_key}': {e}")
    if any(swept.values()):
        logger.info(f"Provider '{dead_key}' deleted — pins reset to auto: {swept}")
    return swept


@router.get("/api/llm/presets")
async def get_llm_presets(request: Request, _=Depends(require_login)):
    """Get available provider presets."""
    from core.chat.llm_providers import provider_registry
    return {"presets": provider_registry.get_presets(), "templates": provider_registry.get_templates()}


@router.get("/api/llm/custom-providers/{provider_key}/models")
async def discover_models(provider_key: str, request: Request, _=Depends(require_login)):
    """Discover available models from a provider (hits /v1/models)."""
    from core.chat.llm_providers import provider_registry

    def _discover():
        models = provider_registry.discover_models(provider_key)
        return models

    try:
        models = await asyncio.to_thread(_discover)
        if models is None:
            return {"models": [], "error": "Model discovery not supported for this provider"}
        return {"models": models}
    except Exception as e:
        return {"models": [], "error": str(e)}


# =============================================================================
# PROVIDER REGISTRY ENDPOINTS (TTS, STT, Embedding)
# =============================================================================

def _dormant_providers(system_name, registered):
    """Providers a plugin declares while that plugin is OFF: the provider card can
    turn the plugin on (and install its packages first). The loader keeps every
    scanned manifest, enabled or not. A plugin that is on but failed to load is
    the plugin manager's problem, not a card's (its toggle would turn it off)."""
    out = []
    try:
        from core.plugin_loader import plugin_loader
        for info in plugin_loader.get_all_plugin_info():
            if info.get('enabled'):
                continue
            manifest = info.get('manifest') or {}
            decl = ((manifest.get('capabilities') or {}).get('providers') or {}).get(system_name)
            if not isinstance(decl, dict) or not decl.get('key') or decl['key'] in registered:
                continue
            out.append({
                'key': decl['key'],
                'display_name': decl.get('display_name') or decl['key'],
                'is_core': False,
                'plugin_name': info['name'],
                'plugin_enabled': False,
                'requires_api_key': bool(decl.get('requires_api_key', False)),
                'api_key_env': decl.get('api_key_env', ''),
                'is_local': bool(decl.get('is_local', False)),
                'description': decl.get('description', ''),
                'missing_deps': list(plugin_loader._check_dependencies(manifest) or []),
            })
    except Exception as e:
        logger.debug(f"dormant {system_name} providers not listed: {e}")
    return out


def _providers_payload(registry, system_name):
    active = registry.get_active_key()
    providers = registry.get_all()
    for p in providers:
        p['is_active'] = p['key'] == active
    providers += _dormant_providers(system_name, {p['key'] for p in providers})
    return {"providers": providers, "active": active}


@router.get("/api/tts/providers")
async def get_tts_providers(request: Request, _=Depends(require_login)):
    """List TTS providers: core + plugin, and the ones a disabled plugin declares
    (`plugin_enabled: false`, with `missing_deps`), so a card can offer them."""
    from core.tts.providers import tts_registry
    return _providers_payload(tts_registry, 'tts')


@router.get("/api/stt/providers")
async def get_stt_providers(request: Request, _=Depends(require_login)):
    """List STT providers (core + plugin + dormant, see get_tts_providers)."""
    from core.stt.providers import stt_registry
    return _providers_payload(stt_registry, 'stt')


@router.get("/api/embedding/providers")
async def get_embedding_providers(request: Request, _=Depends(require_login)):
    """List available embedding providers (core + plugin). Mirrors the TTS/STT
    endpoints so the Settings UI's `mergeRegistryProviders` helper can surface
    plugin-registered providers in the dropdown. Without this, a plugin
    provider (e.g. minilm) doesn't appear in the EMBEDDING_PROVIDER selector —
    the backend swap works via API but the UI dropdown renders the setting as
    'Disabled' because the current value doesn't match any hardcoded option.
    2026-04-21."""
    from core.embeddings import embedding_registry
    return _providers_payload(embedding_registry, 'embedding')
