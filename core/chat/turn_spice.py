# core/chat/turn_spice.py - the spice of a chat that is not the one on screen.
#
# The spice the open chat wears lives in the live prompt state
# (core/prompt_state.py), and the chat switch sets which spice set its lines
# come from. A turn in ANOTHER chat (a satellite, a phone call, her cadence
# tick, an MCP ask) used to run the same rail: it read that chat's settings and
# turn count and wrote the OPEN chat's spice with them, and was itself sent a
# line from the open chat's set. R4-1 stopped the write. This is the other
# half (Krem's ruling, 2026-12-05, fork C): such a chat wears a spice of its
# OWN: from its own set, at its own rhythm, kept here between its turns.
#
# Kept in memory, like the open chat's: a restart starts each chat on a fresh
# line. Keyed by the person and the chat from the first day, so two people's
# chats of one name never share a line (tests/test_two_people.py).
import logging
import threading

logger = logging.getLogger(__name__)

_held = {}                  # (person, chat name) -> {'spice': str, 'next': str}
_lock = threading.Lock()


def pool(settings) -> list:
    """The lines a chat with these settings draws from: every line of the
    categories in its spice set (`default` when it names none, or one that is
    gone). No set at all on this install: every line there is."""
    from core import prompts
    from core.spice_sets import spice_set_manager
    spices = prompts.prompt_manager._spices or {}
    name = (settings or {}).get('spice_set') or 'default'
    try:
        if not spice_set_manager.set_exists(name):
            name = 'default'
        if spice_set_manager.set_exists(name):
            wanted = set(spice_set_manager.get_categories(name) or ())
            return [line for cat, lines in spices.items() if cat in wanted for line in lines]
    except Exception as e:
        logger.debug(f"[SPICE] set '{name}' could not be read: {e}")
    return [line for lines in spices.values() for line in lines]


def _pick(lines, exclude=''):
    from core import prompt_state          # its `random`, so one seam freezes every pick (tests/turn_rig.py)
    if not lines:
        return ''
    fresh = [s for s in lines if s != exclude]
    return prompt_state.random.choice(fresh or lines)


def line_for(chat, settings, turn_count) -> str:
    """The spice a turn in `chat` wears, '' for none. Turns over on that chat's
    own rhythm (every `spice_turns` of ITS turns), as the open chat's does."""
    from core import acting
    settings = settings or {}
    key = (acting.person(), str(chat or ''))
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
    """The spice of the turn in progress: its own chat's when the turn is in a
    chat that is not the open one (the turn's carrier holds it), else the live
    one. Both ways a spice reaches her read it here: the ghost row and the
    system prompt."""
    try:
        from core.chat.stream_brain import get_override
        carrier = get_override()
        if carrier is not None and 'spice' in carrier:
            return carrier['spice'] or ''
    except Exception:
        pass
    from core import prompts
    return prompts.get_current_spice() or ''
