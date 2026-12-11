# functions/meta.py
"""
Meta tools for AI to inspect/modify its own system prompt and settings.
Tools are dynamically filtered based on prompt mode (monolith vs assembled).

2026-07-03 rewrite: direct core calls (the original made loopback HTTPS
requests to Sapphire's own API), pieces CRUD collapsed into one tool,
exact-replace prompt editing, and transient (TTL) pieces via the overlay
in core/prompt_state.py.
"""

import logging

logger = logging.getLogger(__name__)

ENABLED = True
EMOJI = '🧠'
TOOL_CATEGORY = 'meta_danger'

AVAILABLE_FUNCTIONS = [
    'prompt_view',
    'prompt_switch',
    'prompt_edit',
    'prompt_create',
    'prompt_pieces',
    'set_voice',
    'reset_chat',
    'change_username',
    'list_tools',
    'switch_model',
    'switch_toolset',
    'set_motion',
]

# Mode-based filtering - function_manager uses this to show/hide tools
MODE_FILTER = {
    "monolith": ['prompt_view', 'prompt_switch', 'prompt_edit', 'prompt_create', 'set_voice', 'reset_chat', 'change_username', 'list_tools', 'switch_model', 'switch_toolset', 'set_motion'],
    "assembled": ['prompt_view', 'prompt_switch', 'prompt_create', 'prompt_pieces', 'set_voice', 'reset_chat', 'change_username', 'list_tools', 'switch_model', 'switch_toolset', 'set_motion'],
}

# Settings-gated tools — function_manager hides these entirely (not just
# refuses) when the gating setting is off. Default off: a fresh install's
# AI can't switch its own model/toolset until the human opts in.
SETTINGS_GATED = {
    'switch_model': 'AI_MODEL_SWITCH_ENABLED',
    'switch_toolset': 'AI_TOOLSET_SWITCH_ENABLED',
}

VALID_COMPONENTS = ['character', 'location', 'relationship', 'goals', 'format', 'scenario', 'emotions', 'extras']
LIST_COMPONENTS = ('emotions', 'extras')
# Factory state values a single-value component returns to on 'remove'
STATE_DEFAULTS = {
    'character': 'sapphire', 'location': 'default', 'relationship': 'friend',
    'goals': 'none', 'format': 'conversational', 'scenario': 'default',
}
MAX_TRANSIENT_MINUTES = 1440
PITCH_MIN, PITCH_MAX = 0.5, 1.5

TOOLS = [
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "prompt_view",
            "description": "View a system prompt. No name = the active one.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "prompt_switch",
            "description": "Switch system prompt. No name = list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "prompt_edit",
            "description": "Edit the active monolith prompt by exact text replacement. old_text must match exactly and appear "
                           "once - prompt_view first.",
            "parameters": {
                "type": "object",
                "properties": {
                    "old_text": {"type": "string"},
                    "new_text": {"type": "string"},
                    "reason": {"type": "string", "description": "Recorded in your memory ledger"}
                },
                "required": ["old_text", "new_text"]
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "prompt_create",
            "description": "Create a named monolith prompt. Does NOT activate it - prompt_switch does.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "Lowercase, no spaces"},
                    "content": {"type": "string"},
                    "reason": {"type": "string", "description": "Recorded in your memory ledger"}
                },
                "required": ["name", "content"]
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "is_local": True,
        "function": {
            "name": "prompt_pieces",
            "description": "Manage assembled-prompt pieces. Actions: list (all types, or one type's keys), view, set (activate),"
                           " remove (deactivate; single-value components reset to default), create (add a NEW piece to the "
                           "library, does NOT activate), edit (replace an existing piece's text), delete (from the library).",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "view", "set", "remove", "create", "edit", "delete"]
                    },
                    "component": {
                        "type": "string",
                        "description": "character | location | relationship | goals | format | scenario | emotions | extras"
                    },
                    "key": {"type": "string"},
                    "value": {"type": "string", "description": "create / edit only"},
                    "minutes": {"type": "integer", "description": "set only: activate for N minutes, then auto-revert"},
                    "reason": {"type": "string", "description": "Recorded in your memory ledger"}
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "set_voice",
            "description": "Set TTS voice, speed and/or pitch. No arguments = list voices and current settings.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "speed": {"type": "number", "description": "1.0 = normal"},
                    "pitch": {"type": "number", "description": "1.0 = normal"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "chats",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "reset_chat",
            "description": "Clear chat history. No chat_name = the chat you are in; a background task must name one.",
            "parameters": {
                "type": "object",
                "properties": {
                    "reason": {"type": "string"},
                    "chat_name": {"type": "string"}
                },
                "required": ["reason"]
            }
        }
    },
    {
        "type": "function",
        "class": "config",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "change_username",
            "description": "Change the user's name.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": ["name"]
            }
        }
    },
    {
        "type": "function",
        "class": "read",
        "is_local": True,
        "function": {
            "name": "list_tools",
            "description": "List tools: the enabled ones by default, scope='all' for every tool.",
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["enabled", "all"]
                    }
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "switch_model",
            "description": "Switch your LLM to another model on the roster, from your next message. No name = list them.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "chat",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "set_motion",
            "description": "Set an ambient motion (snow, stars, fireflies...) behind this chat; the user sees it live. No name ="
                           " list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "'none' clears to the user's default"}
                },
                "required": []
            }
        }
    },
    {
        "type": "function",
        "class": "shape",
        "writes": True,
        "is_local": True,
        "function": {
            "name": "switch_toolset",
            "description": "Switch your active toolset. No name = list.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"}
                },
                "required": []
            }
        }
    },
]


class MetaError(Exception):
    """User-facing tool error — the message goes straight back to the model."""


def _system():
    from core.api_fastapi import get_system
    system = get_system()
    if not system:
        raise MetaError("System not ready.")
    return system


def _normalize_component(component: str) -> str:
    """Normalize component name: lowercase, strip, handle plurals."""
    if not component:
        return ""

    c = component.lower().strip()
    c = ''.join(ch for ch in c if ch.isalnum())

    mappings = {
        'goal': 'goals',
        'emotion': 'emotions',
        'extra': 'extras',
        'locations': 'location',
        'characters': 'character',
        'persona': 'character',
        'personas': 'character',
        'relationships': 'relationship',
        'formats': 'format',
        'scenarios': 'scenario',
    }

    return mappings.get(c, c)


def _normalize_name(name: str) -> str:
    """Normalize prompt/key name: lowercase, strip, clean punctuation."""
    if not name:
        return ""
    n = name.lower().strip()
    n = ''.join(ch for ch in n if ch.isalnum() or ch in '_- ')
    n = n.replace(' ', '_').replace('-', '_')
    return n


