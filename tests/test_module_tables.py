"""Every table the process keeps in memory, and whose it is.

One person per install meant nobody had to ask. With several, a table keyed by
a chat's name, a scope, an account or a timer's name is where Alice's `default`
meets Bob's: the "key nobody widened" (tmp/v3/V3.md, risk 4). It grows with
every feature, so it is held by a rule and not by a hunt: each table found in
core and the shipped plugins has a line in tests/module_tables.json saying
whose it is. A new table fails this test until it has one.

  PERSON   a person's: keyed by a name a second person could also use, or one
           person's state with no key at all. Must be keyed by person before
           there are two (rung 4, table by table, each with a two-person proof).
  STORE    belongs on a store object (palace, library, vault, history): it
           moves there with the store (rung 3).
  RANDOM   keyed by a random id; the entry says whose it is, and whoever looks
           one up must check.
  HOUSE    the install's: devices, drivers, ports, plugin registries, models.
  PURE     a constant, or a cache of something computed from its key alone.
  UNSORTED not read yet. The number of these only goes down.

What the census sees: a module-level name bound to an EMPTY container, a
`system._x = ...` (state hung on the app object), and the empty containers the
one-per-process classes make in __init__. Since 2026-12-05 (rung 4 recon: the
librarian's `_state`, the open pass and the import's run state were invisible)
it also sees a module-level name that a function rebinds with `global` (the
scalars: "the job in progress", "the last word", a handle, a flag), and a
private lower-case name bound to a NON-empty dict, list or set (`_state =
{'running': False, ...}`). 178 names came in that day, each read by a scout.
What it still does not see: an object made once at import and changed through
its methods (`_stop = threading.Event()`, `_state = SomeClass()`).
"""
import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / 'tests' / 'module_tables.json'
CLASSES = ('PERSON', 'STORE', 'RANDOM', 'HOUSE', 'PURE', 'UNSORTED')
UNSORTED_AT_MOST = 0                # 2026-12-04: all 163 read (by a scout, each note says so). It never goes up.

MAKERS = {'dict', 'set', 'list', 'defaultdict', 'OrderedDict', 'Counter', 'deque',
          'WeakValueDictionary', 'WeakKeyDictionary', 'WeakSet'}
# One object of each for the whole process: what they hold is process-wide state.
SINGLETONS = {'LLMChat', 'ChatSessionManager', 'FunctionManager', 'AgentManager', 'ContinuityScheduler',
              'EventBus', 'HookRunner', 'PluginLoader', 'PromptManager', 'PersonaManager', 'SpiceSetManager',
              'ToolsetManager', 'SettingsManager', 'ApiTokensManager', 'ConversationManager', 'VoiceChatSystem',
              '_Hub', 'ProviderRegistry', 'BaseProviderRegistry', '_VoiceRegistry'}


def _empty_container(v):
    if isinstance(v, (ast.Dict, ast.List, ast.Set)):
        return not (v.keys if isinstance(v, ast.Dict) else v.elts)
    if isinstance(v, ast.Call):
        f = v.func
        return (f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')) in MAKERS
    return False


def _names(t):
    if isinstance(t, ast.Name):
        return [t.id]
    if isinstance(t, (ast.Tuple, ast.List)):
        return [n for e in t.elts for n in _names(e)]
    return []


def tables_in(source, rel='x.py'):
    """The tables one file keeps: {'<rel>::<name>'}."""
    found = set()
    tree = ast.parse(source)
    for node in tree.body:
        targets, value = [], None
        if isinstance(node, ast.Assign):
            targets, value = [n for t in node.targets for n in _names(t)], node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = _names(node.target), node.value
        if value is not None and _empty_container(value):
            found |= {f"{rel}::{n}" for n in targets if n != '__all__'}
        elif isinstance(value, (ast.Dict, ast.List, ast.Set)):      # not empty: state by its name, a constant is UPPER
            found |= {f"{rel}::{n}" for n in targets if n.startswith('_') and not n.startswith('__') and n == n.lower()}
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):                # a function rebinds it: module state, whatever it holds
            found |= {f"{rel}::{n}" for n in node.names}
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            for t in (node.targets if isinstance(node, ast.Assign) else [node.target]):
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'system' \
                        and t.attr.startswith('_'):
                    found.add(f"{rel}::system.{t.attr}")
        if isinstance(node, ast.ClassDef) and node.name in SINGLETONS:
            for fn in node.body:
                if isinstance(fn, ast.FunctionDef) and fn.name == '__init__':
                    for inner in ast.walk(fn):
                        if isinstance(inner, (ast.Assign, ast.AnnAssign)) and getattr(inner, 'value', None) is not None \
                                and _empty_container(inner.value):
                            for t in (inner.targets if isinstance(inner, ast.Assign) else [inner.target]):
                                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == 'self':
                                    found.add(f"{rel}::{node.name}.{t.attr}")
    return found


