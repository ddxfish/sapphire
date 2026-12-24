"""Two Sapphires under one OS user share the config dir: a token made or a key
saved by one must survive a save by the other. Before 2026-12-04 each store
read its file once and wrote its whole copy back (v3 part 2, step P4)."""
import json
import threading
import time

import pytest

from core.api_tokens import secret_of
from core.fs_utils import FreshLock, file_sig


# ── the tokens file

@pytest.fixture
def token_file(tmp_path, monkeypatch):
    import core.api_tokens as mod
    f = tmp_path / 'api_tokens.json'
    monkeypatch.setattr(mod, 'API_TOKENS_FILE', f)
    return mod, f


def _on_disk(f):
    return {t['name'] for t in json.loads(f.read_text(encoding='utf-8'))['tokens']}


def test_a_token_made_in_one_install_survives_a_use_in_the_other(token_file):
    mod, f = token_file
    a = mod.ApiTokensManager()
    mine = secret_of(a.create('valheim'))
    b = mod.ApiTokensManager()                 # the other install, started now
    a.create('made-later')                     # ...and A goes on
    assert b.verify(mine)                      # a use over there saves last_used_at
    assert _on_disk(f) == {'valheim', 'made-later'}
    assert {t['name'] for t in b.list_safe()} == {'valheim', 'made-later'}


def test_a_token_revoked_in_one_install_stops_working_in_the_other(token_file):
    mod, _f = token_file
    a = mod.ApiTokensManager()
    rec = a.create('script')
    b = mod.ApiTokensManager()
    assert b.verify(secret_of(rec))
    assert a.revoke(rec['id'])
    assert b.verify(secret_of(rec)) is None and b.known(secret_of(rec)) is None


def test_two_installs_each_making_tokens_keep_all_of_them(token_file):
    mod, f = token_file
    a, b = mod.ApiTokensManager(), mod.ApiTokensManager()
    for i in range(4):
        a.create(f'a{i}')
        b.create(f'b{i}')
    assert _on_disk(f) == {f'{w}{i}' for w in 'ab' for i in range(4)}
    with pytest.raises(ValueError):
        a.create('b0')                         # the other one's name is taken here too


def test_a_tokens_file_that_turns_unreadable_or_goes_away_keeps_what_is_loaded(token_file):
    mod, f = token_file
    a = mod.ApiTokensManager()
    tok = secret_of(a.create('keep'))
    f.write_text('{ not json', encoding='utf-8')
    assert a.verify(tok)                       # still known
    f.unlink()
    assert a.known(tok)
    a.create('second')
    assert _on_disk(f) == {'keep', 'second'}


# ── the credentials file

@pytest.fixture
def creds(tmp_path, monkeypatch):
    import core.credentials_manager as mod
    monkeypatch.setattr(mod, 'CREDENTIALS_FILE', tmp_path / 'credentials.json')
    monkeypatch.setattr(mod, 'SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt')
    monkeypatch.setattr(mod, 'SCRAMBLE_IDENTITY_FILE', tmp_path / '.scramble_identity')
    monkeypatch.setattr(mod, 'CONFIG_DIR', tmp_path)
    return mod, tmp_path / 'credentials.json'


def test_a_key_saved_in_one_install_survives_a_save_in_the_other(creds):
    mod, f = creds
    a, b = mod.CredentialsManager(), mod.CredentialsManager()
    assert a.set_llm_api_key('alpha', 'key-a')
    assert b.set_plugin_account('social', 'page', fields={'id': '1'}, secrets={'token': 't'})
    assert a.set_discord_account('bot', token='discord-token')
    fresh = mod.CredentialsManager()
    assert fresh.get_llm_api_key('alpha') == 'key-a'
    assert fresh.get_plugin_account('social', 'page')['secrets'] == {'token': 't'}
    assert 'bot' in json.loads(f.read_text(encoding='utf-8'))['discord_accounts']