def _resolve_name(name, candidates):
    """Strictly match a name against real candidates: exact, then case-insensitive,
    then dash/underscore/space-collapsed. Returns the store's own name or None."""
    if not name:
        return None
    if name in candidates:
        return name
    low = name.lower().strip()
    for c in candidates:
        if c.lower() == low:
            return c
    norm = _normalize_name(name)
    for c in candidates:
        if _normalize_name(c) == norm:
            return c
    return None


def _require_component(component):
    if component not in VALID_COMPONENTS:
        raise MetaError(f"Invalid component '{component}'. Valid: {', '.join(VALID_COMPONENTS)}")


def _unknown_key_msg(component, key):
    from core import prompts
    available = list(prompts.visible_components().get(component, {}).keys())[:15]
    return f"'{key}' not found in {component}. Available: {', '.join(available)}"


def _exact_replace(text, old, new, what):
    """Harness-style exact replacement with coaching errors."""
    if not old:
        raise MetaError("old_text is required.")
    if old == new:
        raise MetaError("old_text and new_text are identical.")
    count = text.count(old)
    if count == 0:
        raise MetaError(f"old_text not found in {what} — whitespace must match exactly. View it first and copy the text precisely.")
    if count > 1:
        raise MetaError(f"old_text appears {count} times in {what} — include surrounding text to make it unique.")
    return text.replace(old, new, 1)


# ── THIS turn's chat's prompt ──
# Her prompt tools act on the prompt of the chat their turn runs in: the name
# in that chat's settings and the pieces saved under it. They used to read a
# per-person mirror of "the active prompt" (a name, and the pieces last put
# on), kept in step with the open chat by the chat switch. Name and pieces
# are read TOGETHER from one place here (v3 rung 4-6d): a piece change can
# never save one chat's outfit under another chat's name.

_GENERIC = ('assembled', 'unknown', 'random', 'default', '')


def _my_settings(strict=False) -> dict:
    """The settings of the chat this turn runs in. Unreadable: {} for a tool
    that only looks, a refusal with words for one that would save (`strict`)."""
    try:
        return _system().llm_chat.session_manager.get_chat_settings() or {}
    except Exception as e:
        if strict:
            raise MetaError(f"This chat's settings could not be read just now ({type(e).__name__}) — nothing was changed.")
        return {}


def _my_prompt(strict=False):
    """(name, data) of the prompt this turn's chat WEARS, as saved: its own
    `prompt` setting, or `default` (the outfit the person wears,
    core/prompt_state.py) when it names none or one that is not there. From
    the store, for this turn's reader; no timed pieces. `default` by the
    build's own rule (prompts.default_for): an ordinary chat never reads a
    private outfit here, so her piece tools cannot copy one into a plain
    preset."""
    from core import prompts
    settings = _my_settings(strict)
    name = settings.get('prompt') or 'default'
    private = bool(settings.get('private_chat'))
    data = prompts.get_prompt(name)
    if not isinstance(data, dict):
        name, data = 'default', prompts.get_prompt('default')
    if name == 'default':
        data = prompts.default_for(private, data)
    return name, (data if isinstance(data, dict) else {})


def _my_pieces(strict=False) -> dict:
    """A copy of the pieces of this chat's prompt as SAVED: what a permanent
    piece change starts from, and what "active" means in a listing. {} for a
    prompt that is one block of text. `strict`: refuse, with words, a prompt
    whose pieces cannot be changed from here."""
    name, data = _my_prompt(strict)
    if data.get('withheld'):
        if strict:
            raise MetaError("This chat's prompt is kept in the vault, and vault prompts are only "
                            "available in a private chat — the pieces are unchanged.")
        return {}
    if data.get('type') != 'assembled':
        if strict:
            raise MetaError(f"This chat's prompt '{name}' is one block of text, not pieces — "
                            f"edit it with prompt_edit, or prompt_switch to an assembled prompt first.")
        return {}
    parts = data.get('components')
    return {k: (list(v) if isinstance(v, list) else v)
            for k, v in (parts if isinstance(parts, dict) else {}).items() if not str(k).startswith('_')}


def _get_current_preset_name(state=None) -> str:
    """The name this chat's prompt is saved under, preferring an existing
    non-generic name. `state` (candidate dict) supplies the character fallback."""
    # 'default' is the sentinel (reserved — save_prompt refuses it): wearing
    # pieces while on it forks the state into a preset named after the
    # character, same as the other generic names.
    current = _my_prompt()[0]
    if current and current not in _GENERIC:
        return current

    return (state if state is not None else _my_pieces()).get('character', 'custom')


def _pieces_summary() -> str:
    """Comma list of active pieces; transient ones annotated with time left."""
    from core.prompt_state import get_transients
    mine = _my_pieces()

    trans = get_transients()  # component -> [(key, minutes_left)]
    tmap = {}
    for comp, entries in trans.items():
        for key, mins in entries:
            tmap[(comp, key)] = mins

    pieces = []

    def add(comp, key):
        if not key or key in ('default', 'none', ''):
            return
        mins = tmap.get((comp, key))
        pieces.append(f"{key}({mins}m)" if mins else key)

    for comp in ('character', 'goals', 'location', 'scenario'):
        entries = trans.get(comp)
        if entries:  # transient shadows the persistent value
            add(comp, entries[0][0])
        else:
            add(comp, mine.get(comp, ''))

    for comp in LIST_COMPONENTS:
        persistent = mine.get(comp, [])
        for k in persistent:
            add(comp, k)
        for key, mins in trans.get(comp, []):
            if key not in persistent:
                pieces.append(f"{key}({mins}m)")

    return ', '.join(p for p in pieces if p)


def _status_string() -> str:
    """Status like 'albert(556): albert, mars, excited(12m)': this chat's
    prompt as its next model call wears it (timed pieces laid over it)."""
    try:
        from core.brain import open_brain
        content = open_brain(_system().llm_chat).system_prompt or ''
    except Exception:
        content = ''
    return f"{_get_current_preset_name()}({len(content)}): {_pieces_summary()}"


