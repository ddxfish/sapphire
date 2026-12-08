# core/token_perms.py - what an API token may do (v3 rung 4T).
#
# A token used to be all or nothing, minus a fixed list no token may ever do
# (core/auth.require_browser). Now each token carries PERMISSIONS, ticked by
# the person on Settings > System > API Keys:
#
#   (always)  read       what she has and says: chats, memory, lists, status
#   talk      Talk to her                  a turn of hers, her voice and hearing, saving a memory
#   chats     Manage chats                 create, rename, delete, clear, edit a chat's history
#   shape     Shape her                    chat settings, personas, prompts, toolsets, tasks, settings
#   outside   Accounts and the outside world   accounts, mail and posts sent as her, the person's own mail and calendar
#   machine   Devices and this machine     devices, jobs, files, restart, shutdown, logs
#   bulk      Backups and bulk data        backup create and download, exports, imports
#   browser   Logged-in browser lane       the key's own browser (core/plugins/browser) holds a session of the person's:
#                                          everything the person can do in the web UI. No route and no tool has this class;
#                                          the browser plugin asks for the tick (engine.wants_login).
#
# HER TOOLS carry a class too (4T-3b), the same vocabulary: `"class"` on the
# tool's entry, read by the function manager (`fm.tool_class(name)`). For a
# tool the classes mean:
#   read      looks, lists, searches: her own things and the open web
#   chat      part of the conversation: a card, the stage, a scene, a story move, a timer
#   memory    saves or changes what she remembers (memories, goals, library, self-sheet, notepad)
#   chats     a chat's history
#   shape     who she is and what she will do: prompt, voice, model, toolset, a scheduled task
#   config    a setting of the app's
#   accounts  an account or a contact at an outside service
#   outbound  sends, posts or acts in the outside world as her (money included)
#   personal  reads an outside account's own contents: mail, calendar, a wallet, a browser's pages
#   devices   devices, the camera, the screen, an app running on this machine
#   jobs      long work on this machine: an agent, a picture made on the GPU
#   files     files on this machine
#   system    code and commands on this machine, or one it reaches
#   backup, data   a backup; a bulk import
# What a key started is capped by it (turn_cap, below), and the MCP door asks
# each of its own tools the same way (core/mcp_server.py DOOR_CLASS).
#
# Every route a token can reach has a CLASS, finer than the ticks, so a tick can
# be split later without reading a single route again. Core routes: the table
# core/token_classes.json, keyed by method and path template. A plugin's routes:
# `"class"` on the route in its plugin.json. A route with no class is refused to
# every token (a shipped one also fails tests/test_token_perms.py); a plugin
# that is not shipped and names none gets `read` for a GET and `plugin` for
# anything else.
#
# The check sits where both the token's record and the matched route are in
# hand: core/auth.require_login, and for plugin routes the dispatcher in
# core/routes/plugins.py. A signed-in browser is never asked.
#
# A key is held to its ticks in three places: at the routes (above), at the
# MCP door (every tool there has a class too), and in what it starts (her
# tools in its turn, `turn_cap` below). A persona key works at the MCP door
# only and carries ticks like any other.
import json
import logging
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

logger = logging.getLogger(__name__)

# ── The key a request came in with (v3 rung 4T-3) ──
# A key's record used to end with its request: the MCP door was handed a
# persona's NAME, and a turn of hers knew only whose key it was (core/acting).
# So nothing past the route could ask "which key started this, and what may it
# do". The id is kept here for the rest of the context, set at the proof
# (core/auth.require_login), and everything that carries a context on carries
# it: asyncio.to_thread, the chat inbox (an item runs in the context it was
# put from, so a `tell` that runs after its request has ended still has it),
# a Turn, an agent's thread and the report it sends back later.
# What does NOT carry a context on: the scheduler, a room's own loop, her
# cadence, an event task's worker. Each keeps the key's id with the work and
# puts it back when the work runs (as_caller). And `acting.spawn`,
# `acting.carry`: they carry the PERSON and nothing else on purpose, so a
# thread started that way which later starts a turn or runs a tool is handed
# the key by name (keep).
_caller = ContextVar('api_key_caller', default=None)


def arrive(record):
    """A request proved it holds this key (core/auth.require_login only)."""
    _caller.set(str(record.get('id') or '?') if isinstance(record, dict) else None)


def caller_id():
    """The id of the key that started what is running now, or None. No look
    at the store: for a place that only needs to tell callers apart."""
    return _caller.get()


@contextmanager
def as_caller(key_id):
    """A block run as what the key `key_id` started (None: as nobody's key).
    For a house loop that does a key's work one item at a time and has no
    request of its own: a room's seats answering a key's line, her cadence
    turn that reads what a key deposited."""
    token = _caller.set(str(key_id) if key_id else None)
    try:
        yield
    finally:
        _caller.reset(token)


