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


# ── Owners. Each door asks the one for its kind. Today they all answer ONE;
# when a task, a device, a token, a room seat and an account each carry an
# owner, these read it, and no door has to change.

def session_owner(request=None):
    return ONE


def token_owner(record=None):
    return ONE


def device_owner(row=None):
    return ONE


def mic_owner():
    """Whose this computer's own microphone is: the wake word, hands-free at
    the desk. The one place that says so, until the mic has a device row with
    an owner on it."""
    return device_owner('this-computer')


def task_owner(task=None):
    return ONE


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


# ── The check: where a turn or a tool ran with nobody acting, and how it got
# there. It refuses nothing. Each place is counted, and logged once, so a
# running install's log is the list of doors still to be named.

_CHECKING = True             # a test turns it off to prove that it can be
_LOUD = bool(os.environ.get('SAPPHIRE_DEV')) or 'pytest' in sys.modules
_missing = {}                # "where <- how it got there" -> how many times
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


def expect(where: str, inside=()) -> bool:
    """Called at the places every turn and tool passes. True when somebody is
    acting. With nobody, the place and how it was reached are noted.
    `inside`: file names that ARE the place (a per-person view and the module
    it serves, core/prompt_state.py): the note then names who came to the
    place, not the dozen ways the place reads its own table."""
    if _acting.get() is not None:
        return True
    if _CHECKING:
        key = f"{where} <- {_came_from(inside=inside)}"
        with _missing_lock:
            first = key not in _missing
            _missing[key] = _missing.get(key, 0) + 1
        if first:
            logger.log(logging.WARNING if _LOUD else logging.INFO,
                       f"[ACTING] nobody is acting at {key} (noted once; it refuses nothing yet)")
    return False


def missing() -> dict:
    """{place: times} seen with nobody acting since the process started."""
    with _missing_lock:
        return dict(_missing)
