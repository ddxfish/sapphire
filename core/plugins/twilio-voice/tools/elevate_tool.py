# Elevate tool — spoken-key toolset elevation for live phone calls.
"""
elevate_toolset: the owner calls Sapphire, speaks a key set on the Realtime
rule, and the call's chat gets a real toolset — next turn. Mirror of
functions/meta.py switch_toolset with a phone-shaped lock on it. The keys, the
unlock toolset and the switches ALL live on the Realtime rule (one config
surface, 2026-07-16); the daemon stamps them onto the live call record at setup.

Three kinds of key, each ticked on the rule (2026-12-17). A call takes any
kind its rule has ticked and set:
  password        a fixed passphrase ("the key is alligator three"). Whoever
                  hears one call has it: the rule's page says "insecure".
  authenticator   the six digits an authenticator app shows; a code opens once.
  mental key      two words of a phrase the owner knows by heart, picked by
                  the date and the hour, then a count ("scottish gone 1").
The last two are checked by spoken_key.py, beside this plugin's daemon, and
what was used is kept in the plugin's state (`elevate`, by rule): a key heard
on the line is spent, across calls and across a restart.

Security posture:
- The tool schema reveals NOTHING: no toolset names, no capability hints. It is
  `hidden: true` (out of the UI and the 'all' toolset) and reaches a call's
  chat one way: the daemon names it in the chat's `extra_tools` for the length
  of a call whose rule allows elevation (daemon _arm_key_tool) - a per-caller
  chat or a saved one, on top of whatever toolset the chat has.
- Works only in a chat CURRENTLY hosting a live INBOUND call whose Realtime
  rule has "Allow elevation" checked and a key set. All failures — no call,
  rule not allowed, wrong key, attempts exhausted — return the same generic
  line (no oracle). Guessed keys are never logged.
- Key match is fuzzy (VOIP transcription: normalize case/punctuation, spoken
  digits) but rate-limited: 3 attempts per call, then dead until hangup. And
  across calls: 6 wrong keys on one rule within an hour close it to every
  caller until they age out (a new call used to bring 3 fresh tries).
- The rule's elevate_toolset is a LOCK, not a suggestion: when set, the key
  unlocks that toolset and nothing else — a caller-named toolset is overridden
  (the owner decided the destination in config, not mid-call over a noisy
  line). Only with no lock configured does the spoken toolset name count.
- Elevation dies with the call: the daemon puts the chat's own toolset back
  at hangup. The pre-call values live in the chat's settings (`twilio_hold`),
  so a restart mid-call still restores them (daemon _restore_hold).
- A good key also marks the call verified: the stranger rails come off and
  the line stamp says so (hooks/phone_context.py, hooks/caller_stamp.py).
"""
import difflib
import logging
import re
import threading
import time

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '🔑'
TOOL_CATEGORY = 'meta_danger'
AVAILABLE_FUNCTIONS = [
    'elevate_toolset',
]

TOOLS = [
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "hidden": True,
        "function": {
            "name": "elevate_toolset",
            "description": (
                "Check a passphrase, key words or code the caller speaks on this phone call. A correct one verifies "
                "them as your user and unlocks the call's tools. Call it whenever they give one."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "key": {
                        "type": "string",
                        "description": "Exactly as the caller said it: every word and number, in their order",
                    },
                    "toolset": {
                        "type": "string",
                        "description": "Omit for the configured default",
                    },
                },
                "required": ["key"],
            },
        },
    },
]

_REFUSAL = "That didn't work."
_MAX_ATTEMPTS = 3

# Spoken-digit folding: "alligator three" (STT) must match a stored "alligator3".
_NUM_WORDS = {"zero": "0", "oh": "0", "one": "1", "won": "1", "two": "2",
              "to": "2", "too": "2", "three": "3", "four": "4", "for": "4",
              "five": "5", "six": "6", "seven": "7", "eight": "8", "ate": "8",
              "nine": "9", "ten": "10"}


def _norm_key(s):
    s = re.sub(r"[^\w\s]", " ", (s or "").lower())
    return "".join(_NUM_WORDS.get(w, w) for w in s.split())


def _split_key(s):
    """Normalized key → (alpha_part, digit_part). Spoken-digit folding already
    turned 'three' into '3' in _norm_key, so the digit run is stable across STT."""
    n = _norm_key(s)
    return ("".join(c for c in n if not c.isdigit()),
            "".join(c for c in n if c.isdigit()))


def _resolve_target(named, locked):
    """Pick the elevation target. The owner-configured toolset (the lock) always
    wins; a caller-named toolset only counts when no lock is set. Returns
    (target, overrode) — overrode True when the caller named something else and
    the lock overrode it (the reply says so; post-key honesty is fine)."""
    named = (named or "").strip()
    locked = (locked or "").strip()
    if locked:
        return locked, bool(named and named.lower() != locked.lower())
    return named, False