def keep(fn):
    """`fn`, for another thread, run as what the key in force HERE started.
    For the hand-offs that carry only the person (acting.spawn, acting.carry)
    when what they start is more of that key's work: a device's turn after a
    button a key pressed, an agent's question, a take that lands as a turn.
    Without it that work ran with every tool (hunt, v3 rung 4)."""
    key = _caller.get()

    def run(*args, **kwargs):
        with as_caller(key):
            return fn(*args, **kwargs)
    run.__name__ = getattr(fn, '__name__', 'kept')
    return run


def _name(key):
    """A key's name as it is quoted to her: one line, no quote marks of its
    own (the person typed it; it must not break the line it sits in)."""
    name = ' '.join(str(key.get('name') or '').replace("'", '').replace('"', '').split())[:64]
    return f" '{name}'" if name else ''


def started_by():
    """The API key that started what is running now, or None when no key did
    (the person at a browser, the house's own work). Read from the store AT
    THE ASK: its ticks as they are now, and a key revoked since is answered
    {'gone': True} with no ticks, never None (None is the person). The secret
    is not in the answer."""
    key_id = _caller.get()
    if key_id is None:
        return None
    try:
        from core.api_tokens import api_tokens
        record = api_tokens.get(key_id)
    except Exception as e:
        logger.error(f"the key that started this could not be looked up ({type(e).__name__}): it holds nothing")
        record = None
    if not isinstance(record, dict):
        return {'id': key_id, 'name': '', 'persona': None, 'permissions': [], 'gone': True, DOOR_TICKS: True}
    # `permissions` here is what the key HOLDS (held() has already given a
    # persona key from before its first ticks); DOOR_TICKS says so, or held()
    # asked again about this answer would add them a second time to a persona
    # key the person has unticked.
    return {'id': key_id, 'name': record.get('name') or '', 'persona': record.get('persona') or None,
            'permissions': sorted(held(record)), 'gone': False, DOOR_TICKS: True}

# (id, the words on the page, one line under them). Order is the page's.
TICKS = (
    ('talk', 'Talk to her', "Send her a message, run or stop a turn, her voice and hearing, save or change a memory."),
    ('chats', 'Manage chats', "Create, rename, delete or clear a chat, and edit or import its history."),
    ('shape', 'Shape her', "A chat's settings, personas, prompts, toolsets, scheduled tasks, people's contact rights, "
                           "and Sapphire's own settings and her plugins'."),
    ('outside', 'Accounts and the outside world', "Accounts at outside services, mail and posts sent as her, "
                                                   "and reading your own mailbox and calendar."),
    ('machine', 'Devices and this machine', "Devices and what they do, long jobs, files, restart and shutdown, logs."),
    ('bulk', 'Backups and bulk data', "Make and download backups, export and import in bulk."),
    ('browser', 'Logged-in browser lane', "This key's browser opens this Sapphire's own web UI already signed in as you "
                                          "(with \"Log in to this Sapphire\" on in the Browser plugin). Whoever holds the key "
                                          "can then do everything you can in the web UI, whatever else is ticked or not."),
)
TICK_IDS = tuple(t[0] for t in TICKS)

# class -> the tick that carries it. `read` needs none.
CLASS_TICK = {
    'read': None,
    'chat': 'talk', 'memory': 'talk',
    'chats': 'chats',
    'shape': 'shape', 'config': 'shape',
    'accounts': 'outside', 'outbound': 'outside', 'personal': 'outside',
    'devices': 'machine', 'jobs': 'machine', 'files': 'machine', 'system': 'machine',
    'plugin': 'machine',                # a write route of a plugin that names no class
    'backup': 'bulk', 'data': 'bulk',
}
CLASSES = frozenset(CLASS_TICK)

# What a token with NO `permissions` field may do: it reads. Every token made
# before the page existed is one (they were all-or-nothing keys); the person
# ticks what each still needs, and is told so once (core/notify.py). Krem's
# ruling, 2026-12-06: closed for every existing token, opened per key.
ABSENT = ()

_routes = None


def _table():
    global _routes
    if _routes is None:
        try:
            data = json.loads((Path(__file__).parent / 'token_classes.json').read_text(encoding='utf-8'))
            _routes = {k: v for k, v in data['routes'].items() if v in CLASSES}
        except Exception as e:
            logger.error(f"the token class table could not be read, so a token reaches no core route: {e}")
            _routes = {}
    return _routes


def class_of(method, template):
    """The class of a core route, or None when it has none."""
    return _table().get(f"{str(method).upper()} {template}")


