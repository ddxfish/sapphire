# core/chat/turn_spice.py - the spice of a chat.
#
# Every chat wears a spice of its OWN: a line from its own spice set (the
# chat's `spice_set` setting), turned over at its own rhythm (`spice_turns` of
# ITS turns), kept here between its turns. The chat on screen too (v3 rung
# 4-6d): its line used to live in the process (core/prompt_state.py), drawn
# from a process-wide list of "disabled categories" that the chat switch
# rewrote, and saved to disk, on every switch. A turn in ANOTHER chat (a
# satellite, a phone call, her cadence tick, an MCP ask) once ran that same
# rail and moved the open chat's spice (R4-1 stopped the write; Krem's ruling
# 2026-12-05, fork C, gave such a chat its own line).
#
# Kept in memory: a restart starts each chat on a fresh line. Keyed by the
# person and the chat, so two people's chats of one name never share a line
# (tests/test_two_people.py). A set that changes, or a line that is deleted,
# needs no call here: line_for drops a held line its set no longer has.
import logging
import threading

logger = logging.getLogger(__name__)

_held = {}                  # (person, chat name) -> {'spice': str, 'next': str}
_lock = threading.Lock()


def set_name(settings) -> str:
    """The spice set a chat with these settings draws from: its `spice_set`,
    or `default` when it names none or one that is gone. What a page shows as
    the chat's current set."""
    from core.spice_sets import spice_set_manager
    name = (settings if isinstance(settings, dict) else {}).get('spice_set') or 'default'
    try:
        if not spice_set_manager.set_exists(name):
            name = 'default'
    except Exception:
        pass
    return name


def categories(settings):
    """The categories of that set, or None when this install has no such set
    at all (every category then counts)."""
    from core.spice_sets import spice_set_manager
    name = set_name(settings)
    try:
        if spice_set_manager.set_exists(name):
            return set(spice_set_manager.get_categories(name) or ())
    except Exception as e:
        logger.debug(f"[SPICE] set '{name}' could not be read: {e}")
    return None


def pool(settings) -> list:
    """The lines a chat with these settings draws from: every line of the
    categories in its spice set. No set at all on this install: every line
    there is."""
    from core import prompts
    spices = prompts.prompt_manager._spices or {}
    wanted = categories(settings)
    if wanted is None:
        return [line for lines in spices.values() for line in lines]
    return [line for cat, lines in spices.items() if cat in wanted for line in lines]


def _pick(lines, exclude=''):
    from core import prompt_state          # its `random`, so one seam freezes every pick (tests/turn_rig.py)
    if not lines:
        return ''
    fresh = [s for s in lines if s != exclude]
    return prompt_state.random.choice(fresh or lines)


def held(chat) -> dict:
    """{'spice', 'next'} as this person's `chat` holds them now, '' for none.
    Reads only: a page, the prompt preview. Nothing turns over."""
    from core import acting
    with _lock:
        return dict(_held.get(acting.key(str(chat or ''), "a chat's spice (core/chat/turn_spice.py)"))
                    or {'spice': '', 'next': ''})


def shown(chat, settings) -> dict:
    """What a page shows for `chat`: {'spice', 'next'} as held, or none when
    the chat's spice is switched off (its next turn wears none, and only that
    turn drops the held line)."""
    if not (settings if isinstance(settings, dict) else {}).get('spice_enabled', True):
        return {'spice': '', 'next': ''}
    return held(chat)


def line_for(chat, settings, turn_count) -> str:
    """The spice a turn in `chat` wears, '' for none. Turns over on that chat's
    own rhythm (every `spice_turns` of ITS turns)."""
    from core import acting
    settings = settings or {}
    key = acting.key(str(chat or ''), "a chat's spice (core/chat/turn_spice.py)")
    if not settings.get('spice_enabled', True):
        with _lock:
            _held.pop(key, None)
        return ''
    try:
        every = max(1, int(settings.get('spice_turns', 3)))
    except (TypeError, ValueError):
        every = 3
    lines = pool(settings)
    with _lock:
        held = _held.get(key) or {'spice': '', 'next': ''}
        if held['spice'] not in lines:                  # its set changed, or the line was deleted
            held = {'spice': '', 'next': ''}
        if not held['spice'] or int(turn_count or 0) % every == 0:
            current = held['next'] if held['next'] in lines else _pick(lines)
            held = {'spice': current, 'next': _pick(lines, exclude=current) if current else ''}
        if held['spice']:
            _held[key] = held
        else:
            _held.pop(key, None)
        return held['spice']


def worn() -> str:
    """The spice of the turn in progress: the line its rail put on its carrier
    (a turn in a chat by name: the stream override; the open chat's typed turn:
    its own brain). A carrier nobody gave a line (the prompt preview of another
    chat, a guest) shows what its chat holds. With no turn at all (a page), the
    chat on screen. Both ways a spice reaches her read it here: the ghost row
    and the system prompt."""
    try:
        from core.chat.stream_brain import get_override, get_own
        carrier = get_override()
        if carrier is not None:
            if 'spice' in carrier:
                return carrier['spice'] or ''
            return held(carrier.get('chat'))['spice']
        mine = get_own()
        if mine is not None and 'spice' in mine:
            return mine['spice'] or ''
        from core.api_fastapi import get_system
        return held(get_system().llm_chat.session_manager.get_active_chat_name())['spice']
    except Exception:
        return ''
