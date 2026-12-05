"""Her memories wait for an import (core/memory_waiting.py): the row with one
button, the click behind it, and the line she is told. v3 rung 3I-3."""
import types

import pytest

from core import memory_waiting as mw


@pytest.fixture
def world(monkeypatch):
    """A loader that says what the test tells it, a notification center that
    writes down what it was asked, and the two doors the click goes through."""
    import core.notify as notify
    import core.plugin_loader as pl
    w = types.SimpleNamespace(state='classic-waiting', rows=29, posted=[], forgot=[], repairs={}, toggled=[], started=[],
                              toggle_out={'enabled': True}, start_out=("Import started.", True))
    loader = types.SimpleNamespace(
        engine_state=lambda: w.state,
        classic_waiting=lambda: {'rows': w.rows} if w.state == 'classic-waiting' else None)
    monkeypatch.setattr(pl, 'plugin_loader', loader)
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: w.posted.append((a, k)) or 'row-1')
    monkeypatch.setattr(notify, 'forget', lambda key: w.forgot.append(key))
    monkeypatch.setattr(notify, 'register_repair', lambda name, fn: w.repairs.__setitem__(name, fn))
    import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
    import core.routes.plugins as routes

    def toggle(name, request, _=None):
        w.toggled.append(name)
        if isinstance(w.toggle_out, Exception):
            raise w.toggle_out
        w.state = 'mindpalace'
        return w.toggle_out
    monkeypatch.setattr(routes, 'toggle_plugin', toggle)
    from plugins.mindpalace.tools import import_tools
    monkeypatch.setattr(import_tools, 'start', lambda config, **k: w.started.append(k) or w.start_out)
    return w


def test_while_her_memories_wait_there_is_one_row_with_one_button(world):
    assert mw.offer() == 'row-1'
    (title, level, body), kw = world.posted[0]
    assert title == mw.TITLE and level == 'critical' and kw['key'] == mw.KEY
    assert kw['action'] == {'repair': mw.REPAIR, 'label': 'Import into Mind Palace'}
    assert '29 memories, people and goals' in body and 'nothing has been changed' in body
    assert 'cannot look up people for email or calls' in body       # who can reach her is closed until then, and it says so
    assert world.repairs[mw.REPAIR] is mw.bring_across


def test_when_nothing_waits_the_row_is_taken_away_and_nothing_is_posted(world):
    for state in ('mindpalace', 'none', 'memory'):
        world.state = state
        assert mw.offer() is None
    assert world.posted == [] and world.forgot == [mw.KEY] * 3
    assert mw.REPAIR in world.repairs       # a row from before this boot still has a button that works


def test_a_store_that_could_not_be_counted_is_still_offered_without_a_number(world):
    world.rows = None
    mw.offer()
    assert 'What it kept is safe on disk' in world.posted[0][0][2]


def test_the_click_turns_mind_palace_on_and_then_starts_its_import(world):
    words = mw.bring_across()
    assert world.toggled == ['mindpalace'] and len(world.started) == 1
    assert 'Mind Palace is on' in words and 'not changed' in words


def test_a_second_click_leaves_the_palace_on_and_starts_the_import_again(world):
    mw.bring_across()
    mw.bring_across()                       # the import failed half-way, or the page was open twice
    assert world.toggled == ['mindpalace'] and len(world.started) == 2
    world.start_out = ("An import is already running.", False)
    assert 'coming across' in mw.bring_across()


def test_the_click_says_why_when_it_cannot(world):
    from fastapi import HTTPException
    world.toggle_out = HTTPException(status_code=403, detail="This plugin isn't signed, so it's blocked for safety.")
    with pytest.raises(RuntimeError, match="isn't signed"):
        mw.bring_across()
    assert world.started == []              # no import into a palace that is not on
    world.toggle_out = {'enabled': None}    # another toggle of it is in flight
    with pytest.raises(RuntimeError, match='try again'):
        mw.bring_across()
    world.toggle_out = {'enabled': True}
    world.start_out = ("No classic databases found (memory.db, knowledge.db, goals.db) — nothing to import.", False)
    with pytest.raises(RuntimeError, match='did not start'):
        mw.bring_across()


@pytest.mark.parametrize('state,says', [('none', 'Nothing is waiting'), ('memory', "engine is 'memory'")])
def test_the_click_changes_nothing_on_an_install_that_is_not_waiting(world, state, says):
    world.state = state
    with pytest.raises(RuntimeError, match=says):
        mw.bring_across()
    assert world.toggled == [] and world.started == []


def test_she_is_told_each_turn_and_only_while_it_is_true(world):
    line = mw.line_for_her()
    assert 'not connected' in line and 'safe' in line and 'cannot look up people' in line
    world.state = 'mindpalace'
    assert mw.line_for_her() is None


def test_the_line_reaches_her_turn_with_the_other_core_lines(world):
    from core import ghost_messages
    said = ghost_messages.build_ghost_message(None, {'spice_enabled': False}, '', chat_name='c')
    assert said and 'Your long-term memory is not connected right now' in said
    world.state = 'mindpalace'
    said = ghost_messages.build_ghost_message(None, {'spice_enabled': False}, '', chat_name='c')
    assert not said or 'not connected' not in said


def test_the_mind_page_asks_one_route_and_clicks_another(world):
    from core.routes import plugins as routes
    out = routes.memory_engine(_=None)
    assert out['state'] == 'classic-waiting' and out['waiting'] == {'rows': 29}
    assert out['title'] == mw.TITLE and out['label'] == mw.LABEL and '29 memories' in out['words']
    assert routes.memory_engine_import(_=None)['status'] == 'success'
    assert world.forgot == [mw.KEY], "clicked on the Mind page, the row went on offering an import that was done"
    from fastapi import HTTPException
    world.state = 'none'
    assert routes.memory_engine(_=None) == {'state': 'none', 'waiting': None, 'title': None, 'words': None, 'label': None}
    with pytest.raises(HTTPException) as e:
        routes.memory_engine_import(_=None)
    assert e.value.status_code == 409 and 'Nothing is waiting' in e.value.detail
