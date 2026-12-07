"""Every event the server publishes, and whose it is.

The bus used to stamp nothing: an event went to every open tab of every login.
With two people, Alice's typing dots, her message_added and her task's spoken
reply would reach Bob's tab. Rung 4-7 puts an owner on each event
(core/event_bus.py: the NAME says whether it is the house's or a person's, and
a person's is whoever acts where it is published, or the owner the site names)
and filters at the SSE door. That needs a list of every event name with a
class, and a rule that keeps the list whole, because an event nobody classed
is one the filter either leaks or loses. tests/event_table.json is the list,
a new event name fails this test until it has a line, and the bus's own set
of house names is held to it (test_the_house_names_on_the_bus_are_the_ledgers).

  PERSON  one person's. The words after say where the owner is read from:
          `chat:<key>` (the payload names a chat under that key), `id:<what>`
          (a task, agent, account or ticket in the payload has an owner),
          `store` (the store that publishes knows whose it is), `acting` (the
          turn or thread in progress).
  LAYER   a person's, unless it is about the shared layer (a prompt, toolset
          or spice everyone has).
  KEYED   settings_changed: decided by where the setting key lives.
  HOUSE   the machine's: its speakers, its mic, the screens everyone sees.
  SYSTEM  the install's plumbing: plugins loading, re-embedding, health.
  MIXED   one name used for unrelated things. It is split before it is owned.
  WIRE    made by the stream itself for the tab that connects; never published.
  DEAD    a constant in `Events` that nothing publishes.

The classes were first sorted by a recon scout on 2026-12-05 from the publish
sites. The step that computes an owner (R4-7) reads each line against its
sites again before it trusts it.

What the scan sees: a call to a function named `publish` whose first argument
is `Events.X`, a string, or a module-level string constant; and calls to a
local wrapper that hands its own parameter to `publish`. Any other first
argument is an "indirect" site: it is listed by file and function, with the
names it sends written by hand, and a new one fails until it is listed. The
scan covers core, functions and the shipped plugins. A plugin under user/ is
not read here.
"""
import ast
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
LEDGER = ROOT / 'tests' / 'event_table.json'
CLASSES = ('PERSON', 'LAYER', 'KEYED', 'HOUSE', 'SYSTEM', 'MIXED', 'WIRE', 'DEAD')
HOW = ('chat:', 'id:', 'store', 'acting')
NOT_THE_BUS = 'not the bus'


def _events_constants():
    tree = ast.parse((ROOT / 'core' / 'event_bus.py').read_text(encoding='utf-8'))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'Events')
    return {t.id: n.value.value for n in cls.body if isinstance(n, ast.Assign)
            for t in n.targets if isinstance(t, ast.Name) and isinstance(n.value, ast.Constant)}


def _called(node):
    f = node.func
    return f.attr if isinstance(f, ast.Attribute) else getattr(f, 'id', '')


def sites_in(source, rel='x.py', constants=None):
    """(named, indirect) for one file: named = {event name}, indirect = {'<rel>::<function>'}."""
    constants = constants if constants is not None else _events_constants()
    tree = ast.parse(source)
    strings = {t.id: n.value.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
               and isinstance(n.value.value, str) for t in n.targets if isinstance(t, ast.Name)}

    def name_of(arg):
        if isinstance(arg, ast.Attribute) and isinstance(arg.value, ast.Name) and arg.value.id == 'Events':
            return constants.get(arg.attr)
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            return arg.value
        if isinstance(arg, ast.Name):
            return strings.get(arg.id)
        return None

    # where each call sits, and which functions only pass their own parameter on
    owner = {}

    def walk(node, path):
        for child in ast.iter_child_nodes(node):
            inner = path
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner = path + [child.name]
            if isinstance(child, ast.Call):
                owner[child] = path
            walk(child, inner)
    walk(tree, [])
    own_publish = any(isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == 'publish' for n in tree.body)
    functions = {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
    wrappers = set()
    for call, path in owner.items():
        if _called(call) == 'publish' and call.args and isinstance(call.args[0], ast.Name) and path:
            fn = functions.get(path[-1])
            if fn and call.args[0].id in {a.arg for a in fn.args.args} and fn.name != 'publish' \
                    and not (own_publish and isinstance(call.func, ast.Name)):
                wrappers.add(fn.name)

    def to_wrapper(call):               # `_send(...)` or `self._send(...)`: not `requests.post(...)`
        f = call.func
        local = isinstance(f, ast.Name) or (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name)
                                            and f.value.id in ('self', 'cls'))
        return local and _called(call) in wrappers

    named, indirect = set(), set()
    for call, path in owner.items():
        what = _called(call)
        if what != 'publish' and not to_wrapper(call):
            continue
        if what == 'publish' and own_publish and isinstance(call.func, ast.Name):
            continue        # this file's own `publish` (the social plugin posts to a network), not the bus
        if not call.args:
            continue
        if what == 'publish' and path and path[-1] in wrappers and isinstance(call.args[0], ast.Name):
            continue                                    # the wrapper's own hand-on: its callers are the sites
        name = name_of(call.args[0])
        if name:
            named.add(name)
        else:
            indirect.add(f"{rel}::{'.'.join(path) or '<module>'}")
    return named, indirect


