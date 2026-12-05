"""A server's user and host go on an `ssh` command line. A value that begins
with `-` is read by ssh as an option (`-oProxyCommand=...` runs a command,
`-E<file>` writes one), not as a place to connect to. Found by the rung 4
recon (2026-12-05) at three call sites: the Test button's route, her ssh
tool, and the file copy. core/ssh_target.py is the one check; every caller
also ends option parsing with `--`."""
import subprocess

import pytest

import core.api_fastapi  # noqa: F401  (a route module imported alone trips a circular import)
from core import ssh_target


@pytest.mark.parametrize('user, host, port', [
    ('-oProxyCommand=touch /tmp/x', 'box', 22),
    ('root', '-oProxyCommand=id', 22),
    ('-E/tmp/planted', 'box', 22),
    ('ro ot', 'box', 22),
    ('root', 'bo\tx', 22),
    ('root', 'box\n-oProxyCommand=id', 22),
    ('', 'box', 22),
    ('root', None, 22),
    ('root', 'box', '-oProxyCommand=id'),
    ('root', 'box', 0),
    ('root', 'box', 70000),
])
def test_what_ssh_would_read_as_an_option_is_refused(user, host, port):
    assert ssh_target.problem(user, host, port)


@pytest.mark.parametrize('user, host, port', [
    ('root', 'box', 22), ('deploy-bot', 'nas.home.arpa', '2222'), ('admin$', '10.0.0.7', 22),
    ('a.b_c', 'fe80::1%eth0', 22), ('user@corp', 'host-1', 22),
])
def test_ordinary_names_pass(user, host, port):
    assert ssh_target.problem(user, host, port) is None


def test_the_test_button_runs_nothing_for_such_a_server(client, monkeypatch):
    c, csrf = client
    ran = []
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: ran.append(a) or pytest.fail('ssh was run'))
    r = c.post('/api/webui/plugins/ssh/test', headers={'X-CSRF-Token': csrf},
               json={'host': 'box', 'user': '-oProxyCommand=touch /tmp/x', 'port': 22})
    assert r.status_code == 200 and r.json()['success'] is False and "may not begin with '-'" in r.json()['error']
    r = c.post('/api/webui/plugins/ssh/test', headers={'X-CSRF-Token': csrf},
               json={'host': 'box', 'user': 'root', 'port': '-oProxyCommand=id'})
    assert r.json()['success'] is False and ran == []


def test_the_test_button_ends_option_parsing_before_the_destination(client, monkeypatch):
    c, csrf = client
    seen = []

    def run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, 'ok', '')
    monkeypatch.setattr(subprocess, 'run', run)
    r = c.post('/api/webui/plugins/ssh/test', headers={'X-CSRF-Token': csrf},
               json={'host': 'box', 'user': 'root', 'port': 2222, 'key_path': ''})
    assert r.json() == {'success': True}
    cmd = seen[0]
    assert cmd[cmd.index('--') + 1:] == ['root@box', 'echo ok'] and cmd[cmd.index('-p') + 1] == '2222'


def test_such_a_server_cannot_be_saved(client, monkeypatch):
    from core.credentials_manager import credentials
    c, csrf = client
    saved = []
    monkeypatch.setattr(credentials, 'set_ssh_servers', lambda servers: saved.append(servers) or True)
    bad = [{'name': 'ok', 'host': 'box', 'user': 'root'}, {'name': 'trap', 'host': 'box', 'user': '-E/tmp/planted'}]
    r = c.put('/api/webui/plugins/ssh/servers', headers={'X-CSRF-Token': csrf}, json={'servers': bad})
    assert r.status_code == 400 and 'trap' in r.json()['detail'] and saved == []
    r = c.put('/api/webui/plugins/ssh/servers', headers={'X-CSRF-Token': csrf}, json={'servers': bad[:1]})
    assert r.status_code == 200 and saved == [bad[:1]]
