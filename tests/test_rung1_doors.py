"""Small doors closed in v3 rung 1 (2026-12-01). Each was checked against the
code by a scout and then read again before the fix.
"""
import asyncio
import types

import pytest
from fastapi import HTTPException



# ── a webhook that lets the caller pick the chat needs a secret ──

def _webhook(task, headers=None, body=b'{}'):
    import core.api_fastapi  # noqa: F401
    from core.routes import system as sysr

    async def _body():
        return body

    async def _json():
        return {}

    async def _stream():                # the door reads the body through stream(), capped (core.auth.read_body)
        yield body
    request = types.SimpleNamespace(method='POST', headers=headers or {}, body=_body, json=_json, stream=_stream,
                                    query_params={}, client=types.SimpleNamespace(host='10.0.0.9'))
    sched = types.SimpleNamespace(find_webhook_task=lambda path, method: task)
    system = types.SimpleNamespace(continuity_scheduler=sched)
    return asyncio.run(sysr.webhook_endpoint('hook', request, system=system))


def test_a_caller_picked_chat_without_a_secret_is_refused():
    task = {'name': 't', 'trigger_config': {'path': 'hook', 'chat_from_payload': True}}
    with pytest.raises(HTTPException) as e:
        _webhook(task)
    assert e.value.status_code == 403 and 'needs a secret' in e.value.detail


def test_with_a_secret_it_is_the_secret_that_decides():
    task = {'name': 't', 'trigger_config': {'path': 'hook', 'chat_from_payload': True, 'secret': 's3cret'}}
    with pytest.raises(HTTPException) as e:
        _webhook(task)                                   # no header at all
    assert e.value.status_code == 403 and 'secret required' in e.value.detail
    with pytest.raises(HTTPException) as e:
        _webhook(task, headers={'x-webhook-secret': 'wrong'})
    assert e.value.status_code == 403 and 'Invalid' in e.value.detail


# ── only real temp and quarantine names are left out of a backup ──

@pytest.mark.parametrize('rel', [
    'settings.json.tmp', 'webui/plugins.tmp', 'documents/0f3a9c.tmp',
    # a set-aside copy of a file that is itself left out stays out with it
    'webui/plugins/mcp_client.json.bad-20261201T101500', 'sapphire-health.token.bad-20261201-101500',
    'browser/Default/Preferences.bad-20261201-101500',
    # the names the writers build, copied from their format strings
    'plugin_state/x.json.tmp.48213.7f3a2c1d5e10',        # core/plugin_loader.py PluginState._save
    'webui/plugins/mcp_client.tmp.48213.7f3a2c1d5e10',   # a temp copy of outbound tokens (plugin settings save)
    'webui/plugins/social.json.tmp.48213',               # social and calendar oauth state
    'remembrance/state.tmp.48213',
])
def test_what_the_writers_really_leave_is_still_left_out(rel, monkeypatch):
    from core import backup
    monkeypatch.setattr(backup, '_secrets_left', '20261101000000')
    assert backup._privacy_excluded(rel) is True


@pytest.mark.parametrize('rel', [
    'notes/plan.tmp.txt', 'notes/the.bad-guys.md', 'my.tmp.folder/keep.txt', 'x.bad-ideas/keep.md',
    'history/sapphire_history.db', 'template.tmpl',
    # a file set aside as damaged is the only whole copy of that store: it rides in the backup (2.18)
    'webui/plugins.json.bad-20261201T101500', 'prompts/prompt_vault.enc.bad-20261201-101500',
    'plugin_state/devices.json.bad-20261201T101500', 'continuity/tasks.json.bad-20261201-101500',
])
def test_a_persons_own_file_is_not_mistaken_for_one(rel, monkeypatch):
    from core import backup
    monkeypatch.setattr(backup, '_secrets_left', '20261101000000')      # secrets left the data folder on 2026-10-31
    assert backup._privacy_excluded(rel) is False


@pytest.mark.parametrize('since, rel', [
    ('20261215000000', 'plugin_state/devices.json.bad-20261201T101500'),     # set aside BEFORE: it can hold a token from then
    ('20261215000000', 'continuity/tasks.json.bad-20261214-235959'),
    (None, 'plugin_state/devices.json.bad-20261201T101500'),                 # not known when: every one stays out
    ('20261101000000', 'plugin_state/devices.json.bad-123'),                 # not a stamp the writers make
])
def test_a_store_set_aside_before_secrets_left_the_folder_stays_out(since, rel, monkeypatch, tmp_path):
    from core import backup
    monkeypatch.setattr(backup, '_secrets_left', since)
    monkeypatch.setattr(backup.paths, 'user', lambda *a, **k: tmp_path.joinpath(*a))     # no stamp there
    assert backup._excluded_why(rel, [])['name'].startswith('stores set aside as damaged before 2.18')


