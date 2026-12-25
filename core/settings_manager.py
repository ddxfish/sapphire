"""
Settings Manager - Centralized configuration handling
Loads defaults applies path/URL construction merges user overrides
"""
import json
import os
import sys
import shutil
import logging
import threading
import time
from pathlib import Path
from core.fs_utils import replace_with_retry
from core import paths
from core import acting

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == 'win32'


def _fsync_file(f):
    """Force file contents to disk before close.

    Without this, our 'atomic write' (tmp + rename) is only atomic against
    process crashes — not power loss. A power flicker between the rename
    and the pagecache flush leaves the target file as zero bytes, wiping
    settings/credentials silently. Day-ruiner scout 2026-05-07.
    """
    try:
        f.flush()
        os.fsync(f.fileno())
    except OSError as e:
        logger.warning(f"fsync failed (write may not survive power loss): {e}")


def _fsync_dir(path):
    """Force a directory entry to disk so a rename inside it is durable.

    Without this, the temp+rename can be reordered after power loss — the
    rename hits the journal but the directory's updated entry is still in
    pagecache. Result: file disappears or reverts.
    """
    try:
        dir_fd = os.open(str(path), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        # Windows + some network filesystems don't support directory fsync;
        # the file-level fsync above is the larger safety net anyway.
        pass


def _stt_to_provider(data) -> bool:
    """STT_ENABLED + STT_ENGINE became STT_PROVIDER (enabled -> the engine,
    else 'none'), and the old keys leave the file, from a section or from the
    root (an old wizard wrote them there). Changes the nested settings in
    place; True when it changed anything.

    It has to happen BEFORE the first read: read as-is, an old `STT_ENABLED:
    true` with no provider means the default provider, 'none', and her ears
    are off. It ran from sapphire.py before the manager was built, which every
    other process that builds a manager skipped."""
    stt = data.get('stt', {})
    if not isinstance(stt, dict):
        stt = {}
    if 'STT_PROVIDER' in stt:
        if 'STT_ENABLED' in data or 'STT_ENGINE' in data:
            data.pop('STT_ENABLED', None)
            data.pop('STT_ENGINE', None)
            data['stt'] = stt
            return True
        return False
    if 'STT_ENABLED' not in stt and 'STT_ENABLED' not in data and 'STT_ENGINE' not in stt:
        return False
    was_enabled = stt.get('STT_ENABLED', data.get('STT_ENABLED', False))
    engine = stt.get('STT_ENGINE', data.get('STT_ENGINE', 'faster_whisper'))
    stt['STT_PROVIDER'] = engine if was_enabled else 'none'
    for box in (stt, data):
        box.pop('STT_ENABLED', None)
        box.pop('STT_ENGINE', None)
    data['stt'] = stt
    logger.info(f"Migrated STT settings: enabled={was_enabled} engine={engine} -> provider={stt['STT_PROVIDER']}")
    return True


def _tts_to_provider(data) -> bool:
    """TTS_ENABLED became TTS_PROVIDER (enabled -> 'kokoro', else 'none'). The
    same shape and the same reason as _stt_to_provider."""
    tts = data.get('tts', {})
    if not isinstance(tts, dict):
        tts = {}
    if 'TTS_PROVIDER' in tts:
        if 'TTS_ENABLED' in data:
            data.pop('TTS_ENABLED', None)
            data['tts'] = tts
            return True
        return False
    if 'TTS_ENABLED' not in tts and 'TTS_ENABLED' not in data:
        return False
    was_enabled = tts.get('TTS_ENABLED', data.get('TTS_ENABLED', False))
    tts['TTS_PROVIDER'] = 'kokoro' if was_enabled else 'none'
    tts.pop('TTS_ENABLED', None)
    data.pop('TTS_ENABLED', None)
    data['tts'] = tts
    logger.info(f"Migrated TTS settings: enabled={was_enabled} -> provider={tts['TTS_PROVIDER']}")
    return True


class SettingsManager:
    """Manages application settings with hot-reload and persistence.

    ONE WRITER (v3 rung 2): every change to user/settings.json goes through
    _write(). And building a manager writes NOTHING: what its migrations find
    is applied in memory and remembered (_later), and written once by the app
    itself (persist_boot, from sapphire.py). Every process that imports
    `config` builds a manager - the runner with pre-update code, the Kokoro
    child beside the running app, a dev tool - and each of them used to write
    the file, and an example file, on its way up."""
    corrupt_error = None     # see __init__ (class default: test doubles skip __init__)
    forced_defaults = False  # the file was unreadable at BOOT: nothing of theirs is loaded
    
    # Serializes every settings.json tmp-write+rename across ALL instances.
    # CLASS attribute on purpose: (1) all four persist sites share ONE tmp
    # filename and were reachable unlocked from routes — two concurrent saves
    # interleaved json.dump writes into the same tmp, then renamed the garbage
    # over settings.json (S5 #5 / wave-3 B1, 2026-08-31); (2) test fixtures
    # build managers with a patched __init__, so an instance-only lock
    # AttributeError'd in save() (caught by --long same day).
    _save_lock = threading.Lock()

    def __init__(self, base_dir=None):
        # The code tree (the shipped defaults) and, through core.paths, the data
        # beside it. A manager given another base works wholly on that tree.
        self.BASE_DIR = Path(base_dir) if base_dir else paths.PROJECT_ROOT
        self._defaults = {}
        self._user = {}
        self._config = {}
        self._runtime = {}  # Non-persisted runtime overrides (survive file reload)
        # Why user/settings.json can't be read, or None. While set every save
        # is refused (Krem, hunt 21): the file is the person's, and the
        # defaults she runs on meanwhile must not quietly look like theirs.
        self.corrupt_error = None
        self._reload_callbacks = {}
        self._lock = threading.RLock()
        
        # File watcher state
        self._watcher_thread = None
        self._watcher_running = False
        self._last_mtime = None
        self._last_check = 0
        
        # Restart tracking
        self._restart_pending = False
        self._pending_restart_keys = set()

        # Tool-registered settings: {key: tool_name}
        self._tool_settings = {}
        self._tool_settings_help = {}
        
        self._pending = []      # what the FILE still needs: (change, strip) pairs, see _later()

        self._load_defaults()
        self._apply_construction()
        self._load_user_settings()
        self._merge_settings()
        self._update_mtime()
    
    def _flatten_dict(self, nested_dict, parent_key=''):
        """Flatten nested dict to single level for backward compatibility"""
        items = []
        for k, v in nested_dict.items():
            if k.startswith('_'):  # Skip metadata keys like _comment
                continue
            new_key = k if not parent_key else k  # Don't prepend parent, keep original keys
            if isinstance(v, dict) and not self._is_config_object(k):
                # Recurse into nested dicts (but not config objects like LLM_PRIMARY)
                items.extend(self._flatten_dict(v, new_key).items())
            else:
                items.append((new_key, v))
        return dict(items)
    
    def _is_config_object(self, key):
        """Check if a key represents a config object (not a category)"""
        config_objects = {
            'LLM_PRIMARY', 'LLM_FALLBACK', 'GENERATION_DEFAULTS',
            'FASTER_WHISPER_VAD_PARAMETERS', 'LLM_PROVIDERS',
            'LLM_CUSTOM_PROVIDERS', 'MODEL_GENERATION_PROFILES',
            # the wizard's picks a restart may cut short: {'items', 'tries'}.
            # Left out, the next load took it apart: the picks landed as plain
            # settings with no switch run, and the resume found nothing.
            'SETUP_PENDING',
        }
        return key in config_objects

    _sections = frozenset()     # the section names of the defaults file, set when it is read

    def wrong_shape(self, key, value=None):
        """Why this key, or this value under it, cannot be written; '' when it
        can. The file is read back by taking every object apart into settings
        unless its key is one of the few kept whole. So an object saved under
        any other key is not a value: at the next load its members become
        settings of their own, whatever they are named. And a section's name
        used as a key replaces that whole section."""
        if key in self._sections:
            return f"'{key}' is a section of the settings file, not a setting"
        if isinstance(value, dict) and not self._is_config_object(key):
            return f"'{key}' cannot hold an object"
        return ''
    
    def _load_defaults(self):
        """Load core/settings_defaults.json"""
        defaults_path = self.BASE_DIR / 'core' / 'settings_defaults.json'
        try:
            with open(defaults_path, 'r', encoding='utf-8-sig') as f:
                nested = json.load(f)
            self._defaults = self._flatten_dict(nested)
            self._sections = frozenset(k for k, v in nested.items()
                                       if isinstance(v, dict) and not self._is_config_object(k))
            logger.info(f"Loaded default settings from {defaults_path}")
        except Exception as e:
            # Fatal: without defaults every subsystem limps on empty config
            # (LLM_PROVIDERS missing sent chat.py into a dead legacy branch
            # that died with the wrong error). Die loudly with the real one.
            logger.error(f"Failed to load defaults: {e}")
            raise RuntimeError(f"Cannot load {defaults_path}: {e}") from e
    
    def _apply_construction(self):
        """Apply programmatic path/URL construction and platform-specific defaults"""
        # Add BASE_DIR
        self._defaults['BASE_DIR'] = str(self.BASE_DIR)
        
        # Construct API_URL (for internal use by functions like meta.py)
        # Uses unified FastAPI server (WEB_UI_HOST/WEB_UI_PORT)
        api_host = self._defaults.get('WEB_UI_HOST', '127.0.0.1')
        if api_host == '0.0.0.0':
            api_host = '127.0.0.1'  # localhost for internal requests
        api_port = self._defaults.get('WEB_UI_PORT', 8073)
        api_proto = 'https' if self._defaults.get('WEB_UI_SSL_ADHOC', False) else 'http'
        self._defaults['API_URL'] = f"{api_proto}://{api_host}:{api_port}"
        
        # Apply platform-specific audio device defaults
        if IS_WINDOWS:
            platform_devices = self._defaults.get('RECORDER_PREFERRED_DEVICES_WINDOWS', ['default'])
        else:
            platform_devices = self._defaults.get('RECORDER_PREFERRED_DEVICES_LINUX', ['default'])
        self._defaults['RECORDER_PREFERRED_DEVICES'] = platform_devices
        
        # Auth is now handled entirely by core/setup.py using ~/.config/sapphire/secret_key or %APPDATA%\Sapphire\
        # Remove legacy env var handling
    
    def _load_user_settings(self, keep=False):
        """Load user/settings.json if exists.

        keep=True is a reload of a running Sapphire: a file that can't be
        parsed (a typo mid-edit) leaves the settings she already has in place.
        Falling to defaults there turned her voice and ears off and swapped
        the embedder under her memory, without the confirmation that swap is
        guarded by. Only a boot has nothing to keep (forced_defaults)."""
        user_path = paths.user('settings.json', base=self.BASE_DIR)
        if user_path.exists():
            try:
                from core.fs_utils import read_json_waiting
                # Asked for again for half a second when it is THERE and cannot be opened (a
                # scanner, a backup tool): that is not a damaged file.
                nested = read_json_waiting(user_path)
                if not isinstance(nested, dict):
                    raise ValueError("it does not hold a settings object")
                for fix in (_stt_to_provider, _tts_to_provider):
                    if fix(nested):                     # in memory now; the file when the app says so
                        self._later(lambda on_disk, fix=fix: fix(on_disk) and None)
                self._user = self._flatten_dict(nested)
                self.corrupt_error = None
                self.forced_defaults = False
                logger.info(f"Loaded user settings from {user_path}")
            except Exception as e:
                # Could not be READ (an OSError: held open, a mount that dropped, a disk
                # error) is not a damaged file: nothing is wrong IN it, so no copy of it is
                # made and the words say so. A good file used to be copied to `.corrupt`
                # and called corrupt for the whole run.
                held = isinstance(e, OSError)
                what = (f"could not be read from the disk ({type(e).__name__})" if held else f"can't be read ({e})")
                if keep and not self.forced_defaults:
                    logger.error(f"Settings file at {user_path} {what} — keeping the settings already loaded")
                    self.corrupt_error = (
                        f"Your settings file (user/settings.json) {what}. Sapphire is keeping the "
                        f"settings she already had and won't save changes over the file. "
                        + ("It is left as it is: restart Sapphire once the disk is back." if held else
                           "Fix the file, or reset settings in Settings › System."))
                    return
                logger.error(f"Settings file at {user_path} {what} — using defaults until fixed")
                self.forced_defaults = True
                kept = ''
                if not held:
                    try:
                        # a name of its own each time: the next damaged file does not write over this copy
                        from core.fs_utils import aside_name
                        backup = aside_name(user_path)
                        shutil.copy2(user_path, backup)
                        kept = f" (a copy is beside it as {backup.name})"
                        logger.error(f"Backed up corrupt file to {backup}")
                    except Exception:
                        pass
                self.corrupt_error = (
                    f"Your settings file (user/settings.json) {what}, so Sapphire is running on "
                    f"default settings and won't save changes over it. Internet requests are held until then "
                    f"(your proxy setting is in that file); your local network still works. "
                    + ("The file is left as it is: restart Sapphire once the disk is back." if held else
                       f"Fix the file{kept} or reset settings in Settings › System."))
                self._user = {}
        else:
            logger.info("No user settings found, using defaults")
            self._user = {}
    
    def _migrate_providers(self):
        """Migrate non-core providers from LLM_PROVIDERS to LLM_CUSTOM_PROVIDERS.

        Writes directly to the nested JSON file to ensure keys are actually removed
        from LLM_PROVIDERS (not re-merged by save's deep-update). Only runs if
        non-core keys are found in LLM_PROVIDERS.
        """
        if 'LLM_PROVIDERS' not in self._user:
            return
        providers = self._user.get('LLM_PROVIDERS', {})
        if not isinstance(providers, dict):
            return

        core_keys = {'claude', 'openai', 'gemini'}
        non_core = [k for k in providers if k not in core_keys]
        if not non_core:
            return  # Nothing to migrate — skip entirely

        custom = self._user.get('LLM_CUSTOM_PROVIDERS', {})
        template_map = {
            'fireworks': 'openai', 'openai': 'openai', 'claude': 'claude',
            'anthropic': 'anthropic', 'responses': 'openai_responses',
            'gemini': 'gemini',
        }

        for key in non_core:
            config = providers.pop(key)
            ptype = config.get('provider', 'openai')
            config['template'] = template_map.get(ptype, 'openai')
            config.setdefault('display_name', config.get('display_name', key))
            if key in ('other', 'responses') and not config.get('base_url'):
                continue
            custom[key] = config

        self._user['LLM_PROVIDERS'] = providers
        self._user['LLM_CUSTOM_PROVIDERS'] = custom
        logger.info(f"[SETTINGS] Migrated {len(non_core)} providers to LLM_CUSTOM_PROVIDERS")

        # In the FILE the keys have to be removed, not re-merged: save()'s
        # _deep_update_from_flat only adds and overwrites. The api_key a moved
        # config carries is left in on purpose: the credentials store takes it
        # out of the file itself (forget_secrets), once it holds it.
        def in_file(nested, non_core=tuple(non_core), custom=custom):
            llm = nested.get('llm', {})
            if isinstance(llm.get('LLM_PROVIDERS'), dict):
                for k in non_core:
                    llm['LLM_PROVIDERS'].pop(k, None)
            llm['LLM_CUSTOM_PROVIDERS'] = custom
            nested['llm'] = llm
        self._later(in_file)

    def _migrate_setup_state(self):
        """The old setup wizard stored an int step (0-4; 3 = its last required
        step done, 4 = finished) under SETUP_WIZARD_STEP. The new wizard
        (2026-10-22, tmp/setup-wizard-plan.md) stores SETUP_COMPLETE /
        SETUP_STEP / SETUP_CONSENT. An install that reached 3 or 4 is complete;
        anything else starts the new wizard. The old key leaves the file (and
        the `_wizard_steps` comment key that was flattened in with it); it is
        never reused."""
        if 'SETUP_WIZARD_STEP' not in self._user and '_wizard_steps' not in self._user:
            return
        old = self._user.pop('SETUP_WIZARD_STEP', None)
        self._user.pop('_wizard_steps', None)
        try:
            done = int(old) >= 3
        except (TypeError, ValueError):
            done = str(old) == 'complete'
        # A value the new wizard already wrote wins over the old int.
        set_complete = done and 'SETUP_COMPLETE' not in self._user
        if set_complete:
            self._user['SETUP_COMPLETE'] = True
        logger.info(f"[SETTINGS] Setup wizard state migrated (old step {old!r} -> "
                    f"{'complete' if done else 'not complete'})")

        def in_file(nested, set_complete=set_complete):
            for box in (nested, nested.get('setup') or {}):
                box.pop('SETUP_WIZARD_STEP', None)
                box.pop('_wizard_steps', None)
            if set_complete:
                nested.setdefault('setup', {})['SETUP_COMPLETE'] = True
        self._later(in_file)

    def _migrate_fireworks_affinity(self):
        """Fireworks session affinity moved from a host-sniff in openai_compat
        (per-API-key `user` field) to the generic `{session}` placeholder in
        extra_body (per-chat, 2026-09-25). Existing Fireworks custom providers
        get the field once; a hand-typed `user` or broken JSON is left alone."""
        custom = self._user.get('LLM_CUSTOM_PROVIDERS')
        if not isinstance(custom, dict):
            return
        changed = 0
        for key, cfg in custom.items():
            if not isinstance(cfg, dict) or 'fireworks.ai' not in str(cfg.get('base_url') or '').lower():
                continue
            raw = cfg.get('extra_body')
            try:
                body = raw if isinstance(raw, dict) else (json.loads(raw) if raw else {})
            except (ValueError, TypeError):
                continue
            if not isinstance(body, dict) or 'user' in body:
                continue
            body['user'] = '{session}'
            cfg['extra_body'] = body if (isinstance(raw, dict) or not raw) else json.dumps(body)
            changed += 1
        if changed:
            logger.info(f"[SETTINGS] Fireworks affinity -> extra_body {{session}} on {changed} provider(s)")
            self._later(self._user_into, strip=True)

    # Models whose stock max_tokens was 4096 until 2026-10-26 (now 8192). A
    # frozen copy of that stock is not a choice, so the one-time thinning of
    # an old full-dict save drops it like any other stock value.
    _OLD_STOCK_4096 = frozenset({
        '__fallback__', 'gpt-4o', 'gpt-4o-mini', 'accounts/fireworks/models/gpt-oss-120b',
        'MiniMax-M3', 'MiniMax-M2.7', 'MiniMax-M2.5', 'MiniMax-M2.1', 'zai-org/GLM-4.7',
        'Qwen/Qwen3-32B', 'openai/gpt-oss-120b', 'meta-llama/Llama-3.3-70B-Instruct'})

    # Temperature / top_p that were stock until 2026-10-27 and are blank now
    # (blank = the server's default; Gemini 3 wants its own 1.0). A frozen
    # copy of them is not a choice either (hunt 20).
    _OLD_STOCK_SAMPLING = {
        '__fallback__': (0.7, 0.9), 'gemini-3.8-flash': (0.7, 0.9), 'gemini-3.7-flash': (0.7, 0.9),
        'gemini-3.5-flash': (0.7, 0.9), 'gemini-3.5-flash-lite': (0.7, 0.9),
        'gemini-3.1-pro-preview': (0.65, 0.85)}

    _PROVIDER_MAPS = ('LLM_PROVIDERS', 'LLM_CUSTOM_PROVIDERS')
    _PROVIDER_IDENTITY = ('model', 'base_url', 'enabled', 'template')

    def _thin_providers(self, key, value):
        """A provider map as only what the user changed: per stock provider,
        the fields that differ from stock; a provider stock doesn't know is
        the user's own and stays whole. Every writer hands set() the MERGED
        map (read-modify-write), which used to freeze every stock value
        (lmstudio's URL, a core card's model) into settings.json, so no
        shipped change ever reached that install (scout 2026-11-08). Runtime
        overrides never persist: an lmstudio base_url equal to
        LMSTUDIO_BASE_URL is the env's, not the user's.

        The brain itself is never taken back (Krem 2026-11-13): a model, URL,
        on/off or template the user's file already holds stays there even when
        it equals stock today. Thinned, the next release's stock change moved
        that person's model under them - someone who went back to the stock
        model, or an install whose file predates thinning. A field the file
        never held is still only the merge's echo and stays out."""
        stock = self._defaults.get(key) or {}
        held = self._user.get(key) if isinstance(self._user.get(key), dict) else {}
        env_lms = os.environ.get('LMSTUDIO_BASE_URL') if key == 'LLM_CUSTOM_PROVIDERS' else None
        out = {}
        for name, p in (value or {}).items():
            base = stock.get(name)
            if not (isinstance(p, dict) and isinstance(base, dict)):
                out[name] = p
                continue
            theirs = held.get(name) if isinstance(held.get(name), dict) else {}
            mine = {k: v for k, v in p.items()
                    if (base.get(k, object()) != v or (k in self._PROVIDER_IDENTITY and k in theirs))
                    and not (name == 'lmstudio' and k == 'base_url' and env_lms and v == env_lms)}
            out[name] = mine      # kept even when empty: the entry is still there
        return out

    def _persisted(self, key, value):
        """What set()/set_many() store in the user layer for a key."""
        if key == 'MODEL_GENERATION_PROFILES' and isinstance(value, dict):
            return self._thin_profiles(value)
        if key in self._PROVIDER_MAPS and isinstance(value, dict):
            return self._thin_providers(key, value)
        return value

    def _thin_profiles(self, user, legacy=False):
        """MODEL_GENERATION_PROFILES as only what the user changed: per model,
        the knobs that differ from stock. The core card used to PUT the whole
        merged map, freezing every model's stock into settings.json so no new
        default ever reached that install (scout 2026-10-26). A model stock
        doesn't know is the user's own and stays whole. `legacy` also drops
        the old 4096 stock (see _OLD_STOCK_4096)."""
        stock = self._defaults.get('MODEL_GENERATION_PROFILES') or {}
        out = {}
        for model, p in (user or {}).items():
            if model == '_comment':
                continue        # never the user's own: it is the one-time migration's trigger, and a
                                # differing copy kept it re-running (and saving) every boot (hunt 21)
            base = stock.get(model)
            if model not in stock:
                out[model] = p
            elif isinstance(p, dict) and isinstance(base, dict):
                old = self._OLD_STOCK_SAMPLING.get(model) if legacy else None
                mine = {k: v for k, v in p.items() if base.get(k, object()) != v
                        and not (legacy and k == 'max_tokens' and v == 4096 and model in self._OLD_STOCK_4096)
                        and not (old and (k, v) in (('temperature', old[0]), ('top_p', old[1])))}
                if mine:
                    out[model] = mine
            elif p != base:
                out[model] = p
        return out

    def _migrate_generation_profiles(self):
        """One-time thinning of a frozen full-map save. Self-detecting: every
        old full-map save carried the defaults' `_comment`, which a thinned map
        (stock values dropped) never has, so this runs once and goes quiet."""
        user = self._user.get('MODEL_GENERATION_PROFILES')
        if not isinstance(user, dict) or '_comment' not in user:
            return
        thin = self._thin_profiles(user, legacy=True)
        self._user['MODEL_GENERATION_PROFILES'] = thin
        logger.info(f"[SETTINGS] Generation profiles thinned to the user's own values: "
                    f"{len(user)} entries -> {len(thin)} ({', '.join(sorted(thin)) or 'none'})")
        self._later(self._user_into, strip=True)

    def _merge_settings(self):
        """Merge defaults with user overrides, deep-merging LLM_PROVIDERS"""
        # Run migration before merge
        self._migrate_providers()
        self._migrate_fireworks_affinity()
        self._migrate_setup_state()
        self._migrate_generation_profiles()

        self._config = {**self._defaults, **self._user}

        # Deep-merge LLM_PROVIDERS (core) so new provider fields from defaults aren't lost
        if 'LLM_PROVIDERS' in self._defaults and 'LLM_PROVIDERS' in self._user:
            merged_providers = {}
            for key, default_config in self._defaults['LLM_PROVIDERS'].items():
                if key in self._user['LLM_PROVIDERS']:
                    merged_providers[key] = {**default_config, **self._user['LLM_PROVIDERS'][key]}
                else:
                    merged_providers[key] = default_config
            # Include any user-added core providers not in defaults (shouldn't happen but safe)
            for key, user_config in self._user['LLM_PROVIDERS'].items():
                if key not in merged_providers:
                    merged_providers[key] = user_config
            self._config['LLM_PROVIDERS'] = merged_providers

        # Deep-merge LLM_CUSTOM_PROVIDERS — defaults + user
        default_custom = self._defaults.get('LLM_CUSTOM_PROVIDERS', {})
        user_custom = self._user.get('LLM_CUSTOM_PROVIDERS', {})
        merged_custom = {}
        for key, default_config in default_custom.items():
            if key in user_custom:
                merged_custom[key] = {**default_config, **user_custom[key]}
            else:
                merged_custom[key] = default_config
        for key, user_config in user_custom.items():
            if key not in merged_custom:
                merged_custom[key] = user_config
        self._config['LLM_CUSTOM_PROVIDERS'] = merged_custom

        # Deep-merge MODEL_GENERATION_PROFILES per model, knob by knob: the user
        # file holds only changed knobs (_thin_profiles), stock fills the rest
        if 'MODEL_GENERATION_PROFILES' in self._defaults and isinstance(self._user.get('MODEL_GENERATION_PROFILES'), dict):
            merged = dict(self._defaults['MODEL_GENERATION_PROFILES'])
            for model, p in self._user['MODEL_GENERATION_PROFILES'].items():
                base = merged.get(model)
                merged[model] = {**base, **p} if isinstance(base, dict) and isinstance(p, dict) else p
            self._config['MODEL_GENERATION_PROFILES'] = merged

        # Managed mode: lock down for Docker resale
        if os.environ.get('SAPPHIRE_MANAGED'):
            # lmstudio is a CUSTOM provider (it left LLM_PROVIDERS long ago):
            # popping it from the core map removed nothing
            self._config.get('LLM_CUSTOM_PROVIDERS', {}).pop('lmstudio', None)
            self._config['WAKE_WORD_ENABLED'] = False
            if not os.environ.get('SAPPHIRE_UNRESTRICTED'):
                self._config['ALLOW_UNSIGNED_PLUGINS'] = False

        # Environment variable overrides (Docker/managed deployments)
        _env_overrides = [
            'STT_PROVIDER', 'TTS_PROVIDER', 'EMBEDDING_PROVIDER',
            'SAPPHIRE_ROUTER_URL', 'SAPPHIRE_ROUTER_TENANT_ID',
            'WEB_UI_HOST', 'WEB_UI_PORT', 'WAKE_WORD_ENABLED',
        ]
        for key in _env_overrides:
            val = os.environ.get(key)
            if val is not None:
                # Coerce booleans and ints
                if val.lower() in ('true', 'false'):
                    val = val.lower() == 'true'
                elif val.isdigit():
                    val = int(val)
                self._config[key] = val

        # LMSTUDIO_BASE_URL: the Docker/compose contract (docs/DOCKER.md
        # documents it as THE way to point a container at a host LM Studio)
        # — it was documented but read nowhere (hunt 2026-09-04 S8-1).
        # Runtime-only: env is re-applied every boot; _thin_providers keeps
        # it out of settings.json when a route persists the merged map.
        _lms = os.environ.get('LMSTUDIO_BASE_URL')
        if _lms:
            try:
                # the CUSTOM map (where lmstudio lives); a copy, because the
                # merge hands out the stock defaults dict itself when the
                # user file has no lmstudio entry
                _prov = self._config.get('LLM_CUSTOM_PROVIDERS') or {}
                if 'lmstudio' in _prov:
                    _prov['lmstudio'] = {**_prov['lmstudio'], 'base_url': _lms}
                    logger.info(f"LMSTUDIO_BASE_URL override applied: {_lms}")
            except Exception as e:
                logger.warning(f"LMSTUDIO_BASE_URL override failed: {e}")

        # Derive STT_ENABLED from STT_PROVIDER for backwards compatibility
        stt_provider = self._config.get('STT_PROVIDER', 'none')
        self._config['STT_ENABLED'] = bool(stt_provider and stt_provider != 'none')

        # Derive TTS_ENABLED from TTS_PROVIDER for backwards compatibility
        tts_provider = self._config.get('TTS_PROVIDER', 'none')
        self._config['TTS_ENABLED'] = bool(tts_provider and tts_provider != 'none')

        # Restore runtime-only overrides (set with persist=False, must survive reload)
        if self._runtime:
            self._config.update(self._runtime)
    
    def _ensure_example_file(self):
        """Create user/settings.example.json if it doesn't exist"""
        user_dir = paths.user(base=self.BASE_DIR)
        user_dir.mkdir(exist_ok=True)
        
        example_path = user_dir / 'settings.example.json'
        if not example_path.exists():
            try:
                # Load the defaults again in nested form
                defaults_path = self.BASE_DIR / 'core' / 'settings_defaults.json'
                with open(defaults_path, 'r', encoding='utf-8-sig') as f:
                    nested = json.load(f)
                
                # Remove auth section (has env vars and computed values)
                if 'auth' in nested:
                    del nested['auth']
                
                # Add helpful comment
                nested['_comment'] = 'Example settings - copy to settings.json and customize'
                
                with open(example_path, 'w', encoding='utf-8') as f:
                    json.dump(nested, f, indent=2)
                logger.info(f"Created {example_path}")
            except Exception as e:
                logger.error(f"Failed to create example file: {e}")
    
    def get(self, key, default=None):
        """Get a setting value (returns copies of mutable types to prevent reference leaks)"""
        with self._lock:
            val = self._config.get(key, default)
            if isinstance(val, dict):
                import copy
                return copy.deepcopy(val)
            if isinstance(val, list):
                return val.copy()
            return val
    
    # Settings locked in managed mode (env var only)
    MANAGED_LOCKED_KEYS = {
        'STT_PROVIDER', 'TTS_PROVIDER', 'EMBEDDING_PROVIDER',
        'SAPPHIRE_ROUTER_URL', 'SAPPHIRE_ROUTER_TENANT_ID',
        'WEB_UI_HOST', 'WEB_UI_PORT', 'WEB_UI_SSL_ADHOC',
        'WAKE_WORD_ENABLED', 'AUDIO_INPUT_DEVICE', 'AUDIO_OUTPUT_DEVICE',
        'ALLOW_UNSIGNED_PLUGINS',
        'MAX_DAEMON_TASKS', 'MAX_TOTAL_TASKS',
    }

    def is_managed(self):
        return bool(os.environ.get('SAPPHIRE_MANAGED'))

    def is_docker(self):
        return bool(os.environ.get('SAPPHIRE_DOCKER'))

    def is_unrestricted(self):
        return bool(os.environ.get('SAPPHIRE_UNRESTRICTED'))

    def is_locked(self, key):
        if not self.is_managed():
            return False
        if key == 'ALLOW_UNSIGNED_PLUGINS' and self.is_unrestricted():
            return False
        return key in self.MANAGED_LOCKED_KEYS

    def set(self, key, value, persist=False, _skip_callbacks=False):
        """
        Set a setting value.

        Args:
            key: Setting key
            value: New value
            persist: If True, save to user/settings.json
            _skip_callbacks: If True, suppress hot-reload callbacks for this
                set. Used by route handlers that will explicitly run the
                provider-switch themselves — without this, the callback +
                explicit switch double-fire (e.g., Kokoro restart twice,
                STT recorder torn down + rebuilt twice with flap risk).
                Reload callbacks are still desirable for plugin_loader's
                unload-plugin path, file-watcher reloads, and direct
                settings UI saves — those keep the default behavior.
                Voice-prep code review 2026-05-07 #J.
        """
        if self.is_locked(key):
            logger.warning(f"[MANAGED] Blocked write to locked setting: {key}")
            return
        with self._lock:
            self._config[key] = value

            # Re-derive _ENABLED flags when provider changes (normally only in _merge_settings)
            if key == 'STT_PROVIDER':
                self._config['STT_ENABLED'] = bool(value and value != 'none')
            elif key == 'TTS_PROVIDER':
                self._config['TTS_ENABLED'] = bool(value and value != 'none')

            if persist:
                # profiles persist as the user's own knobs only (stock fills in at merge)
                self._user[key] = self._persisted(key, value)
                self._runtime.pop(key, None)  # Now persisted, no need to preserve
                self.save()

                # Track if this setting requires restart
                tier = self.validate_tier(key)
                if tier == 'restart' and hasattr(self, '_pending_restart_keys'):
                    self._restart_pending = True
                    self._pending_restart_keys.add(key)
            else:
                self._runtime[key] = value  # Track for survival across reloads

            # Trigger hot-reload callback if registered
            if not _skip_callbacks and key in self._reload_callbacks:
                try:
                    self._reload_callbacks[key](value)
                except Exception as e:
                    logger.error(f"Hot-reload callback failed for {key}: {e}")
    
    def set_many(self, settings_dict, persist=False):
        """Set multiple settings at once"""
        for key, value in settings_dict.items():
            self.set(key, value, persist=False)  # Don't save each individually

        if persist:
            self.persist(settings_dict)
    
    # ── the one writer ──

    def _write(self, change, *, fresh=False, strip=False):
        """THE one place user/settings.json is written.

        `change(nested)` is handed the file as it is on disk, in its nested
        form, and changes it in place; returning False means "nothing to
        write". The read, the change and the write happen under ONE lock (the
        read used to sit outside it, so two writers could each build on the
        same old file), the write is atomic (temp, fsync, rename, fsync of the
        folder), and the watcher's mtime is stamped before the lock is let go.
        fresh=True starts from an empty file whatever is on disk (a reset).
        strip=True takes secrets out on the way (a save; see _strip_secrets for
        why the migrations do not). An unreadable file raises and is never
        written over. Returns True when the file was written."""
        user_path = paths.user('settings.json', base=self.BASE_DIR)
        tmp_path = user_path.with_suffix('.json.tmp')
        with self._save_lock:
            if fresh or not user_path.exists():
                nested = {"_comment": "Your custom settings - edit freely or use web UI"}
            else:
                with open(user_path, 'r', encoding='utf-8-sig') as f:
                    nested = json.load(f)
            if change(nested) is False:
                return False
            if strip:
                self._strip_secrets(nested)
            try:
                user_path.parent.mkdir(exist_ok=True)
                with open(tmp_path, 'w', encoding='utf-8') as f:
                    json.dump(nested, f, indent=2)
                    _fsync_file(f)
                replace_with_retry(tmp_path, user_path)
                _fsync_dir(user_path.parent)
                # stamped here, under the lock: no gap in which the watcher
                # sees a new mtime and takes our own write for an outside edit
                self._last_mtime = user_path.stat().st_mtime
            except Exception:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except Exception:
                    pass
                raise
        return True

    @staticmethod
    def _strip_secrets(nested):
        """Keys belong in credentials.json only. BOTH provider maps:
        LLM_CUSTOM_PROVIDERS is where every non-core provider lives, and
        leaving it out re-persisted plaintext api_keys on every save (hunt
        2026-08-17 S9). Done by a SAVE, not by the migrations: a key that is
        still in the file from before the credentials store existed has to
        stay there until that store has read it."""
        llm_section = nested.get('llm', {})
        for _pkey in ('LLM_PROVIDERS', 'LLM_CUSTOM_PROVIDERS'):
            providers = llm_section.get(_pkey) if isinstance(llm_section, dict) else None
            if isinstance(providers, dict):
                for prov in providers.values():
                    if isinstance(prov, dict):
                        prov.pop('api_key', None)
        # service API keys that now live in credentials
        for section in nested.values():
            if isinstance(section, dict):
                for ck in ('STT_FIREWORKS_API_KEY', 'TTS_ELEVENLABS_API_KEY', 'EMBEDDING_API_KEY',
                           'DECISION_API_KEY'):
                    if section.get(ck):
                        section[ck] = ''

    def _user_into(self, nested):
        """The whole user layer laid over the file's nested form: what a save writes."""
        self._deep_update_from_flat(nested, self._user)

    def _later(self, change, strip=False):
        """Remember a change the FILE needs. Building a manager writes nothing
        (see the class); the app writes these once, in persist_boot(), and a
        reload of the running app writes its own at once."""
        if not isinstance(self.__dict__.get('_pending'), list):
            self._pending = []
        self._pending.append((change, strip))

    def _flush_pending(self):
        pending, self._pending = list(self.__dict__.get('_pending') or ()), []
        if not pending or self.corrupt_error:
            return False

        def every(nested):
            for change, _strip in pending:
                change(nested)
        try:
            self._write(every, strip=any(strip for _change, strip in pending))
            logger.info(f"[SETTINGS] {len(pending)} migration step(s) written to settings.json")
            return True
        except Exception as e:
            logger.error(f"[SETTINGS] Failed to persist a settings migration: {e}")
            return False

    def persist_boot(self):
        """What a boot writes, done ONCE and by the app itself (sapphire.py),
        after the credentials store has loaded: the example file, and whatever
        the migrations found when this manager was built. No other process
        that builds a manager calls it."""
        self._ensure_example_file()
        with self._lock:
            return self._flush_pending()

    def save(self):
        """Persist current user settings to disk in nested format"""
        user_path = paths.user('settings.json', base=self.BASE_DIR)
        if self.corrupt_error:
            logger.error("[SETTINGS] save refused: the settings file is unreadable — fix it or reset settings")
            return False
        try:
            self._write(self._user_into, strip=True)
            logger.info(f"Saved user settings to {user_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to save user settings: {e}")
            return False

    def persist(self, values):
        """Make values that are already live the SAVED ones, in one write. For
        a caller that set each with persist=False to run its own side effects
        (the batch route): the same thinning set(persist=True) gives a key, no
        callback fired a second time. Returns what save() returns."""
        with self._lock:
            self._user.update({k: self._persisted(k, v) for k, v in values.items()})
            for key in values:
                self._runtime.pop(key, None)        # now persisted, no need to preserve
            ok = self.save()
        if hasattr(self, '_pending_restart_keys'):
            for key in values:
                if self.validate_tier(key) == 'restart':
                    self._restart_pending = True
                    self._pending_restart_keys.add(key)
        return ok

    def forget_secrets(self, llm=False, services=()):
        """For the credentials store, once a secret is safely in ITS file: the
        copy in settings.json is blanked, and the one in memory with it (so the
        next save cannot write it back). `llm` = the api_key of every provider
        in both maps; `services` = settings keys that hold a service's key.
        Returns True when the file changed."""
        def change(nested):
            found = False
            if llm:
                inner = nested.get('llm') if isinstance(nested.get('llm'), dict) else {}
                for where in (nested, inner):                       # an old flat file, or the nested one
                    for name in self._PROVIDER_MAPS:
                        providers = where.get(name)
                        for prov in (providers.values() if isinstance(providers, dict) else ()):
                            if isinstance(prov, dict) and prov.get('api_key'):
                                prov['api_key'] = ''
                                found = True
            for key in services:
                for where in [nested] + [v for v in nested.values() if isinstance(v, dict)]:
                    if where.get(key):
                        where[key] = ''
                        found = True
            return None if found else False
        with self._lock:
            wrote = self._write(change) if paths.user('settings.json', base=self.BASE_DIR).exists() else False
            for layer in (self._config, self._user):
                if llm:
                    for name in self._PROVIDER_MAPS:
                        providers = layer.get(name)
                        for prov in (providers.values() if isinstance(providers, dict) else ()):
                            if isinstance(prov, dict):
                                prov.pop('api_key', None)
                for key in services:
                    if layer.get(key):
                        layer[key] = ''
        return wrote

    def _deep_update_from_flat(self, nested, flat_updates):
        """Update nested dict structure with flat key-value pairs"""
        # Load category mapping from defaults to know where keys belong
        defaults_path = self.BASE_DIR / 'core' / 'settings_defaults.json'
        try:
            with open(defaults_path, 'r', encoding='utf-8-sig') as f:
                defaults_nested = json.load(f)
        except Exception:
            return nested
        
        # Find which category each flat key belongs to
        for key, value in flat_updates.items():
            if key in self._sections:       # never a setting: written at the root it would replace the section
                logger.error(f"[SETTINGS] '{key}' is a section name, not a setting: not written")
                continue
            category = self._find_category_for_key(defaults_nested, key)
            if category:
                if category not in nested:
                    nested[category] = {}
                
                # Replace, never merge. Config-objects are stored + set WHOLE (every writer is
                # read-modify-write the full dict), so the in-memory value IS the full intended
                # state. Merging re-added deleted sub-keys from the stale disk dict - the
                # "delete a provider, it resurrects on reload" bug. (Fixed 2026-06-18.)
                nested[category][key] = value
                # ...and its one home. A version that does not know this key's section wrote
                # it at the file's ROOT (the fallback below); read back, the root copy wins,
                # so every later save of it landed in the section and was undone at the
                # next start (going back to 2.16.9 and forward again, hunt 8).
                if key in nested:               # (never a section's own name: refused above)
                    del nested[key]
            else:
                # Fallback: put at root level if category unknown
                nested[key] = value
        
        return nested
    
    def _find_category_for_key(self, nested_dict, target_key, current_category=None):
        """Recursively find which category a flat key belongs to"""
        for key, value in nested_dict.items():
            if key.startswith('_'):
                continue
            if key == target_key:
                return current_category
            if isinstance(value, dict) and not self._is_config_object(key):
                result = self._find_category_for_key(value, target_key, key)
                if result:
                    return result
        return None
    
    def reload(self):
        """Reload settings from disk"""
        with self._lock:
            was_error, was_forced = self.corrupt_error, self.forced_defaults
            self._load_user_settings(keep=True)
            self._merge_settings()
            self._update_mtime()
            self._flush_pending()       # a running app's reload found old keys in a hand-edited file
            logger.info("Settings reloaded from disk")
        self._after_readability_change(was_error, was_forced)

    def _after_readability_change(self, was_error, was_forced):
        """The file went unreadable or came back: say so, and re-stamp the
        proxy env when a boot on forced defaults (internet held) just ended."""
        try:
            from core import notify
            if self.corrupt_error and self.corrupt_error != was_error:
                notify.notify("Settings file can't be read", 'error', self.corrupt_error, source='settings',
                              key='settings-corrupt', go={'view': 'settings', 'tab': 'system'})
            elif was_error and not self.corrupt_error:
                notify.forget('settings-corrupt')
                notify.notify("Settings file is readable again", 'info', source='settings')
        except Exception as e:
            logger.debug(f"settings readability notice skipped: {e}")
        if was_forced and not self.forced_defaults:
            try:
                from core import socks_proxy
                socks_proxy.clear_session_cache()
            except Exception as e:
                logger.error(f"Could not re-apply the proxy env after the settings file was fixed: {e}")
    
    def reset_to_defaults(self):
        """Reset all settings to defaults (clears user overrides and file)"""
        with self._lock:
            self._user = {}
            self._runtime = {}  # Clear runtime overrides too
            self._merge_settings()
            
            # Atomically replace the settings file
            self._pending = []          # nothing of the old file is left to migrate
            try:
                self._write(lambda nested: None, fresh=True)
                was_forced, self.forced_defaults = self.forced_defaults, False
                self.corrupt_error = None       # reset IS the fix for an unreadable file
                logger.info("Settings reset to defaults")
                if was_forced:
                    self._after_readability_change(None, True)
                return True
            except Exception as e:
                logger.error(f"Failed to reset settings file: {e}")
                return False
    
    def register_tool_settings(self, tool_name, defaults, help_dict=None):
        """Register settings declared by a tool module.

        Args:
            tool_name: Module name (e.g. 'weather_alerts')
            defaults: Dict of {KEY: default_value}
            help_dict: Optional dict of {KEY: 'description string'}

        Returns:
            list: Setting keys that collided and were skipped (empty if all registered)
        """
        collided = []
        with self._lock:
            for key, value in defaults.items():
                if key in self._defaults:
                    # Same tool re-registering (e.g. plugin reload) — allow it
                    if self._tool_settings.get(key) == tool_name:
                        self._defaults[key] = value
                        if key not in self._config:
                            self._config[key] = value
                        continue
                    owner = self._tool_settings.get(key)
                    if owner:
                        logger.warning(f"Tool '{tool_name}' setting '{key}' collides with tool '{owner}', skipping")
                    else:
                        logger.warning(f"Tool '{tool_name}' setting '{key}' collides with core setting, skipping")
                    collided.append(key)
                    continue
                self._defaults[key] = value
                self._tool_settings[key] = tool_name
                if key not in self._config:
                    self._config[key] = value
            if help_dict:
                for key, text in help_dict.items():
                    if key not in collided:
                        self._tool_settings_help[key] = text
            registered = len(defaults) - len(collided)
            logger.info(f"Registered {registered}/{len(defaults)} settings from tool '{tool_name}'"
                        + (f" ({len(collided)} collided)" if collided else ""))
        return collided

    def unregister_tool_settings(self, tool_name):
        """Remove all settings registered by a tool module.

        Called during plugin unload so reload cycles don't collide with themselves.

        Args:
            tool_name: Module name used during registration
        """
        with self._lock:
            to_remove = [k for k, t in self._tool_settings.items() if t == tool_name]
            for key in to_remove:
                self._defaults.pop(key, None)
                self._tool_settings.pop(key, None)
                self._tool_settings_help.pop(key, None)
                self._config.pop(key, None)
            if to_remove:
                logger.debug(f"Unregistered {len(to_remove)} settings from tool '{tool_name}': {to_remove}")

    def get_tool_settings_meta(self):
        """Get tool settings grouped by tool name, for the API/frontend."""
        grouped = {}
        for key, tool_name in self._tool_settings.items():
            if tool_name not in grouped:
                grouped[tool_name] = []
            grouped[tool_name].append({
                'key': key,
                'value': self._config.get(key),
                'default': self._defaults.get(key),
                'help': self._tool_settings_help.get(key, ''),
            })
        return grouped

    def register_reload_callback(self, key, callback):
        """
        Register a callback to be called when a setting changes.
        
        Args:
            key: Setting key to watch
            callback: Function to call with new value
        """
        self._reload_callbacks[key] = callback
    
    def get_user_overrides(self):
        """Get only the user-overridden settings"""
        return self._user.copy()
    
    def get_all_settings(self):
        """Get all current settings (defaults + user overrides)"""
        return self._config.copy()

    def get_defaults(self):
        """Get the canonical default values (the schema). Used by the
        frontend to drive type coercion on save — the default's type is
        the source-of-truth type, not whatever happens to be in the user
        settings file. This protects against data poisoning bugs where a
        corrupted user value (wrong type) would otherwise self-perpetuate
        through parseValue's duck-typing. 2026-05-16."""
        return self._defaults.copy()
    
    def validate_tier(self, key):
        """
        Check if a setting can be hot-reloaded or requires restart.
        
        Returns:
            'hot': Can be applied immediately (read per-request)
            'restart': Requires full service restart
        """
        # Hot-reload: These are read per-request, no restart needed
        hot_reload = {
            'DEFAULT_USERNAME', 'DEFAULT_PERSONA', 'USER_TIMEZONE', 'PERSONA_FAVORITES',
            'AVATARS_IN_CHAT', 'ICON_COLOR', 'DEFAULT_BACKGROUND', 'IMAGE_UPLOAD_MAX_WIDTH',
            'GENERATION_DEFAULTS', 'MODEL_GENERATION_PROFILES',
            'LLM_MAX_HISTORY', 'CONTEXT_LIMIT', 'TOOL_EXPIRES_AFTER', 'IDLE_NOTICE_MINUTES',
            'IMAGE_MEMORY_TURNS', 'WEB_IMAGES_SAFESEARCH', 'IMAGE_DESCRIBE_ENGINE',
            'CLAUDE_THINKING_ENABLED', 'SPICE_DELIVERY',
            'PRIVATE_ALLOW_UNFLAGGED_TOOLS',
            'LLM_PROVIDERS', 'LLM_CUSTOM_PROVIDERS', 'LLM_FALLBACK_ORDER', 'LLM_REQUEST_TIMEOUT',
            # SOCKS can be hot-reloaded - session cache is cleared on change
            # (which also re-derives the process proxy env + httpx pools)
            'SOCKS_ENABLED', 'SOCKS_HOST', 'SOCKS_PORT', 'SOCKS_TIMEOUT',
            'SOCKS_ROUTE_LLM', 'SOCKS_NO_PROXY_EXTRA', 'SOCKS_REMOTE_DNS',
            # Providers hot-swap at runtime via switch_*_provider() methods
            'STT_PROVIDER', 'TTS_PROVIDER', 'EMBEDDING_PROVIDER', 'STT_LANGUAGE',
            # Decisions - core/decisions reads them at every call, no switch job
            'DECISION_PROVIDER', 'DECISION_API_URL', 'DECISION_API_KEY', 'DECISION_MODEL',
            'DECISION_TIMEOUT', 'DECISION_SOFT_CAP', 'DECISION_HARD_CAP', 'DECISION_LOG',
            # Play speech here - read at every speak()/render()/pump chunk
            'TTS_LOCAL_PLAYBACK',
            # Kokoro primary/fallback - properties read on every sentence (kokoro.py)
            'TTS_PRIMARY_SERVER', 'TTS_FALLBACK_SERVER', 'TTS_FALLBACK_TIMEOUT',
            # Tool settings - read per-request
            'MAX_TOOL_ITERATIONS', 'MAX_PARALLEL_TOOLS',
            # Continuity caps - the scheduler reads them at task-create time
            'MAX_DAEMON_TASKS', 'MAX_TOTAL_TASKS',
            'TOOL_HISTORY_MAX_ENTRIES', 'RAG_SIMILARITY_THRESHOLD',
            # AI self-switch gates + roster - read per-request by the
            # function_manager settings-gate and the meta tools
            'AI_TOOLSET_SWITCH_ENABLED', 'AI_MODEL_SWITCH_ENABLED',
            'AI_MODEL_SWITCH_ROSTER', 'AI_MODEL_SWITCH_RATCHET',
            'COMPACT_DAILY_DAYS', 'DAY_START_HOUR',   # read when a /compact-daily job starts
            # Backup settings - read per-request by backup scheduler
            'BACKUPS_ENABLED', 'BACKUPS_KEEP_DAILY', 'BACKUPS_KEEP_WEEKLY',
            'BACKUPS_KEEP_MONTHLY', 'BACKUPS_KEEP_MANUAL', 'BACKUPS_ENCRYPT_LOCAL', 'BACKUPS_DIR',
            'DEVICE_FIRMWARE_SOURCE', 'DEVICE_FIRMWARE_SOURCES', 'DEVICE_FIRMWARE_SOURCES_OFF',   # read when the Devices page's flasher opens
            'AVATAR_FACE_SOURCE',     # core/avatar_feed reads it at every avatar's look
            # Setup wizard state (core/routes/setup.py) - read per request
            'SETUP_COMPLETE', 'SETUP_STEP', 'SETUP_CONSENT', 'SETUP_MODE',
            'LAUNCHER_LLM_ADOPTED',   # core/launcher_llm.py's once-only marker
            'SETUP_PENDING',          # core/provider_switch.py: the wizard's picks a restart may cut short
            # Conversation (true speech) mode tunables — read fresh on each activation
            'CONVERSATION_VAD_THRESHOLD', 'CONVERSATION_BARGE_HOLD_MS',
            'CONVERSATION_MIN_SPEECH_MS', 'CONVERSATION_ENDPOINT_SILENCE_MS',
            'CONVERSATION_START_WORD', 'CONVERSATION_START_WORD_FUZZY', 'CONVERSATION_DTLN',
            'CONVERSATION_AEC_DELAY_MS', 'CONVERSATION_BARGE_GUARD_MS', 'CONVERSATION_BARGE_RMS_FLOOR',
            # the Off/Local/Browser switch's last choice - read once at boot
            'CONVERSATION_LAST_MODE',
        }
        
        # Everything else requires restart (TTS, STT, modules, etc. are initialized at startup)
        if key in hot_reload:
            return 'hot'
        else:
            return 'restart'
    
    def is_restart_required(self):
        """Check if any settings changes require restart."""
        return getattr(self, '_restart_pending', False)
    
    def get_pending_restart_keys(self):
        """Get list of changed keys that need restart."""
        return list(getattr(self, '_pending_restart_keys', set()))
    
    def clear_restart_pending(self):
        """Clear restart pending flag (call after restart)."""
        with self._lock:
            self._restart_pending = False
            if hasattr(self, '_pending_restart_keys'):
                self._pending_restart_keys.clear()
    
    def _update_mtime(self):
        """Update last known mtime of user settings file"""
        user_path = paths.user('settings.json', base=self.BASE_DIR)
        try:
            if user_path.exists():
                self._last_mtime = user_path.stat().st_mtime
            else:
                self._last_mtime = None
        except Exception as e:
            logger.error(f"Failed to update mtime: {e}")
    
    def _file_watcher_loop(self):
        """Background thread that watches for file changes"""
        user_path = paths.user('settings.json', base=self.BASE_DIR)
        logger.info("File watcher started")

        while self._watcher_running:
            try:
                time.sleep(2)  # Poll every 2 seconds

                if not user_path.exists():
                    continue

                current_mtime = user_path.stat().st_mtime

                # Check if file was modified externally (not by our own save/migration)
                if self._last_mtime is not None and current_mtime != self._last_mtime:
                    # Debounce: wait 0.5s to ensure file write is complete
                    now = time.time()
                    if now - self._last_check < 0.5:
                        continue

                    self._last_check = now
                    time.sleep(0.5)

                    # Re-check mtime after debounce — our own save() may have
                    # updated _last_mtime during the sleep, meaning WE wrote
                    # the file, not an external editor.
                    if user_path.stat().st_mtime == self._last_mtime:
                        continue

                    # Reload settings, remembering what the callback keys held
                    logger.info("Detected settings file change, reloading...")
                    with self._lock:
                        before = {key: self._config.get(key) for key in self._reload_callbacks}
                    self.reload()

                    # Advance _last_mtime BEFORE callback dispatch — pre-fix
                    # the watcher self-triggered when reload callbacks
                    # (switch_tts_provider etc.) ran long enough that the
                    # next poll iteration came around with the file's new
                    # mtime != stored mtime → second reload → second
                    # provider rebuild. Bumping the stamp first closes that
                    # window. Wildcard scout 2026-05-07 W1.
                    try:
                        self._last_mtime = user_path.stat().st_mtime
                    except Exception:
                        pass

                    # Only the keys whose value changed get their callback
                    # (dispatch outside the lock: provider rebuilds take seconds).
                    # WARNING (negspace R1#5, 2026-08-31): set() does NOT use the
                    # snapshot-then-dispatch pattern; its dispatch still runs under
                    # self._lock. Convert set() before adding new reload callbacks.
                    self._dispatch_reload_callbacks(before)
            
            except Exception as e:
                logger.error(f"File watcher error: {e}")
                time.sleep(5)  # Back off on errors
        
        logger.info("File watcher stopped")
    
    def _dispatch_reload_callbacks(self, before):
        """After a reload from disk, call a key's reload callback only when that
        key's value changed. Every callback used to fire on ANY outside write,
        so an unrelated edit rebuilt TTS mid-sentence and reloaded Whisper
        (2026-10-16). Snapshot under the lock, dispatch outside it."""
        with self._lock:
            changed = [(key, cb, self._config.get(key))
                       for key, cb in self._reload_callbacks.items()
                       if key in self._config and self._config.get(key) != before.get(key)]
        if changed:
            logger.info("Settings changed on disk with reload callbacks: " + ", ".join(k for k, _, _ in changed))
        for key, callback, value in changed:
            try:
                callback(value)
            except Exception as e:
                logger.error(f"Callback failed for {key}: {e}")

    def start_file_watcher(self):
        """Start the background file watcher thread"""
        if self._watcher_thread is not None and self._watcher_thread.is_alive():
            logger.warning("File watcher already running")
            return
        
        self._watcher_running = True
        self._watcher_thread = acting.house(
            target=self._file_watcher_loop,
            daemon=True,
            name="SettingsFileWatcher"
        )
        self._watcher_thread.start()
        logger.info("File watcher thread started")
    
    def stop_file_watcher(self):
        """Stop the background file watcher thread"""
        if self._watcher_thread is None:
            return
        
        self._watcher_running = False
        if self._watcher_thread.is_alive():
            self._watcher_thread.join(timeout=5)
        logger.info("File watcher stopped")
    
    def remove_user_override(self, key):
        """
        Remove a user override for a key, reverting to default.
        
        Args:
            key: Setting key to remove override for
            
        Returns:
            bool: True if removed, False if no override existed
        """
        with self._lock:
            if key in self._user:
                del self._user[key]
                self._merge_settings()
                # Directly remove from file instead of using save()
                self._remove_key_from_file(key)
                logger.info(f"Removed user override for '{key}'")
                return True
            return False
    
    def _remove_key_from_file(self, key):
        """Remove a specific key from the user settings file"""
        user_path = paths.user('settings.json', base=self.BASE_DIR)
        try:
            if not user_path.exists():
                return
            
            # found and removed, the file is written; not there, nothing is
            if self._write(lambda nested: self._remove_from_nested(nested, key)):
                logger.debug(f"Removed '{key}' from settings file")
        except Exception as e:
            logger.error(f"Failed to remove key from file: {e}")
    
    def _remove_from_nested(self, nested, target_key):
        """Recursively remove a key from nested dict structure"""
        # Check root level first
        if target_key in nested:
            del nested[target_key]
            return True
        
        # Search in nested categories
        for cat_key, cat_value in list(nested.items()):
            if cat_key.startswith('_'):
                continue
            if isinstance(cat_value, dict) and not self._is_config_object(cat_key):
                if target_key in cat_value:
                    del cat_value[target_key]
                    # Clean up empty categories
                    if not cat_value or all(k.startswith('_') for k in cat_value):
                        del nested[cat_key]
                    return True
        return False
    
    # Make this act like a module for attribute access
    def __getattr__(self, key):
        """Allow settings.KEY_NAME access"""
        if key.startswith('_'):
            return object.__getattribute__(self, key)
        with self._lock:
            if key in self._config:
                return self._config[key]
        raise AttributeError(f"Setting '{key}' not found")
    
    def __contains__(self, key):
        """Allow 'key in settings' checks"""
        with self._lock:
            return key in self._config
    
    def __repr__(self):
        return f"<SettingsManager: {len(self._config)} settings>"


# Create singleton instance
settings = SettingsManager()