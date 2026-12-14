"""One credentials file per person (v3 rung 4-9b).

Krem's rule (2026-12-06): the first person's file is not touched, and each
later person gets a file of their own beside it. So the manager is one object
per FILE: `credentials` is the first person's, as it always was, and
`of(person)` gives a later person's on `credentials.<their id>.json`.

What is held here:
  - with one person nothing is different: `of()` is `credentials`, no second
    file exists, and nothing is written;
  - a later person's file is made at their first save, never before, and
    nothing of the first person's is carried into it (the old key files and
    the keys in settings.json are the first person's);
  - neither file can see or change the other;
  - every manager scrambles with ONE key, and the salt behind it is made
    once however many ask for it at the same moment.

No such person exists yet (rung 6): the tests name two by hand. Nothing here
is a real secret, and every file lives in a temp folder.
"""
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from core import acting
import core.credentials_manager as cm
from core.fs_utils import file_sig
from test_credentials_parity import _answers, _fill

ALICE, BOB = 'a' * 32, 'b' * 32


def _credential_files(folder):
    """The credentials files in the folder. (A manager's empty `.lock` file
    is made the first time it is asked; it holds nothing.)"""
    return sorted(p.name for p in folder.iterdir() if p.name.startswith('credentials') and p.name.endswith('.json'))


@pytest.fixture
def files(tmp_path, monkeypatch):
    with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'credentials.json'), \
         patch('core.credentials_manager.SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', tmp_path):
        monkeypatch.setattr(cm, '_others', {})
        yield tmp_path


@pytest.fixture
def people(monkeypatch):
    known = {ALICE: 'alice', BOB: 'bob'}
    monkeypatch.setattr(acting, '_people', known)
    monkeypatch.setattr(acting, '_strangers', set())
    return known


@pytest.fixture
def first(files, monkeypatch):
    """The first person's manager, filled, standing in for the module's own."""
    m = cm.CredentialsManager()
    _fill(m)
    monkeypatch.setattr(cm, 'credentials', m)
    return m


# ── one person: nothing is different ──

def test_with_one_person_every_ask_is_answered_with_the_one_manager(first, files):
    before = sorted(p.name for p in files.iterdir())
    assert before and cm.of() is first and cm.of(acting.ONE) is first and cm.of(acting.EVERYONE) is first
    with acting.as_(acting.ONE, 'browser'):
        assert cm.of() is first and cm.of(acting.person()) is first
    assert cm._others == {} and sorted(p.name for p in files.iterdir()) == before


def test_the_first_persons_manager_follows_the_modules_file_wherever_it_points(tmp_path):
    """It never keeps the path: a test (and only a test) points it elsewhere."""
    with patch('core.credentials_manager.SCRAMBLE_SALT_FILE', tmp_path / '.scramble_salt'), \
         patch('core.credentials_manager.CONFIG_DIR', tmp_path):
        with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'one.json'):
            m = cm.CredentialsManager()
            assert m.set_llm_api_key('claude', 'key-one-not-real')
        with patch('core.credentials_manager.CREDENTIALS_FILE', tmp_path / 'two.json'):
            assert m.set_llm_api_key('openai', 'key-two-not-real')
        assert 'key-two-not-real' in (tmp_path / 'two.json').read_text(encoding='utf-8')
        assert 'key-two-not-real' not in (tmp_path / 'one.json').read_text(encoding='utf-8')


# ── a later person ──

