"""[REGRESSION_GUARD] In-app restore (Remembrance Stage 3).

The most destructive op in the app — it swaps the live user/ dir. These lock in:
extract-before-swap, the user.old/.prev rollback rotation, trusted symlink
restore, the result-file feedback, and the never-touch-user/-on-failure invariant.
"""
import json
import os
import tarfile

import pytest

from core import restore as R


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Point restore's module-level paths at an isolated temp tree."""
    ur = tmp_path / "user_restore"
    monkeypatch.setattr(R, "RESTORE_DIR", ur)
    monkeypatch.setattr(R, "MARKER", ur / "pending_restore.json")
    monkeypatch.setattr(R, "STAGED", ur / "pending.tar.gz")
    monkeypatch.setattr(R, "RESULT", ur / "last_restore_result.json")
    monkeypatch.setattr(R, "USER", tmp_path / "user")
    monkeypatch.setattr(R, "USER_NEW", tmp_path / "user.new")
    monkeypatch.setattr(R, "USER_OLD", tmp_path / "user.old")
    monkeypatch.setattr(R, "USER_OLD_PREV", tmp_path / "user.old.prev")
    return tmp_path


def _backup(d, name, content, symlink=None):
    su = d / ("src_" + name) / "user"
    su.mkdir(parents=True)
    (su / "f.txt").write_text(content)
    if symlink:
        (su / "plugins").mkdir()
        os.symlink(symlink, su / "plugins" / "drives")
    p = d / (name + ".tar.gz")
    with tarfile.open(p, "w:gz") as t:
        t.add(su, arcname="user")
    return p


def test_validate_accepts_user_root(env):
    assert "user" in R.validate_tar(_backup(env, "v", "x"))


def test_validate_rejects_no_user_root(env):
    su = env / "sx" / "notuser"
    su.mkdir(parents=True)
    (su / "a").write_text("x")
    p = env / "bad.tar.gz"
    with tarfile.open(p, "w:gz") as t:
        t.add(su, arcname="notuser")
    with pytest.raises(ValueError):
        R.validate_tar(p)


def test_full_swap_and_result(env):
    R.USER.mkdir()
    (R.USER / "f.txt").write_text("OLD")
    R.request_restore(_backup(env, "s", "NEW"), source="backup:test", trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / "f.txt").read_text() == "NEW"
    assert (R.USER_OLD / "f.txt").read_text() == "OLD"   # rollback kept
    assert not R.MARKER.exists()                          # consumed
    res = R.read_restore_result()
    assert res["ok"] is True and "test" in res["source"]


def test_rollback_rotation_keeps_original(env):
    R.USER.mkdir()
    (R.USER / "f.txt").write_text("GOOD")
    R.request_restore(_backup(env, "b1", "BAD1"), trusted=True)
    assert R.apply_pending_restore(lambda m: None)
    R.request_restore(_backup(env, "b2", "BAD2"), trusted=True)
    assert R.apply_pending_restore(lambda m: None)
    assert (R.USER / "f.txt").read_text() == "BAD2"
    assert (R.USER_OLD / "f.txt").read_text() == "BAD1"
    assert (R.USER_OLD_PREV / "f.txt").read_text() == "GOOD"  # original survives a double-restore


def test_restore_skips_symlinks(env):
    """Symlinks are skipped on restore (path leak / needs admin on Windows / not
    data) — real files still restore. War-campaign fix E."""
    R.USER.mkdir()
    R.request_restore(_backup(env, "sym", "x", symlink="/mnt/drive"), trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / "f.txt").read_text() == "x"          # real file restored
    assert not (R.USER / "plugins" / "drives").exists()    # symlink skipped


def test_failure_leaves_user_untouched(env):
    R.USER.mkdir()
    (R.USER / "f.txt").write_text("SAFE")
    R.request_restore(_backup(env, "f", "x"), trusted=True)
    R.STAGED.unlink()                                      # force the failure path
    assert R.apply_pending_restore(lambda m: None) is False
    assert (R.USER / "f.txt").read_text() == "SAFE"        # never touched
    assert R.read_restore_result()["ok"] is False


