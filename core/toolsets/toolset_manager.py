# core/toolsets/toolset_manager.py
import logging
import json
import threading
import time
from pathlib import Path
from core.fs_utils import replace_with_retry, flush_to_disk
from core import paths
from core import layers
from core import acting

logger = logging.getLogger(__name__)

class ToolsetManager:
    """Manages toolset definitions with hot-reload and user overrides."""

    _beneath = layers.NoLayer()
    corrupt_error = None         # why the user file can't be read; saves are refused while set
    
    def __init__(self):
        self.BASE_DIR = Path(__file__).parent
        self.USER_DIR = paths.user("toolsets")
        
        self._toolsets = {}
        
        self._lock = threading.Lock()
        self._watcher_thread = None
        self._watcher_running = False
        self._last_mtimes = {}  # Per-file mtime tracking
        self._beneath = layers.Beneath('toolsets', self.BASE_DIR / "toolsets.json")
        
        # Ensure user directory exists
        try:
            self.USER_DIR.mkdir(parents=True, exist_ok=True)
            logger.info(f"Toolset user directory: {self.USER_DIR}")
        except Exception as e:
            logger.error(f"Failed to create toolset user directory: {e}")
        
        self._load()
    
    def _load(self):
        """The person's own toolsets (_load_own), then what ships laid beneath
        them: an item that shipped after the person's file was made, which
        that file never got (core/layers.py). Today that is none."""
        self._load_own()
        laid = sorted(self._beneath.laid)
        if laid:
            logger.info(f"{len(laid)} shipped toolsets shown beneath the person's own: {laid}")

    def _load_own(self):
        """Load toolsets from user file. Seeds from core defaults on first run only.

        After first run, user/toolsets.json is authoritative — deleted toolsets
        stay deleted across restarts. Mirrors the c0b6817 fix for personas.
        """
        user_path = self.USER_DIR / "toolsets.json"
        core_path = self.BASE_DIR / "toolsets.json"

        if user_path.exists():
            # User file is authoritative — no re-seeding on boot
            try:
                with open(user_path, 'r', encoding='utf-8-sig') as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("the file is not a JSON object")
                self._toolsets = self._beneath.lay({k: v for k, v in data.items() if not k.startswith('_')})
                self._readable(True)
                # The ledger first: any save below writes it back, and a save
                # before it was read dropped it - the once-adds then re-ran.
                self._migrations = [m for m in (data.get('_migrations') or []) if isinstance(m, str)]
            except Exception as e:
                # Fail-safe (2026-08-19): an unreadable file must not run the
                # migrations below — they seed factory defaults and SAVE,
                # clobbering a file the user might still hand-recover. On a
                # reload (watcher mid-write race, transient corruption), keep
                # the previous in-memory registry: wiping to {} made every
                # toolset name dangle, so the next apply fell to 'none' —
                # zero tools, cemented until restart. On first load there is
                # nothing to keep — empty registry, file left untouched.
                if self._toolsets:
                    logger.error(f"Failed to load user toolsets: {e} — keeping "
                                 f"{len(self._toolsets)} previously loaded toolsets")
                else:
                    logger.error(f"Failed to load user toolsets: {e} — no toolsets "
                                 f"available; file left untouched for recovery")
                # "Left untouched" was a promise nothing kept: the next save
                # (the librarian adds its own toolsets when they are missing,
                # and here they all are) wrote that ONE toolset over the file.
                self._readable(False, e)
                return
            # Targeted migration: ensure load-bearing toolsets exist. 'default'
            # is referenced by the agent persona (core/personas/personas.json)
            # and the agents plugin default_toolset setting; 'limited_web' is
            # the factory new-chat default (chat_defaults.json). On installs
            # that seeded their user file before these were shipped toolsets,
            # the consumers resolve to 0 tools and silently run with no
            # capability. Scout #8 — 2026-04-20; extended 2026-08-17. If the
            # user deliberately deleted one after this migration, they can
            # remove it again; we only seed when genuinely missing.
            missing = [n for n in ('default', 'limited_web') if n not in self._toolsets]
            if missing:
                try:
                    with open(core_path, 'r', encoding='utf-8') as f:
                        core_data = json.load(f)
                    seeded = []
                    for name in missing:
                        if core_data.get(name):
                            self._toolsets[name] = core_data[name]
                            seeded.append(name)
                    if seeded:
                        self._save_to_user()
                        logger.info(f"Seeded missing toolsets from core defaults (scout #8 migration): {seeded}")
                except Exception as e:
                    logger.warning(f"Toolset seed migration failed: {e}")
            # Targeted migration: rewrite meta tools renamed in a365e37 (2026-07).
            # Seeded-before-the-rename user toolsets still list the old names,
            # which silently drop at resolve time (logged INFO) — e.g. the
            # 'personality' toolset loses ALL its prompt/voice tools. Same shape
            # as the 'default' migration above: rewrite in place, persist once.
            if self._migrate_renamed_tools():
                self._save_to_user()
                logger.info("Migrated renamed meta-tool references in user toolsets")
            # One-time additions, ledgered in the file's _migrations key: each
            # runs once per install, so a tool the user removes afterwards
            # stays removed. (The ledger is read before the first save above.)
            added = self._apply_once_adds()
            seeded = self._apply_once_seeds(core_path)
            if added or seeded:
                self._save_to_user()
            logger.info(f"Loaded {len(self._toolsets)} toolsets")
            return

        # First run — seed from core defaults (they already carry every
        # one-time addition, so all are ledgered as done)
        self._migrations = list(self._ONCE_ADDS) + list(self._ONCE_SEEDS)
        self._toolsets = {}
        try:
            with open(core_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self._toolsets = self._beneath.lay({k: v for k, v in data.items() if not k.startswith('_')})
        except Exception as e:
            logger.error(f"Failed to load core toolsets for first-run seed: {e}")

        if self._toolsets:
            self._save_to_user()
            logger.info(f"First run — seeded {len(self._toolsets)} toolsets from defaults")

    def _readable(self, ok, why=None):
        """Set or clear corrupt_error, and say it once per change (as spice sets do)."""
        was = self.corrupt_error
        self.corrupt_error = None if ok else (
            f"Your toolsets file (user/toolsets/toolsets.json) can't be read ({why}). "
            f"Sapphire won't save toolsets over it. Fix the file, or delete it to start from the defaults.")
        if bool(was) == bool(self.corrupt_error):
            return
        try:
            from core import notify
            if self.corrupt_error:
                notify.notify("Toolsets can't be read", 'error', self.corrupt_error,
                              source='toolsets', key='toolsets-corrupt')
            else:
                notify.forget('toolsets-corrupt')
        except Exception as e:
            logger.debug(f"toolsets notice skipped: {e}")

    # Old -> new names for meta tools renamed in a365e37. The four *_piece tools
    # collapse into the single action-based prompt_pieces (deduped below).
    _TOOL_RENAMES = {
        "view_prompt": "prompt_view",
        "switch_prompt": "prompt_switch",
        "edit_prompt": "prompt_edit",
        "set_piece": "prompt_pieces",
        "remove_piece": "prompt_pieces",
        "create_piece": "prompt_pieces",
        "list_pieces": "prompt_pieces",
        "set_tts_voice": "set_voice",
        # Agents v2 (2026-10-06): the five agent tools, trinity_* and code_session
        # became four core tools. Any ONE of the old names grants all four - a
        # toolset that could only spawn must also be able to peek and answer, or
        # it could never resolve an agent's question.
        "agent_options": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "spawn_agent": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "check_agents": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "recall_agent": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "dismiss_agent": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "code_session": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "trinity_open": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "trinity_read": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "trinity_write": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "trinity_list": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        "trinity_close": ["agent_list", "agent_peek", "agent_spawn", "agent_action"],
        # Home Assistant 2.0 (2026-11-26): the 13 ha_* tools became a hub
        # device behind the three device tools. A toolset seeded before that
        # listed only the old names, and they dropped silently at resolve
        # time: a chat or a task set to it could no longer reach the house at
        # all. A toolset gets back what it could do and no more: one that
        # could change the house gets all three, one that could only look
        # gets the two that look. The phone ping and the camera picture alone
        # grant nothing: the only tool that does either now also switches
        # every thing the person left ticked, and a toolset that held just
        # ha_notify (one given to a Discord server, say) was never trusted
        # with the lights. The person adds device_action there on purpose.
        **{old: ["device_list", "device_status", "device_action"] for old in (
            "ha_activate", "ha_area_light", "ha_area_color", "ha_set_thermostat", "ha_set_light", "ha_set_switch")},
        **{old: ["device_list", "device_status"] for old in (
            "ha_list_scenes_and_scripts", "ha_list_areas", "ha_get_thermostat", "ha_list_lights_and_switches",
            "ha_house_status")},
        "ha_notify": [], "ha_get_camera_image": [],
    }

    # Tools added to shipped toolsets after installs already seeded their own
    # copy. key -> {toolset: [tools]}. A key never changes meaning: a new
    # addition gets a new key.
    _ONCE_ADDS = {
        # Her docs tool, unreachable in a new chat (limited_web) before 2.16.2
        "help_docs_2026_11": {"limited_web": ["search_help_docs"],
                              "personality": ["search_help_docs"]},
    }

    # Whole toolsets shipped after installs already seeded their own copy:
    # key -> [toolset names]. Each is copied in from the core file once, when
    # the user has no toolset of that name. One they made themselves under
    # the same name is left exactly as it is, and one they delete afterwards
    # stays deleted. A key never changes meaning.
    _ONCE_SEEDS = {
        # Memory she can read and nothing she can write: what to give a
        # private chat that should leave nothing outside the vault (her
        # notepad, self sheet and memories are not the vault's). Krem 2026-11-26.
        "memory_read_only_2026_11": ["memory_read_only"],
    }

    def _apply_once_seeds(self, core_path):
        """Copy each pending _ONCE_SEEDS toolset in from the core file, then
        ledger it. Returns True if the ledger or a toolset changed (caller
        persists). An unreadable core file leaves the entry pending."""
        pending = [k for k in self._ONCE_SEEDS if k not in self._migrations]
        if not pending:
            return False
        try:
            with open(core_path, 'r', encoding='utf-8') as f:
                core_data = json.load(f)
        except Exception as e:
            logger.warning(f"Toolset one-time seed skipped, core defaults unreadable: {e}")
            return False
        for key in pending:
            for name in self._ONCE_SEEDS[key]:
                if name not in self._toolsets and isinstance(core_data.get(name), dict):
                    self._toolsets[name] = core_data[name]
                    logger.info(f"Toolset '{name}' added (one-time: {key})")
            self._migrations.append(key)
        return True

    def _apply_once_adds(self):
        """Add each pending _ONCE_ADDS entry's tools to the user's toolsets of
        that name (a toolset the user deleted is skipped), then ledger it.
        Returns True if the ledger or a toolset changed (caller persists)."""
        changed = False
        for key, adds in self._ONCE_ADDS.items():
            if key in self._migrations:
                continue
            for ts_name, tools in adds.items():
                funcs = (self._toolsets.get(ts_name) or {}).get("functions")
                if not isinstance(funcs, list):
                    continue
                new = [t for t in tools if t not in funcs]
                if new:
                    funcs.extend(new)
                    logger.info(f"Toolset '{ts_name}': added {', '.join(new)} (one-time: {key})")
            self._migrations.append(key)
            changed = True
        return changed

    def _migrate_renamed_tools(self):
        """Rewrite renamed tool references in every user toolset, order-preserving
        and deduped (the *_piece collapse can produce repeats). A map value may
        be a list: one old name grants several new ones. Names not in the map
        are left untouched, so custom user tools are never disturbed. Returns
        True if anything changed (caller persists)."""
        changed = False
        for name, ts in self._toolsets.items():
            funcs = ts.get("functions")
            if not isinstance(funcs, list):
                continue
            new_funcs, seen = [], set()
            for fn in funcs:
                mapped = self._TOOL_RENAMES.get(fn, fn)
                for one in (mapped if isinstance(mapped, list) else [mapped]):
                    if one in seen:
                        continue
                    seen.add(one)
                    new_funcs.append(one)
            if new_funcs != funcs:
                logger.info(f"Toolset '{name}': renamed tools migrated "
                            f"({', '.join(f for f in funcs if f not in new_funcs)} -> "
                            f"{', '.join(f for f in new_funcs if f not in funcs)})")
                ts["functions"] = new_funcs
                changed = True
        return changed

    def reload(self):
        """Reload toolsets from disk."""
        with self._lock:
            self._load()
            logger.info("Toolsets reloaded")
    
    def start_file_watcher(self):
        """Start background file watcher."""
        if self._watcher_thread is not None and self._watcher_thread.is_alive():
            logger.warning("Toolset file watcher already running")
            return
        
        self._watcher_running = True
        self._watcher_thread = acting.house(
            target=self._file_watcher_loop,
            daemon=True,
            name="ToolsetFileWatcher"
        )
        self._watcher_thread.start()
        logger.info("Toolset file watcher started")
    
    def stop_file_watcher(self):
        """Stop the file watcher."""
        if self._watcher_thread is None:
            return
        
        self._watcher_running = False
        if self._watcher_thread.is_alive():
            self._watcher_thread.join(timeout=5)
        logger.info("Toolset file watcher stopped")
    
    def _file_watcher_loop(self):
        """Watch for file changes."""
        watch_files = [
            self.BASE_DIR / "toolsets.json",
            self.USER_DIR / "toolsets.json"
        ]
        
        while self._watcher_running:
            try:
                time.sleep(2)
                
                for path in watch_files:
                    if not path.exists():
                        continue
                    
                    path_key = str(path)
                    current_mtime = path.stat().st_mtime
                    last_mtime = self._last_mtimes.get(path_key)
                    
                    if last_mtime is not None and current_mtime != last_mtime:
                        logger.info(f"Detected change in {path.name}")
                        time.sleep(0.5)  # Debounce
                        self.reload()
                        # Update all mtimes after reload to prevent re-trigger
                        for p in watch_files:
                            if p.exists():
                                self._last_mtimes[str(p)] = p.stat().st_mtime
                        break  # Exit inner loop, start fresh
                    
                    self._last_mtimes[path_key] = current_mtime
            
            except Exception as e:
                logger.error(f"Toolset file watcher error: {e}")
                time.sleep(5)
    
    # === Getters ===
    
    def get_toolset(self, name: str) -> dict:
        """Get a toolset by name."""
        return self._toolsets.get(name, {})
    
    def get_toolset_functions(self, name: str) -> list:
        """Get function list for a toolset."""
        return self._toolsets.get(name, {}).get('functions', [])

    def get_toolset_type(self, name: str) -> str:
        """Get type for a toolset. All toolsets in the manager are 'user' type."""
        return 'user'

    def get_toolset_emoji(self, name: str) -> str:
        """Get custom emoji for a toolset, or empty string."""
        return self._toolsets.get(name, {}).get('emoji', '')

    def set_emoji(self, name: str, emoji: str) -> bool:
        """Set custom emoji on any toolset (including presets)."""
        if name not in self._toolsets:
            return False
        with self._lock:
            if emoji:
                self._toolsets[name]['emoji'] = emoji
            else:
                self._toolsets[name].pop('emoji', None)
            return self._save_to_user()
    
    def get_all_toolsets(self) -> dict:
        """Get all toolsets."""
        return self._toolsets.copy()
    
    def get_toolset_names(self) -> list:
        """Get list of toolset names."""
        return list(self._toolsets.keys())
    
    def toolset_exists(self, name: str) -> bool:
        """Check if toolset exists."""
        return name in self._toolsets
    
    # === CRUD for user toolsets ===
    
    def save_toolset(self, name: str, functions: list, *, expected=None) -> bool | None:
        """A stale editor gets None. Older callers can still create or overwrite."""
        with self._lock:
            if expected is not None and (name not in self._toolsets or
                                         self._toolsets[name].get("functions", []) != expected):
                return None
            existing = self._toolsets.get(name, {})
            self._toolsets[name] = {"functions": functions}
            # Preserve emoji if it existed
            if 'emoji' in existing:
                self._toolsets[name]['emoji'] = existing['emoji']
            return self._save_to_user()
    
    def remove_functions(self, names) -> bool:
        """Remove retired functions in one write, preserving order and metadata."""
        if not names:
            return True
        with self._lock:
            if self.corrupt_error:
                return False
            previous = {}
            for name, toolset in self._toolsets.items():
                funcs = toolset.get("functions", [])
                if names.intersection(funcs):
                    previous[name] = funcs
                    toolset["functions"] = [fn for fn in funcs if fn not in names]
            if not previous or self._save_to_user():
                return True
            for name, funcs in previous.items():
                self._toolsets[name]["functions"] = funcs
            return False

    def delete_toolset(self, name: str) -> bool:
        """Delete a toolset."""
        if name not in self._toolsets:
            return False

        with self._lock:
            was = self._toolsets.pop(name)
            if self._save_to_user():
                return True
            self._toolsets[name] = was      # it said no: then it is still there (and the layer hides nothing later)
            return False
    
    def repair_engine_drift(self, engine: str) -> list:
        """Bring every toolset in step with the memory engine that runs
        (core/toolsets/engine_drift.py). Returns the toolsets it changed."""
        from core.toolsets import engine_drift
        with self._lock:
            p = engine_drift.plan(self._toolsets, engine)
            for name, entry in p.items():
                ts = self._toolsets[name]
                ts['functions'] = engine_drift.apply(ts['functions'], entry)
                logger.info(f"Toolset '{name}': in step with {engine} "
                            f"(swapped {sorted(entry['swap']) or '-'}, added {entry['add'] or '-'})")
            if p and not self._save_to_user():
                raise RuntimeError("the toolsets file could not be written")
            return sorted(p)

    def _save_to_user(self) -> bool:
        """Save all toolsets to user file."""
        user_path = self.USER_DIR / "toolsets.json"
        if self.corrupt_error:
            logger.error("Toolsets save refused: the user file is unreadable")
            return False

        try:
            self.USER_DIR.mkdir(parents=True, exist_ok=True)

            data = {"_comment": "Your toolsets"}
            migrations = getattr(self, "_migrations", None)
            if migrations:
                data["_migrations"] = migrations
            data.update(self._beneath.own(self._toolsets))     # the person's own: not what is laid beneath, still as shipped
            
            tmp_path = user_path.with_suffix('.tmp')
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
                flush_to_disk(f)
            replace_with_retry(tmp_path, user_path)
            self._beneath.saved(self._toolsets)
            
            # Update mtime after save to prevent watcher from triggering
            self._last_mtimes[str(user_path)] = user_path.stat().st_mtime
            
            logger.info(f"Saved {len(self._toolsets)} toolsets to {user_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to save toolsets to {user_path}: {e}")
            return False
    
    @property
    def toolsets(self):
        """Property access to toolsets dict (for backward compat)."""
        return self._toolsets


# Singleton instance
toolset_manager = ToolsetManager()