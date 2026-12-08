# core/acting.py — who is acting.
#
# Every turn, task and request is done FOR someone. Until v3 that someone was
# never named: there was one person, and "the user" meant them. This module is
# where the answer lives from now on: a person, and the door they came through.
#
# Today there is exactly one person, so every door answers ONE and nothing is
# refused. What this buys now is PRESENCE: each door sets who is acting, each
# thread started for a person carries it, and a development check lists the
# places where work touched a turn or a tool with nobody acting. The day there
# are two people, the owner helpers below start reading real owners and that
# list has to be empty.
#
# It is its own context variable, deliberately NOT in the scope registry
# (core/chat/function_manager.py): scopes are reset at the start of every turn
# and restored around every tool call, and who is acting must survive both.
#
# Standard library only.
import contextvars
import logging
import os
import sys
import threading
from contextlib import contextmanager
from typing import NamedTuple, Optional

logger = logging.getLogger(__name__)


class _TheOnePerson:
    """The only person there is until the data folder is laid out by person.
    Not a string on purpose: it cannot be written to JSON or to a database, so
    nothing can save it by accident before real ids exist."""
    __slots__ = ()

    def __repr__(self):
        return '<the one person>'

    def __reduce__(self):
        raise TypeError("the one person is not an id and must not be saved")

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


ONE = _TheOnePerson()


class _Everyone:
    """Not a person: the owner of what is the HOUSE's (this machine's speakers
    and mic, the plugins, the settings and prompts everyone shares). An event
    owned by EVERYONE goes to every person's tabs (core/event_bus.py). Like
    ONE it cannot be saved or sent."""
    __slots__ = ()

    def __repr__(self):
        return '<everyone>'

    def __reduce__(self):
        raise TypeError("everyone is not an id and must not be saved")

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self


EVERYONE = _Everyone()


class Who(NamedTuple):
    person: object      # ONE today; a person's id later
    door: str           # how they arrived: 'browser', 'token', 'device', 'task', 'voice', 'room', 'mcp', ...


_acting: contextvars.ContextVar = contextvars.ContextVar('acting', default=None)


def who() -> Optional[Who]:
    """Who is acting in this context, or None for nobody."""
    return _acting.get()


def person():
    """The acting person, or None."""
    w = _acting.get()
    return w.person if w is not None else None


def by_token() -> bool:
    """Is an API token the one acting: an integration, not the person at their
    own screen and not a turn of hers? For code the app's pages share with a
    token's requests (a plugin's read route, a list of files)."""
    w = _acting.get()
    return w is not None and w.door == 'token'


def _who(person, door):
    """A door that found no owner (None) names NOBODY, never a Who with no
    person in it: every check here asks "is anyone acting", and an empty Who
    would answer yes. So an ownerless task run from a browser turn acts as
    nobody, and is noted, instead of quietly passing."""
    return Who(person, door) if person is not None else None


@contextmanager
def as_(person, door: str):
    """Act as `person` for the block, then put back whoever was acting before.
    The way to set it everywhere a thread or a pooled worker lives on after the
    work: a value left behind would be the next job's."""
    token = _acting.set(_who(person, door))
    try:
        yield
    finally:
        _acting.reset(token)


@contextmanager
def unless_someone(person, door: str):
    """Act as `person` for the block only when nobody is acting yet. For a
    place reached both by a door that already named someone (a request) and by
    a house thread that did not (the wake word): the door that proved a person
    wins, and the fallback is the owner of whatever the house thread serves."""
    if _acting.get() is not None:
        yield
        return
    with as_(person, door):
        yield


def arrive(person, door: str):
    """Act as `person` for the rest of this context, with nothing to put back.
    Only for a place that IS its own context and ends with the work: an async
    route dependency (a request is its own task) and the top of a thread made
    by spawn(). Anywhere else use as_()."""
    _acting.set(_who(person, door))


# ── Owners that are written down (v3 rung 4-8) ──
# A device row, an API token and a scheduled task live in files every person's
# doors read. Whose each is is ONE key on the record:
#
#     "person": "<a person's id>"        (core/person.py mints the id)
#
# and NO KEY MEANS THIS INSTALL'S ONE PERSON. That is every record written
# before rung 4, and every record a one-person install writes: stamp() gives
# nothing to write for the one person, so no file changes until a second
# person exists (tests/test_owner_records.py holds the files byte for byte).
#
# What is written is always a plain id, never ONE: ONE refuses to be saved on
# purpose, and the files' savers do not all fail loudly (the task file's logs
# and carries on, losing every later change; the device file's raises from
# then on, for every device).
#
# Reading is LENIENT. An id this install does not know is still the one
# person's while there is one: the token file is shared by every Sapphire
# under one OS user, another install's id is unknown here, and a strict reader
# would lock that install's tokens out.
PERSON_KEY = 'person'