# ── the route's own staging function (core/routes/system.py) ──
# Nothing called it in a test. When the path registry removed restore.BASE
# (2.17.2) it still read that name, and both in-app restore routes answered 500
# until a plan scout read the line (2026-12-02).

def _backup_file(tmp_path):
    src = tmp_path / "src" / "user"
    (src / "history").mkdir(parents=True, exist_ok=True)
    (src / "history" / "chat.json").write_text("[]", encoding="utf-8")
    out = tmp_path / "a-backup.tar.gz"
    with tarfile.open(out, "w:gz") as tar:
        tar.add(src, arcname="user")
    return out


def test_the_restore_route_stages_a_backup(env, tmp_path, monkeypatch):
    import core.api_fastapi  # noqa: F401
    from core.routes import system
    monkeypatch.setattr(system, "_restore_staged", False)
    roots = system._stage_restore_from(_backup_file(tmp_path), "", "a test", trusted=True)
    assert "user" in roots
    assert R.MARKER.exists() and R.STAGED.exists(), "staged for the restart"
    assert system._restore_staged is True

    from fastapi import HTTPException
    with pytest.raises(HTTPException) as e:                 # one at a time
        system._stage_restore_from(_backup_file(tmp_path), "", "a second click", trusted=True)
    assert e.value.status_code == 409


def test_the_restore_route_refuses_while_an_old_runner_holds_the_folder(env, tmp_path, monkeypatch):
    """A runner from before the lock left user/ still holds user/.instance.lock."""
    import core.api_fastapi  # noqa: F401
    from core import paths, single_instance as si
    from core.routes import system
    from fastapi import HTTPException
    monkeypatch.setattr(system, "_restore_staged", False)
    asked = []
    monkeypatch.setattr(si, "legacy_lock_held", lambda root: asked.append(root) or True)
    with pytest.raises(HTTPException) as e:
        system._stage_restore_from(_backup_file(tmp_path), "", "a test", trusted=True)
    assert e.value.status_code == 409 and "Stop Sapphire fully" in e.value.detail
    assert asked == [paths.data_base()], "asked of the folder that holds user/"
    assert not R.MARKER.exists()


# ── the machine's config folder (v3 rung 4-9h) ──
# The managed image keeps it INSIDE the data folder (XDG_CONFIG_HOME=<user>/.config):
# the login (`secret_key`), the API tokens, the credential store and the salt
# that unscrambles it. It is the machine's, not the data's. A backup holds
# none (core/backup.py's privacy floor), and a restore neither brings one nor
# takes one away.

def _config(user, **files):
    cfg = user / '.config' / 'sapphire'
    cfg.mkdir(parents=True)
    for name, text in files.items():
        (cfg / name).write_text(text)
        os.chmod(cfg / name, 0o600)
    return cfg


def _archive_of(d, name, config=None):
    """An archive of a data folder; `config` = what it carries under user/.config/sapphire (None: nothing, as since 4-9h)."""
    su = d / ("src_" + name) / "user"
    su.mkdir(parents=True)
    (su / "f.txt").write_text("from the backup")
    if config is not None:
        _config(su, **config)
    p = d / (name + ".tar.gz")
    with tarfile.open(p, "w:gz") as t:
        t.add(su, arcname="user")
    return p


def _restore(env, archive):
    R.RESTORE_DIR.mkdir(parents=True, exist_ok=True)
    R.MARKER.write_text('{"staged": "%s", "source": "t"}' % archive)
    said = []
    return R.apply_pending_restore(log=said.append), said


LIVE = {'secret_key': 'todays-login-hash', 'credentials.json': '{"llm": "todays keys"}', '.scramble_salt': 'todays-salt',
        'api_tokens.json': '{"tokens": "todays"}'}


