# core/personas/persona_manager.py
import logging
import json
import shutil
import threading
from pathlib import Path
from core.fs_utils import replace_with_retry, flush_to_disk
from core import paths
from core import layers

logger = logging.getLogger(__name__)

# Static (non-scope) persona settings keys. Scope keys are merged dynamically
# from SCOPE_REGISTRY by get_persona_settings_keys() — function, not constant, because
# plugins can register new scopes at runtime and a module-import snapshot would miss them.
_STATIC_PERSONA_SETTINGS_KEYS = [
    "prompt", "toolset", "spice_set", "voice", "pitch", "speed",
    "spice_enabled", "spice_turns", "inject_datetime", "custom_context",
    "llm_primary", "llm_model",
    "trim_color", "background", "motion",
]


def get_persona_settings_keys() -> list:
    """Return the full list of keys a persona can bundle. Dynamic — includes
    all scope setting keys currently in SCOPE_REGISTRY at call time.

    Fixes a pre-existing silent bug where telegram_scope and discord_scope
    were missing from the hardcoded list and got stripped from saved personas.
    """
    from core.chat.function_manager import scope_setting_keys
    return _STATIC_PERSONA_SETTINGS_KEYS + scope_setting_keys()


def _scopes_off() -> dict:
    """Every scope a persona can carry, set to 'none'. A NEW persona starts
    with nothing bound: it used to copy the active chat's scopes (Sapphire's
    memory, her email and bot) or read as 'default' — an account most
    installs never made (Krem, 2026-11-08). The user picks what it gets."""
    from core.chat.function_manager import scope_setting_keys
    return {k: 'none' for k in scope_setting_keys()}