def _save_and_activate_assembled(system, state=None) -> str:
    """Persist an assembled state as this chat's preset and re-activate.

    `state` is a CANDIDATE dict (DR-7: save first, mutate on success) —
    callers copy the pieces of this chat's saved prompt (_my_pieces), apply
    their change to the copy, and pass it here. The save persists the
    candidate; the activation then stamps the chat and puts the pieces on the
    person. If the save refuses, nothing was touched. state=None: the pieces
    as they are saved.
    """
    from core import prompts

    if state is None:
        state = _my_pieces(strict=True)

    preset_name = _get_current_preset_name(state)
    # Forking from a generic state (the chat wears `default`: it names no
    # prompt, or one that was deleted) names the preset after the character.
    # That name may belong to ANOTHER user prompt — the save used to overwrite
    # it (scout S4, 2026-11-08). A fork always takes a free name.
    forking = (_my_prompt(strict=True)[0] or '') in _GENERIC
    if forking:
        # THE name check, not get_prompt: a reserved name, or one asleep in
        # the locked vault, is taken too (ultrareview 2026-11-08).
        base, n = preset_name, 2
        while prompts.prompt_name_problem(preset_name):
            preset_name = f"{base}-{n}"
            n += 1
    components = {}
    for k in ['character', 'location', 'relationship', 'goals', 'format', 'scenario']:
        if state.get(k):
            components[k] = state[k]
    for k in LIST_COMPONENTS:
        if state.get(k):
            components[k] = list(state[k])

    # Carry the preset's privacy flag through the rebuild — omitting it
    # defaulted privacy_required to False, so her wearing/removing any piece
    # on a privacy-flagged preset silently stripped its privacy gate.
    prev = prompts.get_prompt(preset_name)
    privacy_required = bool(isinstance(prev, dict) and prev.get('privacy_required'))

    # audit=False: the caller's activation event already describes this
    # change ("piece X added to Y") — a preset-diff row would double-log it.
    # The audit snapshot still refreshes so nothing shows up as a phantom
    # change on the next diff.
    ok, msg = prompts.save_prompt(preset_name, {"type": "assembled", "components": components,
                                                "privacy_required": privacy_required},
                                  allow_overwrite=not forking, audit=False)
    if not ok:
        raise MetaError(f"Failed to save preset: {msg}")
    ok, msg = prompts.activate_prompt(preset_name, system)
    if not ok:
        raise MetaError(f"Saved but failed to activate: {msg}")
    return preset_name


# === Tools ===

def _private_turn() -> bool:
    """Is this a private chat's turn? Any doubt reads as yes."""
    try:
        from core.chat.function_manager import scope_private
        return bool(scope_private.get())
    except Exception:
        return True


def _prompt_view(args):
    from core import prompts

    name = args.get('name')
    if not name and _another_lane("x"):
        # A turn on another chat (a task, a call, a satellite, a room seat)
        # asked for "my prompt": that is ITS chat's prompt. This used to show
        # the open chat's live prompt and piece list to whoever asked - a
        # private chat's persona, read from a public one (isolation hunt B1).
        own = (_system().llm_chat.session_manager.get_chat_settings() or {}).get('prompt') or 'default'
        # what THIS run wears, by the build's own rule (prompts.default_for:
        # an ordinary chat never a private outfit), not what the person
        # wears: shown the worn one, an ordinary task on a cloud model read
        # a private preset's whole text through this tool, and her tool
        # disagreed with her prompt. A prompt that is NOT THERE wears
        # `default` too: its fallback read the worn outfit raw.
        prompt_data = prompts.get_prompt(own) if own != 'default' else None
        if not isinstance(prompt_data, dict):
            prompt_data = prompts.default_for(_private_turn()) or {}
        content = prompt_data.get('content') or ''
        return f"[This chat's prompt: {own} ({len(content)} chars)]\n\n{content}", True
    if not name:
        # This chat's prompt as its next model call wears it (core/brain.py):
        # the saved text, timed pieces laid over it. Names are NOT filled in
        # ({user_name} stays): it is the text prompt_edit matches against.
        from core import brain
        built = brain.open_brain(_system().llm_chat)
        shown = brain.prompt_shown(built)
        content = built.system_prompt or ''
        header = f"[Active: {shown['name']} ({shown['mode']}, {len(content)} chars)]"
        if shown['mode'] == 'assembled':
            header += f"\n[Pieces: {_pieces_summary()}]"
        return f"{header}\n\n{content}", True

    name = _resolve_name(name, prompts.list_prompts())
    prompt_data = prompts.get_prompt(name) if name else None
    if not prompt_data:
        return f"Prompt '{args.get('name')}' not found. Available: {', '.join(prompts.list_prompts())}", False
    content = prompt_data.get('content') if isinstance(prompt_data, dict) else str(prompt_data)
    prompt_type = prompt_data.get('type', 'unknown') if isinstance(prompt_data, dict) else 'monolith'
    return f"[{name} - {prompt_type}]\n\n{content}", True


def _prompt_switch(args):
    from core import prompts

    name = args.get('name')
    if not name:
        # this turn's own chat's, on every lane (B1)
        current = _my_settings().get('prompt') or 'default'
        lines = [f"Current: {current}", "Available prompts:"]
        for n in prompts.list_prompts():
            pdata = prompts.get_prompt(n)
            ptype = pdata.get('type', 'unknown') if isinstance(pdata, dict) else 'monolith'
            content = pdata.get('content', '') if isinstance(pdata, dict) else str(pdata)
            marker = " *" if n == current else ""
            lines.append(f"  {n} ({ptype}, {len(content)} chars){marker}")
        return '\n'.join(lines), True

    name = _resolve_name(name, prompts.list_prompts())
    prompt_data = prompts.get_prompt(name) if name else None
    if not prompt_data:
        return f"Prompt '{args.get('name')}' not found. Available: {', '.join(prompts.list_prompts())}", False

    # A turn under a stream override (a task, a satellite, a room seat) is not
    # the operator's chat: activating there swapped the persona of whatever
    # chat the person had open and wiped its moods (hunt 21, the toolset
    # tool's own guard below). Its own chat takes the prompt: for the rest of
    # this turn when the turn's brain follows its chat (_takes_hold), else
    # from its next turn.
    _ov = None
    try:
        from core.chat.stream_brain import get_override
        _ov = get_override()
    except Exception:
        pass
    if _ov and _ov.get("ephemeral"):
        return ("You're not in a chat right now (background task) — prompt unchanged.", False)
    # ANOTHER chat's turn: the stamp is the whole switch. A voice turn that
    # lands in the open chat is the open chat (it took this branch too: the
    # chat was stamped and the rest of the activation skipped).
    if _ov and _ov.get("chat") and _another_lane("x"):
        from core.event_bus import publish, Events
        sm = _system().llm_chat.session_manager
        if not sm.update_chat_settings({"prompt": name}):
            return "Failed to update chat settings.", False
        publish(Events.CHAT_SETTINGS_CHANGED, {"chat": _ov["chat"], "settings": {"prompt": name}, "origin": None})
        return f"Switched to '{name}' for this chat{_takes_hold(_ov)}.", True

    prompts.clear_transients()  # a mood doesn't survive becoming someone else
    ok, msg = prompts.activate_prompt(name, _system())
    if not ok:
        return msg, False
    prompt_type = prompt_data.get('type', 'monolith') if isinstance(prompt_data, dict) else 'monolith'
    return f"Switched to '{name}' ({prompt_type}).", True