def test_a_restore_keeps_this_machines_login_and_keys(env):
    """An archive made since 4-9h holds no config folder. Swapped in as it
    is, the app came back with no `secret_key`: its setup page open, with no
    login, to whoever reached a hosted container first."""
    (env / "user").mkdir()
    (env / "user" / "f.txt").write_text("live data")
    _config(env / "user", **LIVE)
    ok, said = _restore(env, _archive_of(env, "new"))
    assert ok is True
    assert (env / "user" / "f.txt").read_text() == "from the backup"
    cfg = env / "user" / ".config" / "sapphire"
    assert {p.name: p.read_text() for p in cfg.iterdir()} == LIVE
    if os.name != 'nt':
        assert all(oct(p.stat().st_mode & 0o777) == '0o600' for p in cfg.iterdir()), "the keys came back readable by others"
    assert {p.name: p.read_text() for p in (env / "user.old" / ".config" / "sapphire").iterdir()} == LIVE, \
        "the rollback point keeps its own copy"
    assert any('config folder' in line for line in said)


def test_an_older_archives_config_folder_is_never_put_over_todays(env):
    """Before 4-9h a managed archive held the config folder it was made with:
    an old password, old keys, an old salt. Restored whole, they replaced
    today's (and the salt with them, so nothing saved since could be read)."""
    (env / "user").mkdir()
    _config(env / "user", **LIVE)
    old = {'secret_key': 'an-old-login-hash', 'credentials.json': '{"llm": "old keys"}', '.scramble_salt': 'an-old-salt',
           'left-over-from-then': 'x'}
    assert _restore(env, _archive_of(env, "old", config=old))[0] is True
    cfg = env / "user" / ".config" / "sapphire"
    assert {p.name: p.read_text() for p in cfg.iterdir()} == LIVE


def test_an_ordinary_install_gets_no_config_folder_from_an_archive(env):
    """Its config folder is outside user/ and is not touched. An archive made
    on a managed image must not plant that image's keys and the salt that
    opens them inside this data folder, where every later backup would take them."""
    (env / "user").mkdir()
    (env / "user" / "f.txt").write_text("live data")
    assert _restore(env, _archive_of(env, "managed", config={'credentials.json': 'theirs', '.scramble_salt': 'theirs'}))[0] is True
    assert (env / "user" / "f.txt").read_text() == "from the backup"
    assert not (env / "user" / ".config").exists()


def test_a_config_folder_that_cannot_be_carried_over_restores_nothing(env, monkeypatch):
    """Half of this is worse than none: user/ swapped and the login gone."""
    (env / "user").mkdir()
    (env / "user" / "f.txt").write_text("live data")
    _config(env / "user", **LIVE)
    for breakage in ('copy', 'differs'):
        if breakage == 'copy':
            monkeypatch.setattr(R.shutil, 'copytree', lambda *a, **k: (_ for _ in ()).throw(OSError('disk full')))
        else:
            monkeypatch.undo()
            monkeypatch.setattr(R, "RESTORE_DIR", env / "user_restore")
            for name, value in (("MARKER", "pending_restore.json"), ("STAGED", "pending.tar.gz"), ("RESULT", "last_restore_result.json")):
                monkeypatch.setattr(R, name, env / "user_restore" / value)
            for name, value in (("USER", "user"), ("USER_NEW", "user.new"), ("USER_OLD", "user.old"), ("USER_OLD_PREV", "user.old.prev")):
                monkeypatch.setattr(R, name, env / value)
            monkeypatch.setattr(R, '_same_files', lambda a, b: False)
        ok, said = _restore(env, _archive_of(env, "new-" + breakage))
        assert ok is False, breakage
        assert (env / "user" / "f.txt").read_text() == "live data", "user/ was swapped anyway"
        assert {p.name: p.read_text() for p in (env / "user" / ".config" / "sapphire").iterdir()} == LIVE
        assert not (env / "user.new").exists() and not (env / "user.old").exists()
        assert R.read_restore_result()['ok'] is False


def test_no_backup_holds_a_config_folder():
    from core.backup import _is_excluded, _privacy_excluded
    for rel in ('.config', '.config/sapphire/credentials.json', '.config/sapphire/.scramble_salt', '.config/sapphire/secret_key',
                '.config/pulse/cookie'):
        assert _privacy_excluded(rel) and _is_excluded(rel, []), rel
    for rel in ('config', 'my.config', 'notes/.config', 'plugin_state/x.config/y'):
        assert not _privacy_excluded(rel), rel


