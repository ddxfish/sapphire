"""Stabilizing at the halfway mark (2026-12-09): what a random sample of the stretch's files turned up.

Twelve product files drawn at random from the 295 the v3 stretch changed, read whole by four scouts, found bugs
that were older than the stretch. These are the ones that act in the outside world or name a private room.
"""
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent


def test_a_chat_whose_named_social_profile_is_gone_posts_nowhere(monkeypatch):
    """It fell through to "the one profile left" and posted under that one's accounts. Only the implicit
    `default` (nobody picked one) may take the single profile."""
    from plugins.social import engine
    monkeypatch.setattr(engine.store, 'profiles', lambda: {'sapphire': {}})
    monkeypatch.setattr(engine, 'current_profile_name', lambda: 'anita')
    profile, why = engine.resolve_profile()
    assert profile is None and "'anita' no longer exists" in why and 'Nothing was posted' in why
    monkeypatch.setattr(engine, 'current_profile_name', lambda: 'default')
    assert engine.resolve_profile() == ('sapphire', None), "nobody picked one and there is one: as ever"
    monkeypatch.setattr(engine.store, 'profiles', lambda: {'sapphire': {}, 'anita': {}})
    assert engine.resolve_profile()[0] is None, "two and none picked: the person picks"
    monkeypatch.setattr(engine, 'current_profile_name', lambda: 'anita')
    assert engine.resolve_profile() == ('anita', None)


def test_a_github_path_is_quoted_into_the_url():
    """`notes/C#.md` pasted raw was sent as `notes/C`: a write or a DELETE landed on another file."""
    from plugins.github.tools import github
    assert github._quoted('csharp/C#.md') == 'csharp/C%23.md'
    assert github._quoted('a?b.txt') == 'a%3Fb.txt'
    assert github._quoted('docs/read me.md') == 'docs/read%20me.md'
    assert github._quoted('plain/path.py') == 'plain/path.py'
    assert github._quoted('/docs//a.md') == 'docs/a.md'
    import pytest
    with pytest.raises(ValueError):
        github._quoted('../../../user/repos')          # the client folds `..`: it reached other endpoints
    assert github._resolve_repo('notes', 'me') == 'me/notes' and github._resolve_repo('org/tool.kit', 'me') == 'org/tool.kit'
    for bad in ('me/notes#x', 'name?x', 'a/b/c', '../x', ''):
        with pytest.raises(ValueError):
            github._resolve_repo(bad, 'me')
    src = (ROOT / 'core/plugins/github/tools/github.py').read_text(encoding='utf-8')
    assert 'contents/{path}' not in src and src.count('contents/{_quoted(path)}') == 5


def test_a_mail_that_may_have_gone_out_is_not_told_as_failed(monkeypatch):
    """The connection died mid-send: the server may have taken the mail. Her tool said "Send failed" and let go of
    the one-answer claim, so the mail could go out twice. The daemon and the page already said "not certain"."""
    from plugins.email.tools import email_tool
    def dies(scope, creds, msg, rcpts):
        e = ConnectionResetError('reset by peer')
        e.unclear = True
        raise e
    monkeypatch.setattr(email_tool.mailbox, 'send', dies)
    note, ok = email_tool._deliver('s', {}, object(), [('A', 'a@example.org')], 'Send')
    assert ok is False and email_tool.UNCLEAR in note and 'Do NOT send it again' in note
    assert 'check the Sent' not in note, "no copy is put in Sent when the line fails: sending her to look there reads as 'not sent'"
    def refused(scope, creds, msg, rcpts):
        raise RuntimeError('the server said no')
    monkeypatch.setattr(email_tool.mailbox, 'send', refused)
    note, ok = email_tool._deliver('s', {}, object(), [('A', 'a@example.org')], 'Send')
    assert ok is False and email_tool.UNCLEAR not in note and 'Send failed' in note
    src = (ROOT / 'core/plugins/email/tools/email_tool.py').read_text(encoding='utf-8')
    assert 'if claimed and UNCLEAR not in note:' in src, "an unclear send keeps its claim: one answer per mail"