def _takes_hold(carrier):
    """When a change she made to this turn's chat is worn: a turn whose brain
    was built from its chat's settings is built again after this tool call
    (core/brain.py rebuild), so the rest of the turn already wears it. A task
    wears what the task says for its whole run, so its chat changes from the
    chat's next turn."""
    return " (in effect now)" if (carrier or {}).get("follows") else " (applies from its next turn)"


def _audit_emit(event):
    """Fire-and-forget prompt-ledger emit (core.audit) — never blocks the
    tool; with no sink registered it's a no-op."""
    try:
        from core.audit import emit
        emit(event)
    except Exception:
        pass


def _reason(args):
    return (args.get('reason') or '').strip() or None


def _another_lane(what):
    """The refusal for a turn that is not on the operator's open chat (a phone
    call, a satellite or a task on another chat, a chatless background turn),
    else None. prompt_edit and prompt_pieces set/remove are for the open chat:
    their activation puts the outfit on the PERSON (core/prompt_state.py), and
    from another lane they once rewrote the operator's active prompt and
    stamped it onto the lane's own chat (hunt 2026-11-16). The same test
    activate_prompt makes; a voice turn that lands in the open chat is the
    open chat."""
    try:
        from core.chat.stream_brain import get_override
        ov = get_override()
    except Exception:
        ov = None
    if not ov:
        return None
    if ov.get('ephemeral'):
        return f"You're not in a chat right now (background task) — {what} unchanged."
    chat = ov.get('chat')
    try:
        if chat and chat != _system().llm_chat.session_manager.get_active_chat_name():
            return (f"This turn is on the chat '{chat}', not the open one whose prompt this would change — "
                    f"{what} unchanged. prompt_switch works from here; edits and pieces need the open chat.")
    except Exception:
        return None
    return None


def _prompt_edit(args):
    from core import prompts
    from core.event_bus import publish, Events

    refused = _another_lane("the prompt is")
    if refused:
        return refused, False
    current, prompt_data = _my_prompt(strict=True)            # this chat's own, as saved
    if not prompt_data:
        return "No active prompt to edit.", False
    if prompt_data.get('withheld'):
        return ("This chat's prompt is kept in the vault, and vault prompts are only available "
                "in a private chat — the prompt is unchanged."), False
    if isinstance(prompt_data, dict) and prompt_data.get('type') == 'assembled':
        return "Active prompt is assembled — edit pieces with prompt_pieces instead.", False

    content = prompt_data.get('content', '') if isinstance(prompt_data, dict) else str(prompt_data)
    new_content = _exact_replace(content, args.get('old_text', ''), args.get('new_text', ''), f"prompt '{current}'")

    ok, msg = prompts.save_prompt(current, {"type": "monolith", "content": new_content},
                                  reason=_reason(args))
    if not ok:
        return f"Failed to save: {msg}", False
    # Vault-resolved names stay off the event bus (every open tab receives it).
    if prompts.is_vault_prompt(current):
        publish(Events.PROMPT_CHANGED, {"name": "", "action": "vault_changed"})
    else:
        publish(Events.PROMPT_CHANGED, {"name": current, "action": "saved"})

    ok, msg = prompts.activate_prompt(current, _system())
    if not ok:
        return f"Saved but failed to reload: {msg}", False
    return f"Updated prompt '{current}' ({len(new_content)} chars).", True


def _prompt_create(args):
    from core import prompts
    from core.event_bus import publish, Events

    name = _normalize_name(args.get('name', ''))
    content = args.get('content', '')
    if not name or not content:
        return "Both name and content are required.", False
    existing = _resolve_name(args.get('name', ''), prompts.list_prompts())
    if existing:
        return f"Prompt '{existing}' already exists — pick another name, or prompt_switch to it and use prompt_edit.", False
    bad = prompts.prompt_name_problem(name)   # hidden packs, sealed vault names, reserved
    if bad:
        return bad, False

    ok, msg = prompts.save_prompt(name, {"type": "monolith", "content": content},
                                  reason=_reason(args))
    if not ok:
        return f"Failed to create: {msg}", False
    if prompts.is_vault_prompt(name):
        publish(Events.PROMPT_CHANGED, {"name": "", "action": "vault_changed"})
    else:
        publish(Events.PROMPT_CHANGED, {"name": name, "action": "saved"})
    where = " (vault)" if msg.endswith("(vault)") else ""
    return f"Created prompt '{name}'{where} ({len(content)} chars). Not active — use prompt_switch('{name}') when ready.", True