def _key_matches(spoken, stored):
    """Digits are LOAD-BEARING (exact match); the word part stays fuzzy for VOIP
    transcription noise. This kills the old hole where fuzzy-0.8 on the whole
    string made the number decorative ('alligator3' matched a bare 'alligator'
    at 0.95). A word+number key now needs the right word AND the exact number."""
    if not stored:
        return False
    sa, sd = _split_key(spoken)
    ta, td = _split_key(stored)
    if not (sa or sd):
        return False
    if sd != td:                    # numeric part must match exactly
        return False
    if not ta:                      # digit-only key — exact match already proven
        return True
    return difflib.SequenceMatcher(None, sa, ta).ratio() >= 0.85


_STATE = "elevate"              # in the plugin's state: {rule: {"used": {hour: n}, "totp_step": n, "fails": [when]}}
_lock = threading.Lock()        # one key is checked and spent at a time


def _sk():
    """spoken_key.py: the keys that change with every use."""
    import importlib
    import sys
    name, by_path = "plugins.twilio-voice.spoken_key", "twilio_voice_spoken_key"
    mod = sys.modules.get(name) or sys.modules.get(by_path)
    if mod is None:
        try:
            mod = importlib.import_module(name)
        except Exception:               # this file was loaded by path (the tests): the file beside its folder
            import importlib.util
            from pathlib import Path
            spec = importlib.util.spec_from_file_location(
                by_path, Path(__file__).absolute().parent.parent / "spoken_key.py")
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            sys.modules[by_path] = mod
    return mod


def _state():
    from core.plugin_loader import plugin_loader
    return plugin_loader.get_plugin_state("twilio-voice")


def _now():
    """(now on the person's clock, now in seconds): the day and the hour a
    mental key is counted by are theirs, not UTC's."""
    from core import clock
    return clock.now(), time.time()


def _kinds(call):
    """The kinds of key this call takes: those its rule ticked that have a
    secret. A record with no ticks (a rule from before them) has a passphrase
    and nothing else."""
    ticked = call.get("elevate_methods")
    if not isinstance(ticked, (list, tuple)):
        ticked = ["password"]
    have = {"authenticator": call.get("elevate_totp"), "mental": call.get("elevate_phrase"),
            "password": call.get("elevate_key")}
    return [kind for kind, secret in have.items() if kind in ticked and secret]


def _check(key, call, row, now, ts):
    """Which kind of key this was, or None. A key that changes with use is
    written into `row` as spent: the caller saves the row BEFORE anyone is
    let in."""
    sk, kinds = _sk(), _kinds(call)
    if "authenticator" in kinds:
        step = sk.code_step(key, call.get("elevate_totp"), ts, row.get("totp_step"))
        if step:
            row["totp_step"] = step
            return "authenticator"
    if "mental" in kinds:
        used = row.get("used") if isinstance(row.get("used"), dict) else {}
        slot = sk.mental_slot(key, call.get("elevate_phrase"), now, used)
        if slot:
            try:
                spent = int(used.get(slot, 0)) + 1
            except (TypeError, ValueError):
                return None
            row["used"] = {**used, slot: spent}
            return "mental"
    if "password" in kinds and _key_matches(key, call.get("elevate_key", "")):
        return "password"
    return None


def _rows():
    rows = _state().get(_STATE)
    return dict(rows) if isinstance(rows, dict) else {}