def test_a_config_folder_that_is_a_link_is_kept_as_the_same_link(env):
    """An operator keeps the machine's config somewhere else and links it in.
    The link is not in any archive: left out of the new tree, the app came
    back with no config folder at all."""
    elsewhere = env / "secrets-volume"
    (elsewhere / "sapphire").mkdir(parents=True)
    (elsewhere / "sapphire" / "secret_key").write_text("todays-login-hash")
    (env / "user").mkdir()
    os.symlink(elsewhere, env / "user" / ".config")
    assert _restore(env, _archive_of(env, "new"))[0] is True
    link = env / "user" / ".config"
    assert link.is_symlink() and os.readlink(link) == str(elsewhere)
    assert (link / "sapphire" / "secret_key").read_text() == "todays-login-hash"
    assert (elsewhere / "sapphire" / "secret_key").read_text() == "todays-login-hash", "what it points at is not touched"


def test_links_inside_the_config_folder_are_compared_as_links(env):
    (env / "user").mkdir()
    cfg = _config(env / "user", **LIVE)
    os.symlink("secret_key", cfg / "also-the-login")
    assert _restore(env, _archive_of(env, "new"))[0] is True
    assert os.readlink(env / "user" / ".config" / "sapphire" / "also-the-login") == "secret_key"


def test_what_an_old_archive_carried_is_said_when_it_is_left_out(env):
    (env / "user").mkdir()
    ok, said = _restore(env, _archive_of(env, "managed", config={'credentials.json': 'theirs'}))
    assert ok is True and any('left out' in line for line in said)
    ok, said = _restore(env, _archive_of(env, "plain"))
    assert ok is True and not any('config folder' in line for line in said), "nothing to say when there was none"


def test_a_leftover_that_cannot_be_removed_stops_the_restore_with_words(env, monkeypatch):
    (env / "user").mkdir()
    (env / "user" / "f.txt").write_text("live data")
    _config(env / "user", **LIVE)
    monkeypatch.setattr(R, 'rmtree_robust', lambda p: None)            # it swallows what it cannot delete
    ok, _said = _restore(env, _archive_of(env, "old", config={'credentials.json': 'theirs'}))
    assert ok is False and 'could not be removed' in R.read_restore_result()['error']
    assert (env / "user" / "f.txt").read_text() == "live data"


def test_a_data_folder_that_is_a_mounted_volume_refuses_a_restore_before_anything_is_staged(env, monkeypatch):
    """A container's data volume mounted AT user/ cannot be renamed aside.
    The swap failed after the restart, every time, with "Device or resource
    busy", while the docs said restore works the same in Docker."""
    (env / "user").mkdir()
    archive = _backup(env, "m", "x")
    assert R.cannot_swap() == ''
    monkeypatch.setattr(os.path, 'ismount', lambda p: str(p) == str(env / "user"))
    assert 'mounted volume' in R.cannot_swap()
    with pytest.raises(RuntimeError, match='mounted volume'):
        R.request_restore(archive, source="backup:test", trusted=True)
    assert not R.MARKER.exists() and not R.STAGED.exists() and archive.exists(), "something was staged all the same"
    import inspect
    import core.api_fastapi  # noqa: F401
    import core.routes.system as rs
    assert 'restore_mod.cannot_swap()' in inspect.getsource(rs._stage_restore_from)


def test_the_config_folders_name_follows_where_the_install_keeps_it(env, monkeypatch):
    import core.setup as setup
    monkeypatch.setattr(setup, 'CONFIG_DIR', env / 'user' / 'cfg' / 'sapphire')
    assert R.config_name() == 'cfg'
    monkeypatch.setattr(setup, 'CONFIG_DIR', env / 'elsewhere' / 'sapphire')
    assert R.config_name() == '.config'
    # and such a folder is carried over too
    monkeypatch.setattr(setup, 'CONFIG_DIR', env / 'user' / 'cfg' / 'sapphire')
    (env / "user" / "cfg" / "sapphire").mkdir(parents=True)
    (env / "user" / "cfg" / "sapphire" / "secret_key").write_text("todays-login-hash")
    assert _restore(env, _archive_of(env, "new"))[0] is True
    assert (env / "user" / "cfg" / "sapphire" / "secret_key").read_text() == "todays-login-hash"