def test_a_rejected_game_move_is_logged_by_its_shape_not_its_words():
    src = (ROOT / 'core/plugins/game-room/gameroom_core.py').read_text(encoding='utf-8')
    assert 'AI decision failed validation: {data}' not in src
    assert 'AI decision failed validation (keys ' in src


def test_a_private_room_tells_a_guests_box_nothing_when_it_is_cleared(monkeypatch):
    """Clearing or deleting a private room sent its (new) name to each guest's box."""
    from core import rooms
    spawned = []
    monkeypatch.setattr(rooms.acting, 'spawn', lambda **k: spawned.append(k) or SimpleNamespace(start=lambda: None))
    room = {'seats': [{'id': 's1', 'kind': rooms.GUEST, 'chat': 'x', 'device': 'd', 'name': 'Guest'}]}
    monkeypatch.setattr(rooms, 'settings_of', lambda chat: {'private_chat': True})
    rooms._reset_guests('plans', room, closed=False)
    assert spawned == []
    monkeypatch.setattr(rooms, 'settings_of', lambda chat: (_ for _ in ()).throw(RuntimeError('unreadable')))
    rooms._reset_guests('plans', room, closed=True)
    assert spawned == [], "cannot tell = private"
    monkeypatch.setattr(rooms, 'settings_of', lambda chat: None)
    rooms._reset_guests('plans', room, closed=True)
    assert spawned == [], "settings that cannot be read (sealed, gone) = private"
    monkeypatch.setattr(rooms, 'settings_of', lambda chat: {'private_chat': False})
    rooms._reset_guests('kitchen', room, closed=False)
    assert len(spawned) == 1, "an ordinary room: her box is told, as ever"


def test_her_memory_file_set_aside_is_said_loudly(monkeypatch, tmp_path):
    """A failed integrity check moved mind.db aside and started an EMPTY one, with a log line and nothing else."""
    import core.fs_utils as fs_utils
    from core import notify
    from plugins.mindpalace.tools import palace_tools as pt
    said = []
    monkeypatch.setattr(notify, 'notify', lambda title, level='info', body='', **k: said.append((title, level, body, k.get('key'))))
    monkeypatch.setattr(pt, '_SAID_ASIDE', set())
    monkeypatch.setattr(fs_utils, 'move_db_aside', lambda src, dst: True)
    assert pt._safe_rename_corrupted(tmp_path / 'mind.db') is True
    title, level, body, key = said[0]
    assert level == 'critical' and 'set aside' in title and 'mind.db.corrupted' in body and 'EMPTY' in body
    monkeypatch.setattr(fs_utils, 'move_db_aside', lambda src, dst: False)
    assert pt._safe_rename_corrupted(tmp_path / 'mind.db') is False
    assert said[1][1] == 'critical' and 'could not be set aside' in said[1][0] and said[1][3] == key
    assert pt._safe_rename_corrupted(tmp_path / 'mind.db') is False
    assert len(said) == 2, "said once per run: a move that keeps failing is re-tried on every palace call"
    monkeypatch.setattr(pt, '_SAID_ASIDE', set())
    monkeypatch.setattr(notify, 'notify', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('no bus')))
    monkeypatch.setattr(fs_utils, 'move_db_aside', lambda src, dst: True)
    assert pt._safe_rename_corrupted(tmp_path / 'mind.db') is True, "a notice that cannot be posted never stops the open"


def test_a_mail_that_could_not_be_put_on_the_wire_is_a_plain_failure():
    src = (ROOT / 'core/plugins/email/mailbox.py').read_text(encoding='utf-8')
    send = src.split('def send(')[1].split('\ndef ', 1)[0]
    assert send.index('except (UnicodeError, ValueError, TypeError, smtplib.SMTPNotSupportedError):') < send.index('e.unclear = True'), \
        "an address or a header that cannot be encoded never left: it is not 'unclear' (an automatic reply's claim would be kept for good)"