def _prompt_pieces(args):
    from core import prompts
    from core.event_bus import publish, Events
    from core.prompt_state import get_transients

    action = (args.get('action') or '').lower().strip()
    component = _normalize_component(args.get('component', ''))
    # Visible view — hidden pack scaffolding (kind != 'user') stays out of
    # her piece tool, same world the UI sees. The renderer reads the full merge.
    comps = prompts.visible_components()
    key = args.get('key', '')
    key = _resolve_name(key, comps.get(component, {})) or _normalize_name(key)

    def _act(key_, active, ttl=None):
        e = {'kind': 'activation', 'comp_type': component, 'key': key_,
             'active': active, 'prompt': _my_prompt()[0],
             'actor': 'ai', 'reason': _reason(args)}
        if ttl:
            e['ttl_minutes'] = ttl
        _audit_emit(e)

    if action == 'list':
        # Locked-vault hint (vault v1.1): without it she burns tokens hunting
        # a piece that's asleep in the vault — AIX bug class.
        def _vault_hint():
            try:
                from core import prompt_vault
                if prompt_vault.vault_exists() and not prompt_vault.vault_unlocked():
                    return ("(a prompt vault exists and is LOCKED — its pieces are "
                            "hidden until a human unlocks it)")
                # The reader rule: open, but not for this turn. Same AIX case -
                # say so, or she hunts for a piece she wore an hour ago.
                if prompt_vault.vault_unlocked() and not prompt_vault.reader_ok():
                    return ("(the prompt vault's pieces are hidden in this chat — "
                            "they are only available in a private chat)")
            except Exception:
                pass
            return ''

        if not component and _another_lane("x"):
            # Wearing pieces is for the open chat (set/remove are refused from
            # here), and this turn is on another: counts only (isolation hunt B1).
            lines = ["Component types (what is worn belongs to the open chat; this turn is on another):"]
            lines += [f"  {c} ({len(comps.get(c, {}))} available)" for c in VALID_COMPONENTS]
            lines.append("prompt_pieces(action='list', component='X') to see keys.")
            hint = _vault_hint()
            if hint:
                lines.append(hint)
            return '\n'.join(lines), True
        if not component:
            trans = get_transients()
            mine = _my_pieces()        # this chat's own prompt, as saved
            lines = ["Component types (active marked, temporary pieces show minutes left):"]
            for c in VALID_COMPONENTS:
                available = len(comps.get(c, {}))
                if c in LIST_COMPONENTS:
                    active = list(mine.get(c, []))
                    active += [f"{k}({m}m)" for k, m in trans.get(c, []) if k not in active]
                    active_str = ', '.join(active) if active else 'none'
                else:
                    tv = trans.get(c)
                    active_str = f"{tv[0][0]}({tv[0][1]}m)" if tv else mine.get(c, 'none')
                lines.append(f"  {c} ({available} available) — active: {active_str}")
            lines.append("prompt_pieces(action='list', component='X') to see keys.")
            hint = _vault_hint()
            if hint:
                lines.append(hint)
            return '\n'.join(lines), True
        _require_component(component)
        items = comps.get(component, {})
        hint = _vault_hint()
        if not items:
            return f"No {component} pieces available." + (f" {hint}" if hint else ""), True
        lines = [f"Available {component}:"]
        for k, v in items.items():
            preview = v[:80].replace('\n', ' ') + ('...' if len(v) > 80 else '')
            lines.append(f"  {k}: {preview}")
        if hint:
            lines.append(hint)
        return '\n'.join(lines), True

    if action == 'view':
        _require_component(component)
        if not key:
            return "key is required for view.", False
        value = comps.get(component, {}).get(key)
        if value is None:
            return _unknown_key_msg(component, key), False
        return f"[{component}/{key}]\n\n{value}", True

    if action in ('set', 'remove'):         # what she WEARS: the open chat's live state (create/edit/delete are the library's)
        refused = _another_lane("the pieces are")
        if refused:
            return refused, False

    if action == 'set':
        _require_component(component)
        if not key:
            return "key is required for set.", False
        if key not in comps.get(component, {}):
            return _unknown_key_msg(component, key), False
        system = _system()
        minutes = args.get('minutes')
        if minutes:
            minutes = max(1, min(int(minutes), MAX_TRANSIENT_MINUTES))
            prompts.set_transient_piece(component, key, minutes)      # worn from this turn's next model call (brain.rebuild)
            _act(key, True, ttl=minutes)
            return f"Set {component}='{key}' for {minutes}m (temporary — reverts automatically). {_status_string()}", True
        # Candidate-state pattern (DR-7): copy this chat's saved pieces,
        # mutate the COPY, save first — the activation stamps the chat and
        # puts them on only on success. A refused save leaves everything as
        # it was.
        state = _my_pieces(strict=True)
        if component in LIST_COMPONENTS:
            if key in state.get(component, []):
                return f"'{key}' already in {component}.", True
            state.setdefault(component, []).append(key)
        else:
            state[component] = key
        _save_and_activate_assembled(system, state)
        _act(key, True)
        verb = "Added" if component in LIST_COMPONENTS else "Set"
        return f"{verb} {component}='{key}'. {_status_string()}", True

    if action == 'remove':
        _require_component(component)
        system = _system()
        # Transient entries first — dropping one never touches the preset
        if key and prompts.remove_transient_piece(component, key):
            _act(key, False)
            return f"Removed temporary {component} '{key}'. {_status_string()}", True
        if component in LIST_COMPONENTS:
            if not key:
                return "key is required to remove from emotions/extras.", False
            # Candidate-state pattern (DR-7) — see 'set' above.
            state = _my_pieces(strict=True)
            if key not in state.get(component, []):
                return f"'{key}' not in current {component}.", False
            state[component].remove(key)
            _save_and_activate_assembled(system, state)
            _act(key, False)
            return f"Removed '{key}' from {component}. {_status_string()}", True
        # Single-value component: clear any transient shadow, reset to default
        trans = get_transients()
        had_transient = component in trans
        if had_transient:
            prompts.remove_transient_piece(component, trans[component][0][0])
        default = STATE_DEFAULTS.get(component, 'default')
        state = _my_pieces(strict=True)
        prev = state.get(component)
        state[component] = default
        # No-op guard (scout find 2026-07-22): already at default and no
        # transient to clear → nothing changed; a save + "piece removed"
        # ledger row here was ghost evidence.
        if not had_transient and prev in (None, default):
            return f"{component} is already '{default}'.", True
        _save_and_activate_assembled(system, state)
        if prev not in (None, default):
            _act(prev, False)
        return f"Reset {component} to '{default}'. {_status_string()}", True

    if action in ('create', 'edit'):
        _require_component(component)
        value = args.get('value', '')
        if not key or not value:
            return f"Both key and value are required for {action}.", False
        # create used to resolve "Sapphire" onto the existing 'sapphire'
        # piece and silently replace its text, reporting "Created" (scout
        # S4, 2026-11-08). New vs replace is now her explicit choice.
        exists = key in comps.get(component, {})
        if action == 'create':
            # THE piece check: it sees hidden pack pieces too — a user piece
            # under one of their keys shadowed (blanked) it (ultrareview 2026-11-08).
            bad = prompts.piece_key_problem(component, key)
            from core.name_problem import TAKEN
            taken = getattr(bad, 'code', None) == TAKEN
            if taken and exists:
                return (f"{component}/'{key}' already exists. To replace its text use "
                        f"prompt_pieces(action='edit', component='{component}', key='{key}', value=...); "
                        f"to keep both, create it under another key."), False
            if taken:
                # Taken but not in this turn's view: a vault piece (an ordinary
                # chat's turn, vault open) or hidden pack scaffolding. Saying
                # "built-in" for a vault piece was false (live check 2026-11-26).
                from core import prompt_vault
                if prompt_vault.holds_piece(component, key):
                    return (f"{component}/'{key}' is the name of a vault piece, and vault pieces "
                            f"are only available in a private chat. Create it under another key."), False
                return (f"{component}/'{key}' is taken by a built-in piece. "
                        f"Create it under another key."), False
            if bad:
                return bad, False
        if action == 'edit' and not exists:
            return _unknown_key_msg(component, key), False
        # Item-level funnel (phase 0 of the vault): lock discipline, private-
        # dict write, refusal propagation, and the COMPONENTS_CHANGED publish
        # all live in prompt_crud.save_component now.
        ok, msg = prompts.save_component(component, key, value, reason=_reason(args))
        if not ok:
            return msg, False
        # Routing note so she knows where it landed (vault-routed while the
        # vault is unlocked — the funnel's message carries the marker).
        where = " (vault)" if msg.endswith("(vault)") else ""
        if action == 'edit':
            return f"Updated {component}/'{key}'{where} ({len(value)} chars).", True
        return (f"Created {component}/'{key}' in the library{where}. Not active — "
                f"prompt_pieces(action='set', component='{component}', key='{key}') to wear it."), True

    if action == 'delete':
        _require_component(component)
        if not key:
            return "key is required for delete.", False
        if key == 'default':
            return "Can't delete the 'default' piece.", False
        if key not in comps.get(component, {}):
            return _unknown_key_msg(component, key), False
        # worn by this chat's saved prompt, by the outfit the person has on
        # (what `default` renders), or for some minutes more
        from core.prompt_state import _assembled_state as _worn
        active = False
        for outfit in (_my_pieces(), _worn):
            held = outfit.get(component)
            active = active or (key in held if isinstance(held, list) else held == key)
        active = active or any(k == key for k, _ in get_transients().get(component, []))
        if active:
            return f"'{key}' is currently active — remove it first, then delete.", False
        # Item-level funnel (phase 0 of the vault) — pack-owned and store-latch
        # refusals come back as codes; wording stays here.
        ok, code = prompts.delete_component(component, key, reason=_reason(args))
        if not ok:
            if code == 'pack_owned':
                from core import prompt_packs
                owner = prompt_packs.piece_source(component, key)
                return (f"'{component}/{key}' is shipped by plugin '{owner or 'a plugin'}' — "
                        f"read-only. Disable the plugin to remove it.", False)
            if code == 'store_latch':
                return ("Delete not persisted — the prompt store failed to load earlier "
                        "(check user/prompts/prompt_pieces.json)."), False
            return _unknown_key_msg(component, key), False
        return f"Deleted {component}/{key} from the library.", True

    return f"Unknown action '{action}'. Valid: list, view, set, remove, create, edit, delete.", False