def census():
    constants = _events_constants()
    named, indirect = set(), set()
    files = [ROOT / 'sapphire.py', ROOT / 'main.py'] + [p for d in ('core', 'functions', 'interfaces')
                                                         for p in sorted((ROOT / d).rglob('*.py'))]
    for py in files:
        rel = py.relative_to(ROOT).as_posix()
        if '/tests/' in rel or rel == 'core/event_bus.py' or not py.exists():
            continue
        try:
            n, i = sites_in(py.read_text(encoding='utf-8'), rel, constants)
        except SyntaxError:
            continue
        named |= n
        indirect |= i
    return named, indirect


def _ledger():
    return json.loads(LEDGER.read_text(encoding='utf-8'))


def _by_hand(ledger):
    """The names the indirect sites send, as the ledger says."""
    return {n for v in ledger['indirect'].values() if not v.startswith(NOT_THE_BUS) for n in v.split()}


def test_every_event_published_has_a_class():
    ledger = _ledger()
    named, _ = census()
    sent = named | _by_hand(ledger)
    new = sorted(sent - set(ledger['events']))
    assert not new, ("a new event name: add it to tests/event_table.json with its class and, for a person's, "
                     f"where the owner is read from: {new}")
    listed = {k for k, v in ledger['events'].items() if v.split()[0] not in ('DEAD', 'WIRE')}
    gone = sorted(listed - sent)
    assert not gone, f"nothing publishes these now: take them out of tests/event_table.json, or class them DEAD: {gone}"


def test_every_site_that_hides_its_event_name_is_listed():
    ledger = _ledger()
    _, indirect = census()
    new = sorted(indirect - set(ledger['indirect']))
    assert not new, ("a publish call whose event name the scan cannot read: list it under 'indirect' in "
                     f"tests/event_table.json with the names it sends (or '{NOT_THE_BUS}: why'): {new}")
    gone = sorted(set(ledger['indirect']) - indirect)
    assert not gone, f"no longer in the code: {gone}"


def test_every_constant_is_on_the_list_and_a_dead_one_is_really_dead():
    ledger = _ledger()
    constants = set(_events_constants().values())
    missing = sorted(constants - set(ledger['events']))
    assert not missing, f"a constant in Events with no line: {missing}"
    named, _ = census()
    sent = named | _by_hand(ledger)
    quiet = {k for k, v in ledger['events'].items() if v.split()[0] in ('DEAD', 'WIRE')}
    woke = sorted(quiet & sent)
    assert not woke, f"classed DEAD or WIRE but published: give it a real class: {woke}"
    assert quiet <= constants, f"DEAD and WIRE are for constants in Events: {sorted(quiet - constants)}"


def test_the_list_is_well_formed():
    events = _ledger()['events']
    words = {k: v.split(None, 2) for k, v in events.items()}
    bad = sorted(k for k, w in words.items() if not w or w[0] not in CLASSES)
    assert not bad, bad
    vague = sorted(k for k, w in words.items() if w[0] == 'PERSON' and (len(w) < 2 or not w[1].startswith(HOW)))
    assert not vague, f"a person's event says where its owner is read from ({', '.join(HOW)}): {vague}"
    unsplit = sorted(k for k, w in words.items() if w[0] == 'MIXED' and len(w) < 2)
    assert not unsplit, f"say what the mixed name is used for: {unsplit}"


@pytest.mark.parametrize('source,named,indirect', [
    ("publish(Events.MESSAGE_ADDED, {})\n", {'message_added'}, set()),
    ("event_bus.publish('room_state', {})\n", {'room_state'}, set()),
    ("EVENT = 'my.job'\ndef f():\n    publish(EVENT, {})\n", {'my.job'}, set()),
    ("def f(kind):\n    bus.publish(MAP[kind], {})\n", set(), {'x.py::f'}),
    ("class A:\n    def go(self):\n        publish(self.name)\n", set(), {'x.py::A.go'}),
    # a wrapper hands its own parameter on: its callers are the sites, and it is not one
    ("def _send(event, data):\n    publish(event, data)\ndef a():\n    _send(Events.NOTIFICATION, {})\n"
     "def b(x):\n    _send(x, {})\n", {'notification'}, {'x.py::b'}),
    ("publish()\nrepublish('x')\n", set(), set()),
    # a file with a `publish` of its own: a bare call is that one; another module's is still asked about
    ("def publish(conn, text):\n    pass\ndef post(conn):\n    publish(conn, 'hi')\n    requests.post(conn)\n"
     "def up(images):\n    for raw in images:\n        drop.publish(raw)\n", set(), {'x.py::up'}),
])
def test_the_scan_reads_what_it_says_it_reads(source, named, indirect):
    assert sites_in(source, 'x.py', {'MESSAGE_ADDED': 'message_added', 'NOTIFICATION': 'notification'}) == (named, indirect)


def test_the_house_names_on_the_bus_are_the_ledgers():
    """core/event_bus.EVERYONE_EVENTS decides who gets an event by its name.
    It is this ledger's HOUSE, SYSTEM and LAYER lines, and settings_changed
    (KEYED: every key is the house's until a person has settings of their
    own). A name moved from one class to another moves there too."""
    from core.event_bus import EVERYONE_EVENTS
    events = _ledger()['events']
    house = {k for k, v in events.items() if v.split()[0] in ('HOUSE', 'SYSTEM', 'LAYER')} | {'settings_changed'}
    assert sorted(EVERYONE_EVENTS - house) == [], "on the bus as everyone's, not in the ledger as the house's"
    assert sorted(house - EVERYONE_EVENTS) == [], "the ledger says the house's, the bus stamps a person"
    persons = {k for k, v in events.items() if v.split()[0] in ('PERSON', 'MIXED')}
    assert not persons & EVERYONE_EVENTS