def census():
    found = set()
    files = [ROOT / 'sapphire.py', ROOT / 'main.py'] + sorted((ROOT / 'core').rglob('*.py')) + sorted((ROOT / 'functions').rglob('*.py'))
    for py in files:
        rel = py.relative_to(ROOT).as_posix()
        if '/tests/' in rel:
            continue
        try:
            found |= tables_in(py.read_text(encoding='utf-8'), rel)
        except SyntaxError:
            continue
    return found


def _ledger():
    return json.loads(LEDGER.read_text(encoding='utf-8'))


def test_every_table_in_memory_says_whose_it_is():
    found, listed = census(), set(_ledger()['tables'])
    new = sorted(found - listed)
    assert not new, ("a new in-memory table: add it to tests/module_tables.json with its class "
                     f"(PERSON, STORE, RANDOM, HOUSE or PURE; not UNSORTED) and what keys it: {new}")
    gone = sorted(listed - found)
    assert not gone, f"no longer in the code, take it out of tests/module_tables.json: {gone}"


def test_the_list_is_well_formed_and_the_unread_ones_only_shrink():
    tables = _ledger()['tables']
    words = {k: v.split(None, 1) for k, v in tables.items()}
    bad = sorted(k for k, w in words.items() if not w or w[0] not in CLASSES)
    assert not bad, bad
    # a person's table, a store's and a random-id one each say what keys them or where they go
    bare = sorted(k for k, w in words.items() if w[0] in ('PERSON', 'STORE', 'RANDOM') and len(w) < 2)
    assert not bare, f"say what keys it: {bare}"
    unsorted = sum(1 for w in words.values() if w[0] == 'UNSORTED')
    assert unsorted <= UNSORTED_AT_MOST, f"{unsorted} unread tables, the limit is {UNSORTED_AT_MOST}: read the new one"
    assert unsorted >= UNSORTED_AT_MOST - 10, (f"{unsorted} unread now: lower UNSORTED_AT_MOST from {UNSORTED_AT_MOST} "
                                                "so the count cannot creep back up")


@pytest.mark.parametrize('source,expect', [
    ("_streams = {}\n", {'x.py::_streams'}),
    ("_seen: set = set()\n", {'x.py::_seen'}),
    ("from collections import defaultdict\n_by_chat = defaultdict(list)\n", {'x.py::_by_chat'}),
    ("import collections\n_q = collections.deque(maxlen=50)\n", {'x.py::_q'}),
    ("_a, _b = {}, []\n", set()),                    # each side is not ONE empty container: rare, and read by eye
    ("_a = _b = {}\n", {'x.py::_a', 'x.py::_b'}),
    ("def start(system):\n    system._live_calls = {}\n", {'x.py::system._live_calls'}),
    ("class LLMChat:\n    def __init__(self):\n        self._by_chat = {}\n        self.n = 0\n", {'x.py::LLMChat._by_chat'}),
    ("class Row:\n    def __init__(self):\n        self.parts = []\n", set()),       # one per row, not one per process
    ("NAMES = {'a': 1}\nLIMIT = 5\n__all__ = []\ndef f():\n    local = {}\n", set()),
    # a scalar a function rebinds, and a private dict that is not empty
    ("_job = None\ndef start():\n    global _job\n    _job = object()\n", {'x.py::_job'}),
    ("_last = 0.0\n_port = 8000\ndef f():\n    global _last\n    _last = 1.0\n", {'x.py::_last'}),
    ("_state = {'running': False, 'chat': None}\n", {'x.py::_state'}),
    ("_DEFAULTS = {'a': 1}\nstate = {'a': 1}\n__slots__ = ['a']\n", set()),
])
def test_the_census_sees_a_table_however_it_is_made(source, expect):
    assert tables_in(source) == expect