def _keep_row(rule, row, now, ts):
    """Write one rule's row. Only what can still matter is kept: the counts
    of the hours a key can be asked for, a code step not yet past, the wrong
    keys of the last hour. A row with none of them (a deleted rule's) goes."""
    sk, rows = _sk(), _rows()
    rows[rule] = row
    hours, step = {sk.slot_of(now), sk.slot_of(now - sk.GRACE)}, int(ts // sk.STEP)
    kept = {}
    for name, r in rows.items():
        if not isinstance(r, dict):
            continue
        out = {}
        used = {k: v for k, v in (r.get("used") or {}).items() if k in hours} if isinstance(r.get("used"), dict) else {}
        if used:
            out["used"] = used
        try:
            last = int(r.get("totp_step") or 0)
        except (TypeError, ValueError):
            last = 0
        if last and last >= step - 1:
            out["totp_step"] = last
        fails = sk.recent_fails(r.get("fails"), ts)
        if fails:
            out["fails"] = fails
        if out:
            kept[name] = out
    _state().save(_STATE, kept)


def _take_key(key, call, attempts, chat):
    """Is this spoken key good, once? Counts a wrong one (this call's three,
    and the rule's six an hour) and spends a right one. True = let them in."""
    rule = str(call.get("rule") or call.get("scope") or "")
    with _lock:
        now, ts = _now()
        sk = _sk()
        try:
            row = _rows().get(rule)
            row = dict(row) if isinstance(row, dict) else {}
        except Exception as e:
            logger.error(f"[TWILIO] elevate: the plugin's state could not be read ({e}): no key is taken")
            return False
        if sk.closed(row.get("fails"), ts):
            logger.warning(f"[TWILIO] elevate is closed on '{call.get('scope')}' (chat={chat}): "
                           f"{sk.MAX_FAILS} wrong keys within the hour, across calls")
            return False
        before = dict(row)
        how = _check(key, call, row, now, ts)
        if how:
            if row.get("fails"):
                row["fails"] = []
        else:
            call["elevate_attempts"] = attempts + 1
            row["fails"] = sk.recent_fails(row.get("fails"), ts) + [ts]
        try:
            if row != before:
                _keep_row(rule, row, now, ts)
        except Exception as e:
            # A key that cannot be marked spent is not taken: it would open again.
            logger.error(f"[TWILIO] elevate: the plugin's state could not be written ({e}): no key is taken")
            return False
        if not how:
            logger.warning(f"[TWILIO] elevate attempt {attempts + 1}/{_MAX_ATTEMPTS} "
                           f"failed on '{call.get('scope')}' (chat={chat})")
            return False
        call["elevate_how"] = how
        return True


def _verified(call):
    """The caller knew the passphrase: this call is the owner's now. The
    stranger rails come off and the line stamp says verified."""
    call["verified"] = True
    call["rails"] = ""


def _elevate(key, toolset=None):
    from core.api_fastapi import get_system

    system = get_system()
    try:
        chat = system.llm_chat.session_manager._effective_chat_name()
    except Exception:
        return _REFUSAL, False
    call = (getattr(system, "_twilio_active_calls", None) or {}).get(chat)
    if not call or call.get("direction") != "inbound":
        return _REFUSAL, False
    # Per-rule opt-in (Realtime modal "Allow elevation" checkbox): a key on the
    # number is not enough — the rule hosting this call must allow it too. Same
    # generic refusal as every other failure (no oracle).
    if not call.get("allow_elevation"):
        return _REFUSAL, False

    attempts = int(call.get("elevate_attempts", 0))
    if attempts >= _MAX_ATTEMPTS:
        logger.warning(f"[TWILIO] elevate locked out (attempts exhausted) on chat '{chat}'")
        return _REFUSAL, False

    # Keys + lock live on the Realtime rule, stamped onto the call record by the
    # daemon at call setup — no credentials lookup mid-call.
    if not _take_key(key, call, attempts, chat):
        return _REFUSAL, False

    # Key accepted — the caller is the owner now; errors past here can be honest.
    target, overrode = _resolve_target(toolset, call.get("elevate_toolset"))
    if not target or target == "none":
        # Nothing chosen to unlock (the rule's "Unlocks toolset" left on none):
        # the key still proves who is calling. Her tools stay as the rule set
        # them - switching to 'none' here took a rule's own toolset away.
        _verified(call)
        logger.info(f"[TWILIO] caller on chat '{chat}' verified by {call.get('elevate_how') or 'key'} on "
                    f"'{call.get('scope')}' (no toolset to unlock)")
        return ("The key matched: this caller is verified as your user. No toolset is set to "
                "unlock on this line, so your tools stay as they are."), True
    # Known by THE toolset rule (function_manager.resolve_tool_names): what
    # this accepts is exactly what the call's turns will resolve.
    try:
        _names, _label, dangling = system.llm_chat.function_manager.resolve_tool_names([target])
    except Exception:
        dangling = target
    if dangling:
        return f"The key matched, but there's no toolset named '{target}'.", False

    try:
        sm = system.llm_chat.session_manager
        s = sm.read_chat_settings(chat) or {}
        prior = s.get("toolset") or "none"
        # The daemon's hold (set when the call began) keeps what the chat had;
        # the first elevation adds the toolset to it. The key tool has done
        # its job and comes off with this write.
        hold = dict(s.get("twilio_hold") or {})
        hold.setdefault("extra_tools", [n for n in (s.get("extra_tools") or [])
                                        if isinstance(n, str) and n != "elevate_toolset"])
        hold.setdefault("toolset", prior)
        if not sm.set_named_chat_settings(chat, {"toolset": target, "twilio_hold": hold,
                                                 "extra_tools": list(hold["extra_tools"])}):
            raise RuntimeError("the chat's settings could not be written")
    except Exception as e:
        logger.error(f"[TWILIO] elevate write failed: {e}")
        return "The key matched, but the switch failed — check the logs.", False
    _verified(call)
    logger.info(f"[TWILIO] call chat '{chat}' elevated to toolset '{target}' "
                f"(was '{prior}') by {call.get('elevate_how') or 'key'} on '{call.get('scope')}'")
    msg = (f"The key matched: this caller is verified as your user. Toolset '{target}' is "
           "active from your next message and lasts until this call ends.")
    if overrode:
        msg += f" (This number is locked to '{target}'.)"
    return msg, True


def execute(function_name, arguments, config):
    try:
        if function_name == "elevate_toolset":
            return _elevate(arguments.get('key', ''), arguments.get('toolset'))
        return f"Unknown function: {function_name}", False
    except Exception as e:
        logger.error(f"[TWILIO] elevate error: {e}", exc_info=True)
        return _REFUSAL, False
