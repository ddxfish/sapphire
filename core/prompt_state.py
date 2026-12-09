import logging
import random
import threading
import time
from collections.abc import MutableMapping
from . import acting
from .prompt_manager import prompt_manager

logger = logging.getLogger(__name__)

# Runtime state (not in JSON) — guarded by _state_lock for thread safety.
# NEVER rebind _assembled_state: meta.py (and others) import the object
# directly, so replacement is always clear()+update() in place under the lock.
#
# ONE PER PERSON (v3 rung 4, R4-6c: "the holder"). What a person is wearing
# that no chat's settings and no stored prompt hold: the outfit `default`
# renders (the pieces they last wore, the name of the preset those came from
# and whether it was private), and the moods they tried on for some minutes.
# It lives in memory only, as it always did, and is kept in _people under the
# person. The two module names below are VIEWS of the acting person's own:
# every reader and writer of `_assembled_state` and `_transient_overlay`, here
# and in meta.py and prompt_crud.py, works on whoever is acting. With nobody
# acting the place is noted and the view is the one person's (core/acting.py
# key).
# THIS IS NOT "THE OPEN CHAT'S PROMPT" (v3 rung 4-6d). A chat's prompt is its
# saved `prompt` setting; its turns, the pages and her tools read that. The
# outfit here is what `default` wears, and opening a chat with an assembled
# prompt, or activating one, is how a person puts an outfit on.
_STATE_DEFAULTS = {
    "character": "sapphire",
    "location": "default",
    "relationship": "friend",
    "goals": "none",
    "format": "conversational",
    "scenario": "default",
    "extras": [],
    "emotions": [],
}
_state_lock = threading.Lock()
_people = {}                 # person -> {'state': {...}, 'timed': {...}}: what each is wearing
_HERE = ('prompt_state.py',)  # for the note made when nobody is acting: it names who came here


def _fresh():
    return {'state': {**{k: (list(v) if isinstance(v, list) else v) for k, v in _STATE_DEFAULTS.items()},
                      "active_preset": "default"},
            'timed': {}}


class _Mine(MutableMapping):
    """The acting person's own dict, behind one module name."""
    __slots__ = ('_field',)

    def __init__(self, field):
        self._field = field

    def _own(self):
        who = acting.key(self._field, 'what a person is wearing (core/prompt_state.py)', _HERE)[0]
        entry = _people.get(who)
        if entry is None:
            entry = _people.setdefault(who, _fresh())
        return entry[self._field]

    def __getitem__(self, key):
        return self._own()[key]

    def __setitem__(self, key, value):
        self._own()[key] = value

    def __delitem__(self, key):
        del self._own()[key]

    def __iter__(self):
        return iter(self._own())

    def __len__(self):
        return len(self._own())

    def __repr__(self):
        return repr(self._own())


_assembled_state = _Mine('state')

# Transient piece overlay — try-on pieces with a TTL. Shadows _assembled_state
# during assembly but never mutates it or the preset files: expiry just deletes
# the overlay entry and the persistent value shows through again. Expiry is
# lazy — expire_transients() runs on the same per-turn rail as spice refresh.
# Guarded by _state_lock. Shape: {component: (key, expires_at)} for
# single-value components, {component: [(key, expires_at), ...]} for
# extras/emotions. The acting person's own, like _assembled_state.
_transient_overlay = _Mine('timed')


def set_transient_piece(component, key, minutes):
    """Activate a piece for N minutes without touching persistent state."""
    expires = time.time() + minutes * 60
    with _state_lock:
        if component in ("extras", "emotions"):
            entries = [e for e in _transient_overlay.get(component, []) if e[0] != key]
            entries.append((key, expires))
            _transient_overlay[component] = entries
        else:
            _transient_overlay[component] = (key, expires)


def remove_transient_piece(component, key):
    """Drop a transient entry. Returns True if something was removed."""
    with _state_lock:
        entry = _transient_overlay.get(component)
        if entry is None:
            return False
        if component in ("extras", "emotions"):
            kept = [e for e in entry if e[0] != key]
            if len(kept) == len(entry):
                return False
            if kept:
                _transient_overlay[component] = kept
            else:
                del _transient_overlay[component]
            return True
        if entry[0] == key:
            del _transient_overlay[component]
            return True
        return False


def clear_transients():
    """Drop all transient pieces (prompt switch, chat reset)."""
    with _state_lock:
        had = bool(_transient_overlay)
        _transient_overlay.clear()
    return had