def test_a_delete_in_one_install_is_not_undone_by_a_save_in_the_other(creds):
    mod, f = creds
    a = mod.CredentialsManager()
    assert a.set_llm_api_key('alpha', 'key-a') and a.set_llm_api_key('beta', 'key-b')
    b = mod.CredentialsManager()
    assert a.clear_llm_api_key('alpha')
    assert b.set_llm_api_key('gamma', 'key-c')
    llm = json.loads(f.read_text(encoding='utf-8'))['llm']
    assert 'alpha' not in llm and llm['beta']['api_key'] == 'key-b' and llm['gamma']['api_key'] == 'key-c'


def test_a_credentials_file_that_turns_unreadable_is_never_saved_over(creds):
    mod, f = creds
    a = mod.CredentialsManager()
    assert a.set_llm_api_key('alpha', 'key-a')
    f.write_text('{ broken by a hand edit', encoding='utf-8')
    assert a.set_llm_api_key('beta', 'key-b') is False
    assert f.read_text(encoding='utf-8') == '{ broken by a hand edit'
    assert a.corrupt_error and list(f.parent.glob('credentials.json.corrupt.*'))
    assert a.get_llm_api_key('alpha') == 'key-a'          # she keeps what she had


def test_the_first_load_and_an_unchanged_file_cost_no_second_read(creds, monkeypatch):
    mod, _f = creds
    a = mod.CredentialsManager()
    calls = []
    monkeypatch.setattr(a, '_fill_schema', lambda table=None: calls.append(1) or False)
    assert a.set_llm_api_key('alpha', 'k') and a.set_llm_api_key('beta', 'k')
    assert calls == []                         # only a change by someone ELSE is re-read


# ── the lock itself

def test_a_nested_take_refreshes_once_and_a_failing_refresh_does_not_stop_the_work(tmp_path):
    seen = []
    lock = FreshLock(lambda: seen.append(1), lambda: tmp_path / 'x.lock')
    with lock:
        with lock:
            with lock:
                pass
    assert seen == [1]
    with lock:
        pass
    assert seen == [1, 1]

    def boom():
        raise RuntimeError("disk on fire")
    bad, ran = FreshLock(boom, lambda: tmp_path / 'y.lock'), []
    with bad:
        ran.append(1)
    assert ran == [1]


def test_another_holder_waits_its_turn(tmp_path):
    path = tmp_path / 'store.lock'
    first = FreshLock(lambda: None, lambda: path)
    second = FreshLock(lambda: None, lambda: path)
    order = []

    def other():
        with second:
            order.append('second in')

    with first:
        t = threading.Thread(target=other)
        t.start()
        time.sleep(0.15)
        order.append('first done')
    t.join(5)
    assert order == ['first done', 'second in']


def test_with_no_os_lock_to_be_had_the_work_still_runs(tmp_path, monkeypatch):
    missing = FreshLock(lambda: None, lambda: tmp_path / 'no-such-folder' / 'x.lock')
    with missing:
        assert missing._fh is None
    path = tmp_path / 'held.lock'
    holder, late = FreshLock(lambda: None, lambda: path), FreshLock(lambda: None, lambda: path)
    monkeypatch.setattr(late, 'WAIT', 0.05)
    with holder:
        with late:                              # same thread, another handle: it cannot have it, and goes on
            assert late._fh is None
    with late:
        assert late._fh is not None
    assert late._fh is None


def test_a_replaced_file_reads_as_changed(tmp_path):
    f = tmp_path / 'a.json'
    assert file_sig(f) is None
    f.write_text('{}', encoding='utf-8')
    one = file_sig(f)
    tmp = tmp_path / 'a.tmp'
    tmp.write_text('{}', encoding='utf-8')     # same size, written at once: only the inode can tell
    tmp.replace(f)
    assert file_sig(f) != one


# ── what the rung-3 hunt found (2026-12-04)

def test_a_reader_follows_the_file_too(creds):
    """Getters take no lock. One that answered from its old copy fed the
    'keep the secret when the field is blank' routes a password the other
    install had since changed, and the save put the old one back."""
    mod, f = creds
    a = mod.CredentialsManager()
    assert a.set_email_account('default', 'me@example.com', 'old-password', 'imap.example.com')
    b = mod.CredentialsManager()
    assert b.set_email_account('default', 'me@example.com', 'new-password', 'imap.example.com')
    assert a.get_email_account('default')['app_password'] == 'new-password'
    assert a._credentials['email_accounts']['default']['address'] == 'me@example.com'   # the routes' own direct read


