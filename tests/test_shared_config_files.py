"""Two Sapphires under one OS user share the config dir: a token made or a key
saved by one must survive a save by the other. Before 2026-12-04 each store
read its file once and wrote its whole copy back (v3 part 2, step P4)."""
import json
import threading
import time

import pytest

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
    mine = a.create('valheim')['token']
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
    assert b.verify(rec['token'])
    assert a.revoke(rec['id'])
    assert b.verify(rec['token']) is None and b.known(rec['token']) is None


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
    tok = a.create('keep')['token']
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
    monkeypatch.setattr(a, '_fill_schema', lambda: calls.append(1) or False)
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