_people = {}                 # a person's id -> the person, on an install with more than one (rung 6 fills it)
_strangers = set()           # ids read that this install does not know: said once each


def owner_of(stored):
    """The person a stored id names: see above. Absent, empty or unknown is
    the one person; nothing here refuses."""
    if not stored or not isinstance(stored, str):
        return ONE
    known = _people.get(stored)
    if known is not None:
        return known
    if _people and stored not in _strangers:
        _strangers.add(stored)
        logger.warning("[ACTING] a record is owned by a person id this install does not know "
                       f"({stored[:8]}...): read as the first person's")
    return ONE


def people() -> list:
    """Every person of this install: the one person today (rung 6 fills
    `_people`). For work done once for EACH of them (a plugin schedule that
    says `for: person`)."""
    return list(_people.values()) or [ONE]


def stamp(who=None):
    """What to WRITE on a record as its owner, for `who` (default: whoever is
    acting): a plain person id, or None = write no key. None for the one
    person, for the house and for nobody acting: an absent key reads back as
    this install's one person. Never ONE."""
    who = person() if who is None else who
    if who is None or who is ONE or who is EVERYONE:
        return None
    for pid, known in _people.items():
        if known == who:
            return pid
    return None


def stamped(record: dict) -> dict:
    """`record`, with its owner written in when there is one to write (stamp).
    For the places that BUILD a record from a list of keys; every other writer
    keeps the whole record, the owner with it."""
    pid = stamp()
    if pid is not None:
        record[PERSON_KEY] = pid
    return record


def _recorded(record):
    return owner_of(record.get(PERSON_KEY)) if isinstance(record, dict) else ONE


# ── Owners. Each door asks the one for its kind. A token, a task and a device
# row read the owner written on them (above); a session, a room, a chat and an
# account still answer the one person. No door has to change when they do not.

def session_owner(request=None):
    return ONE


def token_owner(record=None):
    """Whose API token it is: the record `api_tokens.verify` gave. A plugin's
    own key has no record and is the one person's."""
    return _recorded(record)


def device_owner(row=None):
    """Whose device it is. `row`: the stored row. A caller that holds only the
    device's id, or the short form a driver is handed (id, label, location),
    is answered from the stored row, so none of them reads as the one person
    by accident; a device that is not there is the one person's."""
    if isinstance(row, dict) and (PERSON_KEY in row or 'parts' in row or 'id' not in row):
        return _recorded(row)
    device_id = row.get('id') if isinstance(row, dict) else row
    if not device_id or not isinstance(device_id, str) or not _people:
        return ONE                       # one person: nothing to look up
    try:
        from core.devices import engine
        return _recorded(engine.rows().get(device_id))
    except Exception:
        return ONE


def mic_owner():
    """Whose this computer's own microphone is: the wake word, hands-free at
    the desk. No login stands behind those, so one setting says it:
    LOCAL_MIC_PERSON, a person's id, and empty (every install today) is the
    first person. Not a device row: a "This computer" device already exists
    for the machine's volume, screen and power, a second row would stand in
    her device list and tool text, and no row can be made undeletable
    (Krem left the choice to me, 2026-12-07)."""
    try:
        from core.settings_manager import settings
        return owner_of(settings.get('LOCAL_MIC_PERSON', ''))
    except Exception:
        return ONE


def task_owner(task=None):
    """Whose scheduled task it is: the task as the scheduler holds it."""
    return _recorded(task)


def room_owner(room=None):
    return ONE


def chat_owner(chat=None):
    """Whose chat it is: for work that knows only a chat's name (her unprompted
    turns, an agent's own thread, the voice landing chat)."""
    return ONE


def account_owner(plugin=None, account=None):
    return ONE


def store_owner(store=None):
    """Whose store it is: a chat history, a vault. For work a store does on a
    thread of its own with nobody acting (the vault's idle lock, the eviction
    at boot): it is done for the person the store belongs to."""
    return ONE


# ── Tables. Whatever the process keeps in memory under a name two people can
# both use (each has a chat called `default`) is kept under key(name).