def drop_vault_pieces() -> bool:
    """Take every vault piece out of the live state: what is worn and what is
    timed. For the switch from a private chat to an ordinary one. The render
    was already closed there, but the KEYS stayed: her "active:" line named a
    vault mood to an ordinary (cloud) turn, and her next piece change forked
    them into a new plaintext preset (bug hunt 2026-11-26; the lock does the
    same through prompt_vault._handoff_active). Returns True if anything went.
    A single-value component that wore a vault piece goes back to its default."""
    try:
        from core import prompt_vault
        # holds_piece, not vault_has_piece: at a LOCK the key is dropped before
        # the eviction calls this, and vault_has_piece is False once locked, so
        # the vault's piece keys stayed in the worn outfit and rode `default`
        # to the pages and to an ordinary turn's prompt tools (names, no text;
        # Blue hunt, 2026-12-08). The sealed sidecar answers while locked.
        held = prompt_vault.holds_piece
    except Exception:
        return False
    dropped = False
    with _state_lock:
        for comp, default in _STATE_DEFAULTS.items():
            cur = _assembled_state.get(comp)
            if isinstance(cur, list):
                keep = [k for k in cur if not held(comp, k)]
                if len(keep) != len(cur):
                    _assembled_state[comp] = keep
                    dropped = True
            elif isinstance(cur, str) and cur and held(comp, cur):
                _assembled_state[comp] = default
                dropped = True
        for comp in list(_transient_overlay.keys()):
            entry = _transient_overlay[comp]
            if isinstance(entry, list):
                keep = [(k, exp) for k, exp in entry if not held(comp, k)]
                if len(keep) != len(entry):
                    dropped = True
                    if keep:
                        _transient_overlay[comp] = keep
                    else:
                        del _transient_overlay[comp]
            elif entry and held(comp, entry[0]):
                del _transient_overlay[comp]
                dropped = True
    return dropped


def expire_transients():
    """Drop expired transient pieces. Returns True if anything was dropped."""
    now = time.time()
    dropped = False
    with _state_lock:
        for comp in list(_transient_overlay.keys()):
            entry = _transient_overlay[comp]
            if isinstance(entry, list):
                kept = [e for e in entry if e[1] > now]
                if len(kept) != len(entry):
                    dropped = True
                    if kept:
                        _transient_overlay[comp] = kept
                    else:
                        del _transient_overlay[comp]
            elif entry[1] <= now:
                del _transient_overlay[comp]
                dropped = True
    return dropped


def get_transients():
    """Snapshot of live transients: {component: [(key, minutes_left), ...]}."""
    now = time.time()
    out = {}
    with _state_lock:
        for comp, entry in _transient_overlay.items():
            entries = entry if isinstance(entry, list) else [entry]
            live = [(k, max(1, int(round((exp - now) / 60)))) for k, exp in entries if exp > now]
            if live:
                out[comp] = live
    return out


# ── The name of the outfit ──
# `active_preset` in the state is the preset the worn pieces came from: put
# there by apply_scenario with the pieces, and nowhere else. It is the
# wardrobe's own label, not "the open chat's prompt": a chat's prompt is its
# saved `prompt` setting, and everything that means the chat reads the chat
# (core/brain.py, functions/meta.py). There used to be a second name beside
# this one, on the prompt manager, set for monoliths too and read by the
# pages, her tools and the privacy of `default` (v3 rung 4-6d).

def get_active_preset_name():
    """The preset whose pieces the person is wearing: the outfit `default`
    renders. `default` when it came from no preset (the factory outfit, after
    a reset, or after its preset was deleted or sealed)."""
    return _assembled_state.get("active_preset") or "default"


def set_worn_name(name: str):
    """The outfit stays on; what it is called changes. For a rename of its
    preset, and for the hand-offs to `default` when the preset it came from
    is gone (deleted, its plugin pack unloaded). No event."""
    with _state_lock:
        _assembled_state["active_preset"] = name or "default"


def is_current_prompt_private():
    """Is the outfit the person wears from a prompt marked private (or kept in
    the vault)? This is the privacy of `default` (core/prompt_crud.get_prompt).
    Read off the preset it came from while that preset exists (FULL view: a
    privacy answer never depends on who is reading); else what was true when
    it was put on. A deleted private preset's pieces are still its pieces."""
    name = get_active_preset_name()
    preset = prompt_manager.full_scenario_presets().get(name)
    if isinstance(preset, dict):
        return bool(preset.get('_privacy_required', False))
    return bool(_assembled_state.get('_private'))


def reset_to_defaults():
    """Reset to default assembled state (in place — see _assembled_state note)."""
    with _state_lock:
        _assembled_state.clear()
        _assembled_state.update(
            {k: (list(v) if isinstance(v, list) else v) for k, v in _STATE_DEFAULTS.items()})
        _assembled_state.update({"active_preset": "default"})        # (and no `_private`: the factory outfit is nobody's secret)
    return "Reset to default state"


# (The spice is not part of this state: each chat holds its own line, core/chat/turn_spice.py.)


