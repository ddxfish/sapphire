"""What ships, laid beneath a person's own (core/layers.py). v3 rung 3, step 3G.

Today nothing is laid for anyone: every shipped name is in the frozen list of
names that shipped before the layer existed. These tests ship a made-up LATER
item to see the layer work.
"""
import hashlib
import json
import threading
from pathlib import Path

import pytest

from core import layers

ROOT = Path(__file__).resolve().parent.parent
SHIPPED = {'personas': 'core/personas/personas.json', 'toolsets': 'core/toolsets/toolsets.json',
           'spice_sets': 'core/spice_sets/spice_sets.json'}
# Shipped AFTER the layer existed: these show beneath everyone's own. Add a name
# here in the release that ships it (and never to core/pre_layer.json).
LATER = {'personas': set(), 'toolsets': set(), 'spice_sets': set()}


def _names(rel):
    return {k for k in json.loads((ROOT / rel).read_text(encoding='utf-8')) if not k.startswith('_')}


def test_the_list_of_what_shipped_before_is_frozen():
    """It records a moment. A name added to it later would hide a new shipped
    item from everyone, for good."""
    assert hashlib.sha256((ROOT / 'core' / 'pre_layer.json').read_bytes()).hexdigest() == \
        '5c0afbba58e0336c09ad4863ca71950a6443d24c501fa8458aba472da4324665'


@pytest.mark.parametrize('kind', sorted(SHIPPED))
def test_every_shipped_name_is_an_old_one_or_a_listed_later_one(kind):
    assert _names(SHIPPED[kind]) - layers.pre(kind) == LATER[kind], \
        "a newly shipped item: list it in LATER in this test (it will show beneath everyone's own)"


@pytest.fixture
def hidden_file(tmp_path, monkeypatch):
    f = tmp_path / 'settings' / 'hidden_shipped.json'
    monkeypatch.setattr(layers, '_file', lambda: f)
    return f


def test_which_shipped_items_show_beneath(hidden_file, monkeypatch):
    monkeypatch.setattr(layers, '_pre', {'toolsets': frozenset({'default', 'work'})})
    shipped = {'default': {'functions': ['a']}, 'work': {'functions': ['b']}, 'later': {'functions': ['c']},
               'mine-too': {'functions': ['shipped']}, '_comment': 'x'}
    own = {'default': {'functions': ['mine']}, 'mine-too': {'functions': ['mine']}}
    shown = layers.beneath('toolsets', shipped, own)
    assert shown == {'later': {'functions': ['c']}}                 # not 'work': old and missing = deleted, as ever
    shown['later']['functions'].append('x')
    assert shipped['later'] == {'functions': ['c']}                 # a copy
    assert layers.hide('toolsets', ['later']) and layers.hidden('toolsets') == {'later'}
    assert layers.beneath('toolsets', shipped, own) == {}
    assert layers.hidden('spice_sets') == set()                     # one kind's deletions are not another's


def test_when_a_list_cannot_be_read_nothing_shows_by_itself(hidden_file, monkeypatch, tmp_path):
    shipped = {'later': {'functions': ['c']}}
    monkeypatch.setattr(layers, '_pre', {'toolsets': frozenset()})
    assert layers.beneath('toolsets', shipped, {}) == shipped
    hidden_file.parent.mkdir(parents=True)
    hidden_file.write_text('{ not json', encoding='utf-8')
    assert layers.beneath('toolsets', shipped, {}) == {}            # too little, never something they deleted
    hidden_file.unlink()
    monkeypatch.setattr(layers, '_pre', None)
    monkeypatch.setattr(layers, 'FROZEN', tmp_path / 'missing.json')
    assert layers.beneath('toolsets', shipped, {}) == {}


# ── the three managers ──

def _toolsets(tmp, shipped, own=None):
    from core.toolsets.toolset_manager import ToolsetManager
    m = ToolsetManager.__new__(ToolsetManager)
    m.BASE_DIR, m.USER_DIR = tmp / 'core', tmp / 'user'
    m._toolsets, m._lock, m._last_mtimes = {}, threading.Lock(), {}
    m._watcher_thread, m._watcher_running = None, False
    return _start(m, 'toolsets', 'toolsets.json', shipped, own)


def _spice(tmp, shipped, own=None):
    from core.spice_sets.spice_set_manager import SpiceSetManager
    m = SpiceSetManager.__new__(SpiceSetManager)
    m.BASE_DIR, m.USER_DIR = tmp / 'core', tmp / 'user'
    m._sets, m._lock, m._last_mtimes, m._active_name = {}, threading.Lock(), {}, 'default'
    m._watcher_thread, m._watcher_running, m.corrupt_error = None, False, None
    return _start(m, 'spice_sets', 'spice_sets.json', shipped, own)


def _personas(tmp, shipped, own=None):
    from core.personas.persona_manager import PersonaManager
    m = PersonaManager.__new__(PersonaManager)
    m.BASE_DIR, m.USER_DIR, m.PROJECT_ROOT = tmp / 'core', tmp / 'user', tmp
    m.USER_AVATARS, m.BUILTIN_AVATARS = tmp / 'user' / 'avatars', tmp / 'builtin'
    m._personas, m._scopes_stated, m._lock = {}, False, threading.Lock()
    return _start(m, 'personas', 'personas.json', shipped, own)


def _start(m, kind, name, shipped, own):
    m.BASE_DIR.mkdir(parents=True, exist_ok=True)
    m.USER_DIR.mkdir(parents=True, exist_ok=True)
    (m.BASE_DIR / name).write_text(json.dumps({'_comment': 'shipped', **shipped}), encoding='utf-8')
    if own is not None:
        (m.USER_DIR / name).write_text(json.dumps({'_comment': 'Yours', **own}, indent=2), encoding='utf-8')
    m._beneath = layers.Beneath(kind, m.BASE_DIR / name)
    m._load()
    return m


