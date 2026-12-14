"""Toolsets out of step with the memory engine, and the notification center's
reusable Repair button that fixes them (2026-11-06: a tester switched to the
Mind Palace and lost save/search/delete_knowledge with nothing in their place).
core/toolsets/engine_drift.py, core/notify.py register_repair/repair."""
import inspect
import json
import threading
from pathlib import Path

import pytest

from core.toolsets import engine_drift as ed
from core.toolsets.toolset_manager import ToolsetManager

# main's shipped personality (2026-09), the shape an upgrader carries
MAIN_PERSONALITY = ['prompt_view', 'get_time', 'save_memory', 'search_memory', 'get_recent_memories',
                    'list_entities', 'delete_memory', 'read_self', 'update_self',
                    'save_knowledge', 'search_knowledge', 'delete_knowledge', 'create_goal']


@pytest.fixture
def n(tmp_path, monkeypatch):
    import core.event_bus as eb
    from core import notify
    monkeypatch.setattr(eb, '_bus', eb.EventBus())
    monkeypatch.setattr(notify, 'STORE', tmp_path / 'notifications.json')
    for k, v in (('_rows', {}), ('_once', []), ('_last_tick', {}), ('_repairs', {}), ('_repairing', set())):
        monkeypatch.setattr(notify, k, v)
    monkeypatch.setattr(notify, '_loaded', False)
    monkeypatch.setattr(notify, '_boot_results', lambda: None)
    return notify


# ── the plan ────────────────────────────────────────────────────────────────

def test_palace_swaps_the_classic_tools_everywhere_and_adds_only_to_builtins():
    p = ed.plan({'personality': {'functions': list(MAIN_PERSONALITY)},
                 'mine': {'functions': ['web_search', 'search_knowledge']},
                 'clean': {'functions': ['web_search']}}, 'mindpalace')
    assert set(p) == {'personality', 'mine'}                       # a clean custom toolset is left out
    assert set(p['personality']['swap']) == {'save_knowledge', 'search_knowledge', 'delete_knowledge'}
    assert 'library' in p['personality']['add'] or 'library' in p['personality']['swap']['search_knowledge']
    assert p['mine']['add'] == []                                   # custom: swaps only
    out = ed.apply(MAIN_PERSONALITY, p['personality'])
    assert not {'save_knowledge', 'search_knowledge', 'delete_knowledge'} & set(out)
    assert {'library', 'read_document'} <= set(out) and len(out) == len(set(out))
    assert out[:2] == ['prompt_view', 'get_time']                   # order kept
    assert ed.plan({'personality': {'functions': out}}, 'mindpalace') == {}   # repaired = in step


def test_no_engine_no_plan():
    assert ed.plan({'personality': {'functions': list(MAIN_PERSONALITY)}}, 'none') == {}


# The classic engine's own tool names, the day it left core (v3 rung 3I). Its
# code is no longer here to read them from.
CLASSIC_ONLY = {'save_knowledge', 'search_knowledge', 'delete_knowledge', 'save_person'}


def test_the_tables_name_real_tools():
    palace = ed.tools_of('mindpalace')
    assert palace
    assert set(ed.SWAPS['mindpalace']) == CLASSIC_ONLY
    for old, new in ed.SWAPS['mindpalace'].items():
        assert old not in palace and set(new) <= palace


def test_the_repair_goes_one_way_only():
    """Toward Mind Palace. The classic engine left core: an install that runs a
    copy of it gets no row, no Repair, and no names written into its toolsets."""
    assert set(ed.SWAPS) == {'mindpalace'}
    lw = ['web_search', 'save_memory', 'update_memory', 'library', 'read_document', 'read_self']
    assert ed.plan({'personality': {'functions': list(lw)}, 'default': {'functions': list(lw)}}, 'memory') == {}


# ── the manager applies it ──────────────────────────────────────────────────

def _mgr(tmp_path, data):
    (tmp_path / "toolsets.json").write_text(json.dumps(data), encoding="utf-8")
    tm = ToolsetManager.__new__(ToolsetManager)
    tm.BASE_DIR = Path(inspect.getfile(ToolsetManager)).parent
    tm.USER_DIR = tmp_path
    tm._toolsets, tm._lock, tm._last_mtimes = {}, threading.Lock(), {}
    tm._watcher_thread, tm._watcher_running = None, False
    tm._load()
    return tm


def test_repair_writes_once_and_keeps_the_ledger(tmp_path):
    tm = _mgr(tmp_path, {'_migrations': ['help_docs_2026_11'],
                         'personality': {'functions': list(MAIN_PERSONALITY), 'emoji': 'x'}})
    assert tm.repair_engine_drift('mindpalace') == ['personality']
    disk = json.loads((tmp_path / "toolsets.json").read_text(encoding="utf-8"))
    assert 'save_knowledge' not in disk['personality']['functions']
    assert disk['personality']['emoji'] == 'x' and 'help_docs_2026_11' in disk['_migrations']
    assert tm.repair_engine_drift('mindpalace') == []