def test_a_re_read_table_is_whole_before_any_reader_sees_it(creds, monkeypatch):
    mod, f = creds
    a = mod.CredentialsManager()
    b = mod.CredentialsManager()
    assert b.set_llm_api_key('alpha', 'k')
    raw = json.loads(f.read_text(encoding='utf-8'))
    del raw['socks']                            # written by a version that had no such section
    f.write_text(json.dumps(raw), encoding='utf-8')
    seen = []
    real = a._fill_schema
    monkeypatch.setattr(a, '_fill_schema', lambda table=None: (seen.append('socks' in a._held), real(table))[1])
    assert a.get_socks_credentials() is not None
    assert seen == [True], "the new table was put in place before its sections were filled"
    assert 'socks' in a._held


def test_each_save_writes_through_a_temp_file_of_its_own_and_knows_what_it_wrote(creds, token_file, monkeypatch):
    import os
    mod, f = creds
    a = mod.CredentialsManager()
    used = []
    real = mod.replace_with_retry

    def other_install_saves_right_after(tmp, dst):
        used.append(tmp.name)
        real(tmp, dst)
        raw = json.loads(dst.read_text(encoding='utf-8'))
        raw['llm']['theirs'] = {'api_key': 'their-key'}
        side = dst.with_name('side.tmp')
        side.write_text(json.dumps(raw), encoding='utf-8')
        side.replace(dst)                       # ...between this save's rename and its look at the file
    monkeypatch.setattr(mod, 'replace_with_retry', other_install_saves_right_after)
    assert a.set_llm_api_key('mine', 'my-key')
    monkeypatch.setattr(mod, 'replace_with_retry', real)
    assert len(used) == 1 and used[0].startswith(f'credentials.{os.getpid()}.') and used[0].endswith('.tmp')
    assert not list(f.parent.glob('*.tmp'))
    assert a.set_llm_api_key('mine-too', 'k')   # the next save here re-reads theirs first
    assert set(json.loads(f.read_text(encoding='utf-8'))['llm']) >= {'mine', 'mine-too', 'theirs'}

    tmod, tf = token_file
    t = tmod.ApiTokensManager()
    names = []
    treal = tmod.replace_with_retry
    monkeypatch.setattr(tmod, 'replace_with_retry', lambda tmp, dst: (names.append(tmp.name), treal(tmp, dst))[1])
    t.create('one')
    assert len(names) == 1 and names[0].startswith(f'api_tokens.{os.getpid()}.') and names[0].endswith('.tmp')


def test_a_tokens_file_broken_by_hand_is_kept_aside_and_read_once(token_file, caplog):
    mod, f = token_file
    a = mod.ApiTokensManager()
    tok = secret_of(a.create('keep'))
    f.write_text('{ my hand edit', encoding='utf-8')
    with caplog.at_level('ERROR'):
        assert a.known(tok) and a.known(tok) and a.known(tok)
    assert sum('cannot be read' in r.getMessage() for r in caplog.records) == 1, "said on every request"
    assert a.verify(tok)                        # this use saves over it...
    kept = list(f.parent.glob('api_tokens.json.corrupt.*'))
    assert kept and kept[0].read_text(encoding='utf-8') == '{ my hand edit'      # ...and the edit is not lost
    assert _on_disk(f) == {'keep'}


def test_a_folder_that_cannot_lock_costs_no_wait(tmp_path, monkeypatch):
    """ENOLCK is not 'someone holds it': every take waited the full 2 s."""
    import errno
    import fcntl
    monkeypatch.setattr(fcntl, 'flock', lambda *a: (_ for _ in ()).throw(OSError(errno.ENOLCK, 'no locks here')))
    lock = FreshLock(lambda: None, lambda: tmp_path / 'x.lock')
    began = time.monotonic()
    for _ in range(3):
        with lock:
            assert lock._fh is None
    assert time.monotonic() - began < 0.5