def test_a_later_person_has_a_file_of_their_own_made_at_their_first_save(first, files, people):
    path = files / 'credentials.json'
    before, same_file = path.read_bytes(), file_sig(path)
    bobs = cm.of('bob')
    assert bobs is not first and cm.of('bob') is bobs and cm.of('alice') is not bobs
    with acting.as_('bob', 'browser'):
        assert cm.of() is bobs
    assert bobs.get_email_account('default')['address'] == '' and bobs.list_github_accounts() == []
    assert bobs.get_masked_summary()['email'] == {'has_credentials': False, 'accounts': 0}
    # (credentials.kept.json is the house's own: what its plugins and tasks keep, made by the fill)
    assert _credential_files(files) == ['credentials.json', 'credentials.kept.json'], "asking made a credentials file"

    assert bobs.set_github_account('default', 'bob-octo', 'bobs-pat-not-real')
    theirs = files / f'credentials.{BOB}.json'
    assert theirs.exists() and not (files / f'credentials.{ALICE}.json').exists()
    if sys.platform != 'win32':
        assert stat.S_IMODE(theirs.stat().st_mode) == 0o600
    assert file_sig(path) == same_file and path.read_bytes() == before, "the first person's file was touched"
    assert 'bobs-pat-not-real' not in theirs.read_text(encoding='utf-8'), "a later person's secret is scrambled too"


def test_neither_file_sees_the_other(first, files, people):
    bobs = cm.of('bob')
    assert bobs.set_github_account('default', 'bob-octo', 'bobs-pat-not-real')
    assert bobs.set_llm_api_key('claude', 'bobs-key-not-real')
    assert first.get_github_account('default')['username'] == 'octo'
    assert first.get_llm_api_key('claude') == 'llm-key-not-real'
    assert bobs.get_github_account('default') == {'username': 'bob-octo', 'pat': 'bobs-pat-not-real', 'label': 'default'}
    assert bobs.get_llm_api_key('claude') == 'bobs-key-not-real'
    assert bobs.delete_github_account('default')
    assert first.has_github_account('default')
    assert first.delete_email_account('work')
    assert json.loads((files / f'credentials.{BOB}.json').read_text(encoding='utf-8'))['email_accounts'] == {}


def test_a_boot_on_a_later_persons_file_answers_the_same_and_writes_nothing(files, people):
    bobs = cm.of('bob')
    _fill(bobs)
    path = files / f'credentials.{BOB}.json'
    written, before = path.read_bytes(), _answers(bobs)
    again = cm.CredentialsManager(path, migrate=False)          # a boot
    assert path.read_bytes() == written
    assert _answers(again) == before
    assert path.read_bytes() == written
    assert not (files / 'credentials.json').exists(), "filling a later person's file made the first person's"


def test_nothing_of_the_first_persons_is_carried_into_a_later_persons_file(files, people, tmp_path, monkeypatch):
    """The first run of the FIRST person's file reads two old key files and
    the keys left in settings.json, and takes them out of settings.json. A
    later person's first run must do none of it: those keys are not theirs."""
    socks, claude = files / 'socks_config', files / 'claude_api_key'
    socks.write_text('username=house-proxy\npassword=house-proxy-pass-not-real\n', encoding='utf-8')
    claude.write_text('house-claude-key-not-real\n', encoding='utf-8')
    user_settings = tmp_path / 'settings.json'
    user_settings.write_text(json.dumps({'LLM_PROVIDERS': {'openai': {'api_key': 'house-openai-not-real'}},
                                         'EMBEDDING_API_KEY': 'house-embed-not-real'}), encoding='utf-8')
    kept = user_settings.read_bytes()
    monkeypatch.setattr(cm, 'SOCKS_CONFIG_FILE', socks)
    monkeypatch.setattr(cm, 'CLAUDE_API_KEY_FILE', claude)
    monkeypatch.setattr(cm.paths, 'user', lambda *parts: user_settings)
    forgot = []
    from core.settings_manager import settings
    monkeypatch.setattr(settings, 'forget_secrets', lambda **kw: forgot.append(kw) or True)

    bobs = cm.of('bob')
    assert bobs.get_socks_credentials() == ('', '') and bobs.get_service_api_key('embedding') == ''
    # (A key in the machine's ENVIRONMENT still answers for everyone, a later
    # person too: ANTHROPIC_API_KEY, HA_TOKEN. Whether it should is rung 6's
    # question; it is taken out of the way here, not settled.)
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop('ANTHROPIC_API_KEY', None)
        os.environ.pop('OPENAI_API_KEY', None)
        assert bobs.get_llm_api_key('claude') == '' and bobs.get_llm_api_key('openai') == ''
    assert bobs.set_ha_token('bobs-ha-token-not-real')
    again = cm.CredentialsManager(files / f'credentials.{BOB}.json', migrate=False)     # their file exists now: a boot
    stored = json.loads((files / f'credentials.{BOB}.json').read_text(encoding='utf-8'))
    assert 'house' not in json.dumps(stored), "the house's old keys were copied into a later person's file"
    assert again.get_socks_credentials() == ('', '')
    assert forgot == [] and user_settings.read_bytes() == kept, "a later person's load took keys out of settings.json"

    # and the first person's first run still carries all of it, as it always did
    first = cm.CredentialsManager()
    assert first.get_socks_credentials() == ('house-proxy', 'house-proxy-pass-not-real')
    assert first.get_llm_api_key('claude') == 'house-claude-key-not-real'
    assert first.get_llm_api_key('openai') == 'house-openai-not-real'
    assert first.get_service_api_key('embedding') == 'house-embed-not-real'
    assert forgot, "the first person's first run no longer clears the keys from settings.json"