def key(name, where: str, inside=()) -> tuple:
    """(person, name): the key of one person's entry in an in-memory table.
    Asked with nobody acting, the place is noted and the entry is the one
    person's, as the chat store answers (LLMChat.session_manager): nothing is
    refused yet. A table that needs the person again later (a thread that
    serves an entry, a reverse lookup) keeps key[0] in the entry itself and
    never asks who is acting a second time. `inside`: see expect()."""
    p = person()
    if p is None:
        expect(where, inside)
        p = ONE
    return (p, name)


# ── Threads. A new thread starts with an empty context, so one started from a
# person's turn loses the person. These carry the person and NOTHING else of
# the caller's context: not the memory scope, not the private flag, and not
# the tool context whose absence is what stamps a write as "the user at the
# app" (core/audit.py). Three hand-offs copy the WHOLE context on purpose and
# stay as they are: core/agents/base.py, core/chat/turn.py, core/chat/inbox.py.

def carry(fn):
    """fn, to be run later in a fresh context holding only who is acting NOW."""
    w = _acting.get()

    def run(*args, **kwargs):
        ctx = contextvars.Context()             # built by hand: free-threaded Python inherits the parent's
        if w is not None:
            ctx.run(_acting.set, w)
        return ctx.run(fn, *args, **kwargs)
    run.__name__ = getattr(fn, '__name__', 'carried')
    return run


def nobody(fn):
    """fn, to be run later in a fresh context with nobody acting: the house's
    own work (a watcher, a server loop, a boot job)."""
    def run(*args, **kwargs):
        return contextvars.Context().run(fn, *args, **kwargs)
    run.__name__ = getattr(fn, '__name__', 'house')
    return run


def each(door: str):
    """Decorator for the house's work that is really each person's own: their
    open chat at boot, their outfit, the upkeep of their memory. Run by the
    house (nobody acting), the function runs once for every person of the
    install, as that person, and hands back nothing. One person's failure
    does not cost the next person their turn: everyone is done, then the first
    failure is raised. Run with someone acting it is theirs alone, and its
    answer is theirs. One person today, so one run, as before."""
    def wrap(fn):
        def run(*args, **kwargs):
            if _acting.get() is not None:
                return fn(*args, **kwargs)
            failed = None
            for who in people():
                with as_(who, door):
                    try:
                        fn(*args, **kwargs)
                    except Exception as e:
                        failed = failed or e
            if failed is not None:
                raise failed
            return None
        run.__name__ = getattr(fn, '__name__', 'each')
        run.__doc__ = fn.__doc__
        run.__wrapped__ = fn
        return run
    return wrap


def _given(**kw):
    """Only what the caller gave, so the call reads exactly like the plain
    threading one it stands in for (a test's stand-in Thread sees the same)."""
    return {k: v for k, v in kw.items() if v}


def spawn(target, args=(), kwargs=None, *, name=None, daemon=True) -> threading.Thread:
    """A thread (not started) doing a PERSON's work: it acts as whoever is
    acting where spawn() is called."""
    return threading.Thread(target=carry(target), daemon=daemon, **_given(args=args, kwargs=kwargs, name=name))


def house(target, args=(), kwargs=None, *, name=None, daemon=True) -> threading.Thread:
    """A thread (not started) doing the HOUSE's work, with nobody acting. A
    house loop that picks up work for someone sets them per item, with as_()."""
    return threading.Thread(target=nobody(target), daemon=daemon, **_given(args=args, kwargs=kwargs, name=name))


def spawn_timer(interval, function, args=None, kwargs=None) -> threading.Timer:
    """threading.Timer for a person's delayed work (not started)."""
    return threading.Timer(interval, carry(function), **_given(args=args, kwargs=kwargs))


def house_timer(interval, function, args=None, kwargs=None) -> threading.Timer:
    """threading.Timer for the house's delayed work (not started)."""
    return threading.Timer(interval, nobody(function), **_given(args=args, kwargs=kwargs))


# ── The check: where a turn, a tool or a person's data was reached with nobody
# acting, and how it got there. Each place is counted, and logged once, so a
# running install's log is the list of doors still to be named (missing()).
#
# RULE 1 is the refusal: with nobody acting, the place refuses, and never
# falls back to someone. It is built and OFF (v3 rung 4-11b). It is switched on
# for a running process only (refuse(True), a browser-only route), and a
# restart always comes back off: a switch that persisted could refuse a boot
# step nobody had named yet. It goes on for good, in code, after the list has
# stayed empty through every real door. A refusal always leaves a notice: the
# callers that swallow a refused turn (a phone report, an agent's tell) would
# otherwise drop it in silence.