def plugin_class(method, declared):
    """The class of a plugin's route: what its manifest says, else `read` for a GET and `plugin` for a write."""
    if declared in CLASSES:
        return declared
    return 'read' if str(method).upper() == 'GET' else 'plugin'


# ── The cap: her tools in what a key started (v3 rung 4T-3c) ──
# A key that may only talk used to be able to have her do anything her tools
# can: "delete that chat and mail my boss" was a message like any other. Now
# what a key started runs with the tools the key's own ticks cover, read by
# each tool's class, and nothing else: in the list the model is given (a chat
# turn: chat_streaming's _filtered_enabled_tools; a task or an agent:
# ExecutionContext), and again where every tool call lands
# (function_manager._execute_function), which is the one place every lane
# shares: a tool that runs another tool, the MCP door's own calls.
# The person at their own screen is never capped, nor the house's own work.

def turn_cap():
    """The key whose ticks cap her tools in what is running now, or None when
    nothing is capped (no key started it). A persona key is a key like any
    other here (4T-3d)."""
    return started_by()


def tool_refusal(tool, missing, key):
    """Her words when a tool is refused to the key that started the turn."""
    words = missing[1] if missing and missing[0] else 'a permission no API key holds'
    name = _name(key)
    if key.get('gone'):
        return (f"'{tool}' cannot run: the API key that started this turn has been revoked since. "
                f"Say so in your answer; do not try another way.")
    return (f"'{tool}' cannot run in this turn. An API key{name} started it, and that key does not hold the "
            f"permission \"{words}\". Do not look for another way to do it: tell whoever asked that the key "
            f"needs that permission (Settings > System > API Keys).")


def cap_line():
    """One line for her, at the top of a capped turn (core/ghost_messages.py),
    or None: whose key started it and what it may use, so she does not promise
    what this turn cannot do."""
    key = turn_cap()
    if key is None:
        return None
    name = _name(key)
    if key.get('gone'):
        return f"API key: the key{name} that started this turn has been revoked. Only your reading tools are in your list."
    has = [words for tick, words, _ in TICKS if tick in key['permissions'] and tick != 'browser']
    return (f"API key: this turn was started by the API key{name}, not typed by the user. Its permissions: "
            + (', '.join(f'"{w}"' for w in has) if has else 'reading only')
            + ". A tool that needs another permission is not in your list this turn; if you are asked for one, "
              "say the key lacks that permission.")


def tool_class(declared, dynamic=False):
    """The class of one of HER tools: what its entry declares (`"class"` beside
    `"function"` in the module's TOOLS). One that declares none: `plugin`
    (tick: machine), as a plugin's unclassed write route; a tool that came
    from an outside MCP server at run time (`dynamic`): `outbound`, it runs
    over there. Every shipped tool declares one (tests/test_tool_classes.py)."""
    if declared in CLASSES:
        return declared
    return 'outbound' if dynamic else 'plugin'


# A PERSONA KEY from before the MCP door asked for ticks (4T-3d). Such a key
# was asked nothing there: ask, tell, the persona's voice and memory, every
# tool ticked for the door. It keeps what a persona key is FOR, `talk`, until
# the person sets its ticks (Krem, 2026-12-07: "default perms and let users
# tick more"). Read here, never written: the record is marked `door_ticks`
# when the person saves its ticks, or when a key is made by this version.
PERSONA_FIRST = ('talk',)
DOOR_TICKS = 'door_ticks'


def held(record):
    """The ticks a token record carries, as a set."""
    if not isinstance(record, dict):
        return set(ABSENT)
    perms = record.get('permissions')
    if perms is None:
        out = set(ABSENT)
    else:
        out = {p for p in perms if p in TICK_IDS} if isinstance(perms, (list, tuple, set)) else set()
    if record.get('persona') and not record.get(DOOR_TICKS):
        out |= set(PERSONA_FIRST)
    return out


def clean(perms):
    """A list of ticks as it is stored: known ids, in the page's order, each once."""
    want = set(perms or ()) if isinstance(perms, (list, tuple, set)) else set()
    return [t for t in TICK_IDS if t in want]


def lacks(record, cls):
    """The tick this token needs for a route of class `cls` and does not hold: its
    (id, words), or None when the token may. An unknown class is always lacking."""
    if cls == 'read':
        return None
    tick = CLASS_TICK.get(cls)
    if tick is None:
        return ('', 'a permission Sapphire does not know')
    if tick in held(record):
        return None
    return (tick, next(t[1] for t in TICKS if t[0] == tick))


def refusal(missing, what='This'):
    """The 403's words."""
    tick, words = missing
    if not tick:
        return f"{what} has no permission class, so no API key may use it."
    return (f"{what} needs the permission \"{words}\", which this API key does not have. "
            f"Tick it for the key in Settings > System > API Keys.")