def test_a_later_persons_unreadable_file_is_kept_and_is_theirs_alone(first, files, people):
    theirs = files / f'credentials.{BOB}.json'
    broken = '{"llm": {"claude": {"api_key": "keep-me-not-real",}}}'
    theirs.write_text(broken, encoding='utf-8')
    bobs = cm.of('bob')
    assert bobs.corrupt_error and theirs.name in bobs.corrupt_error
    assert bobs.set_llm_api_key('claude', 'x-not-real') is False
    assert theirs.read_text(encoding='utf-8') == broken
    assert list(files.glob(f'credentials.{BOB}.json.corrupt.*'))
    assert first.corrupt_error is None and first.set_llm_api_key('openai', 'still-saves-not-real')
    assert theirs.name in bobs.start_fresh() and bobs.corrupt_error is None


def test_a_person_this_install_does_not_know_is_refused_never_given_the_first_persons(first, files, people):
    """Nobody acting is answered leniently (rung 4 refuses nothing for a
    missing person yet). A person NAMED is another matter: a wrong name
    answered with `credentials` would hand over the first person's keys. The
    stored id is not a person either: a caller turns it into one first
    (acting.owner_of)."""
    for who in ('carol', BOB, 'b' * 31, '', 0, object()):
        if who in ('', 0):
            continue                                    # falsy is "nobody named": whoever is acting
        with pytest.raises(ValueError):
            cm.of(who)
    with acting.as_('carol', 'browser'):
        with pytest.raises(ValueError):
            cm.of()
    assert cm.of(acting.owner_of(BOB)) is cm.of('bob')
    assert cm.of(acting.owner_of('an-id-from-another-install')) is first       # read leniently, as every stored owner is
    assert set(cm._others) == {BOB}


def test_only_an_id_can_name_a_file(files, monkeypatch):
    monkeypatch.setattr(acting, '_people', {'../../elsewhere': 'mallory', 'A' * 32: 'shouty', 'c' * 32 + '\n': 'trailing'})
    for who in ('mallory', 'shouty', 'trailing'):
        with pytest.raises(ValueError):
            cm.of(who)
    assert cm._others == {} and not [p.name for p in files.iterdir() if p.name.startswith('credentials')]


def test_two_asks_at_once_for_one_person_make_one_manager(files, people):
    got, go = [], threading.Event()

    def ask():
        go.wait(5)
        got.append(cm.of('bob'))
    threads = [threading.Thread(target=ask) for _ in range(8)]
    [t.start() for t in threads]
    go.set()
    [t.join(10) for t in threads]
    assert len(got) == 8 and len({id(m) for m in got}) == 1