def _on_disk(m, name):
    return {k: v for k, v in json.loads((m.USER_DIR / name).read_text(encoding='utf-8')).items() if not k.startswith('_')}


KINDS = [
    # make, file, kind, an old shipped name, an item, the table, exists, names, delete, "change it"
    (_toolsets, 'toolsets.json', 'toolsets', 'work', {'functions': ['web_search']}, '_toolsets',
     lambda m, n: m.toolset_exists(n), lambda m: set(m.get_toolset_names()), lambda m, n: m.delete_toolset(n),
     lambda m, n: m.set_emoji(n, '*')),
    (_spice, 'spice_sets.json', 'spice_sets', 'companion', {'categories': ['tone']}, '_sets',
     lambda m, n: m.set_exists(n), lambda m: set(m.get_set_names()), lambda m, n: m.delete_set(n),
     lambda m, n: m.set_emoji(n, '*')),
    (_personas, 'personas.json', 'personas', 'ada', {'tagline': 't', 'settings': {'prompt': 'default'}}, '_personas',
     lambda m, n: m.exists(n), lambda m: set(m.get_names()), lambda m, n: m.delete(n),
     lambda m, n: m.update(n, {'tagline': 'changed'})),
]


@pytest.fixture(params=KINDS, ids=[k[2] for k in KINDS])
def kind(request, tmp_path, hidden_file, monkeypatch):
    make, file, name, old, item, table, exists, names, delete, change = request.param
    monkeypatch.setattr(layers, '_pre', {name: frozenset({old, 'kept'})})
    try:        # a persona delete tidies who named it: not this test's subject
        from core import referrers
        monkeypatch.setattr(referrers, 'persona_deleted', lambda *a, **k: None)
    except Exception:
        pass
    return dict(make=lambda shipped, own=None: make(tmp_path, shipped, own), file=file, name=name, old=old, item=item,
                table=table, exists=exists, names=names, delete=delete, change=change)


def test_a_later_shipped_item_shows_and_is_not_written_into_their_file(kind):
    k = kind
    own = {'kept': dict(k['item']), 'mine': dict(k['item'])}
    m = k['make']({k['old']: dict(k['item']), 'kept': dict(k['item']), 'later': dict(k['item'])}, own)
    before = (m.USER_DIR / k['file']).read_bytes()
    assert k['names'](m) == {'kept', 'mine', 'later'}              # 'later' shows; the old missing one stays missing
    assert k['exists'](m, 'later') and not k['exists'](m, k['old'])
    assert (m.USER_DIR / k['file']).read_bytes() == before         # loading wrote nothing
    assert k['change'](m, 'mine')                                  # a save of something else
    assert set(_on_disk(m, k['file'])) == {'kept', 'mine'}         # ...still only their own on disk


def test_changing_a_laid_item_makes_it_theirs(kind):
    k = kind
    m = k['make']({'kept': dict(k['item']), 'later': dict(k['item'])}, {'kept': dict(k['item'])})
    assert k['change'](m, 'later')
    assert set(_on_disk(m, k['file'])) == {'kept', 'later'}
    m._load()                                                      # and it is still theirs after a reload
    assert k['names'](m) == {'kept', 'later'} and m._beneath.laid == {}


def test_deleting_a_laid_item_keeps_it_gone(kind, hidden_file):
    k = kind
    m = k['make']({'kept': dict(k['item']), 'later': dict(k['item'])}, {'kept': dict(k['item'])})
    assert k['delete'](m, 'later')
    assert k['names'](m) == {'kept'}
    assert json.loads(hidden_file.read_text(encoding='utf-8')) == {k['name']: ['later']}
    assert set(_on_disk(m, k['file'])) == {'kept'}
    m._load()
    assert k['names'](m) == {'kept'}, "it came back at the next load"


def test_a_reload_lays_it_again_and_remembers_nothing_as_deleted(kind, hidden_file):
    k = kind
    m = k['make']({'kept': dict(k['item']), 'later': dict(k['item'])}, {'kept': dict(k['item'])})
    for _ in range(3):
        m._load()
        m._save_to_user()
    assert k['names'](m) == {'kept', 'later'} and set(_on_disk(m, k['file'])) == {'kept'}
    assert not hidden_file.exists()


def test_their_own_item_wins_over_a_shipped_one_of_the_same_name(kind):
    k = kind
    theirs = dict(k['item'], emoji='mine')
    m = k['make']({'later': dict(k['item'])}, {'later': theirs})
    assert getattr(m, k['table'])['later'] == theirs and m._beneath.laid == {}


@pytest.mark.parametrize('rel,make,file', [(SHIPPED['toolsets'], _toolsets, 'toolsets.json'),
                                             (SHIPPED['spice_sets'], _spice, 'spice_sets.json'),
                                             (SHIPPED['personas'], _personas, 'personas.json')])
def test_with_what_really_ships_today_nothing_is_laid(rel, make, file, tmp_path, hidden_file):
    """An old install that deleted some shipped items, on today's shipped
    files: it sees exactly its own file, as before this step."""
    shipped = {k: v for k, v in json.loads((ROOT / rel).read_text(encoding='utf-8')).items() if not k.startswith('_')}
    keep = sorted(shipped)[::2]
    if file == 'toolsets.json':
        keep = sorted(set(keep) | {'default', 'limited_web'})     # the two the loader puts back at every boot, as ever
    own = {n: shipped[n] for n in keep}
    m = make(tmp_path, shipped, own)
    table = {'toolsets.json': '_toolsets', 'spice_sets.json': '_sets', 'personas.json': '_personas'}[file]
    assert set(getattr(m, table)) == set(own) and m._beneath.laid == {}