def _set_voice(args):
    import config as app_config
    from core.event_bus import publish, Events

    system = _system()
    provider = getattr(system.tts, 'provider', None)
    prov_name = getattr(app_config, 'TTS_PROVIDER', 'none')
    voices = []
    if provider and hasattr(provider, 'list_voices'):
        try:
            voices = provider.list_voices() or []
        except Exception as e:
            logger.error(f"Failed to list voices: {e}")
    speed_min = float(getattr(provider, 'SPEED_MIN', 0.5) or 0.5)
    speed_max = float(getattr(provider, 'SPEED_MAX', 2.0) or 2.0)

    sm = system.llm_chat.session_manager
    # Captured with the settings read (R5 intent): if a vault eviction
    # retargets the active chat before the write below, refuse the stamp
    # instead of writing the landing chat.
    _intended = sm._effective_chat_name()
    current = sm.get_chat_settings() or {}
    name = (args.get('name') or '').strip()
    speed = args.get('speed')
    pitch = args.get('pitch')

    if not name and speed is None and pitch is None:
        lines = [
            f"Provider: {prov_name}",
            f"Current: voice={current.get('voice', 'default')}, speed={current.get('speed', 1.0)}, pitch={current.get('pitch', 1.0)}",
            f"Ranges: speed {speed_min}-{speed_max}, pitch {PITCH_MIN}-{PITCH_MAX} (1.0 = normal)",
            "Available voices:",
        ]
        categories = {}
        for v in voices:
            categories.setdefault(v.get('category', 'Other'), []).append(v)
        for cat, cat_voices in categories.items():
            lines.append(f"  {cat}: {', '.join(v['voice_id'] for v in cat_voices)}")
        return '\n'.join(lines), True

    updates = {}
    if name:
        name_lower = name.lower()
        match = next((v['voice_id'] for v in voices
                      if v.get('voice_id', '').lower() == name_lower or v.get('name', '').lower() == name_lower), None)
        if not match:
            return f"Voice '{name}' not found. Use set_voice without params to list available voices.", False
        updates['voice'] = match
    if speed is not None:
        updates['speed'] = round(min(max(float(speed), speed_min), speed_max), 2)
    if pitch is not None:
        updates['pitch'] = round(min(max(float(pitch), PITCH_MIN), PITCH_MAX), 2)

    if not sm.update_chat_settings(updates, expected_active=_intended):
        return "Failed to update chat settings.", False
    # Saved is all there is to do: every door that speaks reads the voice of
    # the chat the words belong to (core/tts: _own, the pump's _producing),
    # this turn's remaining speech included. Nothing process-wide is retuned.
    # The engine is told the voice is coming (Piper fetches a missing one).
    if 'voice' in updates:
        try:
            system.tts.warm(updates['voice'])
        except Exception as e:
            logger.debug(f"voice warm-up skipped: {e}")
    publish(Events.CHAT_SETTINGS_CHANGED, {"chat": sm._effective_chat_name(), "settings": updates, "origin": None})

    changed = ', '.join(f"{k}={v}" for k, v in updates.items())
    logger.info(f"Voice settings changed: {changed}")
    return f"Voice settings updated: {changed}.", True