# ── one key for every manager, and a salt made once ──

def test_every_manager_scrambles_with_the_same_key(first, files, people):
    """The device secret store scrambles through the first person's manager
    whoever the device belongs to; a later person's file must open with the
    same key after a restart."""
    bobs = cm.of('bob')
    assert first.unscramble_strict(bobs.scramble('shared-not-real')) == 'shared-not-real'
    assert bobs.unscramble_strict(first.scramble('other-way-not-real')) == 'other-way-not-real'


def test_the_salt_is_made_once_however_many_ask_at_the_same_moment(files):
    managers = [cm.CredentialsManager(files / f'credentials.{n:032x}.json', migrate=False) for n in range(8)]
    assert not (files / '.scramble_salt').exists()
    out, go = {}, threading.Event()

    def scramble(i, m):
        go.wait(5)
        out[i] = m.scramble(f'value-{i}-not-real')
    threads = [threading.Thread(target=scramble, args=(i, m)) for i, m in enumerate(managers)]
    [t.start() for t in threads]
    go.set()
    [t.join(10) for t in threads]
    salt = (files / '.scramble_salt').read_bytes()
    assert len(salt) == 32 and len(out) == 8
    reader = cm.CredentialsManager(files / 'reader.json', migrate=False)        # a restart: the key comes from the file
    assert [reader.unscramble_strict(out[i]) for i in range(8)] == [f'value-{i}-not-real' for i in range(8)]
    assert not list(files.glob('.scramble_salt.*')), "a temp file was left"
    if sys.platform != 'win32':
        assert stat.S_IMODE((files / '.scramble_salt').stat().st_mode) == 0o600


def test_a_salt_another_sapphire_made_a_moment_before_is_never_written_over(files, monkeypatch):
    """Two installs under one OS user, both on their first use: this one looked,
    saw no salt and made its own bytes; the other's landed first. This one
    must take the other's. It used to write its own over it, and everything
    the other had scrambled was unreadable from then on."""
    theirs = b'T' * 32
    real_link = os.link

    def beaten(src, dst, **kw):
        (files / '.scramble_salt').write_bytes(theirs)
        return real_link(src, dst, **kw)
    monkeypatch.setattr(cm.os, 'link', beaten)
    assert cm._salt() == theirs
    assert (files / '.scramble_salt').read_bytes() == theirs
    assert not list(files.glob('.scramble_salt.*'))