def __getattr__(name):
    """Module-level backcompat shim for `from ... import PERSONA_SETTINGS_KEYS`.

    External read-only callers still work — they get the current dynamic list.
    Tests that PATCH this name must migrate to patching `get_persona_settings_keys`.
    """
    if name == 'PERSONA_SETTINGS_KEYS':
        return get_persona_settings_keys()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class PersonaManager:
    """Manages persona definitions with user overrides and avatar storage."""

    _beneath = layers.NoLayer()

    def __init__(self):
        self.BASE_DIR = Path(__file__).parent
        project_root = self.BASE_DIR.parent
        while project_root.parent != project_root:
            if (project_root / 'core').exists() or (project_root / 'main.py').exists():
                break
            project_root = project_root.parent

        self.PROJECT_ROOT = project_root
        self.USER_DIR = paths.user("personas")
        self.USER_AVATARS = self.USER_DIR / "avatars"
        self.BUILTIN_AVATARS = project_root / "interfaces" / "web" / "static" / "personas" / "avatars"

        self._personas = {}
        self._beneath = layers.Beneath('personas', self.BASE_DIR / "personas.json")
        self._scopes_stated = False     # see pin_absent_scopes
        self._lock = threading.Lock()

        try:
            self.USER_DIR.mkdir(parents=True, exist_ok=True)
            self.USER_AVATARS.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.error(f"Failed to create persona directories: {e}")

        self._load()

    def _load(self):
        """The person's own personas (_load_own), then what ships laid beneath
        them: an item that shipped after the person's file was made, which
        that file never got (core/layers.py). Today that is none."""
        self._load_own()
        laid = sorted(self._beneath.laid)
        for name in laid:
            self._seed_avatar((self._personas.get(name) or {}).get('avatar'))
        if laid:
            logger.info(f"{len(laid)} shipped personas shown beneath the person's own: {laid}")

    def _load_own(self):
        """Load personas from user file. Seeds from core defaults on first run only.

        After first run, user/personas/personas.json is authoritative — deleted
        personas stay deleted. Use merge_defaults() for explicit user-initiated
        restore of built-ins from the Backup UI.
        """
        user_path = self.USER_DIR / "personas.json"
        self._unread = None

        if user_path.exists():
            # User file is authoritative — no re-seeding on boot
            try:
                from core.fs_utils import read_json_waiting
                data = read_json_waiting(user_path)     # held for a moment (a scanner, a backup tool): asked for again
                self._personas = self._beneath.lay({k: v for k, v in data.items() if not k.startswith('_')})
                self._scopes_stated = bool(data.get(self._STATED))
                logger.info(f"Loaded {len(self._personas)} personas")
                return
            except OSError as e:
                # Could not be READ (a mount that dropped, a lock, a disk
                # error): not a damaged file. It used to be renamed aside like
                # one and the shipped personas saved in its place. Now it is
                # left alone: the shipped ones are shown for this run, and
                # nothing is saved over it (_save_to_user) until Sapphire is
                # started again and can read it.
                self._unread = f"{type(e).__name__}: {e}"
                logger.error(f"[PERSONA] personas.json could not be read ({self._unread}): left as it is, "
                             f"showing the shipped personas, saving nothing until it can be read")
                try:
                    from core.event_bus import publish, Events
                    from core import acting
                    publish(Events.CONTINUITY_TASK_ERROR, owner=acting.EVERYONE, data={
                        "task": "Personas",
                        "error": "Your personas could not be read from the disk, so the ones that ship with "
                                 "Sapphire are shown. Your file was not touched and nothing is saved over it: "
                                 "a change to a persona is not kept. Restart Sapphire once the disk is back.",
                    })
                except Exception:
                    pass
            except Exception as e:
                # 2026-04-22 fix D1 — pre-fix, `self._personas = {}` ran here
                # and the next persona create/update/delete saved the empty
                # dict OVER the corrupt file, permanently destroying whatever
                # salvageable content it had. Now: preserve the corrupt file
                # (timestamped) so manual recovery is possible, and fall
                # through to first-run seed from core defaults. User gets a
                # working Sapphire + their corrupt file on disk for forensics.
                logger.error(f"[PERSONA] Failed to load user personas: {e}")
                try:
                    from datetime import datetime as _dt
                    ts = _dt.now().strftime('%Y%m%d_%H%M%S')
                    preserved = user_path.with_name(user_path.name + f'.corrupt-{ts}')
                    user_path.rename(preserved)
                    logger.warning(f"[PERSONA] Corrupt personas.json preserved at {preserved}")
                except Exception as rename_err:
                    logger.error(f"[PERSONA] Could not preserve corrupt file: {rename_err}")
                    try:
                        shutil.copy2(user_path, preserved)
                        logger.warning(f"[PERSONA] Corrupt personas.json copied to {preserved}")
                    except Exception as copy_err:
                        # Neither moved nor copied: it is the only copy, and the seed
                        # below is not saved over it (_save_to_user asks _unread).
                        self._unread = f"damaged, and no copy of it could be made ({type(copy_err).__name__})"
                        logger.error(f"[PERSONA] No copy of the corrupt file could be made either: nothing is saved over it")
                try:
                    from core.event_bus import publish, Events
                    from core import acting
                    publish(Events.CONTINUITY_TASK_ERROR, owner=acting.EVERYONE, data={
                        "task": "Personas",
                        "error": f"personas.json was corrupt — preserved as backup, "
                                 f"seeded from core defaults. Check user/personas/ "
                                 f"for the corrupt-* backup to recover custom "
                                 f"personas manually.",
                    })
                except Exception:
                    pass
                # Fall through to first-run seed path below — safer than
                # leaving _personas = {} where the next save wipes the file.

        # First run — seed from core defaults
        core_path = self.BASE_DIR / "personas.json"
        try:
            with open(core_path, 'r', encoding='utf-8-sig') as f:
                data = json.load(f)
            self._personas = self._beneath.lay({k: v for k, v in data.items() if not k.startswith('_')})
        except Exception as e:
            logger.error(f"Failed to load core personas: {e}")
            self._personas = {}

        # Copy built-in avatars into user dir
        for persona in self._personas.values():
            self._seed_avatar(persona.get('avatar'))

        if self._personas and self._unread:
            logger.info(f"Showing {len(self._personas)} shipped personas while the person's file cannot be read")
        elif self._personas:
            self._scopes_stated = True      # a fresh seed has nothing older to keep
            self._save_to_user()
            logger.info(f"First run — seeded {len(self._personas)} personas from defaults")
        else:
            logger.info("Loaded 0 personas")

    def _seed_avatar(self, avatar_filename):
        """Copy a built-in avatar to user avatars if not already there."""
        if not avatar_filename:
            return
        src = self.BUILTIN_AVATARS / avatar_filename
        dst = self.USER_AVATARS / avatar_filename
        if src.exists() and not dst.exists():
            try:
                shutil.copy2(src, dst)
                logger.debug(f"Seeded avatar: {avatar_filename}")
            except Exception as e:
                logger.warning(f"Failed to seed avatar {avatar_filename}: {e}")

    not_saved = ''      # why the last change did not reach the disk, in words for the person ('' = it did, or was never tried)

    def _commit(self, change) -> bool:
        """One change to the personas, kept in memory only when it reached the
        disk: `change()` makes it on self._personas, it is saved, and after a
        refused save memory is what it was. A created persona used to stay in
        the list (gone at the next start), and an update or a rename stayed
        changed, after "Failed"."""
        import copy
        with self._lock:
            before = copy.deepcopy(self._personas)
            try:
                change()
            except BaseException:               # half made: memory is what it was, and the next save does not keep it
                self._personas.clear()
                self._personas.update(before)
                raise
            if self._save_to_user():
                return True
            # put back IN PLACE: the layer of shipped personas knows this table by
            # being this very dict (core/layers.py); another dict is "all the person's own"
            self._personas.clear()
            self._personas.update(before)
            return False

    def _save_to_user(self) -> bool:
        """Save all personas to user file."""
        user_path = self.USER_DIR / "personas.json"
        self.not_saved = ''
        if getattr(self, '_unread', None):
            self.not_saved = ("Your personas file could not be read when Sapphire started, so nothing is saved over "
                              "it and this change was not kept. Restart Sapphire once the disk is back.")
            # What is in memory is the shipped set, not the person's: writing
            # it would replace their file with it. Memory is NOT loaded again
            # here: every caller undoes its own change after a refused save,
            # against the dict it changed (a reload under it put the shipped
            # record over the person's own, or raised).
            logger.error(f"[PERSONA] Not saved: personas.json could not be read when Sapphire started "
                         f"({self._unread}). Restart Sapphire once the disk is back.")
            return False
        try:
            self.USER_DIR.mkdir(parents=True, exist_ok=True)
            data = {"_comment": "Your personas"}
            if self._scopes_stated:
                data[self._STATED] = True
            data.update(self._beneath.own(self._personas))     # the person's own: not what is laid beneath, still as shipped
            tmp_path = user_path.with_suffix('.tmp')
            with open(tmp_path, 'w', encoding='utf-8') as f:
                json.dump(data, f, indent=2)
                flush_to_disk(f)                # on the disk before the rename: a power cut left the name on an empty file
            replace_with_retry(tmp_path, user_path)
            self._beneath.saved(self._personas)
            logger.debug(f"Saved {len(self._personas)} personas")
            return True
        except Exception as e:
            logger.error(f"Failed to save personas: {e}")
            self.not_saved = (f"Your personas could not be saved to the disk ({type(e).__name__}), so this change "
                              f"was not kept.")
            return False

    # === Getters ===

    def get_all(self) -> dict:
        return self._personas.copy()

    def get(self, name: str) -> dict | None:
        """One persona with every scope stated: a scope its record doesn't name
        is off ('none'), for every reader alike - activation, new-chat defaults,
        tasks, room seats, agents, the editor. They used to disagree: activation
        filled a missing key with 'default' while the editor showed None and
        saved it, so an untouched Sapphire lost her email at the first edit
        (scout hunt 2026-11-13). A copy: the record changes through update()."""
        p = self._personas.get(name)
        if not isinstance(p, dict):
            return p
        return {**p, "settings": {**_scopes_off(), **(p.get("settings") or {})}}

    def exists(self, name: str) -> bool:
        return name in self._personas

    def get_names(self) -> list:
        return list(self._personas.keys())

    def get_list(self) -> list:
        """Get list of personas with summary info."""
        result = []
        for name, p in self._personas.items():
            result.append({
                "name": name,
                "tagline": p.get("tagline", ""),
                "avatar": p.get("avatar"),
                "trim_color": p.get("settings", {}).get("trim_color", ""),
            })
        return result

    # === CRUD ===

    def repoint_setting(self, key: str, old: str, new: str) -> list:
        """Rename/delete upkeep: personas whose settings[`key`] was `old` now
        hold `new` (a prompt renamed; a scope deleted, which goes to 'none').
        Only that one key of the personas that held it. Returns their names."""
        with self._lock:
            hit = [n for n, p in self._personas.items()
                   if (p.get('settings') or {}).get(key) == old]
            for n in hit:
                self._personas[n]['settings'][key] = new
            if hit:
                self._save_to_user()
        return hit

    def repoint_prompt(self, old_prompt: str, new_prompt: str) -> list:
        """Prompt-rename upkeep: personas whose prompt was `old_prompt`
        now use `new_prompt`. Returns the touched persona names."""
        return self.repoint_setting('prompt', old_prompt, new_prompt)

    @staticmethod
    def _vault_ref_sync(new_prompt, old_prompt):
        """Personas are one of the three referrer classes of the vault
        references index. Called OUTSIDE self._lock, best-effort."""
        try:
            from core.prompt_crud import vault_ref_sync
            vault_ref_sync(new_prompt, old_prompt)
        except Exception:
            pass

    def create(self, name: str, data: dict) -> bool:
        """Create a new persona."""
        self.not_saved = ''
        safe_name = self._sanitize_name(name)
        if not safe_name:
            return False
        if safe_name in self._personas:
            return False

        # avatar is server-owned (set_avatar) — a client-supplied
        # filename was later joined onto the avatars dir and unlinked.
        persona = {
            "name": safe_name,
            "tagline": data.get("tagline", ""),
            "avatar": None,
            "avatar_full": None,
            # Scopes the caller names win; the rest start off.
            "settings": self._clean_settings(
                {**_scopes_off(), **(data.get("settings") or {})})
        }
        ok = self._commit(lambda: self._personas.__setitem__(safe_name, persona))
        if ok:
            self._vault_ref_sync(persona["settings"].get("prompt"), None)
        return ok

    def rename_problem(self, name: str, new_name):
        """Why renaming `name` to `new_name` can't happen (a Problem), or None
        when it can (a same-name no-op is fine). The route answers .status."""
        from core.name_problem import Problem, TAKEN
        safe = self._sanitize_name(new_name or '')
        if not safe:
            return Problem("That name has no usable characters (letters, digits, space, - or _)")
        if safe != name and safe in self._personas:
            return Problem(f"A persona named '{safe}' already exists", TAKEN)
        return None

    def update(self, name: str, data: dict) -> bool:
        """Update an existing persona. A rename that can't land refuses the
        WHOLE update — it used to save the settings, skip the rename, and
        report success, so the editor chased the other persona's name and
        the next edit overwrote it (playwright hunt 2026-11-08)."""
        self.not_saved = ''
        if name not in self._personas:
            return False
        if "name" in data and self.rename_problem(name, data["name"]):
            return False

        old_prompt = (self._personas[name].get("settings") or {}).get("prompt") \
            if "settings" in data else None
        made = {}

        def change():
            persona = made['persona'] = self._personas[name]
            if "tagline" in data:
                persona["tagline"] = data["tagline"]
            if "settings" in data:
                # MERGE, never replace: the editor only sends what it renders
                # and imports only what a card carries — a replace wiped motion,
                # disabled plugins' scopes, and on card overwrite every scope
                # (memory then landed in 'default'). Hunt 2026-11-08.
                persona["settings"] = self._clean_settings(
                    {**(persona.get("settings") or {}), **(data["settings"] or {})})
            if "name" in data:
                # Rename (validated above; same-name is a no-op)
                new_name = self._sanitize_name(data["name"])
                if new_name != name:
                    persona["name"] = new_name
                    self._personas[new_name] = persona
                    del self._personas[name]
        ok = self._commit(change)
        persona = made.get('persona') or {}
        if ok and "settings" in data:
            self._vault_ref_sync(persona["settings"].get("prompt"), old_prompt)
        if ok and persona.get("name") != name:
            from core import referrers
            referrers.persona_renamed(name, persona.get("name"))
        return ok

    def delete(self, name: str) -> bool:
        """Delete a persona. Every holder of the name is released through
        core/referrers.persona_deleted (fix D3, 2026-04-22, moved there and
        corrected 2026-11-08: chats reset to '' — 'default' was a dangling
        name the next persona called "default" would have adopted)."""
        self.not_saved = ''
        if name not in self._personas:
            return False

        with self._lock:
            persona = self._personas[name]

            old_prompt = (persona.get("settings") or {}).get("prompt")
            del self._personas[name]
            ok = self._save_to_user()
            if ok:
                self._unlink_avatar_if_orphan(persona.get("avatar"))
            else:
                self._personas[name] = persona      # it said no: then it is still there (and the layer hides nothing later)
        if not ok:
            return False
        self._vault_ref_sync(None, old_prompt)
        if ok:
            # Chats, defaults, favorites, API keys — core/referrers.py. Runs
            # AFTER the save: the old inline handoff reset chats first, so a
            # failed save left chats pointing nowhere.
            from core import referrers
            referrers.persona_deleted(name)
        return ok

    def duplicate(self, name: str, new_name: str) -> bool:
        """Duplicate a persona with a new name."""
        self.not_saved = ''
        if name not in self._personas:
            return False
        safe_new = self._sanitize_name(new_name)
        if not safe_new or safe_new in self._personas:
            return False

        import copy
        persona = copy.deepcopy(self._personas[name])
        # A copy starts with every mind scope off, like a new persona: a
        # shared memory scope had her reading the original's memories.
        kept = {k: v for k, v in (persona.get("settings") or {}).items()
                if not k.endswith("_scope")}
        persona["settings"] = self._clean_settings({**kept, **_scopes_off()})
        src_prompt = persona["settings"].get("prompt")
        fork = self._fork_prompt(src_prompt, safe_new)
        if fork:
            persona["settings"]["prompt"] = fork
        with self._lock:
            persona["name"] = safe_new
            # Don't copy avatar — let user upload their own
            persona["avatar"] = None
            persona["avatar_full"] = None
            self._personas[safe_new] = persona
            ok = self._save_to_user()
            if not ok:
                del self._personas[safe_new]
        if not ok and fork:
            from core import prompt_crud
            prompt_crud.delete_prompt(fork, reason="persona duplicate failed")
        if ok:
            self._vault_ref_sync(persona["settings"].get("prompt"), None)
        return ok

    @staticmethod
    def _fork_prompt(src, base):
        """A duplicate gets its OWN prompt and character piece. Sharing the
        source's made the copy introduce itself as the original, an edit to
        'her' character rewrote the original, and her card shipped under the
        original's prompt name (Teri's Seraphina, 2026-11-08). Other pieces
        stay shared. Returns the fork's name, or None to keep the pointer
        (no prompt, a sentinel, or one the locked vault hides)."""
        if not src or src in ("default", "__story__"):
            return None
        from core import prompt_crud as pc, prompt_vault
        from core.prompt_manager import prompt_manager
        # The fork lives where its source lives, decided BEFORE the text is
        # read. With no origin a new name follows the vault's lock state: a
        # plain persona duplicated while the vault was open got a private,
        # vault-only prompt (local models only, no card export, asleep at the
        # next lock), and a vault prompt whose vault idle-locked mid-fork
        # would have been written out in plaintext (scout hunt 2026-11-13).
        # 'vault' is refused once the vault is locked: the pointer is kept.
        origin = 'vault' if pc.is_vault_prompt(src) else 'regular'
        data = pc.get_prompt(src)
        if not data:
            return None

        def free(problem):
            return next((n for n in [base] + [f"{base}-{i}" for i in range(2, 100)]
                         if not problem(n)), None)

        name = free(pc.prompt_name_problem)
        if not name:
            return None
        new = {"type": data["type"], "privacy_required": data.get("privacy_required", False)}
        piece = None
        if data["type"] == "monolith":
            new["content"] = data["content"]
        else:
            comps = dict(data["components"])
            char = comps.get("character")
            piece_origin = 'vault' if (isinstance(char, str)
                                       and prompt_vault.vault_has_piece("character", char)
                                       and char not in prompt_manager._components.get("character", {})) \
                else 'regular'
            text = prompt_manager.components.get("character", {}).get(char) \
                if isinstance(char, str) else None
            if isinstance(text, str):
                piece = free(lambda k: pc.piece_key_problem("character", k))
                if piece and pc.save_component("character", piece, text,
                                               reason=f"copied from '{char}' for '{base}'",
                                               origin=piece_origin)[0]:
                    comps["character"] = piece
                else:
                    piece = None
            new["components"] = comps
        ok, msg = pc.save_prompt(name, new, allow_overwrite=False,
                                 reason=f"forked from '{src}' for persona '{base}'", origin=origin)
        if not ok:
            logger.warning(f"Duplicate kept the shared prompt '{src}': {msg}")
            if piece:
                pc.delete_component("character", piece, reason="prompt fork failed")
            return None
        return name

    def create_from_settings(self, name: str, chat_settings: dict) -> bool:
        """Create a persona from current chat settings."""
        self.not_saved = ''
        safe_name = self._sanitize_name(name)
        if not safe_name or safe_name in self._personas:
            return False

        # The chat's prompt/voice/model come along; its scopes don't —
        # including keys of a plugin that's off right now (goal/knowledge).
        kept = {k: v for k, v in chat_settings.items() if not k.endswith('_scope')}
        settings = self._clean_settings({**kept, **_scopes_off()})
        persona = {
            "name": safe_name,
            "tagline": "",
            "avatar": None,
            "avatar_full": None,
            "settings": settings
        }
        ok = self._commit(lambda: self._personas.__setitem__(safe_name, persona))
        if ok:
            self._vault_ref_sync(settings.get("prompt"), None)
        return ok

    # === One-time: scopes a persona never named ===

    _STATED = "_scopes_stated"      # top-level flag in personas.json
    _scopes_stated = False          # class default: test doubles skip __init__

    def pin_absent_scopes(self) -> dict | None:
        """Once per personas file: write down, as 'default', every scope a
        persona doesn't name. Until 2026-11-13 a missing key MEANT 'default'
        (activation filled it in); from here it means off (get()). This keeps
        what each existing persona had before the meaning changed - nobody's
        memory or accounts go quiet on update.

        The four store scopes are pinned whether or not their plugin loaded
        this boot: her memory must not ride on one bad boot. Account scopes
        are pinned for the plugins that are on, loaded this boot or not, and
        for one that replaces a plugin that was on (_on_plugin_scope_keys);
        one enabled later starts off.
        The file itself carries the flag, so an old backup restored later is
        pinned again. Call after plugins registered their scopes. Backs up
        personas.json first. Returns {persona: [keys]} written, or None when
        the file was already stated."""
        if self._scopes_stated or not self._personas:
            return None     # nothing loaded: writing an empty file would stop the next boot's seed
        from core.chat.function_manager import scope_setting_keys
        try:
            on_keys = self._on_plugin_scope_keys()
        except Exception as e:      # her memory scopes must not wait on a plugin's odd manifest
            logger.warning(f"[PERSONAS] plugin manifests not read for the scope pin ({e!r}): loaded plugins only")
            on_keys = set()
        keys = sorted(set(scope_setting_keys()) | {f"{k}_scope" for k in self._STORE_SCOPES} | on_keys)
        changed = {}
        with self._lock:
            for name, p in self._personas.items():
                if not isinstance(p, dict):
                    continue
                if self._beneath.is_laid(name, p):
                    continue        # shipped after this file was made: no older meaning of its absent scopes to keep
                st = p.get("settings") if isinstance(p.get("settings"), dict) else {}
                missing = [k for k in keys if k not in st]
                if missing:
                    changed[name] = missing
            if changed:
                src = self.USER_DIR / "personas.json"
                bak = src.with_name("personas.json.pre-scope-pin.bak")
                if src.exists() and not bak.exists():       # the oldest copy is the one to keep
                    shutil.copy2(src, bak)
                for name, missing in changed.items():
                    p = self._personas[name]
                    if not isinstance(p.get("settings"), dict):
                        p["settings"] = {}
                    for k in missing:
                        p["settings"][k] = 'default'
            self._scopes_stated = True
            if not self._save_to_user():
                # Memory keeps the pins (this session behaves as before); the
                # file has no flag, so the next boot tries again.
                self._scopes_stated = False
                raise RuntimeError("personas.json save failed")
            if changed:
                # The pins are 'default' by name; where no such account exists
                # the one-time release below turns them off, so it runs again.
                try:
                    (self.USER_DIR / self.PHANTOM_MARKER).unlink(missing_ok=True)
                except OSError as e:
                    logger.warning(f"[PERSONAS] could not clear the phantom-release marker: {e}")
        if changed:
            logger.warning(f"[PERSONAS] wrote down scopes that were implied 'default': {changed}")
        return changed

    # === One-time: phantom 'default' scopes ===

    # Scopes where 'default' is a real bucket memories land in (created on
    # first write) — never released here.
    _STORE_SCOPES = ('memory', 'people', 'goal', 'knowledge')
    PHANTOM_MARKER = ".scope_phantoms_released"

    def release_phantom_scopes(self, lists: dict) -> dict | None:
        """Set account scopes stuck on 'default' to 'none' where that account
        doesn't exist. The old dropdown offered a 'default' option for every
        scope and saved it, so personas pointed email/bitcoin/github at an
        account nobody made (Krem, 2026-11-08). `lists` = {scope_key: [real
        values]} as the scope endpoints return them. An empty or missing list
        is skipped (a failed fetch must not look like "no accounts"). Runs once
        per install (marker file); backs up personas.json first. Returns
        {persona: [setting keys]} changed, or None when already done."""
        marker = self.USER_DIR / self.PHANTOM_MARKER
        if marker.exists():
            return None
        implicit = self._implicit_default_scopes()      # raises: nothing is released on a guess
        changed, judged = {}, False
        with self._lock:
            for key, values in (lists or {}).items():
                if key in self._STORE_SCOPES or key in implicit or not values:
                    continue
                judged = True                # a real list came back for this scope
                if 'default' in values:
                    continue
                setting = f"{key}_scope"
                for name, p in self._personas.items():
                    st = p.get("settings") or {}
                    if st.get(setting) == 'default':
                        changed.setdefault(name, []).append(setting)
            if changed:
                src = self.USER_DIR / "personas.json"
                bak = src.with_name("personas.json.pre-scope-release.bak")
                if src.exists() and not bak.exists():       # a second run keeps the first copy
                    shutil.copy2(src, bak)
                for name, keys in changed.items():
                    for k in keys:
                        self._personas[name]["settings"][k] = 'none'
                if not self._save_to_user():
                    raise RuntimeError("personas.json save failed")
            # Only a run that judged something is final: a failed fetch or
            # no accounts yet sends nothing, and marking that done made the
            # release a permanent no-op (ultrareview 2026-11-08).
            if judged:
                self.USER_DIR.mkdir(parents=True, exist_ok=True)
                marker.write_text("phantom 'default' scopes released\n", encoding='utf-8')
        if changed:
            logger.warning(f"[PERSONAS] released phantom 'default' scopes: {changed}")
        return changed

    @staticmethod
    def _implicit_default_scopes() -> set:
        """Scope keys where 'default' works with no account of that name -
        the plugin says so with "implicit_default": true on its scope. Social
        reads it as "the only profile", so releasing it switched off a
        working binding (scout hunt 2026-11-13). Not caught on purpose: if
        the manifests can't be read, the release must not run."""
        from core.plugin_loader import plugin_loader
        out = set()
        for info in list(plugin_loader._plugins.values()):
            caps = ((info or {}).get("manifest") or {}).get("capabilities") or {}
            for d in caps.get("scopes") or []:
                if isinstance(d, dict) and d.get("implicit_default") and d.get("key"):
                    out.add(d["key"])
        return out

    @staticmethod
    def _on_plugin_scope_keys() -> set:
        """Setting keys of the account scopes of every plugin the user has on,
        read from the manifests: the live registry only knows what loaded this
        boot. A plugin that is on but did not load (a missing package, a
        failed load) keeps its scope, and so does one that replaces a plugin
        that was on: Calendar is off on the first boot after it took
        google-calendar's place, and her personas lost it for good (scout
        2026-11-24)."""
        from core.plugin_loader import plugin_loader
        on, off = set(plugin_loader._get_enabled_list()), set(plugin_loader._get_disabled_list())
        out = set()
        for name, info in list(plugin_loader._plugins.items()):
            m = (info or {}).get("manifest") or {}
            if not ((info or {}).get("enabled") or name in on
                    or (m.get("default_enabled") and name not in off)
                    or on & set(m.get("replaces") or [])):
                continue
            for d in (m.get("capabilities") or {}).get("scopes") or []:
                if isinstance(d, dict) and str(d.get("key") or "").isidentifier():
                    out.add(f"{d['key']}_scope")
        return out

    # === Avatar ===

    def delete_avatar(self, name: str) -> bool:
        """Remove avatar for a persona, reverting to fallback."""
        if name not in self._personas:
            return False

        with self._lock:
            avatar = self._personas[name].get("avatar")
            self._personas[name]["avatar"] = None
            self._personas[name]["avatar_full"] = None
            ok = self._save_to_user()
            if ok:
                self._unlink_avatar_if_orphan(avatar)
            return ok

    def set_avatar(self, name: str, data: bytes) -> str | None:
        """Save a new avatar for a persona; returns its filename (None on
        failure). One fresh filename per upload: keyed by the persona name,
        a rename left the file behind and the next persona to take that
        name overwrote — then on delete removed — the renamed persona's
        picture (playwright hunt 2026-11-08). The replaced file goes only
        when no other persona still holds it."""
        if name not in self._personas:
            return None
        import secrets
        filename = f"{name}-{secrets.token_hex(4)}.webp"
        path = self.USER_AVATARS / filename
        try:
            path.write_bytes(data)
            with self._lock:
                if name not in self._personas:      # deleted meanwhile
                    path.unlink(missing_ok=True)
                    return None
                old = self._personas[name].get("avatar")
                self._personas[name]["avatar"] = filename
                if not self._save_to_user():
                    self._personas[name]["avatar"] = old
                    path.unlink(missing_ok=True)
                    return None
                self._unlink_avatar_if_orphan(old)
            return filename
        except Exception as e:
            logger.error(f"Failed to save avatar for {name}: {e}")
            return None

    def _unlink_avatar_if_orphan(self, filename):
        """Remove a user avatar file no persona references anymore. Caller
        holds self._lock. Built-in avatars (static dir) are never touched."""
        if not self._is_bare_filename(filename) \
                or any(p.get("avatar") == filename for p in self._personas.values()):
            return
        path = self.USER_AVATARS / filename
        try:
            path.unlink(missing_ok=True)
        except Exception as e:
            logger.warning(f"Failed to delete avatar {filename}: {e}")

    def get_avatar_path(self, name: str) -> Path | None:
        """Get filesystem path to persona's avatar."""
        persona = self._personas.get(name)
        if not persona or not persona.get("avatar"):
            return None

        avatar_file = persona["avatar"]
        if not self._is_bare_filename(avatar_file):
            return None

        # Check user avatars first
        user_path = self.USER_AVATARS / avatar_file
        if user_path.exists():
            return user_path

        # Fall back to built-in avatars
        builtin_path = self.BUILTIN_AVATARS / avatar_file
        if builtin_path.exists():
            return builtin_path

        return None

    # === Merge ===

    def merge_defaults(self, backup_dir=None):
        """Additive merge: add missing personas from core defaults. Returns count added."""
        if backup_dir:
            dest = Path(backup_dir) / "personas"
            dest.mkdir(parents=True, exist_ok=True)
            src = self.USER_DIR / "personas.json"
            if src.exists():
                shutil.copy2(src, dest / "personas.json")

        core_path = self.BASE_DIR / "personas.json"
        if not core_path.exists():
            return 0

        try:
            with open(core_path, 'r', encoding='utf-8-sig') as f:
                core_personas = {k: v for k, v in json.load(f).items() if not k.startswith('_')}
        except Exception as e:
            logger.error(f"Failed to load core personas for merge: {e}")
            return 0

        added = 0
        with self._lock:
            for name, persona in core_personas.items():
                if name not in self._personas:
                    self._personas[name] = persona
                    self._seed_avatar(persona.get('avatar'))
                    added += 1
                else:
                    # Seed avatar for existing personas that are missing theirs
                    core_avatar = persona.get('avatar')
                    if core_avatar and not self._personas[name].get('avatar'):
                        self._personas[name]['avatar'] = core_avatar
                        self._seed_avatar(core_avatar)
                        added += 1

            if added > 0:
                self._save_to_user()
                logger.info(f"Merged {added} new personas/avatars from defaults")

        return added

    # === Helpers ===

    @staticmethod
    def _is_bare_filename(f) -> bool:
        """A plain file name — no separators, no '..'. Legacy records may
        hold anything; never join one onto a directory unchecked."""
        return isinstance(f, str) and bool(f) and f not in ('.', '..') \
            and Path(f).name == f and '\\' not in f

    def _sanitize_name(self, name: str) -> str:
        """Sanitize persona name."""
        if not name or not name.strip():
            return ""
        safe = "".join(c for c in name if c.isalnum() or c in (' ', '-', '_')).strip()
        return safe.replace(' ', '_').lower()

    def _clean_settings(self, settings: dict) -> dict:
        """Only keep recognized settings keys. Calls get_persona_settings_keys()
        so new plugin scopes are picked up without restart.

        2026-04-22 fix D2 — preserve keys matching the `*_scope` pattern even
        if not currently in the allowlist. Rationale: plugin-provided scope
        keys enter SCOPE_REGISTRY when the plugin loads. If the plugin is
        temporarily unloaded (boot race, user-toggled off during upgrade),
        persona.update() strict-strips those keys from disk — silently
        losing the user's scope binding that would have come back when the
        plugin reloaded. Keep unknown *_scope keys in the persona; log at
        DEBUG so it's visible but not alarming.
        """
        allowed = set(get_persona_settings_keys())
        result = {}
        preserved_scope_keys = []
        for k, v in settings.items():
            if k in allowed:
                result[k] = v
            elif k.endswith('_scope'):
                # Looks like a plugin-provided scope key. Keep it — the plugin
                # may come back. Better to hold a stale binding than silently
                # wipe the user's intent.
                result[k] = v
                preserved_scope_keys.append(k)
        if preserved_scope_keys:
            logger.debug(
                f"[PERSONA] Preserved unknown scope keys not in current "
                f"SCOPE_REGISTRY: {preserved_scope_keys}"
            )
        if 'llm_model' in result:
            # The pair rule (2026-10-07): a model beside an auto/none provider
            # is dead at resolve time and lies to every picker — store ''.
            from core.chat.llm_providers.resolve import normalize_pair
            result['llm_model'] = normalize_pair(result.get('llm_primary'), result['llm_model'])[1]
        return result


# Singleton instance
persona_manager = PersonaManager()
