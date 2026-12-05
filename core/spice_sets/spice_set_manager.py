# core/spice_sets/spice_set_manager.py
import logging
import json
import threading
import time
from pathlib import Path
from core.fs_utils import replace_with_retry
from core import paths
from core import acting
from core import layers

logger = logging.getLogger(__name__)

class SpiceSetManager:
    """Manages spice set definitions with hot-reload and user overrides."""

    _beneath = layers.NoLayer()

    def __init__(self):
        self.BASE_DIR = Path(__file__).parent
        self.USER_DIR = paths.user("spice_sets")

        self._sets = {}
        self._active_name = 'default'
        self.corrupt_error = None    # why the user file can't be read; saves are refused while set

        self._lock = threading.Lock()
        self._watcher_thread = None
        self._watcher_running = False
        self._last_mtimes = {}
        self._beneath = layers.Beneath('spice_sets', self.BASE_DIR / "spice_sets.json")

        try:
            self.USER_DIR.mkdir(parents=True, exist_ok=True)
            logger.info(f"Spice set user directory: {self.USER_DIR}")
        except Exception as e:
            logger.error(f"Failed to create spice set user directory: {e}")

        self._load()

    def _load(self):
        """The person's own spice sets (_load_own), then what ships laid beneath
        them: an item that shipped after the person's file was made, which
        that file never got (core/layers.py). Today that is none."""
        self._load_own()
        laid = sorted(self._beneath.laid)
        if laid:
            logger.info(f"{len(laid)} shipped spice sets shown beneath the person's own: {laid}")

    def _load_own(self):
        """Load spice sets from user file. Seeds from core defaults on first run only.

        After first run, user/spice_sets.json is authoritative — deleted sets
        stay deleted across restarts. Mirrors the c0b6817 fix for personas.
        """
        user_path = self.USER_DIR / "spice_sets.json"
        core_path = self.BASE_DIR / "spice_sets.json"

        if user_path.exists():
            try:
                with open(user_path, 'r', encoding='utf-8-sig') as f:
                    data = json.load(f)
                if not isinstance(data, dict):
                    raise ValueError("the file is not a JSON object")
                self._sets = self._beneath.lay({k: v for k, v in data.items() if not k.startswith('_')})
                self._readable(True)
            except Exception as e:
                # Keep the sets already loaded (none at boot) and refuse every
                # save: the next one used to write an empty file over all of them.
                logger.error(f"Failed to load user spice sets (file left as it is): {e}")
                self._readable(False, e)
            logger.info(f"Loaded {len(self._sets)} spice sets")
            return

        # First run — seed from core defaults
        self._sets = {}
        try:
            with open(core_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            self._sets = self._beneath.lay({k: v for k, v in data.items() if not k.startswith('_')})
        except Exception as e:
            logger.error(f"Failed to load core spice sets for first-run seed: {e}")

        if self._sets:
            self._save_to_user()
            logger.info(f"First run — seeded {len(self._sets)} spice sets from defaults")

    def _readable(self, ok, why=None):
        """Set or clear corrupt_error, and say it once per change."""
        was = self.corrupt_error
        self.corrupt_error = None if ok else (
            f"Your spice sets file (user/spice_sets/spice_sets.json) can't be read ({why}). "
            f"Sapphire won't save spice sets over it. Fix the file, or delete it to start from the defaults.")
        if bool(was) == bool(self.corrupt_error):
            return
        try:
            from core import notify
            if self.corrupt_error:
                notify.notify("Spice sets can't be read", 'error', self.corrupt_error,
                              source='spices', key='spice-sets-corrupt')
            else:
                notify.forget('spice-sets-corrupt')
        except Exception as e:
            logger.debug(f"spice sets notice skipped: {e}")

    def reload(self):
        with self._lock:
            self._load()
            logger.info("Spice sets reloaded")

    def start_file_watcher(self):
        if self._watcher_thread is not None and self._watcher_thread.is_alive():
            return
        self._watcher_running = True
        self._watcher_thread = acting.house(
            target=self._file_watcher_loop, daemon=True, name="SpiceSetFileWatcher"
        )
        self._watcher_thread.start()
        logger.info("Spice set file watcher started")

    def stop_file_watcher(self):
        if self._watcher_thread is None:
            return
        self._watcher_running = False
        if self._watcher_thread.is_alive():
            self._watcher_thread.join(timeout=5)
        logger.info("Spice set file watcher stopped")

    def _file_watcher_loop(self):
        watch_files = [
            self.BASE_DIR / "spice_sets.json",
            self.USER_DIR / "spice_sets.json"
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
                        time.sleep(0.5)
                        self.reload()
                        for p in watch_files:
                            if p.exists():
                                self._last_mtimes[str(p)] = p.stat().st_mtime
                        break
                    self._last_mtimes[path_key] = current_mtime
            except Exception as e:
                logger.error(f"Spice set file watcher error: {e}")
                time.sleep(5)

    # === Getters ===

    def get_set(self, name: str) -> dict:
        return self._sets.get(name, {})

    def get_categories(self, name: str) -> list:
        return self._sets.get(name, {}).get('categories', [])

    def get_emoji(self, name: str) -> str:
        return self._sets.get(name, {}).get('emoji', '')

    def set_emoji(self, name: str, emoji: str) -> bool:
        if name not in self._sets or self.corrupt_error:
            return False
        with self._lock:
            if emoji:
                self._sets[name]['emoji'] = emoji
            else:
                self._sets[name].pop('emoji', None)
            return self._save_to_user()

    def get_all_sets(self) -> dict:
        return self._sets.copy()

    def get_set_names(self) -> list:
        return list(self._sets.keys())

    def set_exists(self, name: str) -> bool:
        return name in self._sets

    @property
    def active_name(self):
        return self._active_name

    @active_name.setter
    def active_name(self, name):
        self._active_name = name

    # === CRUD ===

    def save_set(self, name: str, categories: list) -> bool:
        if self.corrupt_error:
            return False
        with self._lock:
            existing = self._sets.get(name, {})
            self._sets[name] = {"categories": categories}
            if 'emoji' in existing:
                self._sets[name]['emoji'] = existing['emoji']
            return self._save_to_user()

    def delete_set(self, name: str) -> bool:
        if name not in self._sets or self.corrupt_error:
            return False
        with self._lock:
            was = self._sets.pop(name)
            if self._save_to_user():
                return True
            self._sets[name] = was          # it said no: then it is still there (and the layer hides nothing later)
            return False

    def rename_category(self, old: str, new: str) -> bool:
        """A spice category was renamed: every set that held it holds the new name."""
        if self.corrupt_error:
            return False
        with self._lock:
            hit = False
            for s in self._sets.values():
                cats = s.get('categories')
                if isinstance(cats, list) and old in cats:
                    s['categories'] = [new if c == old else c for c in cats]
                    hit = True
            return self._save_to_user() if hit else True

    def _save_to_user(self) -> bool:
        user_path = self.USER_DIR / "spice_sets.json"
        if self.corrupt_error:
            logger.error("Spice sets save refused: the user file is unreadable")
            return False
        try:
            self.USER_DIR.mkdir(parents=True, exist_ok=True)
            data = {"_comment": "Your spice sets"}
            data.update(self._beneath.own(self._sets))     # the person's own: not what is laid beneath, still as shipped
            tmp_path = user_path.with_suffix('.tmp')
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
            replace_with_retry(tmp_path, user_path)
            self._beneath.saved(self._sets)
            self._last_mtimes[str(user_path)] = user_path.stat().st_mtime
            logger.info(f"Saved {len(self._sets)} spice sets to {user_path}")
            return True
        except Exception as e:
            logger.error(f"Failed to save spice sets to {user_path}: {e}")
            return False

    @property
    def sets(self):
        return self._sets


# Singleton instance
spice_set_manager = SpiceSetManager()
