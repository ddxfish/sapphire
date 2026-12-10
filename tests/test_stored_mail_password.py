"""A stored mail password only goes to the server it was saved for (2026-12-10).

The account form sends a blank password to mean "keep the one you have". With
a NEW server typed beside it, Save kept the stored password for that server,
and core's Test tried it there: the account's password went to a host it was
never entered for. The email plugin's own Test already refused this."""
import pytest

STORED = {'address': 'me@example.com', 'app_password': 'hunter2', 'imap_server': 'imap.example.com',
          'smtp_server': 'smtp.example.com', 'imap_port': 993, 'smtp_port': 465}


@pytest.fixture
def account(client, monkeypatch):
    from core.credentials_manager import credentials
    saved = []
    monkeypatch.setattr(credentials, 'get_email_account', lambda scope: dict(STORED), raising=False)
    monkeypatch.setattr(credentials, 'check_stored', lambda *a, **k: None, raising=False)
    monkeypatch.setattr(credentials, 'set_email_account', lambda *a, **k: (saved.append(a), True)[1], raising=False)
    c, csrf = client
    return c, {'X-CSRF-Token': csrf}, saved


FORM = {'address': 'me@example.com', 'app_password': '', 'imap_server': 'imap.example.com',
        'smtp_server': 'smtp.example.com', 'imap_port': 993, 'smtp_port': 465}


def test_a_blank_password_keeps_the_stored_one_for_the_same_server(account):
    c, h, saved = account
    r = c.put('/api/email/accounts/work', headers=h, json={**FORM, 'address': 'renamed@example.com',
                                                           'imap_server': ' IMAP.Example.com. '})
    assert r.status_code == 200, r.text
    assert saved[0][1:3] == ('renamed@example.com', 'hunter2')


@pytest.mark.parametrize('change', [{'imap_server': 'imap.evil.example'}, {'smtp_server': 'smtp.evil.example'},
                                    {'imap_port': 143}, {'smtp_port': 25}])
def test_a_blank_password_is_not_carried_to_another_server_or_port(account, change):
    c, h, saved = account
    r = c.put('/api/email/accounts/work', headers=h, json={**FORM, **change})
    assert r.status_code == 400 and 'Enter the password' in r.json()['detail'], r.text
    assert saved == []                                          # nothing was saved: not the server, not the password
    r = c.put('/api/email/accounts/work', headers=h, json={**FORM, **change, 'app_password': 'typed for it'})
    assert r.status_code == 200 and saved[0][2] == 'typed for it'     # typed for the new server: saved


def test_a_first_account_with_no_stored_password_saves_as_before(account, monkeypatch):
    from core.credentials_manager import credentials
    c, h, saved = account
    monkeypatch.setattr(credentials, 'get_email_account', lambda scope: {}, raising=False)
    r = c.put('/api/email/accounts/new', headers=h, json={**FORM, 'app_password': 'pw'})
    assert r.status_code == 200 and saved[0][2] == 'pw'


def test_the_test_button_never_tries_the_stored_password_on_another_server(account, monkeypatch):
    import imaplib
    c, h, _ = account
    tried = []

    class Fake:
        def __init__(self, host, port, timeout=None):
            tried.append((host, port))

        def login(self, user, pw):
            tried.append((user, pw))

        def select(self, *a, **k):
            return 'OK', [b'3']

        def logout(self):
            pass
    monkeypatch.setattr(imaplib, 'IMAP4_SSL', Fake)
    r = c.post('/api/email/accounts/work/test', headers=h, json={'address': 'me@example.com', 'app_password': '',
                                                                 'imap_server': 'imap.evil.example', 'imap_port': 993})
    assert r.json()['success'] is False and 'Enter the password' in r.json()['error'] and tried == []
    r = c.post('/api/email/accounts/work/test', headers=h, json={'address': 'me@example.com', 'app_password': '',
                                                                 'imap_server': 'imap.example.com', 'imap_port': 993})
    assert r.json()['success'] is True and ('me@example.com', 'hunter2') in tried    # its own server: as before


@pytest.mark.parametrize('given, moved', [
    ({'imap_server': 'imap.example.com', 'imap_port': 993}, False),
    ({'imap_server': '', 'smtp_server': ''}, False),              # a blank host is no server
    ({'imap_server': 'imap.example.com', 'imap_port': None}, False),
    ({'imap_server': 'imap.example.com', 'imap_port': 'x'}, False),
    ({'imap_server': 'other.example.com'}, True),
    ({'smtp_server': 'smtp.example.com', 'smtp_port': 587}, True),
])
def test_another_server(given, moved):
    import core.api_fastapi  # noqa: F401  (the routes import through it)
    from core.routes import plugins as routes
    assert routes._another_server(STORED, **given) is moved


# ── the older single-account routes keep the same rule ──

def test_the_old_single_account_routes_do_not_carry_the_password_to_another_server_either(account, monkeypatch):
    import imaplib
    from core.credentials_manager import credentials
    c, h, _ = account
    saved, tried = [], []
    monkeypatch.setattr(credentials, 'get_email_credentials', lambda: dict(STORED), raising=False)
    monkeypatch.setattr(credentials, 'set_email_credentials', lambda *a, **k: (saved.append(a), True)[1], raising=False)
    monkeypatch.setattr(imaplib, 'IMAP4_SSL', lambda host, port, timeout=None: tried.append(host) or (_ for _ in ()).throw(OSError('no')))
    r = c.put('/api/webui/plugins/email/credentials', headers=h,
              json={'address': 'me@example.com', 'app_password': '', 'imap_server': 'imap.evil.example',
                    'smtp_server': 'smtp.example.com'})
    assert r.status_code == 400 and saved == []
    r = c.put('/api/webui/plugins/email/credentials', headers=h,
              json={'address': 'me@example.com', 'app_password': '', 'imap_server': 'imap.example.com',
                    'smtp_server': 'smtp.example.com'})
    assert r.status_code == 200 and saved[0][1] == 'hunter2'
    r = c.post('/api/webui/plugins/email/test', headers=h,
               json={'address': 'me@example.com', 'app_password': '', 'imap_server': 'imap.evil.example'})
    assert r.json()['success'] is False and 'Enter the password' in r.json()['error'] and tried == []