# ── what a backup does not hold, a restore does not touch (2026-12-09) ──

def _rules(monkeypatch, patterns=()):
    """The backup's rule with one plugin declaring media, and the person's own patterns."""
    from core import backup
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(backup, '_RULES', [0.0, ()])
    monkeypatch.setattr(plugin_loader, 'get_all_plugin_info', lambda: [
        {'name': 'musicvideo', 'band': 'user', 'manifest': {'capabilities': {
            'settings': [{'key': 'backup_videos', 'type': 'boolean'}, {'key': 'backup_working', 'type': 'boolean'}],
            'backup_media': [{'path': '', 'files': ['*.mp4'], 'setting': 'backup_videos'},
                             {'path': '_sets', 'setting': 'backup_working'}]}}}])
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {})
    monkeypatch.setattr(backup, '_exclude_patterns_setting', lambda: list(patterns))


def _tree(root, files):
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


LIVE_TREE = {
    'f.txt': 'OLD', 'memory/mind.db': 'old memory',
    'models/hf/big.bin': 'forty gigabytes', 'browser/Default/Cookies': 'logins',
    'musicvideo/song/song.mp4': 'the finished video', 'musicvideo/song/state.json': 'old project',
    'musicvideo/_sets/still.png': 'a working still', 'comfyui/outputs/a.png': 'a picture',
    'piper-voices/a.onnx': 'a voice', 'mcp-persona.token': 'a token', 'plugin_state/x.json.tmp.1a2b': 'half written',
}


def test_the_list_of_what_stays_is_the_backups_own_rule(env, monkeypatch):
    _rules(monkeypatch, patterns=['piper-voices'])
    _tree(R.USER, LIVE_TREE)
    assert sorted(R.left_out_now()) == ['browser', 'comfyui/outputs', 'mcp-persona.token', 'models', 'musicvideo/_sets',
                                        'musicvideo/song/song.mp4', 'piper-voices']
    monkeypatch.setattr('core.backup._excluded_why', lambda rel, p: (_ for _ in ()).throw(RuntimeError('boom')))
    assert R.left_out_now() == [], "a list that cannot be made is empty: the restore is the plain swap it was"


def test_a_restore_leaves_in_place_what_a_backup_never_holds(env, monkeypatch):
    """It swapped the whole folder: models, the browser's logins, a plugin's media, the person's excluded folders
    and this machine's tokens all went into user.old, and the third restore after that deleted them."""
    _rules(monkeypatch, patterns=['piper-voices'])
    _tree(R.USER, LIVE_TREE)
    src = env / 'src' / 'user'
    _tree(src, {'f.txt': 'NEW', 'memory/mind.db': 'restored memory', 'musicvideo/song/state.json': 'restored project'})
    arc = env / 'b.tar.gz'
    with tarfile.open(arc, 'w:gz') as t:
        t.add(src, arcname='user')
    R.request_restore(arc, source='backup:test', trusted=True)
    said = []
    assert R.apply_pending_restore(said.append) is True
    read = lambda rel: (R.USER / rel).read_text()
    assert read('f.txt') == 'NEW' and read('memory/mind.db') == 'restored memory', "what the archive holds is restored"
    assert read('musicvideo/song/state.json') == 'restored project'
    assert read('models/hf/big.bin') == 'forty gigabytes' and read('browser/Default/Cookies') == 'logins'
    assert read('musicvideo/song/song.mp4') == 'the finished video' and read('musicvideo/_sets/still.png') == 'a working still'
    assert read('comfyui/outputs/a.png') == 'a picture' and read('piper-voices/a.onnx') == 'a voice' and read('mcp-persona.token') == 'a token'
    assert not (R.USER / 'plugin_state').exists(), "a half-written file is not carried"
    assert (R.USER_OLD / 'f.txt').read_text() == 'OLD' and (R.USER_OLD / 'memory/mind.db').read_text() == 'old memory', "the rollback copy"
    assert not (R.USER_OLD / 'models').exists() and not (R.USER_OLD / 'musicvideo/song/song.mp4').exists(), "moved, not copied"
    res = R.read_restore_result()
    assert res['ok'] is True and res['kept'] == 7 and res['left'] == 0 and res['not_kept'] == []
    assert any('7 folder(s) and file(s) that backups never hold stayed in place' in line for line in said)


