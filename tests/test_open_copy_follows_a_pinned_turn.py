# tests/test_open_copy_follows_a_pinned_turn.py - the open chat's copy after a turn that was PINNED to it
# (her unprompted turns, a voice turn, a task's hold; from PIN IT on, every typed turn in a private chat).
#
# A pinned turn writes through a list of its own, loaded fresh from the store. When it saves, the open
# chat's in-memory copy is brought up to date with it (history.py, the write-through). Real store on a
# temp database, the real turn engine; the model is the rig's stand-in.
import pytest

import turn_rig
from core.chat.history import ChatSessionManager


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def _stored(rig, chat, what="seq"):
    """(seq, text) of every row the store holds for the chat, in order. what="rowid": the row's own id
    in the table, which changes when a row is deleted and written again."""
    with rig.sm._get_connection() as conn:
        rows = conn.execute(f"SELECT {what} AS n, message_json FROM chat_messages WHERE chat_name = ? ORDER BY seq", (chat,)).fetchall()
    import json
    return [(r["n"], json.loads(r["message_json"]).get("content")) for r in rows]


def test_a_long_chat_loses_no_old_rows_when_a_typed_turn_follows_a_pinned_one(rig, monkeypatch):
    """The open copy took the pinned turn's LIST and kept its own old place in the store. On a chat longer
    than the load window the two differ, and the open copy's next save rewrote the store from the wrong
    place: the oldest rows of the window were deleted, silently, a window's length back in the chat."""
    monkeypatch.setattr(ChatSessionManager, '_ROWS_LOAD_CAP', 6)          # the window, small enough to cross
    rig.open('open')
    rig.say('one', 'two', 'three', 'four')
    for i in range(4):
        rig.web(f'typed {i}')                                             # 8 rows: past the window
    before = _stored(rig, 'open')
    assert len(before) == 8
    with rig._acting():
        assert rig.sm.create_chat('elsewhere', {'toolset': 'none'})
    rig.open('elsewhere')
    rig.open('open')                                                      # loaded again: the newest 6 only
    with rig._acting():
        assert len(rig.sm.get_messages()) == 6
    rig.say('five')
    rig.web('typed 4')                                                    # the open copy grows: 10 rows in the store
    rig.say('pinned reply')
    rig.pinned('open', 'her own turn, pinned to the open chat')           # loads the newest 6 of 10: another place
    assert len(_stored(rig, 'open')) == 12
    rig.say('typed reply')
    rig.web('typed after it')                                             # the open copy's own save
    after = _stored(rig, 'open')
    assert [text for _, text in after[:8]] == [text for _, text in before], "old rows of the chat are gone"
    assert [seq for seq, _ in after] == list(range(14)), f"the rows were renumbered: {[s for s, _ in after]}"
    assert [text for _, text in after[8:]] == ['typed 4', 'five', 'her own turn, pinned to the open chat',
                                               'pinned reply', 'typed after it', 'typed reply']


def test_the_open_copy_shows_a_pinned_turn_at_once_and_saves_only_what_is_new(rig, monkeypatch):
    """... and on a chat of any length: after a pinned turn the open copy's next save is an append, not a
    rewrite of the whole window (which it was: every row deleted and written again)."""
    rig.open('open')
    rig.say('one')
    rig.web('typed 0')
    rig.say('pinned reply')
    rig.pinned('open', 'pinned to the open chat')
    with rig._acting():
        shown = [m.get('content') for m in rig.sm.get_messages()]
    assert shown == ['typed 0', 'one', 'pinned to the open chat', 'pinned reply'], "the page reads the open copy"
    import contextlib
    deletes, real = [], rig.sm._get_connection

    @contextlib.contextmanager
    def watched(*a, **k):
        with real(*a, **k) as conn:
            conn.set_trace_callback(lambda sql: deletes.append(sql)
                                    if sql.lstrip().upper().startswith('DELETE FROM CHAT_MESSAGES') else None)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)
    monkeypatch.setattr(rig.sm, '_get_connection', watched)
    rig.say('typed reply')
    rig.web('typed 1')
    monkeypatch.setattr(rig.sm, '_get_connection', real)
    assert deletes == [], "the open copy rewrote its whole window after a pinned turn"
    assert [t for _, t in _stored(rig, 'open')] == ['typed 0', 'one', 'pinned to the open chat', 'pinned reply',
                                                     'typed 1', 'typed reply']


def test_regenerate_and_continue_find_a_pinned_turns_rows_in_the_open_copy(rig, monkeypatch):
    """PIN IT's walk: the page's Regenerate removes rows from the OPEN copy (by the row's own time), and
    Continue asks for the last reply. After a turn that was pinned to the open chat both must find that
    turn's rows there, and the removal must rewrite the store from the right place, on a chat past the
    load window too."""
    monkeypatch.setattr(ChatSessionManager, '_ROWS_LOAD_CAP', 6)
    rig.open('open')
    rig.say('one', 'two', 'three', 'four')
    for i in range(4):
        rig.web(f'typed {i}')
    with rig._acting():
        assert rig.sm.create_chat('elsewhere', {'toolset': 'none'})
    rig.open('elsewhere')
    rig.open('open')
    rig.say('five')
    rig.web('typed 4')
    rig.say('pinned reply')
    rig.pinned('open', 'asked in a pinned turn')
    with rig._acting():
        rows = rig.sm.get_messages()
        asked = next(m for m in rows if m.get('content') == 'asked in a pinned turn')
        reply = rows[-1]
        assert reply.get('content') == 'pinned reply'
        assert rig.sm.continue_target(reply['timestamp']) == 'pinned reply', "Continue did not find the pinned turn's reply"
        assert rig.sm.remove_from_user_message('asked in a pinned turn', asked['timestamp']) is True, \
            "Regenerate did not find the pinned turn's user row in the open copy"
    stored = [t for _, t in _stored(rig, 'open')]
    assert stored == ['typed 0', 'one', 'typed 1', 'two', 'typed 2', 'three', 'typed 3', 'four', 'typed 4', 'five'], stored
    rig.say('pinned reply, again')
    rig.pinned('open', 'asked in a pinned turn')                          # the re-send, pinned as the first was
    rig.say('typed reply')
    rig.web('typed after it')
    after = _stored(rig, 'open')
    assert [s for s, _ in after] == list(range(14))
    assert [t for _, t in after][8:] == ['typed 4', 'five', 'asked in a pinned turn', 'pinned reply, again',
                                         'typed after it', 'typed reply']
