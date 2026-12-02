"""[REGRESSION_GUARD] In-app restore (Remembrance Stage 3).

The most destructive op in the app — it swaps the live user/ dir. These lock in:
extract-before-swap, the user.old/.prev rollback rotation, trusted symlink
restore, the result-file feedback, and the never-touch-user/-on-failure invariant.
"""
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