def test_where_the_archive_holds_a_left_out_path_the_archives_copy_is_restored(env, monkeypatch):
    """A backup made BEFORE the folder was left out still holds it: that copy is what a restore of it means."""
    _rules(monkeypatch)
    _tree(R.USER, {'musicvideo/song/song.mp4': 'todays cut', 'models/x.bin': 'm'})
    src = env / 'src' / 'user'
    _tree(src, {'musicvideo/song/song.mp4': 'last weeks cut'})
    arc = env / 'b.tar.gz'
    with tarfile.open(arc, 'w:gz') as t:
        t.add(src, arcname='user')
    R.request_restore(arc, source='backup:old', trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert (R.USER / 'musicvideo/song/song.mp4').read_text() == 'last weeks cut'
    assert (R.USER_OLD / 'musicvideo/song/song.mp4').read_text() == 'todays cut', "nothing is thrown away: it is in user.old"
    assert (R.USER / 'models/x.bin').read_text() == 'm'
    res = R.read_restore_result()
    assert res['kept'] == 1 and res['left'] == 1, "said: one stayed, one was the archive's to restore"


def test_only_paths_inside_the_data_folder_are_moved_and_one_failure_stops_nothing(env, monkeypatch):
    old, new = env / 'old', env / 'new'
    _tree(old, {'models/x.bin': 'm', 'a/b.mp4': 'v', 'stuck/c.mp4': 's'})
    new.mkdir()
    (env / 'outside.txt').write_text('not ours')
    real = R.replace_with_retry
    def sticky(src, dst, **k):
        if 'stuck' in str(src):
            raise PermissionError('held open')
        return real(src, dst, **k)
    monkeypatch.setattr(R, 'replace_with_retry', sticky)
    said = []
    got = R._keep_in_place(['models', 'a/b.mp4', 'stuck/c.mp4', '../outside.txt', '/etc/passwd', 'a//b', '', 7, 'gone/never.bin'],
                           old, new, said.append)
    assert got['kept'] == 2 and (new / 'models/x.bin').exists() and (new / 'a/b.mp4').exists()
    assert (old / 'stuck/c.mp4').exists() and any("'stuck/c.mp4'" in line and 'user.old' in line for line in said)
    assert got['failed'] == ['stuck/c.mp4', '../outside.txt', '/etc/passwd', 'a//b'], "what could not be kept is NAMED, never dropped unsaid"
    assert (env / 'outside.txt').exists() and not (new / 'outside.txt').exists()
    assert R._keep_in_place(None, old, new)['kept'] == 0 and R._keep_in_place('models', old, new)['kept'] == 0


def test_a_restore_asked_for_by_an_older_marker_is_the_plain_swap(env):
    R.USER.mkdir()
    (R.USER / 'f.txt').write_text('OLD')
    _tree(R.USER, {'models/x.bin': 'm'})
    arc = _backup(env, 's', 'NEW')
    R.request_restore(arc, source='backup:test', trusted=True)
    info = json.loads(R.MARKER.read_text())
    info.pop('keep')
    R.MARKER.write_text(json.dumps(info))
    assert R.apply_pending_restore(lambda m: None) is True
    assert not (R.USER / 'models').exists() and (R.USER_OLD / 'models/x.bin').exists()
    assert R.read_restore_result()['kept'] == 0


def test_a_folder_the_archive_holds_part_of_is_merged_not_skipped(env, monkeypatch):
    """An older backup made while "include in backups" was on holds part of the folder. The keep step saw the folder
    in the restored tree and skipped ALL of the live one: everything made since stayed only in user.old, unsaid,
    and two restores later it was deleted (the re-check of 2026-12-09)."""
    old, new = env / 'old', env / 'new'
    _tree(old, {'comfyui/outputs/monday.png': 'monday, newer edit', 'comfyui/outputs/friday.png': 'made since',
                'comfyui/outputs/sets/a.png': 'made since too'})
    _tree(new, {'comfyui/outputs/monday.png': 'monday, as the archive holds it'})
    said = []
    got = R._keep_in_place(['comfyui/outputs'], old, new, said.append)
    assert (new / 'comfyui/outputs/friday.png').read_text() == 'made since' and (new / 'comfyui/outputs/sets/a.png').exists()
    assert (new / 'comfyui/outputs/monday.png').read_text() == 'monday, as the archive holds it', "the archive's copy is the one restored"
    assert (old / 'comfyui/outputs/monday.png').read_text() == 'monday, newer edit', "and the newer one is not thrown away"
    assert got == {'kept': 2, 'left': 1, 'failed': []}


def test_a_files_own_name_is_no_reason_to_leave_it_behind(env):
    """Names come from the live folder: a colon, a backslash or a tilde is a file's name on Linux."""
    old, new = env / 'old', env / 'new'
    names = ['renders/take 10:30.mp4', 'renders/a\\b.mp4', '~drafts/x.mp4', 'notes: old/y.mp4']
    _tree(old, {n: 'v' for n in names})
    new.mkdir()
    got = R._keep_in_place(list(names), old, new)
    assert got == {'kept': 4, 'left': 0, 'failed': []} and all((new / n).exists() for n in names)


def test_a_link_stays_too_since_no_backup_holds_one(env, monkeypatch):
    _rules(monkeypatch)
    _tree(R.USER, {'f.txt': 'x', 'plugins/real/plugin.json': '{}'})
    (env / 'elsewhere').mkdir()
    os.symlink(env / 'elsewhere', R.USER / 'plugins' / 'linked-plugin')
    os.symlink(R.USER / 'f.txt', R.USER / 'shortcut.txt')
    assert sorted(R.left_out_now()) == ['plugins/linked-plugin', 'shortcut.txt']
    arc = _backup(env, 's', 'NEW')
    R.request_restore(arc, source='backup:test', trusted=True)
    assert R.apply_pending_restore(lambda m: None) is True
    assert os.path.islink(R.USER / 'plugins' / 'linked-plugin') and os.path.islink(R.USER / 'shortcut.txt')


def test_what_could_not_be_kept_is_in_the_result_and_a_keep_a_stop_cut_short_is_finished(env, monkeypatch):
    _rules(monkeypatch)
    _tree(R.USER, {'f.txt': 'OLD', 'models/a.bin': 'm', 'musicvideo/song/song.mp4': 'v'})
    arc = _backup(env, 's', 'NEW')
    R.request_restore(arc, source='backup:test', trusted=True)
    real = R.replace_with_retry
    def sticky(src, dst, **k):
        if str(src).endswith('song.mp4'):
            raise PermissionError('held open')
        return real(src, dst, **k)
    monkeypatch.setattr(R, 'replace_with_retry', sticky)
    assert R.apply_pending_restore(lambda m: None) is True
    res = R.read_restore_result()
    assert res['ok'] is True and res['kept'] == 1 and res['not_kept'] == ['musicvideo/song/song.mp4'] and res['not_kept_count'] == 1
    assert not R._keep_marker().exists()
    # a stop between the swap and the keep step: the list is on disk, and the next start finishes it
    monkeypatch.setattr(R, 'replace_with_retry', real)
    R._keep_marker().write_text(json.dumps({'keep': ['musicvideo/song/song.mp4'], 'source': 'backup:test'}))
    assert R.apply_pending_restore(lambda m: None) is None, "no restore was asked for"
    assert (R.USER / 'musicvideo/song/song.mp4').read_text() == 'v' and not R._keep_marker().exists()
    assert R.read_restore_result()['kept'] == 1