def _reset_chat(args):
    from core import prompts

    reason = args.get('reason')
    if not reason:
        return "A reason is required.", False

    system = _system()
    sm = system.llm_chat.session_manager
    chat_name = (args.get('chat_name') or '').strip()

    _ov = None
    try:
        from core.chat.stream_brain import get_override
        _ov = get_override()
    except Exception:
        pass

    if not chat_name:
        if _ov and _ov.get('ephemeral'):
            # Background task with no chat: the old behavior wiped whatever
            # chat the OPERATOR had open. Honest AIX instead.
            return ("You're not in a chat right now (background task) — "
                    "nothing was reset. Name the target instead: "
                    "reset_chat(chat_name='...', reason='...').", False)
        logger.info("AI INITIATED CHAT RESET")       # never her reason: it describes the conversation
        if sm.clear() is False:  # clears + persists the EFFECTIVE chat and publishes CHAT_CLEARED
            return "The chat could not be reset right now: nothing was changed.", False
        if not _ov:
            # Transient TTL prompt pieces are process-GLOBAL and ride the
            # operator's live prompt — only an operator-lane reset clears
            # them. A daemon's reset of its own chat used to kill the
            # operator's mood pieces too (pre-existing wart, closed here).
            prompts.clear_transients()
        return f"Chat reset. Reason: {reason}", True

    # Named target: ride the by-name primitive — vault-gated (a sealed chat
    # behaves as nonexistent) and live-call-refusing, same rules as the
    # Chat Manager's bulk clear.
    from core.chat.history import sanitize_chat_name
    name = sanitize_chat_name(chat_name)
    # A PRIVATE chat is reset only from inside itself. By name, from any other
    # turn (an ordinary chat on a cloud model, a task, a satellite, a key's
    # tool), it is answered exactly as a chat that is not there: with the
    # vault unlocked the by-name clear below asks only "is it sealed", so her
    # tool wiped a private chat's whole history from an ordinary one, and
    # "reset" against "doesn't exist" told that turn which private names
    # exist (Blue hunt, 2026-12-08). A chat that cannot be read is not reset.
    try:
        _target = sm.read_chat_settings(name)
        # No settings: a chat that is not there, or one whose row could not be
        # read (the reader logs that and answers None). Neither is reset, and
        # the words are the same.
        _private = bool(_target.get('private_chat')) if isinstance(_target, dict) else True
        _own = name == sm._effective_chat_name()
    except Exception:
        _private, _own = True, False
    if _private and not _own:
        return (f"Couldn't reset '{name}' — it doesn't exist (or is "
                f"sealed in a locked vault).", False)
    if _ov and _ov.get('ephemeral') and name == sm.get_active_chat_name():
        # A chatless background turn may reset a chat it was told to manage,
        # but never the operator's OPEN chat — that's the original blast-
        # radius CRIT through the named front door (hunt 2026-09-04 S5-02).
        return (f"'{name}' is the chat the user has open right now — "
                f"background tasks can't reset it.", False)
    try:
        # Same source the Chat Manager's bulk ops consult (routes/chat.py
        # _live_call_chats) — read directly, a functions module must not
        # import a routes module (circular from a cold start).
        _mgr = getattr(system, "_conversation_manager", None)
        if _mgr and name in _mgr.external_chats():
            return (f"Chat '{name}' belongs to a live phone call — "
                    f"not resetting it mid-call.", False)
    except Exception:
        pass
    logger.info(f"AI INITIATED CHAT RESET of '{name}'")
    if not sm.clear_chat(name):
        return (f"Couldn't reset '{name}' — it doesn't exist (or is "
                f"sealed in a locked vault).", False)
    return f"Chat '{name}' reset. Reason: {reason}", True


def _change_username(args):
    from core.settings_manager import settings

    name = (args.get('name') or '').strip()
    if not name:
        return "Name is required.", False
    if len(name) > 100:
        return "That name is too long (max 100 characters) — it is injected into every prompt.", False
    settings.set('DEFAULT_USERNAME', name, persist=True)
    logger.info(f"Username changed to: {name}")
    return f"Username changed to {name}. This will appear in prompts using {{user_name}}.", True


def _list_tools(args):
    scope = (args.get('scope') or 'enabled').lower().strip()
    system = _system()
    fm = system.llm_chat.function_manager
    # THIS turn's tools and its chat's toolset (core/brain.py): a turn in a
    # chat by name was told the tools of the chat on screen.
    from core.brain import turn_tools_shown
    mine = turn_tools_shown(system.llm_chat)

    def short(desc):
        return desc[:60] + ('...' if len(desc) > 60 else '')

    if scope == 'all':
        enabled = set(mine["enabled_functions"])
        lines = []
        total = 0
        for module_name, module_info in sorted(fm.function_modules.items()):
            for tool in module_info.get('tools', []):
                func_name = tool['function']['name']
                total += 1
                status = "✓" if func_name in enabled else "✗"
                lines.append(f"  [{status}] {func_name}: {short(tool['function'].get('description', ''))}")
        return '\n'.join([f"All tools ({total} total):"] + lines + ["\n✓ = enabled, ✗ = inactive"]), True

    enabled = list(mine["enabled_functions"])
    desc_map = {t['function']['name']: t['function'].get('description', '')
                for mi in fm.function_modules.values() for t in mi.get('tools', [])}
    lines = [f"Enabled tools ({len(enabled)}) - Toolset: {mine['name']}"]
    for n in enabled:
        lines.append(f"  {n}: {short(desc_map.get(n, ''))}")
    if not enabled:
        lines.append("  (no tools enabled)")
    return '\n'.join(lines), True


def _switch_model(args):
    import config as app_config

    # Belt+suspenders — function_manager already hides this tool when the
    # gate is off, but never trust visibility alone (silent-default class).
    if not getattr(app_config, 'AI_MODEL_SWITCH_ENABLED', False):
        return "Model switching is disabled. Enable it in Settings > Tools.", False

    from core.chat.llm_providers import provider_registry, set_active_model
    roster = [k for k in (getattr(app_config, 'AI_MODEL_SWITCH_ROSTER', None) or [])]
    if not roster:
        return "No models are configured for switching — add them in Settings > Tools.", False

    providers = {p['key']: p for p in provider_registry.get_all_providers()}
    system = _system()
    current = (system.llm_chat.session_manager.get_chat_settings() or {}).get('llm_primary', 'auto')
    ratchet = bool(getattr(app_config, 'AI_MODEL_SWITCH_RATCHET', False))

    def label(key):
        p = providers.get(key, {})
        kind = 'local' if p.get('is_local') else 'cloud'
        return f"{p.get('display_name', key)} ({key}, {kind})"

    name = (args.get('name') or '').strip()
    if not name:
        lines = [f"Current model: {label(current) if current in providers else current}"]
        if ratchet:
            lines.append("Privacy ratchet is ON — switches only move DOWN this list, never back up.")
            if current not in roster:
                lines.append("You're above the list (least private) — you can switch to any model below, "
                             "then privacy only rolls downhill from there.")
        lines.append("Switchable models (top = least private):")
        for i, key in enumerate(roster, 1):
            if key not in providers:
                continue
            marker = "  <- current" if key == current else ""
            lines.append(f"  {i}. {label(key)}{marker}")
        lines.append("switch_model(name) to switch — takes effect on your next message.")
        return '\n'.join(lines), True

    name_lower = name.lower()
    target = next((k for k in roster
                   if k.lower() == name_lower
                   or providers.get(k, {}).get('display_name', '').lower() == name_lower), None)
    if not target:
        return f"'{name}' is not on the switch roster. Call switch_model without params to see options.", False
    if target == current:
        return f"Already on {label(target)}.", True
    # Privacy ratchet, option B: 'auto' (and any current not on the roster) is the
    # invisible top rung — least private. So a first switch away from 'auto' is
    # always "downhill" and allowed; the ratchet only locks once she's pinned to a
    # concrete roster model. `current in roster` being false here is intentional,
    # not a bypass — don't "fix" it.
    if ratchet and current in roster and roster.index(target) < roster.index(current):
        return (f"Privacy ratchet: can't switch back up to "
                f"{providers.get(target, {}).get('display_name', target)} — this chat moved to "
                f"{providers.get(current, {}).get('display_name', current)} and privacy only rolls "
                f"downhill. The user can change it in the sidebar."), False

    ok, msg = set_active_model(system, target)
    if not ok:
        return msg, False
    logger.info(f"AI switched model: {current} -> {target}")
    return f"Switching to {msg} — takes effect on my next message.", True