def test_an_interrupt_while_taking_the_lock_does_not_leave_it_held(tmp_path):
    def refresh():
        raise KeyboardInterrupt
    lock = FreshLock(refresh, lambda: tmp_path / 'x.lock')
    with pytest.raises(KeyboardInterrupt):
        with lock:
            pass
    assert lock._depth == 0 and lock._fh is None
    got = []
    t = threading.Thread(target=lambda: got.append(lock._lock.acquire(timeout=2)))
    t.start()
    t.join(5)
    assert got == [True], "another thread could never take the store again"


# ── what the second read of those fixes found (2026-12-04)

def test_a_file_with_a_section_of_the_wrong_shape_is_read_once_not_on_every_read(creds, monkeypatch):
    """Filling the sections ran before the file was marked as seen, and it
    raises on `"llm": null`: every read of a key then opened, parsed and
    logged the file again, until a save wrote the old table over the edit."""
    mod, f = creds
    a = mod.CredentialsManager()
    assert a.set_llm_api_key('alpha', 'key-a')
    raw = json.loads(f.read_text(encoding='utf-8'))
    raw['socks'] = None
    raw['llm']['beta'] = {'api_key': 'edited-by-hand'}
    f.write_text(json.dumps(raw), encoding='utf-8')
    opened = []
    real = mod.read_json_waiting                # the store's reader of its file (core.fs_utils)
    monkeypatch.setattr(mod, 'read_json_waiting', lambda p, *args, **kw: (opened.append(str(p)), real(p, *args, **kw))[1])
    for _ in range(5):
        assert a.get_llm_api_key('beta') == 'edited-by-hand'
    assert opened.count(str(f)) == 1, f"the file was read {opened.count(str(f))} times"


def test_a_file_that_is_gone_for_a_moment_is_not_a_first_run(creds, monkeypatch):
    """An editor renames the file away and writes a new one. A re-read that
    met the gap went through the boot path: no file = first run = write the
    empty defaults. Every key on disk was gone."""
    mod, f = creds
    a = mod.CredentialsManager()
    assert a.set_llm_api_key('alpha', 'key-a')
    theirs = json.loads(f.read_text(encoding='utf-8'))
    theirs['llm']['beta'] = {'api_key': 'key-b'}
    real_sig, real_open = mod.file_sig, open

    def gone_at_the_open(p, *args, **kw):
        if str(p) == str(f) and 'r' in (args[0] if args else kw.get('mode', 'r')):
            raise FileNotFoundError(str(p))
        return real_open(p, *args, **kw)
    monkeypatch.setattr(mod, 'file_sig', lambda p: ('changed',) if str(p) == str(f) else real_sig(p))
    monkeypatch.setattr('builtins.open', gone_at_the_open)
    real_read = mod.read_json_waiting           # the store's reader of its file meets the same gap
    monkeypatch.setattr(mod, 'read_json_waiting',
                        lambda p, *args, **kw: gone_at_the_open(p, 'r') if str(p) == str(f) else real_read(p, *args, **kw))
    loads = []
    monkeypatch.setattr(a, '_load', lambda: loads.append(1))
    assert a.get_llm_api_key('alpha') == 'key-a'          # she keeps what she had
    monkeypatch.undo()
    monkeypatch.setattr(mod, 'CREDENTIALS_FILE', f)
    assert loads == [], "a re-read must never take the boot path"
    assert not a.corrupt_error and json.loads(f.read_text(encoding='utf-8'))['llm']['alpha']['api_key'] == 'key-a'
    f.write_text(json.dumps(theirs), encoding='utf-8')    # the editor's new file lands
    assert a.get_llm_api_key('beta') == 'key-b'


