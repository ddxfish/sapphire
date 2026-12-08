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
#   browser   Logged-in browser lane       (a persona key's browser signed in to this Sapphire: arrives with the MCP step)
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
# NOTHING ENFORCES A TOOL'S CLASS YET: the cap on a key's turn and the MCP
# door's per-tool check are the next steps.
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
# NOT here yet (4T-3, in steps): what a key may do at the MCP door, and a cap on
# her tools inside a token's own chat turn. A token that may `talk` can still
# ask her to do what that chat's tools allow. The first step is below: the key
# that started something can be asked for (`started_by`).
import json
import logging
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
# What it does NOT follow: a scheduled task made in such a turn (it runs from
# the scheduler, days later), a room's own loop.
_caller = ContextVar('api_key_caller', default=None)


def arrive(record):
    """A request proved it holds this key (core/auth.require_login only)."""
    _caller.set(str(record.get('id') or '?') if isinstance(record, dict) else None)


def caller_id():
    """The id of the key that started what is running now, or None. No look
    at the store: for a place that only needs to tell callers apart."""
    return _caller.get()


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
        return {'id': key_id, 'name': '', 'persona': None, 'permissions': [], 'gone': True}
    return {'id': key_id, 'name': record.get('name') or '', 'persona': record.get('persona') or None,
            'permissions': sorted(held(record)), 'gone': False}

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
    ('browser', 'Logged-in browser lane', "A persona key's own browser signed in to this Sapphire as you. Not in use yet."),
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


def tool_class(declared, dynamic=False):
    """The class of one of HER tools: what its entry declares (`"class"` beside
    `"function"` in the module's TOOLS). One that declares none: `plugin`
    (tick: machine), as a plugin's unclassed write route; a tool that came
    from an outside MCP server at run time (`dynamic`): `outbound`, it runs
    over there. Every shipped tool declares one (tests/test_tool_classes.py)."""
    if declared in CLASSES:
        return declared
    return 'outbound' if dynamic else 'plugin'


def held(record):
    """The ticks a token record carries, as a set."""
    perms = record.get('permissions') if isinstance(record, dict) else None
    if perms is None:
        return set(ABSENT)
    return {p for p in perms if p in TICK_IDS} if isinstance(perms, (list, tuple, set)) else set()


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