class NobodyActing(Exception):
    """Reached with nobody acting while the install refuses that (refusing()).
    Not a RuntimeError on purpose: code that reads RuntimeError as "there is no
    store here" (the library beside a palace) must not read a refusal so."""


_CHECKING = True             # a test turns it off to prove that it can be
_REFUSING = False            # see above: for this process only, never saved
_LOUD = bool(os.environ.get('SAPPHIRE_DEV')) or 'pytest' in sys.modules
_missing = {}                # "where <- how it got there" -> how many times
_told = {}                   # "where <- how" -> when its refusal last left a notice (one row per door, re-said at most every TELL_S)
TELL_S = 600.0
_missing_lock = threading.Lock()
_HERE = os.path.normcase(__file__)


def _came_from(depth=4, inside=()) -> str:
    """The nearest callers outside this file, innermost first: enough to tell
    one door from another (a thread's own target shows up here). `inside`:
    see expect(); those files' frames are left out, and so is the standard
    library's mapping plumbing that sits between them."""
    out, f = [], sys._getframe(2)
    while f is not None and len(out) < depth:
        code = f.f_code
        base = os.path.basename(code.co_filename)
        if os.path.normcase(code.co_filename) != _HERE and not (
                inside and (base in inside or code.co_filename.startswith('<frozen'))):
            out.append(f"{base}:{code.co_name}")
        f = f.f_back
    if inside:
        return ' < '.join(out[:depth - 1]) or '?'
    return ' < '.join(out[1:]) or '?'       # the first one is the place itself, already named by `where`


def expect(where: str, inside=(), refusal=None) -> bool:
    """Called at the places every turn and tool passes, and where a person's
    data is found. True when somebody is acting. With nobody, the place and
    how it was reached are noted; while the install refuses (refusing()) a
    notice is left and it raises: `refusal` (an exception class the place's
    callers already handle, given the words) or NobodyActing.
    `inside`: file names that ARE the place (a per-person view and the module
    it serves, core/prompt_state.py): the note then names who came to the
    place, not the dozen ways the place reads its own table."""
    if _acting.get() is not None:
        return True
    key = where
    if _CHECKING:
        key = f"{where} <- {_came_from(inside=inside)}"
        with _missing_lock:
            first = key not in _missing
            _missing[key] = _missing.get(key, 0) + 1
        if first:
            logger.log(logging.WARNING if _LOUD or _REFUSING else logging.INFO,
                       f"[ACTING] nobody is acting at {key} "
                       f"({'REFUSED' if _REFUSING else 'noted once; it refuses nothing yet'})")
    if _REFUSING:
        _say_refused(where, key)
        raise (refusal or NobodyActing)(
            f"Refused: {where} was reached with nobody acting. Nothing was done; "
            f"the notice in the notification center says where it came from.")
    return False


def missing() -> dict:
    """{place: times} seen with nobody acting since the process started."""
    with _missing_lock:
        return dict(_missing)


def refusing() -> bool:
    return _REFUSING


def refuse(on: bool) -> bool:
    """Switch rule 1 on or off for THIS process. Returns what it is now."""
    global _REFUSING
    _REFUSING = bool(on)
    with _missing_lock:
        _told.clear()                        # a new window says its refusals again
    logger.warning(f"[ACTING] nobody acting is now {'REFUSED' if _REFUSING else 'noted only'} (until the next restart)")
    return _REFUSING


def _say_refused(where: str, key: str):
    """The notice a refusal leaves: one row per door (the place and how it was
    reached), the house's, said again at most every TELL_S while it keeps
    happening: a loop refused every second writes it once, and a row someone
    dismissed comes back if the door is still being refused. Never raises."""
    import time
    now = time.monotonic()
    with _missing_lock:
        last = _told.get(key)
        if last is not None and now - last < TELL_S:
            return
        _told[key] = now
    try:
        from core import notify
        notify.notify("Something was refused: it ran for nobody", level='warning',
                      body=f"{key}. Every turn, tool and read of a person's data has to be done for "
                           f"someone. This one named nobody, so nothing was done.",
                      source='core', key=f"nobody-acting:{key}")
    except Exception as e:
        with _missing_lock:
            _told.pop(key, None)             # not said: the next refusal tries again
        logger.warning(f"[ACTING] the notice of a refusal could not be left: {e}")