def test_two_sapphires_on_their_first_use_at_the_same_moment_end_up_with_one_salt(files):
    """Really two processes (six): each waits for the same instant, makes or
    takes the salt, and says which bytes it will scramble with."""
    code = (
        "import sys, time, pathlib\n"
        "import core.credentials_manager as cm\n"
        "d = pathlib.Path(sys.argv[1])\n"
        "cm.CONFIG_DIR, cm.SCRAMBLE_SALT_FILE = d, d / '.scramble_salt'\n"
        "while time.time() < float(sys.argv[2]): pass\n"
        "print(cm._salt().hex())\n")
    root = str(Path(cm.__file__).resolve().parent.parent)
    env = dict(os.environ, PYTHONPATH=root + os.pathsep + os.environ.get('PYTHONPATH', ''))
    go = time.time() + 6
    procs = [subprocess.Popen([sys.executable, '-c', code, str(files), str(go)], cwd=root, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(6)]
    said = []
    for p in procs:
        out, err = p.communicate(timeout=60)
        assert p.returncode == 0, err[-800:]
        said.append(out.strip().splitlines()[-1])
    on_disk = (files / '.scramble_salt').read_bytes()
    assert len(on_disk) == 32 and set(said) == {on_disk.hex()}, "two processes will scramble with different salts"
    assert not list(files.glob('.scramble_salt.*'))


def test_the_salt_is_written_as_bytes_on_windows_too(files, monkeypatch):
    """A descriptor opened without O_BINARY is in text mode on Windows and
    writes every 0x0A as two bytes: one new salt in eight would be longer on
    disk than the one in memory, and every secret scrambled before the next
    restart unreadable after it (scout hunt 2026-12-07, before this shipped).
    The flag does not exist here, so a stand-in bit is followed instead."""
    assert cm._BYTES == getattr(os, 'O_BINARY', 0)
    bit, opened, real_open = 0x40000000, [], os.open

    def watched(path, flags, *a, **kw):
        if '.scramble_salt' in str(path):
            opened.append((Path(path).name, bool(flags & bit)))
        return real_open(path, flags & ~bit, *a, **kw)
    monkeypatch.setattr(cm, '_BYTES', bit)
    monkeypatch.setattr(cm.os, 'open', watched)
    cm._salt()
    assert len(opened) == 1 and opened[0][1], opened
    (files / '.scramble_salt').unlink()
    monkeypatch.setattr(cm.os, 'link', lambda *a, **kw: (_ for _ in ()).throw(OSError(1, 'no hard links')))
    opened.clear()
    cm._salt()
    assert [binary for _name, binary in opened] == [True, True], opened


def test_a_folder_that_cannot_hard_link_still_gets_one_salt(files, monkeypatch):
    def no_links(src, dst, **kw):
        raise OSError(1, 'Operation not permitted')
    monkeypatch.setattr(cm.os, 'link', no_links)
    made = cm._salt()
    assert len(made) == 32 and (files / '.scramble_salt').read_bytes() == made
    assert cm._salt() == made and not list(files.glob('.scramble_salt.*'))


def test_a_salt_that_is_there_is_read_and_left_exactly_as_it_is(files):
    """Whatever it holds, even nothing: every secret already scrambled was
    scrambled with exactly those bytes."""
    path = files / '.scramble_salt'
    for existing in (b'S' * 32, b'short', b''):
        path.write_bytes(existing)
        same_file = file_sig(path)
        assert cm._salt() == existing and file_sig(path) == same_file


# ── the doors that hand out a whole manager (v3 rung 4-9d) ──
# Three places give a plugin the manager itself: a tool's fifth argument, a
# plugin route's `credentials=`, and plugin_loader.get_credentials() behind
# it. They hand out the credentials of the person the work is FOR. The many
# places in core that import `credentials` by name still read the first
# person's file: the account pages and daemons wait for rung 6, and whose the
# provider keys are (LLM, speech, proxy) is decided there too.

def test_a_plugins_route_is_handed_the_credentials_of_whoever_is_acting(first, files, people):
    from core.plugin_loader import PluginLoader
    door = PluginLoader.get_credentials
    with acting.as_(acting.ONE, 'browser'):
        assert door(None) is first
    with acting.as_('bob', 'token'):
        assert door(None) is cm.of('bob') and door(None) is not first
    with acting.as_('alice', 'browser'):
        assert door(None) is cm.of('alice')


def test_a_tools_fifth_argument_is_the_same_door(first, files, people, tmp_path, monkeypatch):
    """Through the real executor: a plugin tool that takes five arguments is
    handed the credentials of the person its call is made for."""
    import turn_rig
    from core.plugin_loader import plugin_loader
    (tmp_path / 'rig').mkdir()
    rig = turn_rig.Rig(tmp_path / 'rig', monkeypatch)
    try:
        monkeypatch.setattr(cm, 'credentials', first)           # the rig's own setup may have stood another in
        fm = rig.chat.function_manager
        got = []
        fm.function_modules[fm._function_module_map['core_time']]['_plugin'] = 'rigplug'
        fm.execution_map['core_time'] = lambda name, args, config, settings, credentials: got.append(credentials) or ('ok', True)
        monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {})
        with acting.as_(acting.ONE, 'browser'):
            assert 'ok' in str(fm.execute_function('core_time', {'what': 'now'}, allowed_tools={'core_time'}))
        with acting.as_('bob', 'task'):
            assert 'ok' in str(fm.execute_function('core_time', {'what': 'now'}, allowed_tools={'core_time'}))
        assert got == [first, cm.of('bob')] and got[1] is not first
        with acting.as_('carol', 'task'):                        # nobody this install knows: the tool does not run
            said = str(fm.execute_function('core_time', {'what': 'now'}, allowed_tools={'core_time'}))
        assert len(got) == 2 and 'not a person this install knows' in said
    finally:
        rig.close()


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_asking_for_whoever_is_acting_with_nobody_acting_is_noted_and_answered(first, monkeypatch):
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', True)
    assert cm.of() is first
    assert [k.split(' <- ')[0] for k in acting.missing()] == ['credentials.of']
    assert cm.of(acting.ONE) is first and cm.of(acting.EVERYONE) is first
    assert sum(acting.missing().values()) == 1, "a person named is not a missing one"