def assemble_prompt():
    """Assemble the live prompt from current state + transient overlay.

    Rendering itself lives in prompt_manager.assemble_from_components — the
    single renderer shared with every CRUD/preview path. This function only
    contributes the runtime pieces: the state snapshot (thread-safe), the
    transient overlay, and template replacement for going live.

    Spice DOES NOT go into the assembled system prompt. Pre-2026-05-08 this
    appended `URGENT ALERT: {spice}`, which mutated the system prompt every
    rotation and broke Claude's prompt cache. Spice rides the ghost-message
    rail (core/ghost_messages.py) or, with SPICE_DELIVERY='system', is woven
    in by _get_system_prompt — never here. The prompt stays cacheable.
    """
    assembled = prompt_manager.assemble_from_components(live_state())
    return {"role": "system", "content": prompt_manager._replace_templates(assembled)}


def live_state():
    """What the live prompt wears right now: the state plus unexpired timed
    pieces. One snapshot for the renderer and for the vault check on it."""
    # Snapshot mutable state under lock to prevent iteration crash
    with _state_lock:
        return _with_timed(_assembled_state)


def wear_timed(components: dict) -> dict:
    """These pieces with the unexpired timed ones laid over them: a mood tried
    on for some minutes is worn over whatever outfit the open chat's turn
    builds (core/brain.py), as the live prompt wears it. A copy; with nothing
    timed it equals what was given."""
    with _state_lock:
        return _with_timed(components)


def _with_timed(components):
    """(under _state_lock) a copy of `components` with the timed overlay on it.
    Expired entries are skipped here and physically removed by
    expire_transients() on the per-turn rail."""
    state = {k: (list(v) if isinstance(v, list) else v) for k, v in components.items()}
    now = time.time()
    for comp, entry in _transient_overlay.items():
        if isinstance(entry, list):
            for key, exp in entry:
                if exp > now and key not in state.get(comp, []):
                    state.setdefault(comp, []).append(key)
        elif entry[1] > now:
            state[comp] = entry[0]
    return state


def apply_scenario(scenario_name) -> bool:
    """Apply a scenario preset (piece-based). All-or-nothing.

    Validates the preset's shape FIRST and builds a complete replacement
    state, then swaps it in under the lock — a bad value can no longer
    abort mid-loop and leave a chimera of old and new pieces (C-4).

    Complete-outfit semantics (Krem's ruling 2026-08-09): a preset IS the
    whole outfit. Components it omits reset to defaults (extras/emotions
    to []) instead of bleeding through from the previous preset.

    The outfit carries its own label and privacy: `active_preset` (the
    preset it came from) and `_private` (that preset was marked private, or is
    kept in the vault, when it was put on). No event is published here.

    Returns True on success, False on unknown name / bad shape — callers
    abort activation cleanly on False, keeping the previous prompt live.
    """
    # Full view: this installs piece KEYS, never text. On the reader's view a
    # missed lane would read a vault preset as "unknown" and the callers hand
    # the active prompt off to 'default' - a state change from seeing less.
    scenario = prompt_manager.full_scenario_presets().get(scenario_name)
    if not isinstance(scenario, dict):
        logger.error(f"apply_scenario: unknown scenario '{scenario_name}'")
        return False

    new_state = {k: (list(v) if isinstance(v, list) else v) for k, v in _STATE_DEFAULTS.items()}
    for component_type, value in scenario.items():
        # Underscore keys (_privacy_required) are preset metadata, not
        # components — keep them out of runtime state.
        if component_type.startswith('_'):
            continue
        if component_type in ("extras", "emotions"):
            if not isinstance(value, list):
                logger.error(f"apply_scenario: preset '{scenario_name}' has non-list "
                             f"{component_type} ({type(value).__name__}) — not applied")
                return False
            keys = [v for v in value if isinstance(v, str)]
            if len(keys) != len(value):
                logger.warning(f"apply_scenario: preset '{scenario_name}' {component_type} "
                               f"contains non-string keys — skipped")
            new_state[component_type] = keys
        else:
            if not isinstance(value, str):
                logger.error(f"apply_scenario: preset '{scenario_name}' has non-string "
                             f"{component_type} ({type(value).__name__}) — not applied")
                return False
            new_state[component_type] = value

    from_vault = False
    try:
        from core import prompt_vault
        from_vault = bool(prompt_vault.vault_has_prompt(scenario_name)
                          and scenario_name not in prompt_manager._scenario_presets)
    except Exception:
        from_vault = True                       # cannot tell: fail closed
    with _state_lock:
        new_state["active_preset"] = scenario_name
        new_state["_private"] = bool(scenario.get('_privacy_required', False)) or from_vault
        _assembled_state.clear()
        _assembled_state.update(new_state)
    return True