# sapphire.py - Sapphire Voice Assistant Core Application
import os
import sys
import time
import signal
import threading
import subprocess
import errno
from pathlib import Path

from core import paths as _paths      # where user/ is: standard library only, touches nothing

# One Sapphire per user/ (2026-10-16): a bare `python sapphire.py` takes the
# instance lock itself; under main.py the runner already holds it and says so
# ("v2:<pid>"). A runner from before the lock moved (a bare pid) holds only the
# old file, so the child takes the new lock itself (hunt 20).
if __name__ == "__main__" and not os.environ.get('SAPPHIRE_INSTANCE_LOCK', '').startswith('v2:'):
    from core.single_instance import acquire_or_exit as _acquire_or_exit
    _instance_lock = _acquire_or_exit(Path(__file__).parent, who='sapphire.py')

# THE SLOT: every decision about the data folder's layout is made here, by
# this process (always the code on disk; the runner is whatever was on disk
# when IT started), with the instance lock held, before the first import that
# creates a folder (the logging import below makes twelve).
# A newer Sapphire may have moved user/ into a layout this version cannot
# read: refuse and leave it as it is. Exit 44 = the runner does not restart on
# it (in a container it stays up and serves a page that says why). The lock
# comes first since 2.18: what the slot will do next (taking a moved folder
# back, on a go-ahead) must never be done by two processes at once. Taking
# the lock removes an old lock file from user/ and nothing else.
if __name__ == "__main__":
    # First: a person may have asked for a folder a newer Sapphire moved to be
    # taken back (tools/rollback.py writes the go-ahead), or a taking-back is
    # half done. It is done here and nowhere else (core/rollback.py); when it
    # ends well the folder is this version's again and the start goes on.
    from core import rollback as _rollback
    try:
        _version = (Path(__file__).parent / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        _version = '0'
    _stop = _rollback.in_the_slot(_paths.user(), _version, log=_rollback.to_console)
    if _stop is not None:
        sys.exit(_stop)
    # A restore that was stopped with the data folder set aside: there is no
    # folder under its name, and the first import below would make an empty
    # one (the runner asks this too; a start WITHOUT the runner did not).
    from core import restore as _restore
    _stranded = _restore.stranded()
    if _stranded:
        _rollback.to_console(_stranded)
        sys.exit(1)
    from core import layout as _layout
    _moved = _layout.moved_to(_paths.user())
    if _moved:
        print(_layout.refusal(_moved), file=sys.stderr, flush=True)
        sys.exit(_layout.stop_code(_moved))
    # And the files inside it: a newer Sapphire that keeps them in a newer
    # form says so in the folder's stamp (core/datastamp.py).
    from core import datastamp as _datastamp
    _gen = _datastamp.newer_generation(_paths.user())
    if _gen:
        print(_datastamp.refusal(_gen, str((_datastamp.read(_paths.user()) or {}).get('version') or '')),
              file=sys.stderr, flush=True)
        sys.exit(44)

# Windows: Set event loop policy before ANY asyncio usage (imports like FastAPI trigger it)
if sys.platform == 'win32':
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

# Quiet-egress env (negspace hunt 2026-08-31): tiktoken caches its BPE
# file in the system temp dir — tmpfs on many boxes, so it re-downloaded
# from openaipublic.blob.core.windows.net every reboot. Point it at a
# persistent user/ dir (tiktoken mkdirs it). HF telemetry UA is pure
# phone-home; off unconditionally. setdefault — a user's own env wins.
os.environ.setdefault("TIKTOKEN_CACHE_DIR",
                      str(_paths.user("cache", "tiktoken")))
os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
# Hugging Face serves a large file two ways. The newer one (xet) talks to a
# second server and, when that server cannot be reached, hangs for minutes
# with no timeout of ours (a first Whisper download: 19 minutes at 0%,
# 2026-11-24). The classic path times out in seconds and is plenty fast for a
# model fetched once, so it is the default for every hub call in this process
# and its children. The downloads a person waits on go through core/hf_fetch.py,
# which still tries xet second. setdefault: a user's own choice wins.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
# Windows MAX_PATH safety: HuggingFace's cache nests ~120 chars deep under the
# profile dir and overflows 260 with a long username. Must be set HERE, before
# the TTS server spawns with a copy of this env — it used to live in
# core/embeddings, imported only when the memory plugin loaded (after Kokoro
# had cached into the deep path), so the first monitor restart re-downloaded
# the model. setdefault: a user's own HF_HOME wins. (Windows scout 2026-09-20)
if sys.platform == 'win32':
    os.environ.setdefault("HF_HOME", str(_paths.user("models", "hf")))

# CRITICAL: Import logging setup FIRST before any core modules
try:
    import core.sapphire_logging
except OSError:
    # The first things a start makes are the log folder and the log. A data
    # folder that cannot be written (in Docker: a mount Docker made as root
    # because the folders were not there) ended here in a traceback about a
    # missing log file, five times, and in a container for ever. Asked only
    # now that the start HAS failed (core/paths.py unwritable): words and exit
    # 44, which the runner does not restart on and a container shows as a page.
    _why = _paths.unwritable() if __name__ == "__main__" else ''
    if not _why:
        raise
    try:
        print(_why, file=sys.stderr, flush=True)
    except UnicodeError:                    # a folder name the console's code page cannot print
        print(_why.encode('ascii', 'backslashreplace').decode('ascii'), file=sys.stderr, flush=True)
    sys.exit(44)
import logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Restart signaling
_restart_requested = False
_shutdown_requested = False

def _switches_closing():
    """A provider switch this exit cuts short is not a failed one: its pick is
    kept and runs again at the next boot (core/provider_switch.py). Only sets
    a flag: safe from a signal handler."""
    try:
        from core import provider_switch
        provider_switch.closing()
    except Exception:
        pass

def request_restart():
    """Signal that a restart has been requested."""
    global _restart_requested
    _restart_requested = True
    _switches_closing()
    logger.info("Restart requested - will exit with code 42")

def request_shutdown():
    """Signal that a clean shutdown has been requested."""
    global _shutdown_requested
    _shutdown_requested = True
    _switches_closing()
    logger.info("Shutdown requested")

# Bootstrap user files before any modules try to load them
from core import acting
from core.setup import ensure_prompt_files, ensure_chat_defaults
ensure_prompt_files()
ensure_chat_defaults()

# Whose data folder this is (core/person.py): the id is written here, once,
# before anything below could want to stamp a row with it.
from core import person as _person
_person.ensure()

# Run data migrations (e.g. persona -> character rename)
from core.migration import run_all as run_migrations
run_migrations()

# The folder is now opened by this version: say so in its stamp
# (core/datastamp.py). What ran on it before is read first: an older Sapphire
# on data a newer one has used is said once, further down, when there is a
# place to say it.
from core import datastamp as _datastamp_w
try:
    _this_version = (Path(__file__).parent / 'VERSION').read_text(encoding='utf-8').strip()
except OSError:
    _this_version = ''
_data_seen_newer = _datastamp_w.newer_version(_paths.user(), _this_version) if _this_version else ''
if _this_version and not _datastamp_w.write(_paths.user(), _this_version):
    logger.warning("The data folder's version stamp (user/.stamp.json) could not be written")

# Wrap all further imports to catch errors
try:
    from core.stt import AudioRecorder as WhisperRecorder
    from core.stt.stt_null import NullWhisperClient
    from core.stt.providers import get_stt_provider
    from core.chat import LLMChat, ConversationHistory
    from core.api_fastapi import app, set_system
    from core.settings_manager import settings
    from core.credentials_manager import credentials  # noqa: F401 — init early to migrate keys from settings.json
    from core.ssl_utils import get_ssl_context
    import config
    import uvicorn
except Exception as e:
    logger.critical(f"FATAL: Import error during startup: {e}", exc_info=True)
    sys.exit(1)

# The settings file is written here and by nobody's start-up but this one:
# building a settings manager writes nothing (the runner, the Kokoro child and
# dev tools all build one). AFTER the credentials import above: a key still in
# an old settings.json has to be read out by that store before any migration
# rewrites the file.
settings.persist_boot()

# An older Sapphire on data a newer one has used (a downgrade by hand, a newer
# backup restored): said once per pair of versions. It is only said: a newer
# version whose files this one cannot read is refused before this line
# (core/datastamp.py), so what is here reads the same in both.
if _data_seen_newer:
    logger.warning(f"This data was last used by Sapphire {_data_seen_newer}; this is {_this_version}")
    try:
        from core import notify as _notify_stamp
        _notify_stamp.notify(
            f"This data was used by a newer Sapphire ({_data_seen_newer})", 'warning',
            f"This is version {_this_version}. Your data was last used by {_data_seen_newer}. It opens the same in "
            f"both, but anything only the newer version knows about is not shown or used here. Updating puts it back.",
            source='core', key=f"older-code:{_this_version}:{_data_seen_newer}", once=True,
            go={'view': 'settings', 'tab': 'dashboard'})
    except Exception as _e:
        logger.debug(f"older-code notice not posted: {_e}")

# Proxy env — stamped BEFORE anything spawns or dials out. Fail-closed:
# SOCKS on + broken proxy = loud request failures, never silent direct
# traffic. Daemon subprocesses inherit via dict(os.environ) at spawn.
# (SOCKS-for-all, 2026-08-31)
from core.socks_proxy import apply_proxy_env
try:
    apply_proxy_env()
except Exception as _e:
    logger.error(f"apply_proxy_env failed at boot: {_e}")

from core.process_manager import ProcessManager, kill_process_on_port

from core import prompts
from core.event_bus import publish, Events
from core.toolsets import toolset_manager


# Ensure wakeword models exist (downloads if needed)
if config.WAKE_WORD_ENABLED:
    from core.setup import ensure_wakeword_models
    ensure_wakeword_models()


class VoiceChatSystem:
    def __init__(self):
        start_time = time.time()
        self.is_listening = False
        self.current_session = None
        # One blocking turn at a time PER PERSON (the REST and wake-word doors).
        # It was one lock for the house: a second person's turn came back empty
        # and silent while the first one's ran (hunt, v3 rung 4).
        self._processing_locks = {}
        self._processing_guard = threading.Lock()
        self._web_active_count = 0  # Ref-counted wakeword suppression during web UI activity
        self._web_active_stamp = 0.0  # last inc time -- TTL guard against stranded counts (N3)
        # Conversation mode (v3): live flag + audio-session handle. The switch's
        # last choice persists as CONVERSATION_LAST_MODE (ConversationManager.resume).
        self.conversation_mode_enabled = False
        self.conversation_session = None
        self.conversation_source = None      # "local" | "browser" | None
        # Whose a BROWSER session is: a tab's own microphone, so one person's.
        # (The local mic's is the house's.) One browser session runs at a time;
        # only its person's socket may adopt it or switch it off.
        self.conversation_owner = None
        self._conversation_manager = None  # lazy ConversationManager (true speech mode)

        self.history = ConversationHistory(max_history=config.LLM_MAX_HISTORY)

        base_dir = Path(__file__).parent.resolve()

        # Initialize TTS via provider system
        self.tts_server_manager = None
        self._voices_held = {}                # voice engines kept running beside her own (hold_voice): key -> who holds it
        self._voice_holds = threading.RLock()     # one hold, release or stop of a held engine at a time, start to finish
        self._kokoro_gen = 0                  # bumped by every Kokoro start/stop: a fetch thread spawns only for its own generation
        self._kokoro_lock = threading.Lock()
        self._kokoro_server = threading.RLock()     # one start or stop of the worker at a time (a hold beside a switch started two)
        tts_provider = getattr(config, 'TTS_PROVIDER', 'none')
        # Legacy compat: if TTS_PROVIDER missing but TTS_ENABLED is true, assume kokoro
        if tts_provider == 'none' and getattr(config, 'TTS_ENABLED', False):
            tts_provider = 'kokoro'
        self._init_tts_provider(tts_provider, base_dir)

        # Audio backend detached (no sound server / no libportaudio)? Land it
        # in the boot-errors lane so the UI toasts it -- boot used to die here.
        from core.audio import backend as _audio_backend
        _audio_backend.publish_boot_error()

        self.llm_chat = LLMChat(self.history, system=self)

        # Vaulted chats Phase 3 (ruling F2): hook runner resolves each fire's
        # effective chat + privacy through the session manager; private turns
        # then reach only privacy_aware plugins.
        from core.hooks import hook_runner as _hr
        _llm = self.llm_chat                    # asked for its manager at each call: the manager is a door, not a thing to keep

        def _resolve_privacy(name=None):
            # name given (a fire site pre-stamped it — stream-brain override
            # lane): resolve THAT chat's privacy; an unknown name fails
            # CLOSED. No name: the active/override chat as before.
            # (S1 #7 / wave-3 B2, 2026-08-31)
            _sm = _llm.session_manager
            if name is not None:
                s = _sm.get_settings_for(name)
                return (name, True if s is None else bool(s.get('private_chat')))
            return (_sm._effective_chat_name(),
                    bool((_sm.get_chat_settings() or {}).get('private_chat')))

        _hr.set_privacy_resolver(_resolve_privacy)

        self._hand_back_game_chat()
        self._prime_default_prompt()
        self._apply_initial_chat_settings()
        self.init_components()

        # Agent system — background workers (types registered by plugins during scan)
        from core.agents import AgentManager
        import core.agents as agents_module
        self.agent_manager = AgentManager()
        agents_module.agent_manager = self.agent_manager
        logger.info("Agent manager initialized")

        # Load plugins (hooks, voice commands, tools, etc.)
        _plugins_scanned = False
        try:
            from core.plugin_loader import plugin_loader
            plugin_loader.scan(function_manager=self.llm_chat.function_manager)
            _plugins_scanned = True
        except Exception as e:
            logger.critical(f"Plugin loader failed — ALL plugins unavailable: {e}", exc_info=True)
            try:
                plugin_loader.report_load_error({
                    'plugin': 'plugins', 'title': 'Plugins did not load',
                    'error': f"The plugin loader failed, so no plugin is running (memory and tools included): {e}",
                    'hint': 'see the log, then restart'})
            except Exception:
                pass

        # Personas from before "a scope a persona doesn't name is off": write
        # down what they had (once per personas file). Needs the plugins'
        # scopes, so not on a boot where the loader itself failed.
        if _plugins_scanned:
            try:
                from core.personas import persona_manager
                persona_manager.pin_absent_scopes()
            except Exception as e:
                logger.error(f"Persona scope pin failed (tried again next boot): {e}")

        # Re-derive proxy env now that plugins have registered their
        # direct hosts (register_direct_hosts): the boot stamp ran
        # pre-scan, so NO_PROXY lacked LAN-gear names. This is the belt
        # for unmigrated raw-requests callers and for plugin daemons
        # spawned post-boot (they inherit env). Zero-edit self-heal --
        # no install ever needs a manual bypass entry. 2026-09-01.
        try:
            from core.socks_proxy import apply_proxy_env as _ape
            _ape()
        except Exception as e:
            logger.error(f"post-scan apply_proxy_env failed: {e}")

        # Re-prime the prompt if the active chat wears a PACK-owned one
        # (story prompts like 'rose', pack monoliths): _prime_default_prompt
        # ran before the scan, so those names couldn't resolve yet and boot
        # fell to the hardcoded fallback until the next chat activation.
        # Mirrors the toolset resync plugin_loader already does. 2026-08-03.
        self.reprime_pack_prompt(moment="after plugin scan")

        # Essential-plugin boot assertion — a plugin with manifest.essential=true
        # MUST be loaded or we scream loud. essential can also be a GROUP STRING
        # (e.g. "memory" on both the classic memory plugin and mindpalace): the
        # group is satisfied if ANY plugin sharing that string loaded, so
        # mutually-exclusive alternates don't false-alarm. Silent boot without
        # memory/core tools is worse than refusing to work. (Doesn't raise —
        # degraded-mode is still better than dead — but surfaces the failure to
        # the UI and logs.)
        self._missing_essential_plugins = []
        try:
            from core.plugin_loader import plugin_loader as _pl
            _loaded_groups = {
                _i["manifest"].get("essential")
                for _i in _pl._plugins.values()
                if _i.get("loaded") and isinstance(_i.get("manifest", {}).get("essential"), str)
            }
            _groups = {}      # group string -> alternates, none of which loaded
            for _name, _info in _pl._plugins.items():
                _ess = _info.get("manifest", {}).get("essential")
                if not _ess or _info.get("loaded"):
                    continue
                if isinstance(_ess, str):
                    if _ess not in _loaded_groups:
                        _groups.setdefault(_ess, []).append(_name)
                    continue  # An alternate in the same group carries the load
                self._missing_essential_plugins.append(_name)
                # verify_msg is a STATUS, not a failure: a disabled plugin with
                # a good signature carries verify_msg="verified" — printing that
                # as the reason sent debugging the wrong way (2026-07-16).
                if not _info.get("enabled"):
                    reason = "disabled"
                elif _info.get("verify_msg") and _info.get("verify_msg") != "verified":
                    reason = _info.get("verify_msg")
                else:
                    reason = "load failed"
                logger.critical(
                    f"ESSENTIAL PLUGIN NOT LOADED: '{_name}' — reason: {reason}. "
                    f"Sapphire is running in degraded mode. Fix: re-sign the plugin "
                    f"(python tools/sign_plugin.py core/plugins/{_name}) or set ALLOW_UNSIGNED_PLUGINS=true."
                )
                print(f"\n{'='*60}\nSAPPHIRE WARNING: Essential plugin '{_name}' did not load ({reason})\nRunning in degraded mode — memory/core tools unavailable.\n{'='*60}\n", flush=True)
                # The boot-toast lane is what the UI actually shows (the event
                # below has no consumer, row 19, 2026-10-16).
                try:
                    if not any(e.get('plugin') == _name for e in _pl._load_errors):
                        _pl.report_load_error({
                            'plugin': _name,
                            'error': f"essential plugin did not load ({reason}); memory/core tools are unavailable",
                            'hint': f"python tools/sign_plugin.py core/plugins/{_name}, or ALLOW_UNSIGNED_PLUGINS=true, then restart",
                        })
                except Exception:
                    pass
            for _group, _names in _groups.items():
                # A whole group off is ONE failure, not one "re-sign the plugin"
                # per alternate: for the memory pair it is nearly always a
                # choice (classic turned off before the palace existed), and
                # the fix is a switch, not a signature (hunt 2026-11-01, A7).
                self._missing_essential_plugins.extend(_names)
                _rows = {n: _pl._plugins[n] for n in _names}
                _titles = " and ".join(r["manifest"].get("short_name") or n for n, r in _rows.items())
                # Blocked, not chosen: scan already marks a blocked plugin
                # enabled=False, so the signal is its verify_msg or a load
                # error row (hunt of the hunt 2026-11-01, H10).
                _broken = [n for n, r in _rows.items()
                           if r.get("verify_msg") not in (None, "verified")
                           or any(e.get("plugin") == n for e in _pl._load_errors)]
                if _broken:
                    _why = "; ".join(f"{n}: {r.get('verify_msg') if r.get('verify_msg') not in (None, 'verified') else 'load failed'}"
                                     for n, r in _rows.items() if n in _broken)
                    _err = f"No {_group} engine loaded ({_why}); memory tools are unavailable"
                    # The folder it is really in: an engine may be the person's
                    # own install, and the hint named core's folder for it.
                    _folder = _rows[_broken[0]].get("path")
                    try:
                        _folder = os.path.relpath(str(_folder)) if _folder else f"core/plugins/{_broken[0]}"
                    except ValueError:
                        _folder = str(_folder)
                    _hint = (f"python tools/sign_plugin.py {_folder}, or "
                             "ALLOW_UNSIGNED_PLUGINS=true, then restart")
                    logger.critical(f"ESSENTIAL GROUP NOT LOADED: {_group} — {_why}. Sapphire is running in degraded mode.")
                    print(f"\n{'='*60}\nSAPPHIRE WARNING: no {_group} engine loaded ({_why})\nRunning in degraded mode — memory tools unavailable.\n{'='*60}\n", flush=True)
                    _title = f"No {_group} engine is running"
                elif _group == "memory" and _pl.classic_waiting():
                    # Her engine was classic memory, which left core: its rows
                    # are on disk and nothing has been touched (v3 rung 3I).
                    _n = _pl.classic_waiting().get("rows")
                    _err = ("Memory (legacy) is no longer part of Sapphire, so she has no memory engine right now. "
                            + (f"The {_n} memories, people and goals it kept are on disk" if _n
                               else "One of its databases could not be read, so what it kept was not counted")
                            + ", and nothing has been changed")
                    _hint = "one button brings them into Mind Palace: Notifications, or the Mind page"
                    _title = None       # said by its own row, the one with the button (core/memory_waiting.py)
                    logger.warning(f"{_err}. {_hint}.")
                else:
                    _off = f"{_titles} is off" if len(_rows) == 1 else f"{_titles} are both off"
                    _err = f"No {_group} engine is on: {_off}, so Sapphire has no memory"
                    _hint = ("Settings › Plugins turns it on" if len(_rows) == 1
                             else "Settings › Plugins turns one on (only one runs at a time)")
                    _title = f"No {_group} engine is running"
                    logger.warning(f"{_err}. {_hint}.")
                try:   # keyed by the group, not a member's id (classic's id IS the group word)
                    _key = f"{_group} engine"
                    if _title and not any(e.get('plugin') == _key for e in _pl._load_errors):
                        _pl.report_load_error({'plugin': _key, 'error': _err, 'hint': _hint, 'title': _title})
                except Exception:
                    pass
            if self._missing_essential_plugins:
                try:
                    from core.event_bus import publish, Events
                    publish(Events.SYSTEM_WARNING if hasattr(Events, 'SYSTEM_WARNING') else 'system_warning',
                            {"type": "missing_essential_plugins", "plugins": self._missing_essential_plugins})
                except Exception:
                    pass
        except Exception as _e:
            logger.warning(f"Essential-plugin check failed: {_e}")
        # Classic memory waiting for its import: the row with the one button,
        # or that row taken away when nothing waits (v3 rung 3I).
        try:
            from core import memory_waiting
            memory_waiting.offer()
        except Exception as _e:
            logger.warning(f"Memory import offer skipped: {_e}")

        # No toolset is applied at boot (v3 rung 4-6d): nothing in the process
        # holds "the enabled tools". Each turn resolves its tools from its
        # chat's stored settings when it runs (core/brain.py), so plugin tools
        # registered by the scan above are simply there. The block that stood
        # here re-applied the open chat's toolset after the scan, and its
        # history (a name resolved before its plugin loaded, 'Enabled: []' on
        # Prime, 2026-08-19) is the history of keeping a second copy.
        self._say_open_tools()

        # SWITCH MEANS APPLY (2026-08-22): from here on, every successful
        # set_active_chat applies the landing chat's settings to the brain
        # via apply_on_switch. The vault-lock eviction switched the store
        # and left the FM on the private chat's toolset while the sidebar
        # painted the landing chat's (Prime, 2026-08-22). Installed HERE,
        # after the plugin scan: the two boot switches (game-chat handback,
        # boot eviction) ran pre-scan, before plugin prompts exist. Captures
        # self — get_system() raises 503 until the server is up.
        self._hook_the_switch()

        # RAG orphan cleanup runs AFTER plugin_loader.scan() (Phase 4 reorder).
        # Previously this ran at line 100, BEFORE plugin loading, which meant it
        # imported memory/knowledge via the regular Python import path before the
        # plugin loader had a chance to install the exec'd module in sys.modules.
        # That created a double-module hazard (Scout 3 L1). Now cleanup runs in a
        # fully-initialized environment — memory plugin is registered, sys.modules
        # has the canonical entry, and the import here resolves to the SAME module
        # the plugin loader registered.
        self._cleanup_orphaned_rag()

        # Wire reload callbacks for provider keys so live singletons swap
        # when settings change. Without this, plugin_loader.unload_plugin
        # sets TTS_PROVIDER='none' on disk but the live TTSClient keeps
        # the disabled plugin's provider — user sees "voice was working,
        # I disabled an unrelated plugin, now silent" with no log line.
        # subsystem-integrity scout 2026-05-07 #1.
        # The callbacks ENQUEUE a switch job (core/provider_switch.py,
        # 2026-10-22): they fire inside settings._lock, where a switch that
        # persists would deadlock, and a job gets a notification row.
        try:
            from core.settings_manager import settings as _settings
            from core import provider_switch
            for _key in ('TTS_PROVIDER', 'STT_PROVIDER', 'EMBEDDING_PROVIDER'):
                _settings.register_reload_callback(_key, provider_switch.enqueue(_key))
            logger.info("Provider reload callbacks registered (TTS/STT/EMBEDDING)")
        except Exception as _e:
            logger.warning(f"Failed to register provider reload callbacks: {_e}")

        # Apply persisted LOG_LEVEL + register hot-reload. Boot defaults to
        # INFO via sapphire_logging; the saved setting takes over here.
        try:
            from core.sapphire_logging import set_log_level
            from core.settings_manager import settings as _settings
            set_log_level(getattr(config, 'LOG_LEVEL', 'INFO'))
            _settings.register_reload_callback('LOG_LEVEL', set_log_level)
        except Exception as _e:
            logger.warning(f"Failed to apply LOG_LEVEL setting: {_e}")

        logger.info(f"System init took: {(time.time() - start_time)*1000:.1f}ms")

    @property
    def _web_active(self):
        # TTL guard: the counter is a one-way ratchet -- one lost decrement
        # (tab killed mid-record, release path threw) used to suppress the
        # wakeword FOREVER; a restart "fixed" it, so it read as a flake.
        # Every legit hold refreshes the stamp (press inc + the transcribe
        # route's own inc), so 15 min of silence = stale, not busy.
        # (negspace N3, 2026-08-31)
        return (self._web_active_count > 0
                and (time.time() - self._web_active_stamp) < 900)

    def web_active_inc(self):
        self._web_active_count += 1
        self._web_active_stamp = time.time()

    def web_active_dec(self):
        self._web_active_count = max(0, self._web_active_count - 1)

    # The steps below are each person's own (their open chat, their outfit,
    # their documents). Boot is the house's and names nobody, so each runs
    # once for every person, as that person (acting.each).
    @acting.each('boot')
    def _say_open_tools(self):
        try:
            from core import brain
            _shown = brain.tools_shown(self.llm_chat.function_manager, brain.open_brain(self.llm_chat))
            logger.info(f"The open chat's toolset after the plugin scan: '{_shown['name']}' "
                        f"({_shown['function_count']} functions)")
        except Exception as e:
            logger.debug(f"open chat's tools not read at boot: {e}")

    @acting.each('boot')
    def _hook_the_switch(self):
        from core.api_fastapi import apply_on_switch
        self.llm_chat.session_manager.on_switched = (
            lambda name, settings, gen: apply_on_switch(self, name, settings, gen))

    @acting.each('boot')
    def _cleanup_orphaned_rag(self):
        """Remove RAG scopes for chats that no longer exist."""
        try:
            from core import documents
            # include_hidden: boot always comes up vault-sealed, so the plain
            # list omits vaulted chats — treating them as orphans would DELETE
            # their RAG documents. A sweep that deletes must never run blind.
            chat_names = [c["name"] for c in
                          self.llm_chat.session_manager.list_chat_files(include_hidden=True)]
            documents.sweep_orphans(chat_names)
        except Exception as e:
            logger.warning(f"RAG orphan cleanup failed: {e}", exc_info=True)

    @acting.each('boot')
    def _hand_back_game_chat(self):
        """Boot with a game/story chat still active → hand Chat back to a
        normal chat first.

        The Game Room hands back when you leave it deliberately, but a closed
        tab never runs that cleanup — so the game chat stayed active and the
        NEXT boot primed her in-costume (a story role) with the story's
        empty toolset, and wakeword/voice landed in the story transcript
        (finding 4.6). Runs before the prompt/toolset prime so both read the
        chat we actually want."""
        try:
            sm = self.llm_chat.session_manager
            active = sm.get_active_chat_name()
            if not active:
                return
            chats = sm.list_chat_files()          # newest first
            here = next((c for c in chats if c["name"] == active), None)
            if not here or here.get("mode") != "game":
                return
            target = next((c["name"] for c in chats
                           if c["name"] != active and not c.get("mode")
                           and not c.get("archived") and not c.get("private_chat")),
                          "default")
            if sm.set_active_chat(target):
                logger.info(f"Boot: game chat '{active}' was still active "
                            f"(tab closed mid-game) — handed Chat back to '{target}'")
        except Exception as e:
            logger.warning(f"Boot game-chat handback skipped: {e}")

    @acting.each('boot')
    def reprime_pack_prompt(self, moment="late registration"):
        """Put the open chat's outfit on the person once its prompt is in the
        prompt registry. Boot calls it after the plugin scan; late registrars
        (game-room's costume re-merge lands on a retry thread AFTER this,
        because costumes now live in the chat DB behind get_system — hunt
        2026-08-17 P1) call it again once their names exist. Idempotent: no-op
        when that outfit is already on. Only an assembled preset has pieces
        to put on; the chat's TURNS need nothing from here (they build their
        prompt from the registry when they run)."""
        try:
            from core import prompts as _prompts
            _want = (self.llm_chat.session_manager.get_chat_settings() or {}).get('prompt')
            if _want and _prompts.get_active_preset_name() != _want:
                _pd = _prompts.get_prompt(_want)
                if isinstance(_pd, dict):
                    if _want in _prompts.prompt_manager.full_scenario_presets():
                        if not _prompts.apply_scenario(_want):
                            logger.warning(f"Pack preset '{_want}' failed to apply "
                                           f"cleanly — pieces may be stale")
                        logger.info(f"Re-primed prompt '{_want}' ({moment})")
                else:
                    # Never silent (Sapph-not-Rose bug, 2026-08-05): the chat
                    # wants a name no pack registered — its turns wear the
                    # `default` outfit until the name is there (core/brain.py).
                    logger.warning(f"Prompt re-prime ({moment}): chat wants "
                                   f"'{_want}' but no such name is registered — "
                                   f"its turns wear `default` until it is")
        except Exception as e:
            logger.warning(f"Prompt re-prime ({moment}) failed: {e}")

    @acting.each('boot')
    def _prime_default_prompt(self):
        try:
            import json
            from pathlib import Path

            # Priority 1: active chat's saved prompt setting
            prompt_name = None
            try:
                chat_settings = self.llm_chat.session_manager.get_chat_settings()
                prompt_name = chat_settings.get('prompt')
                if prompt_name:
                    logger.info(f"Startup prompt from chat settings: '{prompt_name}'")
            except Exception:
                pass

            # Priority 2: chat_defaults.json
            if not prompt_name:
                chat_defaults_path = _paths.user("settings", "chat_defaults.json")
                if chat_defaults_path.exists():
                    with open(chat_defaults_path, 'r', encoding='utf-8') as f:
                        defaults = json.load(f)
                        prompt_name = defaults.get('prompt', 'sapphire')
                else:
                    prompt_name = 'sapphire'
                logger.info(f"Startup prompt from defaults: '{prompt_name}'")

            prompt_details = prompts.get_prompt(prompt_name)
            if not prompt_details:
                raise ValueError(f"Prompt '{prompt_name}' not found")

            # The open chat's outfit goes on the person (an assembled preset's
            # pieces: what a chat on `default` then renders). A monolith has
            # none; nothing else is "primed": a turn builds its own prompt.
            if prompt_name in prompts.prompt_manager.full_scenario_presets():
                if not prompts.apply_scenario(prompt_name):
                    logger.warning(f"Preset '{prompt_name}' failed to apply cleanly "
                                   f"at boot — pieces may be stale")
            logger.info(f"System primed with '{prompt_name}' prompt.")
        except Exception as e:
            # A missing NAME may be a plugin-pack prompt (story 'rose',
            # pack monoliths) that registers during the scan a moment from
            # now — the post-scan re-prime picks it up. Only that case is
            # routine; anything else is still a real error. 2026-08-03.
            if isinstance(e, ValueError) and "not found" in str(e):
                logger.warning(f"Prompt not primed yet ({e}) — pack prompts register "
                               f"during plugin scan; re-prime follows. `default` until then.")
            else:
                logger.error(f"FATAL: Could not prime default prompt: {e}")
            # Nothing is "loaded" here any more: a turn builds its prompt when it
            # runs, and a chat whose prompt is not there wears the `default`
            # outfit (core/brain.py), which is the factory one until something
            # is put on. This used to put a hard-coded four-line persona into a
            # process-wide prompt and call it 'fallback'.

    @acting.each('boot')
    def _apply_initial_chat_settings(self):
        """Run the open chat's settings through the SAME apply the chat
        switch uses (_apply_chat_settings), at boot and after a voice engine
        swap. What that apply still does (v3 rung 4-6d left it nothing
        process-wide to write): an ordinary chat takes vault pieces off the
        person's outfit, and the voice engine hears which voice is coming.

        Prompt is deliberately stripped: _prime_default_prompt owns boot
        prompt (plugin costume prompts may not be registered yet at this
        point — Sapph-not-Rose class).

        Toolset is stripped too: there is no toolset leg any more (a turn
        builds its tools), only its event for the pages, and no page is open
        yet."""
        try:
            settings = self.llm_chat.session_manager.get_chat_settings()
            from core.api_fastapi import _apply_chat_settings
            _skip = ("prompt", "toolset", "ability", "extra_toolsets")
            _apply_chat_settings(self, {k: v for k, v in settings.items() if k not in _skip})
            logger.info("Applied chat settings on startup (runtime apply path)")
        except Exception as e:
            logger.warning(f"Could not apply initial settings: {e}")

    def init_components(self):
        try:
            if config.WAKE_WORD_ENABLED:
                from core.wakeword.audio_recorder import AudioRecorder as RealAudioRecorder
                from core.wakeword.wake_detector import WakeWordDetector as RealWakeWordDetector
                
                self.wake_word_recorder = RealAudioRecorder()
                self.wake_detector = RealWakeWordDetector(model_name=config.WAKEWORD_MODEL)
                self.wake_detector.set_audio_recorder(self.wake_word_recorder)
                self.wake_detector.set_system(self)
                logger.info("Wake word components initialized successfully")
            else:
                from core.wakeword.wakeword_null import NullAudioRecorder, NullWakeWordDetector
                self.wake_word_recorder = NullAudioRecorder()
                self.wake_detector = NullWakeWordDetector(None)
        except Exception as e:
            logger.error(f"Wake word initialization failed: {e}")
            logger.warning("Continuing without wake word functionality")
            from core.wakeword.wakeword_null import NullAudioRecorder, NullWakeWordDetector
            self.wake_word_recorder = NullAudioRecorder()
            self.wake_detector = NullWakeWordDetector(None)
            # Publish a loud warning so the UI can surface "wakeword silently
            # fell back to null." Scout 4 finding: without this event, user
            # thinks wakeword is up (UI toggle says on) but Sapphire is deaf.
            try:
                from core.event_bus import publish, Events
                publish(Events.CONTINUITY_TASK_ERROR, owner=acting.EVERYONE, data={
                    "task": "Wake Word",
                    "error": f"Wake word initialization failed ({type(e).__name__}: {e}). "
                             f"Sapphire booted without wake word detection — "
                             f"check model file and reinitialize via settings.",
                })
                # Also land it in the boot-errors lane (/api/init -> toast):
                # the SSE publish above fires before any tab is connected and
                # nothing is kept for a later one, so it was guaranteed-
                # invisible (negspace N7, 2026-08-31).
                from core.plugin_loader import plugin_loader as _pl_boot
                _pl_boot.report_load_error({
                    "plugin": "wakeword", "title": "Wake word did not start",
                    "error": ("Wake word init failed -- Sapphire booted DEAF. "
                              "Check the wakeword model / settings, then "
                              "re-toggle wake word."),
                })
            except Exception:
                pass
        
        self.whisper_recorder = WhisperRecorder()
        self.whisper_client = NullWhisperClient()
        self.stt_why = None          # words for why STT is down (None = off, or still loading)

    def stop_components(self):
        if hasattr(self, 'wake_detector') and self.wake_detector:
            self.wake_detector.stop_listening()
        if hasattr(self, 'wake_word_recorder') and self.wake_word_recorder:
            self.wake_word_recorder.stop_recording()

    def start_voice_components(self):
        self.wake_word_recorder.start_recording()
        self.wake_detector.start_listening()
        logger.info("Voice components are running.")

    def toggle_wakeword(self, enabled: bool):
        """Hot-swap wakeword components at runtime."""
        from core.wakeword.wakeword_null import NullAudioRecorder, NullWakeWordDetector

        if enabled:
            # Already real? Just resume listening — but verify the mic
            # actually opened: this branch used to return True by
            # construction, green checkbox on a deaf Sapphire (S7-2).
            if not isinstance(self.wake_detector, NullWakeWordDetector):
                logger.info("Wakeword already initialized, resuming")
                ok = self.wake_word_recorder.start_recording()
                if ok is False or getattr(self.wake_word_recorder, 'stream', None) is None:
                    logger.error("Wakeword resume failed — mic did not open")
                    return False
                self.wake_detector.start_listening()
                return True

            # Cold start: ensure models exist, then load real components
            try:
                from core.setup import ensure_wakeword_models
                if not ensure_wakeword_models():
                    raise RuntimeError("Failed to download wakeword models")
                from core.wakeword.audio_recorder import AudioRecorder as RealAudioRecorder
                from core.wakeword.wake_detector import WakeWordDetector as RealWakeWordDetector

                self.wake_word_recorder = RealAudioRecorder()
                self.wake_detector = RealWakeWordDetector(model_name=config.WAKEWORD_MODEL)
                self.wake_detector.set_audio_recorder(self.wake_word_recorder)
                self.wake_detector.set_system(self)
                # The same check as the resume branch above: without it a mic
                # that did not open read as "Wake word listening" on a deaf
                # Sapphire, and every Easy setup starts cold (hunt 2026-11-15).
                ok = self.wake_word_recorder.start_recording()
                if ok is False or getattr(self.wake_word_recorder, 'stream', None) is None:
                    raise RuntimeError("the microphone did not open")
                self.wake_detector.start_listening()
                logger.info("Wakeword hot-started successfully")
                return True
            except Exception as e:
                logger.error(f"Wakeword hot-start failed: {e}")
                self.wake_word_recorder = NullAudioRecorder()
                self.wake_detector = NullWakeWordDetector(None)
                return False
        else:
            # Tear down if real
            if not isinstance(self.wake_detector, NullWakeWordDetector):
                self.wake_detector.stop_listening()
                self.wake_word_recorder.stop_recording()
                logger.info("Wakeword stopped")
            return True

    # ONE start or stop of conversation mode at a time. "Is it on?" and "it is on now" were half a
    # second apart (the wake word is stopped and the mic opened in between), so two starts (a double
    # click, two tabs, the boot's resume racing a click) each opened a microphone and the second
    # overwrote the first: an orphaned mic that went on hearing, and her answering, with the mode shown
    # OFF, until a restart. A re-entrant lock: a start that fails restores the wake word under it.
    _conv_lock = threading.RLock()

    def enter_conversation_mode(self, acquire_audio):
        with self._conv_lock:
            return self._enter_conversation_mode(acquire_audio)

    def enter_conversation_mode_external(self, acquire_audio, source_label="browser"):
        with self._conv_lock:
            return self._enter_conversation_mode_external(acquire_audio, source_label)

    def exit_conversation_mode(self):
        with self._conv_lock:
            return self._exit_conversation_mode()

    def _enter_conversation_mode(self, acquire_audio):
        """Fail-safe handoff INTO conversation mode (v3 Rollout 1 — SAFETY CRITICAL).

        Acquire + verify conversation audio BEFORE committing; on ANY failure the
        wakeword pipeline is restored so Sapphire is NEVER left deaf. This is the
        Rollout-1 acceptance criterion: a conversation-mode failure (incl.
        Windows/WASAPI) must degrade to "feature unavailable," never a broken
        wakeword. The guarantee is pure control flow, so it holds on every OS.

        `acquire_audio` is a zero-arg callable that opens the conversation audio
        session (mic + AEC — filled in by Rollout 2 / the browser intake) and
        returns a session object (optional `.close()`); it may raise. Returns
        True if conversation mode is now active, else False.
        """
        from core.wakeword.wakeword_null import NullWakeWordDetector
        from core.event_bus import publish, Events

        if isinstance(self.wake_detector, NullWakeWordDetector):
            logger.warning("[CONV] wakeword not active — cannot enter conversation mode")
            return False
        if self.conversation_mode_enabled:
            return True

        # Phase 1: release the mic. Two INPUT streams on one device corrupt
        # (wake_detector.py:254), so the wakeword mic must be CLOSED before
        # conversation audio opens its own. Reversible via _restore_wakeword.
        try:
            self.wake_detector.stop_listening()
            self.wake_word_recorder.stop_recording()
        except Exception as e:
            logger.error(f"[CONV] could not release wakeword mic ({e}); restoring, aborting")
            self._restore_wakeword()
            return False
        # Phase 2: acquire + verify conversation audio. The just-released wakeword
        # device can take a moment to free (PipeWire/WASAPI lag well past any fixed
        # wait), so settle + retry with backoff rather than one blind attempt.
        # ANY final failure -> restore wakeword (Sapphire is never left deaf).
        session = None
        last_err = None
        for attempt in range(3):
            time.sleep(0.2 * (attempt + 1))     # 0.2, 0.4, 0.6 — settle, then escalating backoff
            try:
                session = acquire_audio()
                if session is None:
                    raise RuntimeError("acquire_audio returned None")
                break
            except Exception as e:
                last_err = e
                logger.warning(f"[CONV] audio acquire attempt {attempt + 1}/3 failed ({e})")
        if session is None:
            logger.error(f"[CONV] audio acquisition failed after retries ({last_err}); restoring wakeword")
            self._restore_wakeword()
            return False

        # Phase 3: commit — only now is the wakeword fully yielded.
        self.conversation_session = session
        self.conversation_mode_enabled = True
        self.conversation_source = "local"
        publish(Events.CONVERSATION_MODE_CHANGED, {"enabled": True, "source": "local"})
        logger.info("[CONV] conversation mode ON — wakeword suppressed")
        return True

    def _enter_conversation_mode_external(self, acquire_audio, source_label="browser"):
        """Fail-safe handoff into the OPERATOR's external conversation mode (browser
        mic — their own audio transport, not the server mic). Phone calls do NOT come
        through here anymore: they run as manager external sessions (Phase II), never
        touching this flag or the wakeword.

        No server-device conflict: wakeword is paused if it's running (she shouldn't
        wake-trigger mid-conversation) but a missing/disabled wakeword does NOT block —
        a headless box must still take browser/phone calls. No settle/retry: nothing
        contends for a device. On any acquire failure the wakeword is restored (no-op
        if it was Null) — same never-left-deaf guarantee as local. `source_label` tags
        the mode ('browser' | 'phone' | ...) for the UI + mutual exclusion.
        """
        from core.wakeword.wakeword_null import NullWakeWordDetector
        from core.event_bus import publish, Events

        if self.conversation_mode_enabled:
            return False                       # caller handles replace/reject

        paused = False
        if not isinstance(self.wake_detector, NullWakeWordDetector):
            try:
                self.wake_detector.stop_listening()
                self.wake_word_recorder.stop_recording()
                paused = True
            except Exception as e:
                # Partial pause is possible — restore below will re-arm whatever stopped.
                logger.warning(f"[CONV] wakeword pause for browser mode failed ({e}); continuing")
                paused = True

        try:
            session = acquire_audio()
            if session is None:
                raise RuntimeError("acquire_audio returned None")
        except Exception as e:
            logger.error(f"[CONV] browser audio acquisition failed ({e})")
            if paused:
                self._restore_wakeword()
            return False

        self.conversation_session = session
        self.conversation_mode_enabled = True
        self.conversation_source = source_label
        self.conversation_owner = acting.person() if source_label == "browser" else None
        # a browser session is told to its person's tabs alone; the event is the house's by name otherwise
        publish(Events.CONVERSATION_MODE_CHANGED, {"enabled": True, "source": source_label},
                **({"owner": self.conversation_owner} if self.conversation_owner is not None else {}))
        logger.info(f"[CONV] {source_label} conversation mode ON")
        return True

    def _exit_conversation_mode(self):
        """Tear down conversation audio and restore the wakeword pipeline.
        Idempotent and fail-safe — always tries to leave wakeword listening."""
        from core.event_bus import publish, Events
        if not self.conversation_mode_enabled:
            return
        session = self.conversation_session
        owner, self.conversation_owner = getattr(self, "conversation_owner", None), None
        self.conversation_session = None
        self.conversation_mode_enabled = False
        self.conversation_source = None
        if session is not None:
            try:
                close = getattr(session, "close", None)
                if callable(close):
                    close()
            except Exception as e:
                logger.warning(f"[CONV] conversation session close error: {e}")
        self._restore_wakeword()
        publish(Events.CONVERSATION_MODE_CHANGED, {"enabled": False, "source": None},
                **({"owner": owner} if owner is not None else {}))
        logger.info("[CONV] conversation mode OFF — wakeword restored")

    def _restore_wakeword(self):
        """Bring the wakeword pipeline back up after conversation mode or a failed
        handoff: reopen the mic and restart detection; hard-reset if that throws.
        Never raises — restoring Sapphire's ears is the one thing that must not fail."""
        from core.wakeword.wakeword_null import NullWakeWordDetector
        if isinstance(self.wake_detector, NullWakeWordDetector):
            return
        if not config.WAKE_WORD_ENABLED:
            # Switched off while running: the real detector is kept, stopped. Its
            # mic stays closed (it was reopened here: the mic light back on, pass 3).
            return
        try:
            # Settled: the conversation's stream may still be releasing the
            # device. A False here used to pass as success - deaf, shown ON.
            if not self.wake_word_recorder.start_recording_settled():
                raise RuntimeError("the microphone did not reopen")
            self.wake_detector.start_listening()
        except Exception as e:
            logger.error(f"[CONV] wakeword restore failed ({e}); hard reset via toggle_wakeword")
            try:
                self.toggle_wakeword(True)
            except Exception as e2:
                logger.error(f"[CONV] hard reset ALSO failed: {e2}")

    def get_conversation_manager(self):
        """Lazy-create the true-speech-mode (conversation mode) manager. Lazy so
        nothing (silero, the engine, the driver) loads until it's first used."""
        if getattr(self, "_conversation_manager", None) is None:
            from core.conversation import ConversationManager
            self._conversation_manager = ConversationManager(self)
        return self._conversation_manager

    def reload_wakeword_model(self, model_name=None):
        """Hot-swap the wake word model on a live detector.

        Settings already wrote the new value to config.WAKEWORD_MODEL by
        the time this fires. If wakeword isn't currently listening, this
        is a no-op — the next toggle_wakeword(True) cold-start will read
        the new value from settings on its own.
        """
        from core.wakeword.wakeword_null import NullAudioRecorder, NullWakeWordDetector

        # Disabled / never started — setting will apply on first enable
        if isinstance(self.wake_detector, NullWakeWordDetector):
            logger.info(f"Wakeword model set to '{config.WAKEWORD_MODEL}' (will apply when wakeword is enabled)")
            return True

        if not config.WAKE_WORD_ENABLED:
            return True

        try:
            logger.info(f"Reloading wakeword detector with model: {config.WAKEWORD_MODEL}")
            self.wake_detector.stop_listening()
            self.wake_word_recorder.stop_recording()

            from core.setup import ensure_wakeword_models
            if not ensure_wakeword_models():
                raise RuntimeError("Failed to download wakeword models")
            from core.wakeword.audio_recorder import AudioRecorder as RealAudioRecorder
            from core.wakeword.wake_detector import WakeWordDetector as RealWakeWordDetector

            self.wake_word_recorder = RealAudioRecorder()
            self.wake_detector = RealWakeWordDetector(model_name=config.WAKEWORD_MODEL)
            self.wake_detector.set_audio_recorder(self.wake_word_recorder)
            self.wake_detector.set_system(self)
            self.wake_word_recorder.start_recording()
            self.wake_detector.start_listening()
            logger.info("Wakeword model reloaded successfully")
            return True
        except Exception as e:
            logger.error(f"Wakeword model reload failed: {e}")
            self.wake_word_recorder = NullAudioRecorder()
            self.wake_detector = NullWakeWordDetector(None)
            return False

    def _quiesce_recorder(self, timeout=3.0):
        """Signal the outgoing recorder and wait for its loop to exit before
        replacing it — the TTS swap has always stopped-and-waited; STT never
        did, so a mid-recording orphan kept the InputStream open and the NEW
        recorder's constructor probed the same busy device (mic latched to
        Null while every status surface said enabled — hunt 2026-08-17 K6)."""
        old = getattr(self, 'whisper_recorder', None)
        if old is None:
            return
        try:
            old.stop()   # signal-only; the recording loop closes its own stream
            deadline = time.time() + timeout
            while getattr(old, '_recording', False) and time.time() < deadline:
                time.sleep(0.05)
            if getattr(old, '_recording', False):
                logger.warning(f"Old STT recorder still mid-recording after {timeout}s — replacing anyway")
        except Exception:
            pass

    def switch_stt_provider(self, provider_name: str):
        """Hot-swap STT provider at runtime."""
        if not provider_name or provider_name == 'none':
            from core.stt.stt_null import NullAudioRecorder
            self.stt_why = None          # off by choice: nothing failed
            if not isinstance(self.whisper_client, NullWhisperClient):
                logger.info("STT stopped, unloading provider")
                self._quiesce_recorder()
                old, self.whisper_client = self.whisper_client, NullWhisperClient()
                self._close_stt(old)
                self.whisper_recorder = NullAudioRecorder()
            return True

        try:
            logger.info(f"Hot-loading STT provider: {provider_name}")
            old, self.whisper_client = self.whisper_client, get_stt_provider(provider_name)
            self._close_stt(old)
            self.stt_why = None
            if isinstance(self.whisper_client, NullWhisperClient):
                # The registry fell back to the null client (the reason is its
                # last_error, which the caller says): nothing was switched to, so
                # no microphone is opened and no hook hears of a provider that
                # never came up. The log used to say "switched" here (2026-11-24).
                logger.warning(f"STT provider {provider_name} did not start; speech-to-text stays off")
                return True
            # Ensure real recorder if switching from disabled (not needed for router)
            from core.stt.stt_null import NullAudioRecorder
            if provider_name == 'sapphire_router':
                self._quiesce_recorder()
                self.whisper_recorder = NullAudioRecorder()
            elif isinstance(self.whisper_recorder, NullAudioRecorder):
                try:
                    from core.stt.recorder import AudioRecorder as RealAudioRecorder
                    self.whisper_recorder = RealAudioRecorder()
                except Exception as mic_err:
                    logger.warning(f"No mic available — STT will work via web UI only: {mic_err}")
                    self.whisper_recorder = NullAudioRecorder()
            logger.info(f"STT provider switched to {provider_name}")
            try:
                from core.hooks import hook_runner, HookEvent
                if hook_runner.has_handlers("provider_switched"):
                    hook_runner.fire("provider_switched", HookEvent(
                        metadata={'kind': 'stt', 'provider': provider_name}
                    ))
            except Exception as e:
                logger.debug(f"provider_switched hook fire failed: {e}")
            return True
        except Exception as e:
            logger.error(f"STT provider switch failed: {e}")
            from core.stt.stt_null import NullAudioRecorder as _NullRec
            self.whisper_client = NullWhisperClient()
            self.whisper_recorder = _NullRec()
            self._publish_stt_fallback_event(provider_name, e)
            return False

    @staticmethod
    def _close_stt(old):
        """A replaced provider ends what it runs (Whisper's worker). It waits for a
        transcription in flight, so it never holds up the new one's first word."""
        close = getattr(old, 'close', None)
        if close:
            acting.house(target=close, name='stt-close', daemon=True).start()

    def toggle_stt(self, enabled: bool):
        """Legacy compat — maps to switch_stt_provider. Persists STT_PROVIDER."""
        from core.settings_manager import settings as _settings
        if enabled:
            provider = getattr(config, 'STT_PROVIDER', 'faster_whisper')
            if provider == 'none':
                provider = 'faster_whisper'
            if self.switch_stt_provider(provider):
                # Same double-fire guard as toggle_tts (HDF scout, 2026-07-19).
                _settings.set('STT_PROVIDER', provider, persist=True,
                              _skip_callbacks=True)
                return True
            return False
        _settings.set('STT_PROVIDER', 'none', persist=True,
                      _skip_callbacks=True)
        return self.switch_stt_provider('none')

    def _init_tts_provider(self, provider_name, base_dir=None):
        """Initialize TTS with the given provider. Starts Kokoro subprocess if needed."""
        from core.tts.providers import get_tts_provider
        from core.tts.tts_client import TTSClient
        if base_dir is None:
            base_dir = Path(__file__).parent.resolve()

        # Stop any in-flight playback AND wait for the generation thread to
        # exit before reassigning. Without the wait, the old TTSClient becomes
        # orphaned with its background thread still alive (held by the provider
        # HTTP request) and can publish stale TTS_STOPPED events AFTER the new
        # TTS client has already started, confusing frontend state.
        # Scout 4 finding (2026-04-19).
        if hasattr(self, 'tts') and hasattr(self.tts, 'stop'):
            self.tts.stop()
            if hasattr(self.tts, 'wait'):
                try:
                    self.tts.wait(timeout=2)
                except Exception as e:
                    logger.warning(f"TTS wait during provider swap timed out: {e}")

        if not provider_name or provider_name == 'none':
            self._stop_kokoro_server()
            self.tts = TTSClient(provider=get_tts_provider('none'))
            logger.info("TTS disabled")
            return True

        # Start Kokoro subprocess if needed
        if provider_name == 'kokoro':
            self._start_kokoro_server(base_dir)
        else:
            self._stop_kokoro_server()

        try:
            provider = get_tts_provider(provider_name)
            self.tts = TTSClient(provider=provider)
            logger.info(f"TTS provider active: {provider_name}")
            return True
        except Exception as e:
            logger.error(f"TTS init failed for {provider_name}: {e}")
            self._stop_kokoro_server()
            self.tts = TTSClient(provider=get_tts_provider('none'))
            return False

    def _start_kokoro_server(self, base_dir):
        """Start Kokoro TTS subprocess if not already running."""
        self.kokoro_why = None      # why it was left off this time (a failed model download), for the switch that waits
        tts_script = base_dir / "core" / "tts" / "tts_server.py"
        # Under the worker's own lock, as _spawn is: a hold (hold_voice, from a
        # plugin's thread) beside a switch to Kokoro both found no manager here
        # and each started a worker, the second killing the first off the port.
        with self._kokoro_server:
            if self.tts_server_manager:
                if self.tts_server_manager.is_running():
                    return
                # A manager whose child is between death and respawn: stop it (that
                # joins its monitor) before building another, or two monitors fight
                # over the port for good (row 11, 2026-10-16).
                self.tts_server_manager.stop()
                self.tts_server_manager = None
            if not tts_script.exists():
                logger.warning(f"Kokoro server script not found: {tts_script}")
                return
            tts_port = getattr(config, 'TTS_SERVER_PORT', 5012)
            if kill_process_on_port(tts_port, owner=str(tts_script)):
                logger.info(f"Cleaned up orphaned TTS process on port {tts_port}")
        logger.info("Starting Kokoro TTS server...")

        # Multi-GPU users can pin Kokoro to a specific GPU via the
        # KOKORO_CUDA_DEVICE setting. Without it, both Kokoro and Whisper
        # default to cuda:0 — concurrent CUDA-context init at startup
        # corrupts the heap (SIGABRT in malloc, observed by user "defiance"
        # on dual-GPU Linux 2026-04-25). We set CUDA_VISIBLE_DEVICES at
        # the OS level for the Kokoro subprocess so it physically can't
        # see the other GPU. Whisper meanwhile uses FASTER_WHISPER_CUDA_DEVICE
        # on the main process. Common config: KOKORO_CUDA_DEVICE=1,
        # FASTER_WHISPER_CUDA_DEVICE=0 → no shared GPU. Single-GPU users
        # leave this empty (default) — same behavior as before. 2026-04-26.
        def _env_callback():
            import os
            env = os.environ.copy()
            kokoro_dev = getattr(config, 'KOKORO_CUDA_DEVICE', '')
            if kokoro_dev != '' and str(kokoro_dev).strip() != '':
                env['CUDA_VISIBLE_DEVICES'] = str(kokoro_dev).strip()
                logger.info(f"Kokoro subprocess pinned to CUDA_VISIBLE_DEVICES={env['CUDA_VISIBLE_DEVICES']}")
            # CPU threading: use 1.5x physical cores (leverages some HT/SMT
            # without full contention), capped at 12 (diminishing returns on
            # many-core systems for an 82M model). On CUDA systems this only
            # affects the small CPU portion (phonemization) — harmless.
            # Benchmark-proven 7.4% gain on i5-8250U (4c/8t). 2026-05-20.
            if 'OMP_NUM_THREADS' not in env:
                try:
                    import psutil
                    phys = psutil.cpu_count(logical=False) or 4
                    logical = psutil.cpu_count(logical=True) or phys
                    intra_op = min(int(phys * 1.5), logical, 12)
                    env['OMP_NUM_THREADS'] = str(intra_op)
                    env['MKL_NUM_THREADS'] = str(intra_op)
                    logger.info(f"Kokoro CPU threads: {intra_op} "
                                f"(physical={phys}, logical={logical})")
                except Exception as e:
                    logger.debug(f"CPU thread auto-tune skipped: {e}")
            return env

        def _spawn():
            with self._kokoro_server:
                if self.tts_server_manager and self.tts_server_manager.is_running():
                    return                  # another start got here first: one worker, one monitor
                self.tts_server_manager = ProcessManager(
                    script_path=tts_script, log_name="kokoro", base_dir=base_dir,
                    env_callback=_env_callback,
                )
                self.tts_server_manager.start()
                self.tts_server_manager.monitor_and_restart(check_interval=2)   # her voice: back within seconds of a restart
                # Don't block startup — Kokoro server loads model in subprocess.
                # KokoroTTSProvider.generate() handles connection errors gracefully
                # if the server isn't ready yet. Brief sleep to let the process bind the port.
                time.sleep(1)

        # The model (330 MB), its config and the default voice are fetched HERE,
        # in the parent, under a progress row in the notification center: the
        # worker is a subprocess with no line to it, and a first boot on a slow
        # line looked like Kokoro never coming up (user report 2026-10-20). Off
        # the boot thread so the web UI comes up meanwhile; a stop or a provider
        # switch during the download wins (the generation moved on). Everything
        # cached, the usual boot: spawn at once, as before.
        from core.tts import kokoro_files
        need = kokoro_files.missing()
        if not need:
            _spawn()
            return
        with self._kokoro_lock:
            self._kokoro_gen += 1
            gen = self._kokoro_gen
            self.kokoro_why = None      # under the lock: an older attempt's failure cannot land after this

        def _fetch_then_spawn():
            def _wanted():
                return gen == self._kokoro_gen

            def _failed(words):
                # No worker yet: it would fetch the same files itself, with no
                # row, restarted forever by its monitor. The reason is on the
                # download's row, and here for whoever waits on the switch.
                with self._kokoro_lock:
                    if gen == self._kokoro_gen:
                        self.kokoro_why = words or "its voice model could not be downloaded"

            # Tried again on a backoff (kokoro_files.fetch_until): a failed
            # download at boot used to leave her voice off until Try again or
            # a restart. A stop, a provider switch or Try again moves the
            # generation on and ends this attempt.
            ok = kokoro_files.fetch_until(_wanted, _failed)
            with self._kokoro_lock:
                if gen != self._kokoro_gen:
                    logger.info("Kokoro start abandoned: the provider changed during the model download")
                    return
                if not ok:
                    return
                self.kokoro_why = None
                _spawn()

        logger.info(f"Kokoro files to fetch before the worker starts: {', '.join(need)}")
        acting.house(target=_fetch_then_spawn, name='kokoro-fetch', daemon=True).start()

    def hold_voice(self, key, on=True, holder=''):
        """A voice engine other than her own is wanted for a while (the video
        maker speaks a film with it): its model server runs until it is let
        go (on=False), whichever voice is in use. Kept in memory only, so a
        restart forgets every hold. Blocks while a server stops: call it off
        the event loop.

        `holder`: who wants it, a plugin's own name. The engine runs while
        ANYONE holds it: one holder letting go no longer takes it from
        another (it was one flag for all). And what a named holder held is
        let go when its plugin is switched off or removed (release_voices);
        a hold with no name can only be let go by whoever took it."""
        holder = str(holder or '')
        from core.plugin_loader import plugin_loader
        # The whole of it under one lock, the start or stop too: a release that had
        # decided "nobody holds it" stopped the worker a hold had just found running,
        # and two holders' words to the plugin loader could land in the wrong order.
        with self._voice_holds:
            who = self._voices_held.setdefault(key, set())
            (who.add if on else who.discard)(holder)
            if not who:
                self._voices_held.pop(key, None)
            held = key in self._voices_held
            if key == 'kokoro':
                if held:
                    self._start_kokoro_server(Path(__file__).parent.resolve())
                elif type(getattr(self.tts, '_provider', None)).__name__ != 'KokoroTTSProvider':
                    self._stop_kokoro_server()
            plugin_loader.hold_voice(key, held)

    def release_voices(self, holder):
        """Every voice engine `holder` held is let go: its plugin was switched
        off or removed, and nothing else would ever let them go."""
        holder = str(holder or '')
        if not holder:
            return
        with self._voice_holds:
            keys = [k for k, who in self._voices_held.items() if holder in who]
        for key in keys:
            logger.info(f"Voice engine '{key}' let go: its holder '{holder}' is gone")
            self.hold_voice(key, False, holder)

    def _stop_kokoro_server(self):
        """Stop Kokoro subprocess if running, and void a model fetch still in flight.
        Not while it is held (hold_voice): asked and acted on under the holds'
        own lock, so a hold cannot arrive between the two."""
        with self._voice_holds:
            if 'kokoro' in self._voices_held:
                return
            with self._kokoro_lock:
                self._kokoro_gen += 1
            with self._kokoro_server:
                if self.tts_server_manager:
                    self.tts_server_manager.stop()
                    self.tts_server_manager = None
                    logger.info("Kokoro TTS server stopped")

    def _drain_live_turns(self, timeout=5.0):
        """Server-owned turns keep writing after every tab is gone; on shutdown
        flag them and wait (bounded) so the engine's finally lands its row and
        counters instead of leaving a dangling user message. 2026-09-15."""
        llm = getattr(self, 'llm_chat', None)
        if llm is None:
            return
        llm.closing = True      # begin_stream refuses new turns (inbox, cadence, continuity) from here on
        if not getattr(llm, 'any_streaming', lambda: False)():
            return
        n = llm.cancel_streams(everyone=True)       # the house is closing: every person's turns
        logger.info(f"Shutdown: cancelled {n} live turn(s), waiting up to {timeout}s for their writes")
        # Each person's own store, asked for by name: `llm.session_manager` is
        # the ACTING person's, and shutdown acts as nobody. Under rule 1 that
        # read was refused (getattr swallows only AttributeError) and the wait
        # was skipped: a row could be left dangling (hunt, v3 rung 4 pass 3).
        end = time.monotonic() + timeout
        for who in acting.people():
            ev = getattr(llm.manager_for(who), '_no_streams_event', None)
            if ev is not None and not ev.wait(max(0.0, end - time.monotonic())):
                logger.warning("Shutdown: live turn(s) still running after the wait — a row may be left dangling")
                break

    def cancel_generation(self, chat_name: str = None, exclude_chats=None) -> bool:
        """Public cancel for in-progress LLM streaming.

        Since H4 (2026-04-22) streaming is per-request rather than a shared
        singleton, this delegates to LLMChat.cancel_streams. Optional
        chat_name scopes the cancel to one chat's active streams; omit to
        cancel all active streams. exclude_chats spares named chats from an
        unscoped cancel (live phone-call chats — their streams belong to the
        phone surface, same contract as the web routes).

        Called by voice-commands stop hook and any plugin that wants to
        interrupt generation. Returns True if at least one stream was
        flagged, False otherwise.
        """
        try:
            llm_chat = getattr(self, 'llm_chat', None)
            if llm_chat is None or not hasattr(llm_chat, 'cancel_streams'):
                return False
            count = llm_chat.cancel_streams(chat_name=chat_name, exclude_chats=exclude_chats)
            if count:
                logger.info(f"cancel_generation: flagged {count} stream(s)")
                return True
            return False
        except Exception as e:
            logger.warning(f"cancel_generation failed: {e}")
            return False

    def switch_embedding_provider(self, provider_name):
        """Hot-swap embedding provider at runtime."""
        from core.embeddings import switch_embedding_provider as _switch
        _switch(provider_name)
        try:
            from core.hooks import hook_runner, HookEvent
            if hook_runner.has_handlers("provider_switched"):
                hook_runner.fire("provider_switched", HookEvent(
                    metadata={'kind': 'embed', 'provider': provider_name}
                ))
        except Exception as e:
            logger.debug(f"provider_switched hook fire failed: {e}")

    def switch_tts_provider(self, provider_name):
        """Hot-swap TTS provider at runtime.

        The client holds no voice (v3 rung 4-6d): the next words are spoken in
        their chat's saved voice, checked against the new engine when they are
        read. The open chat's settings are run through the apply once more
        only so the new engine hears which voice is coming (Piper fetches it).
        """
        logger.info(f"Switching TTS provider to: {provider_name}")
        base_dir = Path(__file__).parent.resolve()
        ok = self._init_tts_provider(provider_name, base_dir)
        try:    # a voice plugin's model server runs only while its voice is the one in use
            from core.plugin_loader import plugin_loader
            plugin_loader.sync_voice_services(provider_name if ok else 'none')
        except Exception as e:
            logger.warning(f"Voice plugin services not synced: {e}")
        if ok and provider_name and provider_name != 'none':
            try:
                self._apply_initial_chat_settings()
            except Exception as e:
                logger.warning(f"Post-swap settings reapply failed: {e}")
        if ok:
            try:
                from core.hooks import hook_runner, HookEvent
                if hook_runner.has_handlers("provider_switched"):
                    hook_runner.fire("provider_switched", HookEvent(
                        metadata={'kind': 'tts', 'provider': provider_name}
                    ))
            except Exception as e:
                logger.debug(f"provider_switched hook fire failed: {e}")
        return ok

    def toggle_tts(self, enabled: bool):
        """Legacy compat — maps to switch_tts_provider. Persists TTS_PROVIDER."""
        from core.settings_manager import settings as _settings
        if enabled:
            provider = getattr(config, 'TTS_PROVIDER', 'kokoro')
            if provider == 'none':
                provider = 'kokoro'
            if self.switch_tts_provider(provider):
                # _skip_callbacks: the reload callback IS switch_tts_provider —
                # without it the switch fires twice, the second time INSIDE
                # settings._lock, stalling every config read app-wide for the
                # provider-restart duration (HDF scout, 2026-07-19).
                _settings.set('TTS_PROVIDER', provider, persist=True,
                              _skip_callbacks=True)
                return True
            return False
        _settings.set('TTS_PROVIDER', 'none', persist=True,
                      _skip_callbacks=True)
        return self.switch_tts_provider('none')

    def speak_error(self, error_type):
        error_messages = {
            'file': "File creation error",
            'speech': "No speech heard",
            'stt_failed': "Speech recognition failed. The bell says why.",
            'recording': "Recording error",
            'processing': "Processing error",
            # New keys mapped from recorder.last_failure_reason. These
            # replace generic 'file' for the actual failure modes a user
            # can do something about. 2026-04-28.
            'mic_busy': "Microphone is busy. Please try again.",
            'no_speech_captured': "I didn't hear anything.",
            'save_failed': "Could not save audio file.",
        }
        # In the voice of the chat the wake word lands in, as its reply is.
        # One that cannot be read names no chat: the house voice.
        lands = None
        try:
            from core.chat.history import landing_chat
            sm = self.llm_chat.session_manager
            lands = sm.get_settings_for(landing_chat(sm))
        except Exception:
            pass
        self.tts.speak(error_messages.get(error_type, "Error"), chat_settings=lands)

    def _landed_in_room(self):
        """Whether a wake turn's words went to an open chat room (the landing
        chat) rather than to her."""
        try:
            from core.chat.history import landing_chat
            from core import rooms
            return rooms.is_room(landing_chat(self.llm_chat.session_manager))
        except Exception:
            return False

    def _settings_of(self, chat):
        """A named chat's settings for a privacy gate. One that cannot be read
        is judged as private."""
        try:
            return self.llm_chat.session_manager.get_settings_for(chat) or {'private_chat': True}
        except Exception:
            return {'private_chat': True}

    def process_llm_query(self, query, skip_tts=False, voice_turn=False, keep_notices=False):
        """A blocking turn. A request that reaches it already acts as its
        caller; the wake word's listen thread names nobody, so there it acts
        as the owner of this computer's microphone (core/acting.py)."""
        with acting.unless_someone(acting.mic_owner(), 'voice'):
            return self._process_llm_query(query, skip_tts, voice_turn, keep_notices)

    def _process_llm_query(self, query, skip_tts=False, voice_turn=False, keep_notices=False):
        """Blocking turn for the non-streaming doors.

        voice_turn=True (the wakeword door): publish the same
        VOICE_TURN_START/CHUNK/END events the conversation driver publishes,
        so an open web page streams the reply in live and the Stop button
        works (/api/cancel reaches the turn's registered stream). The reply
        still SPEAKS as one blob via tts.speak — unless the user cancelled,
        in which case the partial is saved to history but not read aloud.
        REST /api/chat and body keep voice_turn=False: their callers own the
        response, and unsolicited live-render into whatever chat is open
        would double-paint. Merge dividend, 2026-08-17 — pre-merge the old
        blob engine had no events to publish, which is why wake turns never
        streamed ("2 systems" bug).
        """
        with self._processing_guard:
            _turn_lock = self._processing_locks.setdefault(acting.person(), threading.Lock())
        if not _turn_lock.acquire(timeout=0.5):
            logger.warning("process_llm_query: already processing, skipping duplicate")
            return None
        on_event = None
        turn_state = {"cancelled": False}
        # F1 post-eviction cloud-TTS corner (closed 2026-08-17): remember
        # which chat this turn RUNS in. A vault seal mid-turn defers its
        # eviction to end_streaming — i.e. it always completes before the
        # speak below — and the TTS privacy gate would then read the PUBLIC
        # landing chat and happily send a private chat's reply to cloud TTS.
        # A mid-turn active-chat change can only be an eviction (user
        # switches are refused while streaming), so: world moved → no speak.
        try:
            _turn_chat = self.llm_chat.get_active_chat()
        except Exception:
            _turn_chat = None
        # The chat the words LAND in (llm_chat.chat queues there): a chat
        # room open on the screen, else the open chat. The events name it.
        # In a room the words become the person's line and the seats answer
        # with their own turns (core/rooms.py): no turn of hers runs at this
        # door, so nothing is framed as one. It used to be named as the open
        # chat's own turn, and a tab on the Chat view painted it.
        _chat_name, _in_room = _turn_chat, False
        try:
            from core.chat.history import landing_chat
            from core import rooms
            _lands = landing_chat(self.llm_chat.session_manager)
            if isinstance(_lands, str) and _lands:
                _chat_name, _in_room = _lands, bool(rooms.is_room(_lands))
        except Exception:
            pass
        from core.chat.history import foreign_to_open
        _foreign = foreign_to_open(_chat_name, _turn_chat)      # the words land in another chat than the open one (a room)
        voice_turn = voice_turn and not _in_room
        if voice_turn:
            import uuid as _uuid
            _mid = _uuid.uuid4().hex
            publish(Events.VOICE_TURN_START,
                    {"message_id": _mid, "user_text": query,
                     "chat": _chat_name, "foreign": _foreign})

            def on_event(ev):
                if not isinstance(ev, dict):
                    return
                et = ev.get("type")
                if et == "content":
                    publish(Events.VOICE_TURN_CHUNK,
                            {"message_id": _mid, "text": ev.get("text", ""),
                             "chat": _chat_name, "foreign": _foreign})
                elif et == "final" and ev.get("cancelled"):
                    turn_state["cancelled"] = True
        try:
            # AI_TYPING_START/END ride the turn engine now (chat() consumes
            # chat_stream, which publishes both) — publishing here too
            # double-fired them after the 2026-08-17 dual-path merge.
            response_text = self.llm_chat.chat(query, on_event=on_event)

            if response_text:
                if not skip_tts and not turn_state["cancelled"]:
                    try:
                        _now_chat = self.llm_chat.get_active_chat()
                    except Exception:
                        _now_chat = _turn_chat
                    if _turn_chat is not None and _now_chat != _turn_chat:
                        logger.warning(
                            "[VOICE] active chat changed during the turn "
                            "(vault eviction) — reply withheld from TTS")
                    elif self._landed_in_room():
                        # The words went into an open room as the person's line:
                        # the answer is the room's note ("Posted to the room..."),
                        # never speech. The seats speak their own turns (hunt 21).
                        logger.info("[VOICE] wake line landed in a room — the seats answer, nothing spoken here")
                    else:
                        # After the turn, so the chat is named: ITS privacy
                        # decides whether its words may be spoken, and its
                        # voice speaks them (the open chat or another).
                        self.tts.speak(response_text, chat_settings=self._settings_of(_chat_name))
                return response_text
            else:
                logger.warning("Empty response from processing")

        except Exception as e:
            logger.error(f"Error in process_llm_query: {e}")
            if not skip_tts:
                self.speak_error('processing')
        finally:
            if voice_turn:
                # Always close the turn — the web UI's live bubble reconciles
                # with saved history on END (error/cancel paths included).
                publish(Events.VOICE_TURN_END,
                        {"message_id": _mid, "chat": _chat_name,
                         "foreign": _foreign,
                         "cancelled": turn_state["cancelled"]})
            # Voice path has no toast channel — drain notices so they don't
            # accumulate and leak into the next web turn as stale toasts
            # (e.g. user voice-chats with missing toolset, fixes it, opens
            # web → stale "missing" toast fires). In finally so the drain
            # still runs if chat() raised mid-turn. 2026-05-16.
            # keep_notices: the REST door reads them into its answer AFTER this
            # returns. Drained here for every caller, it never got one (pass 3).
            if not keep_notices:
                self.llm_chat.pending_notices = []
            _turn_lock.release()

        return None

    def _publish_stt_fallback_event(self, provider_name, exc):
        """A notification when STT fell back to null, so the UI surfaces 'STT
        silently deaf' instead of lying that it's enabled (H7 fix 2026-04-22).
        The words also stay on stt_why: the mic button says them when pressed."""
        if isinstance(exc, ImportError):
            why = "its Python package isn't installed"
        else:
            try:
                from core.hf_words import why as hf_why
                why = hf_why(exc)
            except Exception:
                why = str(exc)
            why = why.removeprefix("Failed to initialize STT model: ") or "it failed to load"
        self.stt_why = (f"Speech-to-text couldn't start ({why}). Pick the engine again in "
                        f"Settings › STT to retry, or pick another one.")
        try:
            from core import notify
            notify.notify("Speech-to-text couldn't start", 'error', self.stt_why, source='stt',
                          go={'view': 'settings', 'tab': 'stt'}, key='stt-down')
        except Exception:
            pass

    def start_background_services(self):
        provider = getattr(config, 'STT_PROVIDER', 'none')
        # Legacy compat: if STT_PROVIDER missing but STT_ENABLED is true, assume faster_whisper
        if (not provider or provider == 'none') and getattr(config, 'STT_ENABLED', False):
            provider = 'faster_whisper'
        if provider and provider != 'none':
            logger.info(f"Initializing STT provider: {provider}")
            try:
                self.whisper_client = get_stt_provider(provider)
                self.stt_why = None
                if isinstance(self.whisper_client, NullWhisperClient):
                    # The registry fell back to null (offline with no model,
                    # a broken CUDA, a missing package): say so - it used to
                    # read "Speech model loading..." forever (hunt 21).
                    from core.stt.providers import stt_registry
                    self._publish_stt_fallback_event(
                        provider, getattr(stt_registry, 'last_error', None) or RuntimeError("it failed to load"))
                    return True     # an ear is never worth the app: chat stays up, and Settings can fix it
                # Router/API providers don't need local mic — audio comes via browser
                if provider == 'sapphire_router':
                    from core.stt.stt_null import NullAudioRecorder
                    self.whisper_recorder = NullAudioRecorder()
                else:
                    try:
                        from core.stt.recorder import AudioRecorder as RealAudioRecorder
                        self.whisper_recorder = RealAudioRecorder()
                        # Kick off silero VAD warmup in background — verifies
                        # model downloads + loads on this machine without
                        # blocking startup. Recorder reads silero_vad.is_available()
                        # before attempting silero; result also drives
                        # /api/stt/vad-status for the UI status badge.
                        try:
                            from core.stt import silero_vad as _svad
                            _svad.warmup_async()
                        except Exception as _svad_err:
                            logger.warning(f"Silero warmup kickoff failed: {_svad_err}")
                    except Exception as mic_err:
                        logger.warning(f"No mic available — STT will work via web UI only: {mic_err}")
                        from core.stt.stt_null import NullAudioRecorder
                        self.whisper_recorder = NullAudioRecorder()
            except ImportError as e:
                logger.error(f"STT provider '{provider}' not available: {e}")
                self.whisper_client = NullWhisperClient()
                self._publish_stt_fallback_event(provider, e)
                return True
            except RuntimeError as e:
                logger.error(f"Failed to initialize STT provider '{provider}': {e}")
                self.whisper_client = NullWhisperClient()
                self._publish_stt_fallback_event(provider, e)
                return True
        else:
            logger.info("STT disabled - skipping initialization")

        return True

    def stop(self):
        """Stop all components with error isolation - one failure won't block others."""
        logger.info("Stopping voice chat system...")

        from core.plugin_loader import plugin_loader as _pl
        stop_actions = [
            # TTS first: its restart-monitor must stand down before anything else
            # can block, or it resurrects a child systemd already SIGTERMed
            # (KillMode=control-group) and the unit hangs in stop-sigterm.
            ("TTS server", lambda: self.tts_server_manager and self.tts_server_manager.stop()),
            ("STT worker", lambda: self._close_stt(self.whisper_client)),
            ("live turns", self._drain_live_turns),
            # what still WAITS in the chats' inboxes is dropped with notice (each door's on_drop fires)
            ("inbox", lambda: __import__('core.chat.inbox', fromlist=['shutdown']).shutdown()),
            # before the plugins go: their drivers let go of what they started
            ("device presence", lambda: __import__('core.devices.presence', fromlist=['stop']).stop()),
            ("device health", lambda: __import__('core.devices.health', fromlist=['stop']).stop()),
            ("plugin services", _pl.stop_all_services),
            ("plugin daemons", _pl.stop_all_daemons),
            ("plugin tools", _pl.stop_all_tools),
            ("agents", lambda: hasattr(self, 'agent_manager') and self.agent_manager and self.agent_manager.shutdown()),
            ("voice components", self.stop_components),
            ("cadence organ", lambda: __import__('core.cadence', fromlist=['stop']).stop()),
            ("continuity scheduler", lambda: hasattr(self, 'continuity_scheduler') and self.continuity_scheduler and self.continuity_scheduler.stop()),
            ("backup scheduler", lambda: __import__('core.backup', fromlist=['backup_manager']).backup_manager.stop()),
            ("settings watcher", settings.stop_file_watcher),
            ("prompt watcher", lambda: prompts.prompt_manager.stop_file_watcher()),
            ("prompt vault timer", lambda: __import__('core.prompt_vault', fromlist=['stop']).stop()),
            ("toolset watcher", toolset_manager.stop_file_watcher),
            ("spice set watcher", lambda: __import__('core.spice_sets', fromlist=['spice_set_manager']).spice_set_manager.stop_file_watcher()),
            ("plugin watcher", _pl.stop_watcher),
        ]

        for name, action in stop_actions:
            try:
                action()
            except Exception as e:
                logger.error(f"Failed to stop {name}: {e}")


def run():
    """Main application entry point. Returns exit code."""
    global _restart_requested, _shutdown_requested
    _restart_requested = False
    _shutdown_requested = False
    
    # Signal handler - sets flag so main loop exits cleanly (no exception/traceback)
    def handle_shutdown_signal(signum, frame):
        global _shutdown_requested
        _shutdown_requested = True
        _switches_closing()
    
    signal.signal(signal.SIGINT, handle_shutdown_signal)
    if hasattr(signal, 'SIGTERM'):
        signal.signal(signal.SIGTERM, handle_shutdown_signal)
    if hasattr(signal, 'SIGHUP'):
        signal.signal(signal.SIGHUP, handle_shutdown_signal)
    if hasattr(signal, 'SIGBREAK'):
        signal.signal(signal.SIGBREAK, handle_shutdown_signal)   # Windows: the launcher's graceful stop

    # Another server already LISTENS on the web port: say so now, before a
    # whole boot (bots logging in, schedulers arming, Kokoro) that could only
    # end at the bind (hunt 21). A port merely lingering from the last run's
    # connections (no listener) is left to the bind's own wait.
    try:
        from core.single_instance import bind_listener, is_port_taken, port_holder, EXIT_ANOTHER_INSTANCE
        try:
            bind_listener(config.WEB_UI_HOST, config.WEB_UI_PORT).close()
        except OSError as _e:
            _who = port_holder(config.WEB_UI_PORT) if is_port_taken(_e) else ''
            if _who:
                logger.error(f"Port {config.WEB_UI_PORT} is already taken by {_who}. Not starting: stop that "
                             f"program or change WEB_UI_PORT.")
                return EXIT_ANOTHER_INSTANCE
    except Exception as e:
        logger.debug(f"early port probe skipped: {e}")

    # An unreadable settings file: she runs on defaults and refuses every save
    # (core/settings_manager.py corrupt_error) - and says so, every boot, until
    # it is fixed or reset (hunt 21: the wizard came back, the port and SSL
    # changed, and every change vanished at the next restart, all silently).
    try:
        from core.settings_manager import settings as _sm_boot
        if _sm_boot.corrupt_error:
            from core import notify
            notify.notify("Settings file can't be read", 'error', _sm_boot.corrupt_error, source='settings',
                          key='settings-corrupt', go={'view': 'settings', 'tab': 'system'})
    except Exception as e:
        logger.debug(f"settings-corrupt notice skipped: {e}")
    # The same for her saved keys and passwords: never written over, said every
    # boot, with a button that starts fresh (the old file is kept beside it).
    try:
        from core.credentials_manager import credentials as _creds_boot
        from core import notify
        notify.register_repair('credentials-fresh', _creds_boot.start_fresh)
        if _creds_boot.corrupt_error:
            notify.notify("Saved keys can't be read", 'error', _creds_boot.corrupt_error, source='settings',
                          key='credentials-corrupt', action={'repair': 'credentials-fresh', 'label': 'Start fresh'})
        else:
            notify.forget('credentials-corrupt')        # it reads again: the notice and its button go
        # and what her plugins and tasks keep, in its own file beside it (credentials.kept.json)
        _kept_broken = _creds_boot.kept_error
        if _kept_broken:
            notify.notify("Plugin keys can't be read", 'error', _kept_broken, source='settings', key='kept-secrets-corrupt')
        else:
            notify.forget('kept-secrets-corrupt')
    except Exception as e:
        logger.debug(f"credentials-corrupt notice skipped: {e}")
    # And for the stored secrets of her devices (their own file beside it).
    try:
        from core.devices import secret_store as _dev_secrets
        from core import notify
        notify.register_repair('device-secrets-fresh', _dev_secrets.start_fresh)
        _dev_broken = _dev_secrets.unreadable()
        if _dev_broken:
            notify.notify("Device secrets can't be read", 'error', _dev_broken, source='devices',
                          key='device-secrets-corrupt', action={'repair': 'device-secrets-fresh', 'label': 'Start fresh'})
        else:
            notify.forget('device-secrets-corrupt')     # it reads again: the notice and its button go
    except Exception as e:
        logger.debug(f"device-secrets-corrupt notice skipped: {e}")
    
    # Auto-detect timezone if unset (upgrades skip setup wizard)
    # 'UTC' is also the DEFAULT, so it only means "unset" when the person
    # never saved it: someone who picked UTC had it replaced at every boot.
    _tz = getattr(config, 'USER_TIMEZONE', '') or ''
    if not _tz or (_tz == 'UTC' and 'USER_TIMEZONE' not in getattr(settings, '_user', {})):
        try:
            _tz_name = None
            # Read /etc/localtime symlink (Linux) — gives proper IANA name
            from pathlib import Path as _P
            _link = _P('/etc/localtime')
            if _link.is_symlink() and 'zoneinfo/' in str(_link.resolve()):
                _tz_name = str(_link.resolve()).split('zoneinfo/')[-1]
            if not _tz_name:
                # Windows (and non-symlink Linux): tzlocal knows the IANA
                # name. Optional dep — used when present, skipped quietly
                # when not. (The old astimezone().tzinfo.key "last resort"
                # was dead code: bare astimezone() returns a fixed-offset
                # timezone on EVERY platform, .key never exists.)
                try:
                    from tzlocal import get_localzone_name
                    _tz_name = get_localzone_name()
                except Exception:
                    _tz_name = None
            if _tz_name and _tz_name != 'UTC':
                settings.set('USER_TIMEZONE', _tz_name, persist=True)
                logger.info(f"Auto-detected timezone: {_tz_name}")
            elif sys.platform == 'win32':
                logger.warning("Timezone auto-detect unavailable on this box — "
                               "USER_TIMEZONE is UTC; scheduled tasks and the "
                               "prompt clock run in UTC until you set it in "
                               "Settings (pip install tzlocal enables detection)")
        except Exception:
            pass

    print("Starting Sapphire Voice Chat System")
    try:
        voice_chat = VoiceChatSystem()
    except Exception as e:
        print(f"FATAL: System init failed: {e}")
        import traceback
        traceback.print_exc()
        return 1
    
    print("Starting Sapphire server")

    try:
        if not voice_chat.start_background_services():
            logger.critical("Essential background services failed to start.")
            voice_chat.stop()
            return 1

        voice_chat.start_voice_components()

        # Inject system into FastAPI app
        set_system(voice_chat, restart_callback=request_restart, shutdown_callback=request_shutdown)

        # Conversation mode comes back the way it was left (local here; a browser tab resumes itself)
        acting.house(target=voice_chat.get_conversation_manager().resume,
                         daemon=True, name='conv-resume').start()

        # Continuity - scheduled autonomous tasks
        from core.continuity import ContinuityScheduler, ContinuityExecutor
        continuity_executor = ContinuityExecutor(voice_chat)
        continuity_scheduler = ContinuityScheduler(voice_chat, continuity_executor)
        voice_chat.continuity_scheduler = continuity_scheduler  # Attach for stop() and API routes
        continuity_scheduler.start()
        logger.info("Continuity scheduler started")

        # The cadence organ — her unprompted turns (rooms arm it per chat)
        from core import cadence as _cadence
        _cadence.start(voice_chat)

        # a chat room's seat chats whose room or seat is gone (core/rooms.py)
        try:
            from core import rooms as _rooms
            _rooms.sweep()
        except Exception as e:
            logger.warning(f"room seat-chat sweep failed: {e}")

        # The Sapphire Launcher's LLM joins Auto, first, the first boot it is seen
        from core import launcher_llm
        launcher_llm.adopt_in_background()

        # The setup wizard's picks that a restart cut short mid-download run again
        try:
            from core import provider_switch
            provider_switch.resume()
        except Exception as e:
            logger.warning(f"picks left by a restart were not picked up: {e}")

        # Wire scheduler into plugin loader for plugin schedule tasks
        from core.plugin_loader import plugin_loader
        plugin_loader.set_scheduler(continuity_scheduler)

        # Background update checker (checks GitHub every 24h)
        from core.updater import updater as app_updater
        app_updater.start_background_checker()

        # Plugin Spotlight: the store's featured list, checked about once a day (never with the store off)
        try:
            from core.routes.store import start_spotlight_refresher
            start_spotlight_refresher()
        except Exception as e:
            logger.warning(f"spotlight refresher not started: {e}")

        # Scheduled backups (daily at 3am)
        from core.backup import backup_manager
        backup_manager.start_scheduler()

        # Devices whose things come and go (a keyboard is plugged in): their
        # drivers are kept told. A fault here must never stop the start.
        try:
            from core.devices import presence as _presence
            _presence.start()
            from core.devices import glass as _glass
            _glass.start()                   # screens follow their chat's name and scene
        except Exception as e:
            logger.error(f"Device presence did not start: {e}", exc_info=True)
        # Is each device reachable: one keeper believes online or offline.
        try:
            from core.devices import health as _health
            _health.start()
            from core.devices import engine as _dev_engine
            _dev_engine.retell()          # the device tools' descriptions name the fleet
        except Exception as e:
            logger.error(f"Device health did not start: {e}", exc_info=True)
        # Devices with storage are backup targets: the 3am run ships to them.
        try:
            from core.devices import storage as _dev_storage
            _dev_storage.register()
        except Exception as e:
            logger.error(f"Device backup targets did not register: {e}", exc_info=True)

        # Dev mode: auto-reload plugins on file changes
        import os
        if os.environ.get("SAPPHIRE_DEV"):
            plugin_loader.start_watcher()
            logger.info("Plugin file watcher started (SAPPHIRE_DEV)")

        settings.start_file_watcher()

        from core import prompts
        prompts.prompt_manager.start_file_watcher()
        logger.info("Prompt file watcher started")

        toolset_manager.start_file_watcher()
        logger.info("Toolset file watcher started")

        from core.spice_sets import spice_set_manager
        spice_set_manager.start_file_watcher()
        logger.info("Spice set file watcher started")

        from core import gpu_status
        gpu_status.start_background()   # can this torch see the card? (Status page, voice tabs, log)

        # Display clickable URL for user
        protocol = 'https' if config.WEB_UI_SSL_ADHOC else 'http'
        host_display = 'localhost' if config.WEB_UI_HOST in ('0.0.0.0', '127.0.0.1') else config.WEB_UI_HOST
        url = f"{protocol}://{host_display}:{config.WEB_UI_PORT}"

        # ANSI colors: cyan background, black text, bold
        CYAN_BG = '\033[46m'
        BLACK = '\033[30m'
        BOLD = '\033[1m'
        RESET = '\033[0m'
        # SOCKS boot probe — late on purpose: plugin scan is done, so the
        # load_errors toast lane exists for a dead-proxy warning.
        from core.socks_proxy import start_boot_probe
        start_boot_probe()

        logger.info(f"Sapphire is running. Starting uvicorn server...")

        # Bind the web port HERE, in the main thread, before the banner. uvicorn
        # binding inside its daemon thread died with a swallowed SystemExit on a
        # taken port, and the rest of her kept running headless on the same
        # user/ as the instance that had the port (the twin, 2026-10-16).
        from core.single_instance import (bind_when_free, is_port_taken, is_addr_not_ready,
                                          port_holder, EXIT_ANOTHER_INSTANCE, EXIT_CONFIG)
        try:
            web_sock = bind_when_free(config.WEB_UI_HOST, config.WEB_UI_PORT, log=logger.warning)
        except OSError as e:
            if is_addr_not_ready(e):
                # Not a config error: exit 44 told systemd never to restart, so a
                # VPN that came up a minute late kept her down for good.
                logger.error(f"Address {config.WEB_UI_HOST} is still not up: {e}. Exiting so the runner retries.")
                return 1
            if is_port_taken(e):
                who = port_holder(config.WEB_UI_PORT)
                logger.error(f"Port {config.WEB_UI_PORT} is already taken{' by ' + who if who else ''}: "
                             f"another Sapphire is probably running at {url}. Not starting a second one.")
                return EXIT_ANOTHER_INSTANCE
            logger.error(f"Cannot listen on {config.WEB_UI_HOST}:{config.WEB_UI_PORT}: {e}. Check WEB_UI_HOST and WEB_UI_PORT.")
            return EXIT_CONFIG

        # Run uvicorn on that socket, in a thread so the main loop can watch for
        # restart/shutdown signals and for the server thread itself dying.
        ssl_paths = get_ssl_context()
        server_config = uvicorn.Config(
            app,
            host=config.WEB_UI_HOST,
            port=config.WEB_UI_PORT,
            log_level="info",
            # No access log. core/sapphire_logging pins `uvicorn.access` quiet,
            # but building this Config re-ran uvicorn's own logging setup,
            # which gave that logger its own stdout handler at INFO: every
            # request line went to the journal with its full query string
            # (the words typed into chat search, a memory's private key, a
            # chat's name on nearly every call), past the redaction filter.
            # Found by the log scout 2026-11-26; 69 lines in three minutes.
            access_log=False,
            ssl_certfile=ssl_paths[0] if ssl_paths else None,
            ssl_keyfile=ssl_paths[1] if ssl_paths else None,
        )
        server = uvicorn.Server(server_config)
        server_failure = []
        server_done = threading.Event()

        def run_server():
            try:
                server.run(sockets=[web_sock])
            except BaseException as e:      # SystemExit included: uvicorn exits its thread on a bad start
                server_failure.append(e)
            finally:
                server_done.set()

        server_thread = acting.house(target=run_server, daemon=True, name='uvicorn')
        server_thread.start()

        # The banner waits for the server to be really up. A bad certificate or
        # host dies in that thread: a configuration exit, not a headless run.
        deadline = time.monotonic() + 60
        while not server.started and not server_done.is_set() and time.monotonic() < deadline:
            time.sleep(0.1)
        if not server.started:
            why = server_failure[0] if server_failure else ('did not start within 60 s' if not server_done.is_set() else 'stopped before it started')
            logger.error(f"Web server failed to start on {config.WEB_UI_HOST}:{config.WEB_UI_PORT}: {why!r}. "
                         "Check WEB_UI_HOST, WEB_UI_PORT and the SSL certificate settings.")
            return EXIT_CONFIG

        print(f"\n{CYAN_BG}{BLACK}{BOLD} * SAPPHIRE IS NOW ACTIVE: {url} {RESET}\n")

        # Main loop - check for restart/shutdown signals, and for the web server dying
        while not _restart_requested and not _shutdown_requested:
            try:
                time.sleep(0.5)
            except KeyboardInterrupt:
                # Windows: KeyboardInterrupt can bypass signal handler during sleep
                _shutdown_requested = True
            if server_done.is_set() and not _restart_requested and not _shutdown_requested:
                # nobody asked and the web server is gone: a headless Sapphire is not a Sapphire
                logger.error(f"Web server stopped unexpectedly: {server_failure[0]!r}" if server_failure
                             else "Web server stopped unexpectedly")
                return 1

        # Determine exit code
        if _restart_requested:
            logger.info("Restart signal received, shutting down for restart...")
            exit_code = 42
        else:
            logger.info("Shutdown signal received...")
            exit_code = 0

        # Signal uvicorn to shutdown
        server.should_exit = True

    finally:
        # If stopping wedges, the watchdog dumps every thread's stack and ends
        # the process with the code the runner expects, instead of a restart
        # that never comes. It also covers the interpreter's own wait for
        # non-daemon threads after this function returns.
        from core import watchdog
        watchdog.arm(60, lambda: 42 if _restart_requested else (0 if _shutdown_requested else 1))
        voice_chat.stop()

    return exit_code


if __name__ == "__main__":
    # Allow direct execution for debugging
    sys.exit(run())