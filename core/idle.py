# core/idle.py - how long a chat (or the whole app) has been quiet
#
# One clock for everything that asks "how long since anyone talked here":
# her idle line in the ghost message (IDLE_NOTICE_MINUTES), the Idle
# Heartbeat (core/continuity/scheduler.py), and plugins. (The context
# budgeter's warm-cache hold keeps its own per-provider send times.)
#
#   from core import idle
#   idle.minutes('default')               # since the last message there (anyone's)
#   idle.minutes('default', person=True)  # since the person last wrote there
#   idle.minutes()                        # since the last message in ANY chat
#   idle.since(chat, person=False)        # the same as an epoch time, or None
#
# History stamps the clock as each message lands (touch, from history.py's
# MESSAGE_ADDED sites: a new row, never an edit). The person is stamped only
# from a person lane (is_person); a row from her own lanes carries `origin`
# and the restart seed skips it. After a restart a chat's
# first ask reads its last rows' own timestamps, so a quiet night survives a
# reboot. A sealed (vaulted) chat answers None: its rows are not read.
#
# The app-wide person clock (since(None, person=True), the Idle Heartbeat's)
# is a high-water mark kept in user/idle.json: it never moves backwards. A
# cleared or deleted chat, or a vaulted one the restart seed cannot read,
# used to drop it to an older chat's stamp ("quiet 3 days" minutes after
# they spoke, hunt 19). Only the time is stored, never a chat.
#
# Every clock here is one PERSON's (v3 rung 4): the tables are keyed (person,
# chat), "any chat" means any chat of theirs, and each has their own last
# word. One person talking used to make the other look present. The saved
# file is still the one idle.json: it is a person's own file (core/paths.py
# HOMES) and gets a place per person when the data folder does.
import json
import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional
from core import acting, paths

logger = logging.getLogger(__name__)

# Inbox/cadence sources that are the person speaking (core/rooms.py reads it
# too). Anything else - cadence ticks, agents, MCP, timers, tasks - is her own
# activity: it counts as "anyone", never as the person.
PERSON_SOURCES = ('web', 'voice', 'conversation', 'device')


def is_person(source) -> bool:
    """A turn from this source is the person's. None = a direct engine call
    (the web chat, the wake word), which is the person."""
    return source is None or str(source).split(':', 1)[0] in PERSON_SOURCES


_lock = threading.Lock()
_any = {}           # (person, chat) → epoch of its last message (anyone's)
_person = {}        # (person, chat) → epoch of the person's last message
_seeded = set()     # (person, chat): chats whose stored rows have been read once
_all_seeded = set() # people whose every chat has been read
HW_FILE = paths.user('idle.json')
_hw = {}            # person → epoch of their last word anywhere, never lowered
_hw_loaded = set()  # people whose saved clock has been read


def _me():
    return acting.key('', 'her idle clock (core/idle.py)')[0]


def _load_hw(me):
    """Under _lock: read this person's saved clock, once."""
    if me in _hw_loaded:
        return
    _hw_loaded.add(me)
    try:
        t = float(json.loads(HW_FILE.read_text(encoding='utf-8')).get('person'))
        if 946684800 < t:
            _hw[me] = max(_hw.get(me) or 0, min(t, time.time()))
    except (OSError, ValueError, TypeError, AttributeError):
        pass


def _save_hw(t):
    try:
        HW_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = HW_FILE.with_suffix('.json.tmp')
        tmp.write_text(json.dumps({'person': t}), encoding='utf-8')
        from core.fs_utils import replace_with_retry
        replace_with_retry(tmp, HW_FILE)
    except OSError as e:
        logger.debug(f"[IDLE] person clock not saved: {e}")


def touch(chat: str, role: str = 'assistant', at: Optional[float] = None):
    """A message landed in `chat`. role 'user' (or 'pair') is the person."""
    if not chat:
        return
    now = min(at or time.time(), time.time())       # a stamp from the future never pins the clock
    me = _me()
    key = (me, chat)
    raised = False
    with _lock:
        _any[key] = max(now, _any.get(key, 0))
        if role in ('user', 'pair'):
            _person[key] = max(now, _person.get(key, 0))
            _load_hw(me)
            if _hw.get(me) is None or now > _hw[me]:
                _hw[me], raised = now, True
        _seeded.add(key)                # what lands now is newer than anything stored
    if raised:
        _save_hw(now)


def forget(chat: str, new_name: Optional[str] = None):
    """A chat cleared or deleted (its clock goes), or renamed (it moves)."""
    me = _me()
    old, new = (me, chat), (me, new_name)
    with _lock:
        a, p = _any.pop(old, None), _person.pop(old, None)
        _seeded.discard(old)
        if new_name:
            if a:
                _any[new] = a
            if p:
                _person[new] = p
            _seeded.add(new)


def _epoch(stamp) -> Optional[float]:
    """A stored naive local stamp as epoch, or None. Windows raises OSError on
    a pre-1970 local time; a stamp in the future (a clock that ran ahead) is
    taken as now."""
    try:
        t = datetime.fromisoformat(str(stamp)).timestamp()
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    return min(t, time.time()) if t > 946684800 else None      # before 2000: not a real message time


def _seed(chat: Optional[str]):
    """Read the stored rows' timestamps once: one chat of the acting person's,
    or every chat of theirs (None). Their own chat store answers."""
    me = _me()
    if (chat is None and me in _all_seeded) or (chat is not None and (me, chat) in _seeded):
        return
    try:
        from core import acting
        from core.api_fastapi import get_system
        # the clock's own bookkeeping, whoever asks first: read as an API key
        # (the store keeps private chats from one) the seed was latched
        # without the private chats' stamps until the next restart
        with acting.as_(acting.person() or acting.ONE, 'house'):
            rows = get_system().llm_chat.session_manager.last_activity(chat)
    except Exception as e:
        logger.debug(f"[IDLE] seed skipped: {e}")
        return                          # not latched: the next ask tries again (early boot)
    with _lock:
        for name, (any_ts, person_ts) in rows.items():
            key = (me, name)
            if key in _seeded:
                continue                # a touch since boot is newer
            a, p = _epoch(any_ts), _epoch(person_ts)
            if a:
                _any[key] = a
            if p:
                _person[key] = p
            _seeded.add(key)
        if chat is None:
            _all_seeded.add(me)
        else:
            _seeded.add((me, chat))


def since(chat: Optional[str] = None, person: bool = False) -> Optional[float]:
    """Epoch of the last message in `chat` (None = in any chat of the acting
    person's); person=True: the person's last. None when nothing is known."""
    _seed(chat)
    me = _me()
    book = _person if person else _any
    with _lock:
        if chat is None:
            t = max((at for (whose, _chat), at in book.items() if whose == me), default=None)
            if person:
                _load_hw(me)
                if _hw.get(me) is not None:
                    t = max(t or 0, _hw[me])
            return t
        return book.get((me, chat))


def minutes(chat: Optional[str] = None, person: bool = False) -> Optional[float]:
    """Minutes since the last message (see since()), or None."""
    t = since(chat, person)
    return None if t is None else max(0.0, (time.time() - t) / 60.0)


def words(mins: float) -> str:
    """'45 min', '2 h 10 min', '3 days 4 h'."""
    m = int(mins)
    if m < 60:
        return f"{m} min"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h} h {m} min" if m else f"{h} h"
    d, h = divmod(h, 24)
    return f"{d} day{'s' if d != 1 else ''} {h} h" if h else f"{d} day{'s' if d != 1 else ''}"