def test_a_file_broken_by_hand_and_then_mended_is_read_again_without_a_restart(creds):
    mod, f = creds
    a = mod.CredentialsManager()
    assert a.set_llm_api_key('alpha', 'key-a')
    good = json.loads(f.read_text(encoding='utf-8'))
    f.write_text('{ half an edit', encoding='utf-8')
    assert a.get_llm_api_key('alpha') == 'key-a' and a.corrupt_error
    assert a.set_llm_api_key('gamma', 'k') is False       # never saved over
    assert len(list(f.parent.glob('credentials.json.corrupt.*'))) == 1
    for _ in range(3):
        a.get_llm_api_key('alpha')
    assert len(list(f.parent.glob('credentials.json.corrupt.*'))) == 1, "copied aside again on every read"
    good['llm']['beta'] = {'api_key': 'key-b'}
    f.write_text(json.dumps(good), encoding='utf-8')      # the person finishes the edit
    assert a.get_llm_api_key('beta') == 'key-b' and a.corrupt_error is None
    assert a.set_llm_api_key('gamma', 'key-c')


def test_a_save_s_temp_file_is_private_from_its_first_byte_and_old_ones_are_cleared(creds, token_file, tmp_path):
    import os
    import stat
    import sys
    from core.fs_utils import private_temp, sweep_temps
    target = tmp_path / 'secrets.json'
    one, fh = private_temp(target)
    two, fh2 = private_temp(target)
    try:
        assert one != two and one.parent == target.parent     # the same pid twice (two containers) is still two names
        if sys.platform != 'win32':
            assert stat.S_IMODE(os.stat(one).st_mode) == 0o600, "made at the umask, with every key about to go in"
    finally:
        fh.close()
        fh2.close()
    old_shared = target.with_suffix('.tmp')
    old_shared.write_text('{}', encoding='utf-8')
    for p in (one, old_shared):
        os.utime(p, (1, 1))
    sweep_temps(target)
    assert not one.exists() and not old_shared.exists() and two.exists(), "a save in flight must be left alone"
    mod, f = creds
    left = f.with_name('credentials.4242.abcdef.tmp')
    left.parent.mkdir(parents=True, exist_ok=True)
    left.write_text('{"every": "key"}', encoding='utf-8')
    os.utime(left, (1, 1))
    mod.CredentialsManager()
    assert not left.exists(), "a copy of every key left by a save that died"


def test_a_tokens_file_held_open_for_a_moment_is_never_saved_over(token_file, monkeypatch):
    """Another Sapphire under this OS user made a key and revoked one; this one looked at the file while a
    scanner held it. That went through the damaged-file arm, and the next key made HERE wrote the old table
    back: the other side's new key was gone and its revoke was undone (2026-12-24)."""
    import builtins
    mod, f = token_file
    a = mod.ApiTokensManager()
    old = a.create('revoked-over-there')
    a.create('keep')
    b = mod.ApiTokensManager()                              # the other Sapphire
    theirs = secret_of(b.create('made-over-there'))
    assert b.revoke(old['id'])
    after_theirs = f.read_bytes()
    real_open = builtins.open

    def held(p, *args, **kw):
        mode = args[0] if args else kw.get('mode', 'r')
        if str(p) == str(f) and 'r' in mode and '+' not in mode:
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')
        return real_open(p, *args, **kw)
    monkeypatch.setattr(builtins, 'open', held)
    assert a.known(secret_of(old)) is not None              # what was loaded still answers while it cannot be read
    with pytest.raises(RuntimeError):
        a.create('made-here-meanwhile')
    with pytest.raises(RuntimeError):
        a.revoke(next(t['id'] for t in a.list_safe() if t['name'] == 'keep'))
    assert f.read_bytes() == after_theirs, "the held file was written over"
    assert not list(f.parent.glob('api_tokens.json.corrupt.*')), "a whole file was taken for a damaged one"
    monkeypatch.setattr(builtins, 'open', real_open)
    a._retry_at = 0.0                                       # (it is asked again every 5 s)
    assert a.known(theirs) is not None, "the other side's new key is not known here"
    assert a.known(secret_of(old)) is None, "the other side's revoke was undone"
    a.create('made-here-after')
    assert _on_disk(f) == {'keep', 'made-over-there', 'made-here-after'}