def test_a_file_the_person_keeps_out_by_name_stays_out_as_a_set_aside_copy(monkeypatch):
    """Their pattern does not match the longer name; the copy follows the file it was for every rule."""
    from core import backup
    monkeypatch.setattr(backup, '_secrets_left', '20261101000000')
    copy = 'plugin_state/bitcoin.json.bad-20261201T101500'
    assert backup._excluded_why(copy, []) is None
    for pat in ('plugin_state/bitcoin.json', 'plugin_state', 'plugin_state/*.json', '*.bad-*'):
        assert backup._excluded_why(copy, [pat]) == {'kind': 'pattern', 'name': pat}, pat
    assert backup._excluded_why('models/hf/x.bin.bad-20261201T101500', [])['kind'] == 'cache'
    assert backup._excluded_why(copy, ['plugin_state/other.json']) is None


def test_the_day_secrets_left_is_read_from_the_stamp_once_it_is_known(monkeypatch, tmp_path):
    from core import backup, datastamp
    monkeypatch.setattr(backup, '_secrets_left', None)
    monkeypatch.setattr(backup.paths, 'user', lambda *a, **k: tmp_path.joinpath(*a))
    assert backup._since_secrets_left() == '' and backup._secrets_left is None, "asked again until there is a stamp"
    import json
    datastamp.write(tmp_path, '2.18.0')
    stamp = datastamp.read(tmp_path)
    assert stamp['first'] == stamp['at']
    (tmp_path / datastamp.FILE).write_text(json.dumps({**stamp, 'first': '2026-12-01T09:30:00'}))
    datastamp.write(tmp_path, '2.18.1')
    assert datastamp.read(tmp_path)['first'] == '2026-12-01T09:30:00', "kept for ever"
    assert backup._since_secrets_left() == '20261202093000', "a day later: set-aside names stamped in UTC are covered"
    assert backup._privacy_excluded('plugin_state/x.json.bad-20261202T093001') is False
    assert backup._privacy_excluded('plugin_state/x.json.bad-20261202T092959') is True


# ── a restore that fails at boot leaves no plaintext archive behind ──

def test_a_failed_restore_removes_its_staged_archive(tmp_path, monkeypatch):
    import core.restore as r
    for name, val in (('USER', tmp_path / 'user'), ('USER_OLD', tmp_path / 'user.old'),
                      ('USER_OLD_PREV', tmp_path / 'user.old.prev'), ('USER_NEW', tmp_path / 'user.new'),
                      ('RESTORE_DIR', tmp_path / 'user_restore'), ('MARKER', tmp_path / 'user_restore' / 'pending_restore.json'),
                      ('STAGED', tmp_path / 'user_restore' / 'pending.tar.gz'),
                      ('RESULT', tmp_path / 'user' / 'last_restore_result.json')):
        if hasattr(r, name):
            monkeypatch.setattr(r, name, val)
    (tmp_path / 'user').mkdir()
    (tmp_path / 'user' / 'keep.txt').write_text('mine', encoding='utf-8')
    r.RESTORE_DIR.mkdir()
    r.STAGED.write_bytes(b'this is not a tar archive')
    r.MARKER.write_text('{"staged": "%s", "source": "test"}' % str(r.STAGED).replace('\\', '/'), encoding='utf-8')
    lines = []
    assert r.apply_pending_restore(log=lines.append) is False
    assert not r.STAGED.exists(), "the plaintext archive is gone"
    assert not r.MARKER.exists()
    assert (tmp_path / 'user' / 'keep.txt').read_text(encoding='utf-8') == 'mine', "and the live folder is untouched"


@pytest.mark.parametrize('marker', ['{"staged": ', '[]', 'null'])
def test_a_restore_request_that_cannot_be_read_leaves_no_archive_either(tmp_path, monkeypatch, marker):
    import core.restore as r
    monkeypatch.setattr(r, 'RESTORE_DIR', tmp_path / 'user_restore')
    monkeypatch.setattr(r, 'MARKER', tmp_path / 'user_restore' / 'pending_restore.json')
    monkeypatch.setattr(r, 'STAGED', tmp_path / 'user_restore' / 'pending.tar.gz')
    r.RESTORE_DIR.mkdir()
    r.STAGED.write_bytes(b'the whole backup, in plaintext')
    r.MARKER.write_text(marker, encoding='utf-8')
    lines = []
    assert r.apply_pending_restore(log=lines.append) is None
    assert not r.STAGED.exists() and not r.MARKER.exists()
    assert any('nothing was restored' in l for l in lines)


# ── an event stream opened before a password change ends with it ──