def test_a_stored_secret_can_be_checked_without_reaching_into_the_manager(files):
    m = cm.CredentialsManager()
    assert m.set_email_account('default', 'one@example.com', 'app-pass-not-real')
    assert m.check_stored('email_accounts', 'default', 'app_password') is None
    assert m.check_stored('email_accounts', 'nobody', 'app_password') is None
    assert m.check_stored('no_such_section', 'x', 'y') is None and m.check_stored('socks', 'username', 'x') is None
    path = files / 'credentials.json'
    data = json.loads(path.read_text(encoding='utf-8'))
    data['email_accounts']['default']['app_password'] = 'enc:this-will-not-decrypt'
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(cm.DecryptionError):
        m.check_stored('email_accounts', 'default', 'app_password')


def test_an_account_page_never_saves_blank_over_a_secret_it_cannot_read(first, files, client):
    """The mail and calendar pages send a blank secret for "keep it". Their
    routes check the stored one first, through the manager's public check
    (they used to reach into its table), and refuse the save."""
    c, csrf = client
    path = files / 'credentials.json'
    h = {'X-CSRF-Token': csrf}
    # the servers the account is stored on: a blank password is kept only for those (test_stored_mail_password.py)
    mail = {'address': 'one@example.com', 'imap_server': 'imap.gmail.com', 'smtp_server': 'smtp.gmail.com'}
    assert c.put('/api/email/accounts/default', json=mail, headers=h).status_code == 200
    assert first.get_email_account('default')['app_password'] == 'app-pass-not-real', "a readable one is kept"
    assert c.put('/api/gcal/accounts/default', json={'client_id': 'gcal-client', 'label': 'Mine'}, headers=h).status_code == 200
    kept = first.get_gcal_account('default')
    assert (kept['client_secret'], kept['refresh_token']) == ('gcal-secret-not-real', 'gcal-refresh-not-real')

    data = json.loads(path.read_text(encoding='utf-8'))
    data['email_accounts']['default']['app_password'] = 'enc:will-not-decrypt'
    data['gcal_accounts']['default']['client_secret'] = 'enc:will-not-decrypt'
    data['gcal_accounts']['work']['refresh_token'] = 'enc:will-not-decrypt'
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')
    broken = path.read_bytes()
    for url, body in (('/api/email/accounts/default', mail),
                      ('/api/gcal/accounts/default', {'client_id': 'gcal-client'}),
                      ('/api/gcal/accounts/work', {'client_id': 'gcal-client-2', 'client_secret': 'typed-again-not-real'})):
        r = c.put(url, json=body, headers=h)
        assert r.status_code == 500 and 'Cannot read existing' in r.json()['detail'], (url, r.status_code, r.text[:200])
        assert path.read_bytes() == broken, f"{url} saved over a secret it could not read"