def test_an_early_migration_save_keeps_the_once_add_ledger(tmp_path):
    """Two scouts, 2026-11-06: the seed/rename saves ran before _migrations
    was read, dropped it from the file, and the once-adds re-ran next boot."""
    _mgr(tmp_path, {'_migrations': ['help_docs_2026_11'],
                    'personality': {'functions': ['view_prompt']}})       # rename + 'default' seed both save
    disk = json.loads((tmp_path / "toolsets.json").read_text(encoding="utf-8"))
    assert disk['_migrations'][0] == 'help_docs_2026_11'                  # kept; later one-time keys follow it
    assert disk['_migrations'].count('help_docs_2026_11') == 1
    assert 'search_help_docs' not in disk['personality']['functions']    # not re-added


# ── the reusable Repair button ──────────────────────────────────────────────

def test_a_row_wears_a_repair_and_the_button_runs_it(n):
    calls = []
    n.register_repair('fix-it', lambda: calls.append(1) or 'Fixed the thing.')
    rid = n.notify('Something is off', 'warning', 'details', key='k', action='fix-it')
    assert n.get(rid)['action'] == {'repair': 'fix-it', 'label': 'Repair'}
    ok, words = n.repair(rid)
    row = n.get(rid)
    assert ok and words == 'Fixed the thing.' and calls == [1]
    assert row['level'] == 'success' and row['state'] == 'done' and row['action'] is None
    with pytest.raises(LookupError):                                  # the button is spent
        n.repair(rid)


def test_a_failed_repair_says_why_and_keeps_the_button(n):
    def boom():
        raise RuntimeError('disk full')
    n.register_repair('fix-it', boom)
    rid = n.notify('Something is off', 'warning', action={'repair': 'fix-it', 'label': 'Fix'})
    ok, words = n.repair(rid)
    row = n.get(rid)
    assert not ok and words == 'disk full'
    assert row['level'] == 'error' and 'disk full' in row['body'] and row['action']['label'] == 'Fix'


def test_unknown_or_running_repairs_refuse(n):
    rid = n.notify('Off', 'warning', action='nobody')
    with pytest.raises(LookupError):
        n.repair(rid)
    n.register_repair('slow', lambda: 'ok')
    rid2 = n.notify('Off', 'warning', action='slow')
    n._repairing.add('slow')
    with pytest.raises(RuntimeError):
        n.repair(rid2)


def test_check_posts_and_clears_the_drift_row(n, monkeypatch):
    from core.toolsets import toolset_manager
    state = {'personality': {'functions': list(MAIN_PERSONALITY)}}
    monkeypatch.setattr(toolset_manager, 'get_all_toolsets', lambda: state)
    monkeypatch.setattr(ed, '_engine', lambda: 'mindpalace')
    rid = ed.check()
    row = n.get(rid)
    assert row['action']['repair'] == ed.REPAIR and 'old memory tools' in row['body'] and len(row['body']) < 200
    state['personality']['functions'] = ['save_memory']
    monkeypatch.setattr(ed, '_adds', lambda engine: {})
    assert ed.check() is None and n.get(rid) is None


def test_import_settle_runs_the_repairs_work_and_clears_the_row(n, monkeypatch, tmp_path):
    """The Mind Palace import ends with settle(): the Repair button's own work."""
    from core.toolsets import toolset_manager
    state = {'personality': {'functions': list(MAIN_PERSONALITY)}}
    monkeypatch.setattr(toolset_manager, 'get_all_toolsets', lambda: state)
    monkeypatch.setattr(ed, '_engine', lambda: 'mindpalace')
    rid = ed.check()
    assert n.get(rid) is not None
    ran = []

    def fake_repair():
        ran.append(1)
        state['personality']['functions'] = ed.apply(
            state['personality']['functions'], ed.plan(state, 'mindpalace')['personality'])
        return '1 toolset now match Mind Palace.'
    monkeypatch.setattr(ed, 'repair', fake_repair)
    assert ed.settle() == '1 toolset now match Mind Palace.' and ran == [1]
    assert n.get(rid) is None                                       # in step: the row is gone
    assert ed.settle() is None and ran == [1]                       # nothing to do: no second run


def test_tests_never_see_a_running_engine():
    assert ed._engine() is None and ed.settle() is None


# ─── The hunt before dev (2026-12-13) ────────────────────────────────────────

def test_a_tool_that_joined_the_shipped_toolsets_later_is_not_drift():
    """delete_document went into the shipped limited_web and personality on 2026-12-06, "not
    retroactive". Every install seeded before that wore a "needs a Mind Palace repair" row from its
    first 2.18 start, and Repair handed out the new verb."""
    shipped = json.loads((Path(ed.__file__).parent / 'toolsets.json').read_text(encoding='utf-8'))
    assert 'delete_document' in shipped['limited_web']['functions']         # new installs get it
    mine = {n: {'functions': [t for t in shipped[n]['functions'] if t != 'delete_document']}
            for n in ed.BUILTIN if n in shipped}
    assert ed.plan(mine, 'mindpalace') == {}
    # ... and a tool the baseline did carry is still asked back
    mine['limited_web']['functions'].remove('save_memory')
    assert ed.plan(mine, 'mindpalace') == {'limited_web': {'swap': {}, 'add': ['save_memory']}}
    assert ed.NOT_DRIFT <= ed.tools_of('mindpalace')