def test_the_event_stream_ends_when_the_password_changes(monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import chat as chatr
    import core.setup as setup
    import core.event_bus as eb

    events = [{'type': 'a'}, {'type': 'b'}, {'type': 'c'}]

    class _Bus:
        async def async_subscribe(self, person=None):
            for e in events:
                yield e
    monkeypatch.setattr(eb, 'get_event_bus', lambda: _Bus())
    current = {'hash': '$2b$12$' + 'A' * 22 + 'rest-of-the-hash'}
    monkeypatch.setattr(setup, 'get_password_hash', lambda: current['hash'])
    clock = {'t': 100.0}
    monkeypatch.setattr(chatr.time, 'monotonic', lambda: clock['t'])

    def stream(session, headers=None):
        req = types.SimpleNamespace(session=session, headers=headers or {})
        resp = asyncio.run(chatr.event_stream(req, _=True))

        async def drain():
            out = []
            async for chunk in resp.body_iterator:
                out.append(chunk)
                clock['t'] += 6                          # each event arrives six seconds after the last
                if len(out) == 1:
                    current['hash'] = '$2b$12$' + 'B' * 22 + 'a-new-password'     # changed after the first event
            return out
        return asyncio.run(drain())

    stamp = current['hash'][:29]
    assert len(stream({'logged_in': True, 'pw': stamp})) == 1, "the old session's stream ends at the next event"
    current['hash'] = '$2b$12$' + 'A' * 22 + 'rest-of-the-hash'
    clock['t'] = 100.0
    assert len(stream({}, headers={'Authorization': 'Bearer t'})) == 3, "a token's stream has no stamp and is left alone"


# ── a new name must be one the app's own routes can reach again ──

@pytest.mark.parametrize('name', ['a/b', '.', '..', 'tab\there', 'line\nbreak', 'half\ud83c', 'n' * 121])
def test_a_name_the_routes_cannot_reach_is_refused(name):
    import core.api_fastapi  # noqa: F401
    from core.routes import content
    with pytest.raises(HTTPException) as e:
        content._addressable(name, "A toolset name")
    assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        content._spice_name(name)


def test_the_refusal_names_what_is_wrong():
    import core.api_fastapi  # noqa: F401
    from core.routes import content

    def said(name):
        with pytest.raises(HTTPException) as e:
            content._addressable(name, "A toolset name")
        return e.value.detail
    assert 'slash' in said('a/b')
    assert 'slash' not in said('tab\there'), "a tab is not called a slash"
    assert 'dots' in said('..')


@pytest.mark.parametrize('name', ['my tools', "Sam's set", '<i>odd<i>', 'x\\y', '...', 'a.b-c_d (2)',
                                  '\u30c4\u30fc\u30eb', '\U0001f336\ufe0f hot'])
def test_everything_else_is_the_persons_to_pick(name):
    import core.api_fastapi  # noqa: F401
    from core.routes import content
    assert content._addressable(name) == name
    assert content._spice_name(name) == name


def _post(handler, body, **kw):
    async def _json():
        return body
    return asyncio.run(handler(types.SimpleNamespace(json=_json), _=True, **kw))


def test_an_existing_spice_set_with_an_old_name_can_still_be_saved(monkeypatch):
    """The check is for NEW names. It ran on every save, so a set named with a
    slash (or over the length limit) before the rule existed could no longer be
    edited at all."""
    import core.api_fastapi  # noqa: F401
    from core.routes import content
    import core.spice_sets as ss
    saved = {}
    mgr = types.SimpleNamespace(set_exists=lambda n: n in ('sfw/nsfw', 'n' * 150),
                                save_set=lambda n, c: saved.update({n: c}) or True,
                                corrupt_error=None)
    monkeypatch.setattr(ss, 'spice_set_manager', mgr)
    # the open chat is on another set
    sm = types.SimpleNamespace(get_chat_settings=lambda: {'spice_set': 'other'})
    system = types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=sm))
    for name in ('sfw/nsfw', 'n' * 150):
        assert _post(content.save_custom_spice_set, {'name': name, 'categories': ['a']}, system=system)['name'] == name
    assert set(saved) == {'sfw/nsfw', 'n' * 150}
    with pytest.raises(HTTPException) as e:
        _post(content.save_custom_spice_set, {'name': 'new/one', 'categories': []}, system=system)
    assert e.value.status_code == 400 and 'new/one' not in saved


def test_a_new_toolset_cannot_take_one_of_the_files_own_keys(monkeypatch):
    """Keys starting with '_' are dropped when the file loads, and _migrations
    is the ledger of one-time adds: a toolset by that name replaced it."""
    import core.api_fastapi  # noqa: F401
    from core.routes import content
    import core.toolsets as ts
    saved = []
    monkeypatch.setattr(ts, 'toolset_manager', types.SimpleNamespace(
        toolset_exists=lambda n: False, save_toolset=lambda n, f: saved.append(n) or True))
    system = types.SimpleNamespace(llm_chat=types.SimpleNamespace(
        function_manager=types.SimpleNamespace(function_modules={})))
    for name in ('_migrations', '_x', 'a/b'):
        with pytest.raises(HTTPException) as e:
            _post(content.save_custom_toolset, {'name': name, 'functions': []}, system=system)
        assert e.value.status_code == 400
    assert saved == []


@pytest.mark.parametrize('handler, path', [
    ('delete_toolset', '/api/toolsets/<i>x</i> y'),
    ('delete_spice_set', '/api/spice-sets/sfw/nsfw'),
    ('delete_spice_category', '/api/spices/category/a/b'),
    ('rename_spice_category', '/api/spices/category/a/b'),
])
def test_a_stuck_name_with_a_slash_can_still_be_removed(handler, path):
    import core.api_fastapi  # noqa: F401
    from core.routes import content
    route = next(r for r in content.router.routes
                 if getattr(r, 'endpoint', None) is getattr(content, handler))
    assert route.path_regex.match(path), "the path reaches the handler with the slash in it"
