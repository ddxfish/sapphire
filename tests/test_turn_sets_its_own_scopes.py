"""A turn sets its own scopes. Opening a chat sets none.

A scope says, for the tools of ONE turn, which memory room they read and write,
which chat's documents they see and whether the chat is private. Scopes are
context variables: one written while a chat is opened, a setting is saved or a
persona is loaded lives in that request and is gone with it. No turn ever read
such a write. Each turn resets every scope and applies its own chat's, at its
start (core/chat/chat_streaming.py), and hands that picture to every tool call.

So the chat switch writes no scope (v3 rung 4-6d, the first leg). These tests
are the guards that used to sit on the switch (R5: the documents follow the
chat; R6: a room the chat does not name is the default one, never the last
chat's), moved to where they are true: the turn.
"""
import pytest

import turn_rig
from turn_rig import CHATS, PROVIDER_KEY


@pytest.fixture
def rig(tmp_path, monkeypatch, scope_snapshot):
    from core.chat.function_manager import register_plugin_scope
    r = turn_rig.Rig(tmp_path, monkeypatch)
    r.room = register_plugin_scope('rigroom', 'test')          # a plugin's scope: the chat setting is `rigroom_scope`
    side = {**CHATS['side'], 'llm_primary': PROVIDER_KEY}       # a chat whose tools include mind_save
    assert r.sm.create_chat('work', {**side, 'rigroom_scope': 'ledger'})
    assert r.sm.create_chat('plain', side)                      # names no room
    assert r.sm.create_chat('closed', {**side, 'rigroom_scope': 'none'})
    r.seen = []
    real = r.fm.execute_function

    def execute_function(name, args, **kw):
        r.seen.append(dict(kw['scopes']))                       # the picture this turn hands its tool
        return real(name, args, **kw)
    monkeypatch.setattr(r.fm, 'execute_function', execute_function)
    yield r
    r.close()


def _her_tool_runs(rig):
    rig.say({'tool': 'mind_save', 'args': {'what': 'x'}}, 'done.')


def _left_behind(rig, room='somebody-elses', docs='__rag__:elsewhere', private=False):
    """What some earlier work left in this thread's context."""
    from core.chat.function_manager import scope_private, scope_rag
    rig.room.set(room)
    scope_rag.set(docs)
    scope_private.set(private)


def test_a_typed_turn_gives_its_tools_the_scopes_of_its_own_chat(rig):
    rig.open('work')
    _left_behind(rig)
    _her_tool_runs(rig)
    rig.web('save this')
    assert len(rig.seen) == 1
    assert rig.seen[0]['rigroom'] == 'ledger'
    assert rig.seen[0]['rag'] == '__rag__:work'
    assert rig.seen[0]['private'] is False


def test_a_room_the_chat_does_not_name_is_the_default_one_never_the_last_chats(rig):
    rig.open('work')
    _her_tool_runs(rig)
    rig.web('save this')
    rig.open('plain')
    _her_tool_runs(rig)
    rig.web('and this')
    assert [s['rigroom'] for s in rig.seen] == ['ledger', 'default']
    assert rig.seen[1]['rag'] == '__rag__:plain'


def test_a_chat_that_closed_a_room_gives_its_tools_no_room(rig):
    rig.open('closed')
    _left_behind(rig)
    _her_tool_runs(rig)
    rig.web('save this')
    assert rig.seen[0]['rigroom'] is None


def test_a_turn_in_a_chat_by_name_has_that_chats_scopes_and_the_open_chat_keeps_its_own(rig):
    rig.open('plain')
    _her_tool_runs(rig)
    rig.pinned('work', 'a tick')
    _her_tool_runs(rig)
    rig.web('typed')
    by_name, typed = rig.seen
    assert (by_name['rigroom'], by_name['rag']) == ('ledger', '__rag__:work')
    assert (typed['rigroom'], typed['rag']) == ('default', '__rag__:plain')


def test_a_scheduled_task_has_its_own_scopes_whatever_chat_is_open(rig):
    rig.open('work')
    _left_behind(rig)
    seen = []
    real = rig.fm.execute_function

    def execute_function(name, args, **kw):
        from core.chat.function_manager import snapshot_all_scopes
        seen.append(snapshot_all_scopes())
        return real(name, args, **kw)
    rig.mp.setattr(rig.fm, 'execute_function', execute_function)
    _her_tool_runs(rig)
    rig.task({'prompt': 'rig_mono', 'toolset': 'all', 'inject_datetime': False, 'rigroom_scope': 'errands'}, 'go')
    assert seen and seen[0]['rigroom'] == 'errands'


# ── the switch writes none ──

def _ambient(rig):
    from core.chat.function_manager import scope_private, scope_rag
    return rig.room.get(), scope_rag.get(), scope_private.get()


def test_opening_a_chat_sets_no_scope(rig):
    _left_behind(rig, room='mine', docs='__rag__:mine', private=True)
    for chat in ('work', 'plain', 'closed', 'open'):
        rig.open(chat)
        assert _ambient(rig) == ('mine', '__rag__:mine', True), chat


def test_applying_saved_settings_sets_no_scope(rig):
    """The settings PUT, a persona load, the delete of the open chat and a
    voice-engine change all end in this one call."""
    import core.api_fastapi as api
    _left_behind(rig, room='mine', docs='__rag__:mine')
    api._apply_chat_settings(rig.system, {'rigroom_scope': 'ledger', 'private_chat': True})
    assert _ambient(rig) == ('mine', '__rag__:mine', False)


def test_the_switch_has_no_scope_leg_left():
    import inspect
    import core.api_fastapi as api
    for fn in (api._apply_chat_settings_unlocked, api._apply_chat_settings_rest, api.apply_on_switch,
               api._apply_chat_settings, api._persona_edited, api.reapply_if_active):
        src = inspect.getsource(fn)
        for writer in ('reset_scopes', 'apply_scopes', 'set_rag_scope', 'set_scope(', 'set_private_chat'):
            assert writer not in src, f'{fn.__name__} writes a scope again: {writer}'