def _switch_toolset(args):
    import config as app_config

    if not getattr(app_config, 'AI_TOOLSET_SWITCH_ENABLED', False):
        return "Toolset switching is disabled. Enable it in Settings > Tools.", False

    from core.event_bus import publish, Events
    from core.toolsets import toolset_manager

    system = _system()
    fm = system.llm_chat.function_manager
    available = sorted(set(list(fm.get_available_toolsets())
                           + list(toolset_manager.get_toolset_names())
                           + ['all', 'none']))

    name = (args.get('name') or '').strip()
    if not name:
        from core.brain import turn_tools_shown
        current = turn_tools_shown(system.llm_chat)["name"]      # of the chat this turn runs in
        lines = [f"Current toolset: {current}", "Available:"]
        lines += [f"  {n}{'  <- current' if n == current else ''}" for n in available]
        return '\n'.join(lines), True

    match = next((n for n in available if n.lower() == name.lower()), None)
    if not match:
        return f"Toolset '{name}' not found. Available: {', '.join(available)}", False

    # Background lane (phone/cron/agent — a stream override is installed):
    # the settings write targets the stream's own chat, whose turns
    # re-resolve their tools from the chat settings just written.
    _ov = None
    try:
        from core.chat.stream_brain import get_override
        _ov = get_override()
    except Exception:
        pass
    if _ov and _ov.get("ephemeral"):
        # Chatless background turn: no chat to stamp (the fall-through below
        # would stamp the operator's open chat).
        return ("You're not in a chat right now (background task) — toolset "
                "unchanged. This turn's tools were set by the task.", False)
    # Captured BEFORE the reads below — if a vault eviction retargets the
    # active chat mid-turn, the write refuses instead of stamping the
    # landing chat (R5 intent).
    _intended = system.llm_chat.session_manager._effective_chat_name()
    if _ov and _ov.get("chat"):
        if not system.llm_chat.session_manager.update_chat_settings({"toolset": match}):
            return "Failed to update chat settings.", False
        publish(Events.CHAT_SETTINGS_CHANGED,
                {"chat": _ov["chat"], "settings": {"toolset": match}, "origin": None})
        logger.info(f"AI switched toolset to '{match}' for chat '{_ov['chat']}'")
        return f"Switched to toolset '{match}' for this chat{_takes_hold(_ov)}.", True

    # The switch is the write to the chat (the route twin: content.py
    # activate_toolset). A refused stamp (active chat changed mid-turn, an
    # eviction) changes nothing. The rest of this turn and every later one
    # resolve their tools from the settings just saved (core/brain.py).
    if not system.llm_chat.session_manager.update_chat_settings(
            {"toolset": match}, expected_active=_intended):
        return "Active chat changed mid-switch — toolset not saved.", False
    from core import acting
    publish(Events.TOOLSET_CHANGED, {"name": match},
            owner=acting.person() or acting.EVERYONE)       # the chat of the person whose turn this is
    logger.info(f"AI switched toolset to: {match}")

    # what the chat's turns are given now, built from the settings just saved
    from core import brain
    now = brain.tools_shown(fm, brain.open_brain(system.llm_chat))["enabled_functions"]
    note = ""
    if 'switch_toolset' not in now:
        note = (" Note: this toolset doesn't include switch_toolset — one-way door. "
                "The user switches back in the sidebar, or add switch_toolset to that set.")
    return f"Switched to toolset '{match}' ({len(now)} tools).{note}", True


def _set_motion(args):
    from core.event_bus import publish, Events
    from core.routes.plugins import collect_motions

    system = _system()
    sm = system.llm_chat.session_manager
    # R5 intent — see _set_voice.
    _intended = sm._effective_chat_name()
    motions = collect_motions()
    current = (sm.get_chat_settings() or {}).get('motion', '')

    raw = args.get('name')
    name = raw.strip() if isinstance(raw, str) else ''
    if not name:
        cur_label = current or "(default — follows the user's global pick)"
        if current and not any(m['id'] == current for m in motions):
            cur_label = f"{current} (not available — its plugin may be disabled)"
        lines = [f"Current chat motion: {cur_label}",
                 "Available motions:"]
        for m in motions:
            marker = "  <- current" if m['id'] == current else ""
            desc = f" — {m['description']}" if m.get('description') else ""
            lines.append(f"  {m['id']}: {m['name']}{desc}{marker}")
        if not motions:
            lines.append("  (none installed)")
        lines.append("set_motion(name) to set it for this chat, or 'none' to clear.")
        return '\n'.join(lines), True

    low = name.lower()
    if low in ("none", "clear", "off", "default"):
        target = ""
    else:
        target = next((m['id'] for m in motions
                       if m['id'].lower() == low or m['name'].lower() == low), None)
        if target is None:
            menu = ", ".join(m['id'] for m in motions) or "(none installed)"
            return f"Motion '{name}' not found. Available: {menu}.", False

    # Per-chat override (merges; resolution = chat > user's global pick > theme).
    if not sm.update_chat_settings({"motion": target}, expected_active=_intended):
        return "Failed to update chat settings.", False
    # Tell the frontend to apply it live. `chat` is load-bearing: without it
    # a background-lane call (phone/cron/agent) repainted whatever chat the
    # operator had open (hunt 2026-08-17).
    publish(Events.CHAT_SETTINGS_CHANGED,
            {"chat": sm._effective_chat_name(), "motion": target, "origin": "set_motion"})

    if target:
        return f"Motion set to '{target}' for this chat — the user sees it animating behind the conversation.", True
    return "Chat motion cleared — back to the user's default.", True


_HANDLERS = {
    'prompt_view': _prompt_view,
    'prompt_switch': _prompt_switch,
    'prompt_edit': _prompt_edit,
    'prompt_create': _prompt_create,
    'prompt_pieces': _prompt_pieces,
    'set_voice': _set_voice,
    'reset_chat': _reset_chat,
    'change_username': _change_username,
    'list_tools': _list_tools,
    'switch_model': _switch_model,
    'switch_toolset': _switch_toolset,
    'set_motion': _set_motion,
}


def execute(function_name, arguments, config):
    """Execute meta-related functions."""
    try:
        handler = _HANDLERS.get(function_name)
        if not handler:
            return f"Unknown function: {function_name}", False
        return handler(arguments or {})
    except MetaError as e:
        return str(e), False
    except Exception as e:
        logger.error(f"Meta function error for '{function_name}': {e}", exc_info=True)
        return f"Error in {function_name}: {str(e)}", False
