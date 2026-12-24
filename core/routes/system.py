# core/routes/system.py - Backup, audio devices, continuity, avatars, system restart/shutdown
import asyncio
import json
import os
import threading
import time
import logging
from pathlib import Path

from fastapi import APIRouter, Request, Depends, HTTPException, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse

import config
from core.http_words import server_error
from core.auth import require_login, require_browser, token_caller
from core.api_fastapi import get_system
from core import acting, paths

logger = logging.getLogger(__name__)

router = APIRouter()

PROJECT_ROOT = Path(__file__).parent.parent.parent
STATIC_DIR = PROJECT_ROOT / "interfaces" / "web" / "static"


# =============================================================================
# OPTIONAL SETS (core/extras.py): installed into her environment when a page
# first needs one. Only the sets named there, plus `plugin:<name>` built from a
# plugin's own manifest; nothing from a request reaches pip.
# =============================================================================

@router.get("/api/system/extras")
async def extras_status(request: Request, _=Depends(require_login)):
    from core import extras
    return {"extras": await asyncio.to_thread(extras.status)}


@router.get("/api/system/extras/{name}")
async def extras_state(name: str, request: Request, _=Depends(require_login)):
    from core import extras
    if not await asyncio.to_thread(extras.known, name):
        raise HTTPException(status_code=404, detail=f"There is no optional set called '{name}'.")
    st = await asyncio.to_thread(extras.state, name)
    st['set'] = await asyncio.to_thread(extras.describe, name)   # a plugin's set is not in the status() list
    return st


@router.post("/api/system/extras/{name}/install")
async def extras_install(name: str, request: Request, _=Depends(require_browser)):
    from core import extras
    try:
        return await asyncio.to_thread(extras.start, name)
    except extras.ExtraError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/api/system/acting")
async def acting_state(_=Depends(require_login)):
    """Where work reached a turn, a tool or a person's data with nobody acting
    since this process started ({place: times}), and whether that is refused."""
    from core import acting
    return {"refusing": acting.refusing(), "places": acting.missing()}


@router.put("/api/system/acting")
async def acting_refuse(request: Request, _=Depends(require_browser)):
    """{"refusing": true|false}: refuse work that names nobody, for this
    process only (a restart always comes back off). A person at their screen:
    it can stop a house loop nobody has named yet."""
    from core import acting
    try:
        data = await request.json()
    except Exception:
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("refusing"), bool):
        raise HTTPException(status_code=422, detail='Send {"refusing": true} or {"refusing": false}.')
    return {"refusing": acting.refuse(data["refusing"]), "places": acting.missing()}


@router.get("/api/system/gpu")
async def gpu_state(request: Request, refresh: bool = False, _=Depends(require_login)):
    """Whether this torch can use the NVIDIA card: the boot probe's verdict,
    re-probed in the background when refresh is set (read again later)."""
    from core import gpu_status, gpu_install
    from core.settings_manager import settings
    if refresh:
        gpu_status.start_background(refresh=True)
    out = gpu_status.peek()
    out['install'] = gpu_install.plan(out, managed=settings.is_managed())   # what the button would do, or None
    out['pending'] = gpu_install.pending()
    out['last_install'] = gpu_install.last_result()
    try:
        report = getattr(get_system().whisper_client, 'report', None)
    except Exception:       # no system yet: torch's half of the answer still stands
        report = None
    out['whisper'] = report() if report else None       # Whisper has its own library: torch's verdict can't speak for it
    return out


@router.post("/api/system/gpu/install")
async def gpu_install_request(request: Request, _=Depends(require_login)):
    """Queue the GPU torch install and restart. pip runs in the runner's window
    before sapphire.py exists: a loaded torch DLL cannot be replaced on Windows."""
    from core import gpu_status, gpu_install
    from core.settings_manager import settings
    from core.api_fastapi import get_restart_callback
    p = gpu_install.plan(gpu_status.peek(), managed=settings.is_managed())
    if not p:
        raise HTTPException(status_code=400, detail="There is nothing to install for this box.")
    callback = get_restart_callback()
    if not callback:
        raise HTTPException(status_code=503, detail="Restart is not available in this run mode.")
    gpu_install.request(p['index'])
    from core import notify as _notify
    _notify.restarting(f"installing GPU torch ({p['index']})")
    callback()
    return {"status": "restarting", "index": p['index']}


# =============================================================================
# BACKUP ROUTES
# =============================================================================

@router.get("/api/backup/list")
async def list_backups(request: Request, _=Depends(require_login)):
    """List all backups."""
    from core.backup import backup_manager
    return {"backups": backup_manager.list_backups()}


@router.get("/api/backup/health")
async def backup_health(request: Request, _=Depends(require_login)):
    """Backup trust at a glance (negspace N11, 2026-08-31): sentinel halt,
    scheduler-thread liveness, newest backup age, last scheduled result."""
    from core.backup import backup_manager
    return backup_manager.health_summary()


@router.post("/api/backup/send")
async def send_backup(request: Request, _=Depends(require_login)):
    """Send one local backup (the newest unless named) to every device that
    holds backups, sealed first; answers at once, the health door says when
    it landed (2026-10-06)."""
    from core import backup_targets
    from core.backup import BackupRefused
    try:
        data = await request.json()
    except Exception:
        data = {}
    try:
        filename, labels = backup_targets.send_async((data or {}).get('filename') or None)
    except BackupRefused as e:
        raise HTTPException(status_code=409 if 'Already sending' in str(e) else 400, detail=str(e))
    return {"status": "sending", "filename": filename, "targets": labels}


@router.post("/api/backup/create")
async def create_backup(request: Request, _=Depends(require_login)):
    """Create a backup."""
    from core.backup import backup_manager
    data = await request.json() or {}
    backup_type = data.get('type', 'manual')
    if backup_type not in ('daily', 'weekly', 'monthly', 'manual'):
        raise HTTPException(status_code=400, detail="Invalid backup type")
    if backup_type != 'manual' and token_caller(request):
        # each create rotates its own tier: seven `daily` creates aged out every real daily (4T-0)
        raise HTTPException(status_code=403, detail="An API token makes manual backups. The daily, weekly and monthly ones are the schedule's.")

    # Hold the backup lock across create + rotate so this manual trigger
    # can't interleave with the 3am scheduled cycle. Witch-hunt 2026-04-21
    # finding R5 — without this, overlapping runs could delete an in-flight
    # partial via rotation mtime sort.
    # Health gate: don't create new backups while corruption sentinels are
    # active — the whole point is to preserve last-known-good. R1.
    if backup_manager._active_corruption_sentinels():
        raise HTTPException(status_code=409, detail=(
            "Corruption sentinel active — backup creation halted to preserve "
            "last-known-good tarballs. See user/health/CORRUPT_*.flag."
        ))
    def _make():
        with backup_manager._backup_op_lock:
            fn = backup_manager.create_backup(backup_type)
            if fn:
                backup_manager.rotate_backups(hold=bool(backup_manager.last_backup_omitted))
            return fn
    # A thread, never the event loop: a backup takes minutes on a big user/
    # (longer under Windows AV), and waiting on the lock behind the 3am run
    # froze the UI, voice and satellites for all of it (hunt 19).
    filename = await asyncio.to_thread(_make)
    if filename:
        return {"status": "success", "filename": filename,
                "omitted": backup_manager.last_backup_omitted}
    # A refusal with a reason (encryption on, no password) beats a bare 500.
    reason = backup_manager.last_backup_error
    if reason:
        raise HTTPException(status_code=400, detail=reason)
    # Explain the most common failure: nothing left after exclusions.
    try:
        if backup_manager.estimate_size().get("total_bytes", 1) == 0:
            raise HTTPException(status_code=400, detail="Backup would be empty — your exclude "
                                "patterns match every file. Check 'Exclude from backups'.")
    except HTTPException:
        raise
    except Exception:
        pass
    raise HTTPException(status_code=500, detail="Backup creation failed")


@router.delete("/api/backup/delete/{filename}")
async def delete_backup(filename: str, request: Request, _=Depends(require_browser)):
    """Delete a backup."""
    from core.backup import backup_manager
    if backup_manager.delete_backup(filename):
        return {"status": "success", "deleted": filename}
    else:
        raise HTTPException(status_code=404, detail="Backup not found")


@router.get("/api/backup/download/{filename}")
async def download_backup(filename: str, request: Request, _=Depends(require_login)):
    """Download a backup."""
    from core.backup import backup_manager
    filepath = backup_manager.get_backup_path(filename)
    if filepath:
        return FileResponse(filepath, filename=filename, media_type='application/gzip')
    else:
        raise HTTPException(status_code=404, detail="Backup not found")


@router.put("/api/backup/password")
async def set_backup_password(request: Request, _=Depends(require_browser)):
    """Set (or clear with '') THE backup password — one password for encrypted
    local backups, device/path targets and the Remembrance vault. Stored
    scrambled in ~/.config/sapphire (machine-bound), never inside user/.
    Moved here from the Remembrance panel 2026-10-06 (one home, DRY)."""
    from core.credentials_manager import credentials
    data = await request.json() or {}
    pw = data.get("password", "")
    if not isinstance(pw, str):
        raise HTTPException(status_code=400, detail="password must be a string")
    if not credentials.set_backup_password(pw):
        raise HTTPException(status_code=500, detail="Failed to store the password")
    return {"ok": True, "status": credentials.backup_password_status()}


@router.post("/api/backup/estimate")
async def estimate_backup(request: Request, _=Depends(require_login)):
    """Estimate the uncompressed backup size with the given (live/unsaved)
    exclude patterns + a per-folder breakdown — for tuning excludes on the page."""
    from core.backup import backup_manager
    data = await request.json() or {}
    patterns = data.get("patterns")
    if patterns is not None and not isinstance(patterns, list):
        patterns = None
    extra = data.get("extra_patterns")
    if not isinstance(extra, list):
        extra = []
    clean = None if patterns is None else [str(p).strip() for p in patterns if str(p).strip()]
    extra = [str(p).strip() for p in extra if str(p).strip()]
    # On a worker thread: it walks the whole data folder (the page asks on
    # opening now), and on the event loop every voice turn and page waited for it.
    return await asyncio.to_thread(backup_manager.estimate_size, patterns=clean, extra_patterns=extra)


def _schedule_restart():
    """Trigger a restart shortly after the response flushes (mirrors the update
    route). main.py applies the staged restore before re-spawning sapphire.py."""
    import asyncio
    from core.api_fastapi import get_restart_callback
    cb = get_restart_callback()
    if not cb:
        raise HTTPException(status_code=503, detail="Restart not available — cannot apply restore")

    async def _delayed():
        await asyncio.sleep(0.8)
        try:
            cb()
        except Exception:
            pass
    from core import notify as _notify
    _notify.restarting("applying a restore")
    asyncio.create_task(_delayed())


_restore_lock = threading.Lock()
_restore_staged = False         # one staged and the restart under way: nothing more until it lands


def _stage_restore_from(source_path, password: str, source_label: str, trusted: bool = False):
    """One restore at a time (the staging runs on a thread now, so two clicks
    could interleave their marker and archive), and never while a runner from
    before the lock left user/ still holds user/.instance.lock: the swap would
    only fail after the restart, with a hint that can't help (hunt 20)."""
    global _restore_staged
    from core import restore as restore_mod
    from core.single_instance import legacy_lock_held
    if legacy_lock_held(paths.data_base()):         # the folder that holds user/ (restore's own BASE went with the path registry)
        raise HTTPException(status_code=409, detail=(
            "This Sapphire was last started before an update that changed how it guards against running "
            "twice, and that old start still holds a file inside user/, so a restore can't swap the "
            "folder. Stop Sapphire fully (launcher Stop, or the service), start it again, then restore."))
    why = restore_mod.cannot_swap()                 # a data folder that is a mounted volume: said now, not after a restart
    if why:
        raise HTTPException(status_code=409, detail=why)
    if _restore_staged or not _restore_lock.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="A restore is already under way. Wait for Sapphire to restart.")
    try:
        roots = _stage_restore_inner(source_path, password, source_label, trusted)
        _restore_staged = True
        return roots
    finally:
        _restore_lock.release()


def _stage_restore_inner(source_path, password: str, source_label: str, trusted: bool = False):
    """Decrypt (if needed), validate (real tar.gz rooted at user/), and stage the
    backup for a restart-time swap. Returns the archive's top-level entries.
    `trusted` = the user's own backup (faithful extract); False = uploaded (strict).
    Raises HTTPException on any problem (wrong password, not a backup, etc.)."""
    import tarfile
    import uuid
    from core import backup_crypto
    from core import restore as restore_mod
    restore_mod.RESTORE_DIR.mkdir(parents=True, exist_ok=True)
    tar_path = restore_mod.RESTORE_DIR / f"staging.{uuid.uuid4().hex}.tar.gz"

    try:
        if backup_crypto.is_encrypted_backup(source_path):
            if not password:
                raise HTTPException(status_code=400, detail="This backup is encrypted — a password is required")
            try:
                backup_crypto.decrypt_file(source_path, tar_path, password)
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        else:
            import shutil as _sh
            _sh.copy2(source_path, tar_path)
        try:
            tar_path.chmod(0o600)  # plaintext at rest — restrict before it lingers
        except OSError:
            pass

        try:
            roots = restore_mod.validate_tar(tar_path)
        except restore_mod.NewerBackup as e:
            raise HTTPException(status_code=409, detail=str(e))     # a good backup, from a newer Sapphire: its own words
        except (ValueError, tarfile.TarError) as e:
            raise HTTPException(status_code=400, detail=f"That file isn't a Sapphire backup, or it's damaged. "
                                                        f"Pick a .sapphirebak file made by Backup Now ({e}).")

        restore_mod.request_restore(tar_path, source=source_label, trusted=trusted)
        return roots
    except HTTPException:
        raise
    except Exception as e:
        # Any unexpected failure (corrupt header, disk, etc.) → clean 400, not 500.
        raise HTTPException(status_code=400, detail=f"Sapphire couldn't read that backup. It may be damaged, "
                                                    f"or the disk is full ({e}).")
    finally:
        # Never leak the plaintext staging file on a failure (success moved it away).
        if tar_path.exists():
            tar_path.unlink(missing_ok=True)


@router.post("/api/backup/restore")
async def restore_backup(request: Request, _=Depends(require_browser)):
    """Restore one of the existing backups over user/. Validates + decrypts (if
    encrypted), stages it, and restarts — main.py swaps user/ before sapphire
    re-spawns (the current user/ is kept as user.old for rollback)."""
    from core.backup import backup_manager
    data = await request.json() or {}
    filename = data.get("filename")
    password = data.get("password", "")
    if not filename:
        raise HTTPException(status_code=400, detail="filename required")
    path = backup_manager.get_backup_path(filename)
    if not path:
        raise HTTPException(status_code=404, detail="Backup not found")
    roots = await asyncio.to_thread(_stage_restore_from, path, password, f"backup:{filename}", True)
    _schedule_restart()
    return {"status": "restoring", "roots": roots}


@router.post("/api/backup/restore-upload")
async def restore_backup_upload(request: Request, file: UploadFile = File(...),
                                password: str = Form(""), _=Depends(require_browser)):
    """Restore from an uploaded .tar.gz / .sapphirebak of a user/ folder."""
    import uuid
    from core import restore as restore_mod
    restore_mod.RESTORE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = restore_mod.RESTORE_DIR / f"upload.{uuid.uuid4().hex}.tmp"   # per-request → no collision
    try:
        with open(tmp, "wb") as f:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                f.write(chunk)
        try:
            tmp.chmod(0o600)
        except OSError:
            pass
        roots = await asyncio.to_thread(_stage_restore_from, tmp, password, f"upload:{file.filename}")
    finally:
        tmp.unlink(missing_ok=True)
    _schedule_restart()
    return {"status": "restoring", "roots": roots}


@router.get("/api/backup/restore-result")
async def get_restore_result(request: Request, _=Depends(require_login)):
    """Outcome of the last restore, for the post-reboot banner. {} if none."""
    from core import restore as restore_mod
    return restore_mod.read_restore_result(clear=False) or {}


@router.delete("/api/backup/restore-result")
async def clear_restore_result(request: Request, _=Depends(require_login)):
    """Dismiss the restore-result banner."""
    from core import restore as restore_mod
    restore_mod.read_restore_result(clear=True)
    return {"status": "cleared"}


# =============================================================================
# AUDIO DEVICE ROUTES
# =============================================================================

@router.get("/api/audio/devices")
async def get_audio_devices(request: Request, _=Depends(require_login)):
    """Get audio devices."""
    from core.audio import get_device_manager
    from core.audio import backend as _audio_backend
    dm = get_device_manager()
    devices = dm.query_devices(force_refresh=True)

    input_devices = []
    output_devices = []

    for dev in devices:
        dev_info = {'index': dev.index, 'name': dev.name}
        if dev.max_input_channels > 0:
            input_devices.append({**dev_info, 'channels': dev.max_input_channels, 'sample_rate': int(dev.default_samplerate), 'is_default': dev.is_default_input})
        if dev.max_output_channels > 0:
            output_devices.append({**dev_info, 'channels': dev.max_output_channels, 'sample_rate': int(dev.default_samplerate), 'is_default': dev.is_default_output})

    return {
        'input': input_devices,
        'output': output_devices,
        'configured_input': getattr(config, 'AUDIO_INPUT_DEVICE', None),
        'configured_output': getattr(config, 'AUDIO_OUTPUT_DEVICE', None),
        # None when PortAudio is up; the detached reason otherwise (headless/VM, no sound server)
        'backend_error': _audio_backend.error(),
    }


def _quiesce_wakeword(system):
    """Stop the LISTEN THREAD before touching its stream. The old flow
    called pause_recording() straight from the HTTP worker — Pa_StopStream
    landing on a reader blocked in Pa_ReadStream (which it is >90% of wall
    time) is undefined behavior, not an exception (hunt 2026-08-17 K4).
    Returns (listener_stopped, stream_paused) for _resume_wakeword."""
    listener_stopped = False
    try:
        det = getattr(system, 'wake_detector', None)
        if det is not None and getattr(det, 'running', False):
            det.stop_listening()
            listener_stopped = True
    except Exception:
        pass
    paused = False
    try:
        rec = getattr(system, 'wake_word_recorder', None)
        if rec and hasattr(rec, 'pause_recording'):
            paused = rec.pause_recording()
            if paused:
                time.sleep(0.3)
    except Exception:
        pass
    return listener_stopped, paused


def _resume_wakeword(system, listener_stopped, paused):
    if paused:
        try:
            time.sleep(0.2)
            system.wake_word_recorder.resume_recording()
        except Exception:
            pass
    if listener_stopped:
        try:
            det, rec = system.wake_detector, system.wake_word_recorder
            det.start_listening()
            # A wake turn that ended while the wake word was held here found
            # `running` False: it left the microphone closed and its thread
            # ended, so the start above found no stream and gave up quietly,
            # deaf while every status said ON (hunt 2026-11-16). Reopen it.
            if not getattr(det, 'running', True) and rec.get_stream() is None:
                if rec.start_recording_settled():
                    det.start_listening()
                else:
                    logger.error("[AUDIO] the wake word's microphone did not reopen after an audio test")
        except Exception as e:
            logger.warning(f"[AUDIO] the wake word did not resume after an audio test: {e!r}")


@router.post("/api/audio/test-input")
async def test_audio_input(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Test audio input device."""
    import asyncio
    data = await request.json() or {}
    device_index = data.get('device_index')
    duration = min(data.get('duration', 3.0), 5.0)

    if device_index == 'auto' or device_index == '':
        device_index = None
    elif device_index is not None:
        try:
            device_index = int(device_index)
        except (ValueError, TypeError):
            device_index = None

    def _test_input():
        from core.audio import get_device_manager, classify_audio_error
        listener_stopped, wakeword_paused = _quiesce_wakeword(system)
        try:
            dm = get_device_manager()
            return dm.test_input_device_safe(device_index=device_index, duration=duration)
        except Exception as e:
            return {'success': False, 'error': classify_audio_error(e)}
        finally:
            _resume_wakeword(system, listener_stopped, wakeword_paused)

    import asyncio
    return await asyncio.to_thread(_test_input)


def play_test_tone(system, device_index=None, duration=0.5, frequency=440):
    """A short tone on an output device (None = the system default): the
    speaker test of Settings > Audio and of Easy setup. Blocks while it plays."""
    import numpy as np
    from core.audio.backend import sd

    # Pause wakeword stream to avoid audio device conflict
    listener_stopped, wakeword_paused = _quiesce_wakeword(system)

    try:
        sample_rate = None
        default_rate = 44100
        if device_index is not None:
            try:
                dev_info = sd.query_devices(device_index)
                default_rate = int(dev_info['default_samplerate'])
            except Exception:
                pass

        for rate in [default_rate, 48000, 44100, 32000, 24000, 22050, 16000]:
            try:
                stream = sd.OutputStream(device=device_index, samplerate=rate, channels=1, dtype=np.float32)
                stream.close()
                sample_rate = rate
                break
            except Exception:
                continue

        if sample_rate is None:
            return {'success': False, 'error': "That speaker didn't accept any common sample rate. Pick another output device."}

        t = np.linspace(0, duration, int(sample_rate * duration), False)
        tone = np.sin(2 * np.pi * frequency * t)
        fade_samples = int(sample_rate * 0.02)
        fade_in = np.linspace(0, 1, fade_samples)
        fade_out = np.linspace(1, 0, fade_samples)
        tone[:fade_samples] *= fade_in
        tone[-fade_samples:] *= fade_out
        tone = (tone * 0.5 * 32767).astype(np.int16)

        try:
            sd.play(tone, sample_rate, device=device_index)
            # never sd.wait(): a device that vanishes mid-play (a Bluetooth
            # headset, a USB unplug) can stop the finished callback, and the
            # wait then held this thread - and the paused wakeword - forever
            import time as _t
            _t.sleep(duration + 0.3)
            sd.stop()
        except Exception as e:
            from core.audio.errors import classify_audio_error
            logger.warning(f"[AUDIO] test-output failed: {e!r}")
            return {'success': False, 'error': classify_audio_error(e)}
        return {'success': True, 'duration': duration, 'frequency': frequency, 'sample_rate': sample_rate}
    finally:
        _resume_wakeword(system, listener_stopped, wakeword_paused)


@router.post("/api/audio/test-output")
async def test_audio_output(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Test audio output device."""
    import asyncio
    data = await request.json() or {}
    device_index = data.get('device_index')
    duration = min(data.get('duration', 0.5), 2.0)
    frequency = data.get('frequency', 440)

    if device_index == 'auto' or device_index == '' or device_index is None:
        device_index = None
    else:
        try:
            device_index = int(device_index)
        except (ValueError, TypeError):
            device_index = None

    return await asyncio.to_thread(play_test_tone, system, device_index, duration, frequency)


# =============================================================================
# CONTINUITY ROUTES
# =============================================================================

def _mask_locked_target(system, task: dict) -> dict:
    """P3-T14: while the vault is sealed, a task aimed at a private chat must
    not show that chat's name in the Schedule UI (ruling 7 — no names while
    locked). The name stays intact AT REST (tasks.json is user-authored);
    only the served copy masks. The scheduler treats the sentinel as
    'keep existing' on write, so a sealed round-trip edit can't clobber."""
    try:
        tgt = task.get("chat_target")
        if tgt and system.llm_chat.session_manager.is_chat_hidden(tgt):
            task = dict(task)
            task["chat_target"] = "__locked__"
    except Exception:
        pass
    return task


# What an API token may not read of a task, and may not set (v3 rung 4). A
# webhook's secret and the phone's passphrase were served to any token in the
# task list. A token could also SET them, and the switches beside them: the
# toolset the passphrase unlocks, and `chat_from_payload`, which lets an outside
# caller pick the chat that answers (and with it that chat's tools and memory).
from core.continuity.task_secrets import FIELDS as _TASK_SECRETS      # the one list: a fifth field is kept from a token the day it is added
_TASK_GRANTS = _TASK_SECRETS + ('allow_elevation', 'elevate_methods', 'elevate_toolset', 'chat_from_payload')


def _task_private(system, task) -> bool:
    """Does this task answer in a private chat, or wear a private prompt?"""
    if task.get("privacy_required"):
        return True
    tgt = task.get("chat_target")
    if not tgt:
        return False
    try:
        sm = system.llm_chat.session_manager
        return bool(sm.is_chat_hidden(tgt) or (sm.get_settings_for(tgt) or {}).get("private_chat"))
    except Exception:
        return True                     # cannot tell = private


def _kept_task(system, task, request) -> bool:
    """A private task does not exist for an API token: not in the list, and 404
    by id. Running one was refused first (R4-3); its message could still be
    read, rewritten or deleted (4T-0). And another person's task does not
    exist for anyone but its owner (the tail of rung 4): the same answer on
    the list, by id, and for an edit, a delete or a run."""
    if not task:
        return False
    me = acting.person()
    if me is not None and acting.task_owner(task) != me:
        return True
    return token_caller(request) and _task_private(system, task)


def _rows_shown(system, rows, request) -> list:
    """Task activity and timeline rows as a caller gets them. An API token is
    never shown a private task's: the list hid the task (_kept_task) while its
    name, its runs and its error text were served here (Blue hunt). A row
    whose task is gone cannot be judged, so a token does not get it."""
    if not token_caller(request):
        return rows
    get = system.continuity_scheduler.get_task
    shown = []
    for row in rows or []:
        task = get(row.get("task_id")) if isinstance(row, dict) else None
        if task and not _task_private(system, task):
            shown.append(row)
    return shown


def _by_key(task: dict) -> dict:
    """A task an API key made or shaped (scheduler._keep_key), as the page is
    told: `by_key` = {name, gone, may} in place of the key's id. It runs with
    that key's permissions until the person saves it."""
    if not isinstance(task, dict) or "key" not in task:
        return task
    task = dict(task)
    key_id = task.pop("key")
    name, gone, may = "", True, []
    try:
        from core import token_perms
        from core.api_tokens import api_tokens
        record = api_tokens.get(key_id)
        if record is not None:
            held = token_perms.held(record)
            name, gone = str(record.get("name") or ""), False
            may = [label for tick, label, _ in token_perms.TICKS if tick in held and tick != "browser"]
    except Exception:
        pass
    task["by_key"] = {"name": name, "gone": gone, "may": may}
    return task


def _task_as_served(system, task: dict, request) -> dict:
    """The copy a caller gets. A browser: the task (its private target's name
    masked while the vault is sealed). An API token: also no secret, and no
    private chat's name even while the vault is open. The secrets are REMOVED,
    never replaced by a mask: a mask sent back in an edit would be saved as the
    secret."""
    mine = (getattr(getattr(request, "state", None), "token", None) or {}).get("id")
    theirs = task.get("key") if isinstance(task, dict) else None
    task = _by_key(_mask_locked_target(system, task))
    if not token_caller(request):
        return task
    task = dict(task)
    if "by_key" in task and theirs != mine:
        # another key's name and ticks are not this key's to read (the key list shows a key its own row only)
        task["by_key"] = {"name": "", "gone": task["by_key"]["gone"], "may": []}
    tc = task.get("trigger_config")
    if isinstance(tc, dict) and any(k in tc for k in _TASK_SECRETS):
        task["trigger_config"] = {k: v for k, v in tc.items() if k not in _TASK_SECRETS}
    tgt = task.get("chat_target")
    try:
        if tgt and (system.llm_chat.session_manager.get_settings_for(tgt) or {}).get("private_chat"):
            task["chat_target"] = "__locked__"
    except Exception:
        task["chat_target"] = "__locked__"
    return task


def _token_task_write(request, data, stored=None):
    """What a token sent to create or change a task, made safe to save, or 403.
    Its `trigger_config` keeps the stored secrets and grants (it was never
    served the secrets, so an edit that sends back what it read must not strip
    them); a different value for any of them is refused. (A private task is
    never reached here: for a token it does not exist.) A browser's body is
    returned as it came."""
    if not token_caller(request) or not isinstance(data, dict):
        return data
    kept = (stored or {}).get("trigger_config") or {}
    from core import token_perms
    record = getattr(getattr(request, "state", None), "token", None) or {}
    # A plugin's own task (its manifest schedule, a clock alarm) runs the
    # plugin's code: changing when it runs, or switching it on, is running
    # it, and asks what the Run button asks of a key.
    if str((stored or {}).get("source") or "").startswith("plugin:"):
        missing = token_perms.lacks(record, "plugin")
        if missing is not None:
            raise HTTPException(status_code=403, detail=token_perms.refusal(missing, "Changing a plugin's own task"))
    # A LIVE rule (a phone line, a voice channel) is never run as a task: its
    # plugin reads the rule's chat, persona and toolset and answers callers
    # itself, with no key in sight. So no cap can follow it: an API key
    # neither makes nor changes one.
    sources = {str((d or {}).get("source") or "") for d in (kept, data.get("trigger_config") if isinstance(data.get("trigger_config"), dict) else {})}
    try:
        from core.plugin_loader import plugin_loader
        live = sorted(s for s in sources if s and plugin_loader._is_realtime_source(s))
    except Exception:
        live = sorted(s for s in sources if s)          # cannot tell which sources are live: none is touched
    if live:
        raise HTTPException(status_code=403, detail=(
            f"A live rule ({', '.join(live)}) answers callers by itself, so it is made and changed from a signed-in "
            "browser only, not with an API key."))
    if isinstance(data.get("trigger_config"), dict):
        sent = data["trigger_config"]
        changed = sorted(k for k in _TASK_GRANTS if k in sent and sent[k] != kept.get(k) and (stored is not None or sent[k]))
        if changed:
            raise HTTPException(status_code=403, detail=(
                "A task's secret, its phone passphrase and what that unlocks, and letting a caller pick the chat are set "
                f"from a signed-in browser only, not with an API token: {', '.join(changed)}"))
        data = {**data, "trigger_config": {**{k: v for k, v in sent.items() if k not in _TASK_GRANTS},
                                           **{k: kept[k] for k in _TASK_GRANTS if k in kept}}}
    return data


@router.get("/api/continuity/tasks")
async def list_continuity_tasks(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """List continuity tasks. Optional ?heartbeat=true/false or ?type=daemon/webhook filter."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        return {"tasks": []}
    tasks = [_task_as_served(system, t, request)
             for t in system.continuity_scheduler.list_tasks()
             if not _kept_task(system, t, request)]

    # Type filter (new)
    from core.continuity.scheduler import task_type
    type_filter = request.query_params.get("type")
    if type_filter:
        tasks = [t for t in tasks if task_type(t) == type_filter]

    # The Heartbeat / Scheduled tabs: heartbeat=true|false, by TYPE (the old
    # bool is derived from it) - daemon and webhook are neither
    hb_filter = request.query_params.get("heartbeat")
    if hb_filter is not None:
        want_hb = hb_filter.lower() in ("true", "1", "yes")
        tasks = [t for t in tasks if task_type(t) in ("task", "heartbeat")
                 and (task_type(t) == "heartbeat") == want_hb]
    return {"tasks": tasks}


@router.post("/api/continuity/tasks")
async def create_continuity_task(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Create a continuity task."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Continuity scheduler not available")
    data = _token_task_write(request, await request.json())
    try:
        task_id = system.continuity_scheduler.create_task(data)
    except ValueError as e:
        # Task caps and the provider check (2026-09-21) are 400s, not 500s.
        raise HTTPException(status_code=400, detail=str(e))
    # `task_id` has always been the whole new task. A webhook's secret is made
    # here when none was sent: the person's page reads it from this answer, a
    # token does not.
    return {"status": "success", "task_id": _task_as_served(system, task_id, request) if isinstance(task_id, dict) else task_id}


@router.get("/api/continuity/tasks/{task_id}")
async def get_continuity_task(task_id: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get a continuity task."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Continuity scheduler not available")
    task = system.continuity_scheduler.get_task(task_id)
    if task and not _kept_task(system, task, request):
        return _task_as_served(system, task, request)
    else:
        raise HTTPException(status_code=404, detail="Task not found")


@router.put("/api/continuity/tasks/{task_id}")
async def update_continuity_task(task_id: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Update a continuity task."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Continuity scheduler not available")
    data = await request.json()
    if token_caller(request):
        stored = system.continuity_scheduler.get_task(task_id)
        if not stored or _kept_task(system, stored, request):
            raise HTTPException(status_code=404, detail="Task not found")
        data = _token_task_write(request, data, stored)
    try:
        ok = system.continuity_scheduler.update_task(task_id, data)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if ok:
        # The person saved it from their own browser, with more than the on/off
        # switch: a task an API key had made or shaped is theirs from here
        # (scheduler.own_task). A key's own edit keeps the key (update_task).
        if not token_caller(request) and isinstance(data, dict) and set(data) - {"enabled"}:
            system.continuity_scheduler.own_task(task_id)
        return {"status": "success"}
    else:
        raise HTTPException(status_code=404, detail="Task not found")


@router.delete("/api/continuity/tasks/{task_id}")
async def delete_continuity_task(task_id: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Delete a continuity task."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Continuity scheduler not available")
    if _kept_task(system, system.continuity_scheduler.get_task(task_id), request):
        raise HTTPException(status_code=404, detail="Task not found")
    if system.continuity_scheduler.delete_task(task_id):
        return {"status": "success"}
    else:
        raise HTTPException(status_code=404, detail="Task not found")


@router.post("/api/continuity/tasks/{task_id}/run")
def run_continuity_task(task_id: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Manually run a continuity task. Sync so it runs in threadpool, not blocking event loop."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Continuity scheduler not available")
    if token_caller(request):
        # The answer carries her reply. For a task that answers in a private
        # chat, or wears a private prompt, that was the one door left through
        # which a token read one (v3 rung 4 hunt).
        task = system.continuity_scheduler.get_task(task_id)
        if task and _task_private(system, task):
            raise HTTPException(status_code=403, detail="This task is private, and API tokens can't run or read private tasks.")
        # A task that is a turn of hers runs with the tools this key's ticks
        # cover (core/token_perms.py turn_cap). One that is NOT a turn never
        # meets a tool call, so it is asked for here: a Device task runs a
        # device's action as its owner (a lock, a light, an ssh command), a
        # plugin's task runs the plugin's own code (an offsite backup).
        need = None
        if task and task.get('device_action'):
            need = 'devices'
        elif task and str(task.get('source') or '').startswith('plugin:'):
            need = 'plugin'
        if need:
            from core import token_perms
            missing = token_perms.lacks(getattr(request.state, 'token', None) or {}, need)
            if missing is not None:
                raise HTTPException(status_code=403, detail=token_perms.refusal(missing, "Running this task"))
    result = system.continuity_scheduler.run_task_now(task_id)
    if token_caller(request) and isinstance(result, dict) and result.get("private"):
        # Private only at RUN time (a task on `default` while the person wears a
        # private outfit, a prompt moved into the vault since): the check above
        # reads what is stored and let the key run it, and the answer carried
        # her reply (Blue hunt, 2026-12-08).
        result = {**result, "responses": [],
                  "detail": "This run was private: its reply is not shown to an API token."}
    return result


@router.post("/api/continuity/tasks/{task_id}/cancel")
async def cancel_continuity_task(task_id: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Stop a task's in-flight run (⏹). The run ends at its next cancel
    point — between LLM rounds; queued fires behind it are dropped. The task
    stays enabled. Toggle-off does the same cancel implicitly."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Continuity scheduler not available")
    if _kept_task(system, system.continuity_scheduler.get_task(task_id), request):
        raise HTTPException(status_code=404, detail="Task not found")      # a private task does not exist for a token: it could stop one's run
    result = system.continuity_scheduler.cancel_task(task_id)
    if not result.get("success"):
        raise HTTPException(status_code=404, detail=result.get("error", "Task not found"))
    return result


@router.get("/api/continuity/status")
async def get_continuity_status(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get continuity scheduler status."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        return {"running": False}
    return system.continuity_scheduler.get_status(shown=lambda t: not _kept_task(system, t, request))


@router.get("/api/continuity/activity")
async def get_continuity_activity(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get continuity activity log."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        return {"activity": []}
    limit = int(request.query_params.get("limit", 50))
    return {"activity": _rows_shown(system, system.continuity_scheduler.get_activity(limit), request)}


@router.get("/api/continuity/timeline")
async def get_continuity_timeline(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get continuity task timeline (future only, legacy)."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        return {"timeline": []}
    hours = int(request.query_params.get("hours", 24))
    return {"timeline": _rows_shown(system, system.continuity_scheduler.get_timeline(hours), request)}


@router.get("/api/continuity/merged-timeline")
async def get_continuity_merged_timeline(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Get merged timeline: past activity + future schedule with NOW marker."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        return {"now": None, "past": [], "future": []}
    hours_back = int(request.query_params.get("hours_back", 12))
    hours_ahead = int(request.query_params.get("hours_ahead", 12))
    merged = system.continuity_scheduler.get_merged_timeline(hours_back, hours_ahead)
    if isinstance(merged, dict):
        merged = {**merged, "past": _rows_shown(system, merged.get("past"), request),
                  "future": _rows_shown(system, merged.get("future"), request)}
    return merged


# =============================================================================
# AVATAR ROUTES
# =============================================================================

@router.get("/api/avatars")
async def get_avatars(request: Request, _=Depends(require_login)):
    """Get avatar paths."""
    avatar_dir = paths.user('public', 'avatars')
    static_dir = STATIC_DIR / 'users'

    result = {}
    for role in ('user', 'assistant'):
        custom = list(avatar_dir.glob(f'{role}.*')) if avatar_dir.exists() else []
        if custom:
            ext = custom[0].suffix
            result[role] = f"/user-assets/avatars/{role}{ext}"
        else:
            for ext in ('.webp', '.png', '.jpg'):
                if (static_dir / f'{role}{ext}').exists():
                    result[role] = f"/static/users/{role}{ext}"
                    break
            else:
                result[role] = None
    return result


@router.post("/api/avatar/upload")
async def upload_avatar(file: UploadFile = File(...), role: str = Form(...), _=Depends(require_login)):
    """Upload avatar."""
    if role not in ('user', 'assistant'):
        raise HTTPException(status_code=400, detail="Invalid role")

    allowed_ext = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
    ext = os.path.splitext(file.filename or '')[1].lower()
    if ext not in allowed_ext:
        raise HTTPException(status_code=400, detail="Invalid file type")

    contents = await file.read()
    if len(contents) > 4 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File too large. Max 4MB")

    avatar_dir = paths.user('public', 'avatars')
    avatar_dir.mkdir(parents=True, exist_ok=True)

    # Delete existing
    existing = list(avatar_dir.glob(f'{role}.*'))
    for old_file in existing:
        try:
            old_file.unlink()
        except Exception:
            pass

    save_path = avatar_dir / f'{role}{ext}'
    with open(save_path, 'wb') as f:
        f.write(contents)

    return {"status": "success", "path": f"/user-assets/avatars/{role}{ext}"}


@router.get("/api/avatar/check/{role}")
async def check_avatar(role: str, request: Request, _=Depends(require_login)):
    """Check if custom avatar exists."""
    if role not in ('user', 'assistant'):
        raise HTTPException(status_code=400, detail="Invalid role")

    avatar_dir = paths.user('public', 'avatars')
    existing = list(avatar_dir.glob(f'{role}.*')) if avatar_dir.exists() else []

    if existing:
        ext = existing[0].suffix
        return {"exists": True, "path": f"/user-assets/avatars/{role}{ext}"}
    return {"exists": False, "path": None}


# =============================================================================
# SYSTEM MANAGEMENT ROUTES
# =============================================================================

@router.post("/api/system/restart")
async def request_system_restart(request: Request, _=Depends(require_login)):
    """Request system restart."""
    from core.api_fastapi import get_restart_callback
    callback = get_restart_callback()
    if not callback:
        raise HTTPException(status_code=503, detail="Restart not available")
    from core import notify as _notify
    _notify.restarting("asked from Settings")
    callback()
    return {"status": "restarting", "message": "Restart initiated"}


@router.post("/api/system/shutdown")
async def request_system_shutdown(request: Request, _=Depends(require_login)):
    """Request system shutdown."""
    from core.api_fastapi import get_shutdown_callback
    callback = get_shutdown_callback()
    if not callback:
        raise HTTPException(status_code=503, detail="Shutdown not available")
    callback()
    return {"status": "shutting_down", "message": "Shutdown initiated"}


# =============================================================================
# UPDATE ROUTES
# =============================================================================

@router.get("/api/system/update-check")
async def check_for_update(request: Request, _=Depends(require_login)):
    """Return cached update status. Fires a background GitHub check if cache is stale.
    Non-blocking: the dashboard shouldn't wait 4s on a network round-trip.
    Users who want a fresh check can call ?force=1 (or POST /api/system/update-check-now)."""
    from core.updater import updater
    from core.settings_manager import settings
    import asyncio
    force = request.query_params.get('force') in ('1', 'true', 'yes')
    if force:
        # Blocking GitHub round-trip — off the event loop, or one slow check
        # freezes chat/voice WS for its duration (2026-08-06 hunt, C3).
        status = await asyncio.to_thread(updater.check_for_update, True)
    else:
        # Every page load comes through here. With the check switched off the person was promised no
        # unprompted call to GitHub: only Check now (force) asks then.
        if settings.get('UPDATE_CHECK_ENABLED', True):
            updater.check_for_update_async()
        status = updater.status()
    status['docker'] = settings.is_docker()
    status['managed'] = settings.is_managed()
    return status


@router.post("/api/system/update")
async def do_update(request: Request, _=Depends(require_browser)):
    """Schedule a deferred update. Pre-flights everything; refuses with a
    specific reason if anything's weird. On success, writes a pending-update
    marker and requests restart — main.py runs the pull + pip install before
    re-spawning sapphire.py. Result is readable via /api/system/last-update-result.
    """
    from core.updater import updater
    from core.settings_manager import settings
    import asyncio

    if settings.is_docker() or settings.is_managed():
        raise HTTPException(status_code=403, detail="Use docker compose pull to update Docker installations")

    # No restart callback = the marker would sit until some future manual
    # restart, while the UI promises "Restarting to apply" — the stranded-
    # marker hazard (H4). Refuse up front instead of scheduling a lie.
    from core.api_fastapi import get_restart_callback
    callback = get_restart_callback()
    if not callback:
        raise HTTPException(status_code=503,
                            detail="Restart isn't available in this run mode — can't apply an update automatically")

    # A major version is installed only when the person chose it by name:
    # the page sends the version number they typed, and only that version
    # is installed on it.
    try:
        body = await request.json()
    except Exception:
        body = {}
    accept_major = body.get('accept_major') if isinstance(body, dict) else None
    accept_major = accept_major[:40] if isinstance(accept_major, str) else None

    # Preflight (git fetch) + full user/ backup — seconds to tens of seconds
    # of blocking work. Off the loop (C3).
    success, message = await asyncio.to_thread(updater.do_update, accept_major)
    if not success:
        raise HTTPException(status_code=400, detail=message)

    # Return the HTTP response BEFORE triggering the restart — otherwise the
    # socket can be torn down mid-response and the client sees "update failed"
    # when it actually scheduled fine. Schedule restart on a short delay so
    # the response has time to flush.
    async def _delayed_restart():
        await asyncio.sleep(0.5)
        try:
            callback()
        except Exception:
            pass
    from core import notify as _notify
    _notify.restarting("applying the update")
    asyncio.create_task(_delayed_restart())

    return {"status": "scheduled", "message": message}


@router.delete("/api/system/update")
async def cancel_pending_update(request: Request, _=Depends(require_login)):
    """Cancel a scheduled update that hasn't applied yet (H4 — a stranded
    marker used to block all future updates with no recourse in the UI)."""
    from core.updater import updater
    if not updater.cancel_pending_update():
        raise HTTPException(status_code=404, detail="No update is pending")
    return {"status": "cancelled"}


@router.post("/api/system/update-skip")
async def skip_update(request: Request, _=Depends(require_browser)):
    """Skip the release on offer: no bell row and no badge for it; the next
    release is offered as usual. {"version": "<the one on the card>"}. The
    person's own act, as lifting a hold is: a key could hide a release."""
    from core.updater import updater
    try:
        body = await request.json()
    except Exception:
        body = {}
    version = str((body or {}).get('version') or '').strip() if isinstance(body, dict) else ''
    if not version or version != str(updater.latest_version or ''):
        raise HTTPException(status_code=400, detail="That version is not the one on offer")
    return updater.skip(version)


@router.delete("/api/system/update-skip")
async def unskip_update(request: Request, _=Depends(require_browser)):
    """Take a skip back: the release is offered again."""
    from core.updater import updater
    return updater.skip(None)


@router.delete("/api/system/update-hold")
async def lift_update_hold(request: Request, _=Depends(require_browser)):
    """Lift a hold on updates (one is set when Sapphire was taken back to an
    earlier version on purpose). The person's own act: a browser, not a key."""
    from core import updater as upd
    try:
        lifted = upd.lift_hold()
    except OSError as e:
        raise server_error("lift the hold", e)
    if not lifted:
        raise HTTPException(status_code=404, detail="Updates are not on hold")
    return upd.updater.status()


@router.get("/api/system/last-update-result")
async def last_update_result(request: Request, _=Depends(require_login)):
    """Return the result of the most recent deferred update attempt, then
    clear it so the UI only shows the toast once per update cycle."""
    from core.updater import read_last_update_result
    clear = request.query_params.get('clear', '1') in ('1', 'true', 'yes')
    result = read_last_update_result(clear=clear)
    return {"result": result}


# =============================================================================
# METRICS ROUTES
# =============================================================================

@router.get("/api/metrics/enabled")
async def metrics_enabled(request: Request, _=Depends(require_login)):
    """Check if metrics tracking is enabled."""
    return {"enabled": getattr(config, 'METRICS_ENABLED', True)}


@router.put("/api/metrics/enabled")
async def set_metrics_enabled(request: Request, _=Depends(require_login)):
    """Toggle metrics tracking."""
    from core.settings_manager import settings
    data = await request.json()
    enabled = bool(data.get("enabled", True))
    # persist — a privacy-adjacent toggle silently reverting on restart is
    # the wrong kind of surprise (HDF scout, 2026-07-19).
    settings.set("METRICS_ENABLED", enabled, persist=True)
    return {"enabled": enabled}


@router.get("/api/metrics/summary")
async def metrics_summary(request: Request, _=Depends(require_login)):
    """Aggregate token usage summary."""
    from core.metrics import metrics
    days = int(request.query_params.get("days", 30))
    return metrics.summary(days=days)


@router.get("/api/metrics/breakdown")
async def metrics_breakdown(request: Request, _=Depends(require_login)):
    """Token usage broken down by model."""
    from core.metrics import metrics
    days = int(request.query_params.get("days", 30))
    return {"models": metrics.breakdown_by_model(days=days)}


@router.get("/api/metrics/daily")
async def metrics_daily(request: Request, _=Depends(require_login)):
    """Daily token usage for charting."""
    from core.metrics import metrics
    days = int(request.query_params.get("days", 30))
    return {"daily": metrics.daily_usage(days=days)}


# =============================================================================
# EVENT ROUTES (Daemons + Webhooks)
# =============================================================================

@router.get("/api/events/sources")
async def get_event_sources(request: Request, _=Depends(require_login)):
    """Get available daemon event sources from loaded plugins."""
    from core.plugin_loader import plugin_loader
    return {"sources": plugin_loader.get_event_sources()}


@router.post("/api/events/emit/{source_name}")
async def emit_event(source_name: str, request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Emit a daemon event to trigger matching tasks. Used by daemon plugins.
    It is the caller's event: only the caller's own tasks hear it (the caller
    chooses the payload, the account in it too, so nobody fires another
    person's tasks from here)."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Scheduler not available")
    data = await request.json()
    event_data = json.dumps(data) if isinstance(data, dict) else str(data)

    from core.plugin_loader import plugin_loader
    plugin_loader.emit_daemon_event(source_name, event_data, owner=acting.person())
    return {"status": "emitted", "source": source_name}


@router.api_route("/api/events/webhook/{path:path}", methods=["GET", "POST", "PUT"])
async def webhook_endpoint(path: str, request: Request, system=Depends(get_system)):
    """Webhook endpoint — no auth required. Matches path to webhook tasks."""
    if not hasattr(system, 'continuity_scheduler') or not system.continuity_scheduler:
        raise HTTPException(status_code=503, detail="Scheduler not available")

    method = request.method
    task = system.continuity_scheduler.find_webhook_task(path, method)
    if not task:
        raise HTTPException(status_code=404, detail=f"No webhook configured for {method} /{path}")

    # Verify secret if task has one configured
    trigger_config = task.get("trigger_config", {})
    webhook_secret = trigger_config.get("secret")
    if trigger_config.get("chat_from_payload") and not webhook_secret:
        # The caller names the chat that answers, and that chat's persona, tools,
        # model and memory scope come with it. Without a secret, anyone who knows
        # the path chooses the most powerful chat (2026-12-01).
        raise HTTPException(status_code=403, detail="This webhook lets the caller pick the chat, "
                            "so it needs a secret. Add one to the task.")
    # Payload size limit (1MB), by what ARRIVES: the limit was asked of the Content-Length header after the
    # signature check had read the whole body, and a JSON body sent in chunks (no length) was never asked
    # at all. This door has no login: on a webhook with no secret anyone could send a body of any size.
    raw_body = b''
    if method in ("POST", "PUT"):
        from core.auth import read_body
        raw_body = await read_body(request, 1_048_576, "Payload too large (max 1MB)")
    if webhook_secret:
        import hashlib, hmac
        auth_header = request.headers.get("x-webhook-secret", "")
        sig_header = request.headers.get("x-hub-signature-256", "")
        if sig_header:
            # GitHub-style HMAC: x-hub-signature-256: sha256=<hex>
            expected = "sha256=" + hmac.new(webhook_secret.encode(), raw_body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig_header, expected):
                raise HTTPException(status_code=403, detail="Invalid webhook signature")
        elif auth_header:
            # Simple secret comparison
            if not hmac.compare_digest(auth_header, webhook_secret):
                raise HTTPException(status_code=403, detail="Invalid webhook secret")
        else:
            raise HTTPException(status_code=403, detail="Webhook secret required but not provided")

    # Build event data from request
    content_type = request.headers.get("content-type", "")
    if "json" in content_type:
        try:
            body = json.loads(raw_body)
            event_data = json.dumps(body, indent=2)
        except Exception:
            event_data = raw_body.decode("utf-8", errors="replace")
    elif method in ("POST", "PUT"):
        event_data = raw_body.decode("utf-8", errors="replace")
    else:
        # GET — use query params
        event_data = json.dumps(dict(request.query_params))

    client_ip = request.client.host if request.client else "unknown"
    logger.info(f"[Webhook] {method} /{path} from {client_ip} (task: {task.get('name')})")

    result = system.continuity_scheduler.fire_event_task(task["id"], event_data)

    from core.event_bus import publish, Events
    # no login at this door: the task's owner
    publish(Events.WEBHOOK_FIRED, {"path": path, "method": method, "task_id": task["id"]},
            owner=acting.task_owner(task))

    return {"status": "triggered", "task": task["name"], "queued": result.get("queued", False)}


# =============================================================================
# DASHBOARD HERO — system-info readout
# =============================================================================

def _format_uptime(seconds: float) -> str:
    """Compact uptime string. e.g. '3d 4h 12m', '5h 22m', '14m', '47s'."""
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    m, s = divmod(s, 60)
    if m < 60:
        return f"{m}m"
    h, m = divmod(m, 60)
    if h < 24:
        return f"{h}h {m}m"
    d, h = divmod(h, 24)
    return f"{d}d {h}h {m}m"


@router.get("/api/dashboard/system-info")
async def dashboard_system_info(_=Depends(require_login)):
    """Lightweight stats for the dashboard hero: process memory, disk usage
    on the volume Sapphire's user/ lives on, thread count, uptime.
    Cross-platform via psutil (Linux/Mac/Windows). Cheap to call (~ms)."""
    try:
        import psutil
    except ImportError:
        raise HTTPException(status_code=500, detail="psutil not installed")

    proc = psutil.Process()
    user_dir = paths.user()
    # Anchor disk_usage on a path that exists; fall back to PROJECT_ROOT if
    # user/ is somehow missing (fresh install before first boot).
    target = user_dir if user_dir.exists() else PROJECT_ROOT
    try:
        du = psutil.disk_usage(str(target))
    except Exception:
        du = None

    mem_mb = round(proc.memory_info().rss / 1024 / 1024)
    uptime_seconds = max(0.0, time.time() - proc.create_time())

    # Pull the backup schedule hour so the Backups panel can show
    # "Daily 03:00" without a second round-trip.
    try:
        backups_hour = int(getattr(config, 'BACKUPS_HOUR', 3))
    except Exception:
        backups_hour = 3

    display_name = (getattr(config, 'DASHBOARD_DISPLAY_NAME', '') or 'Sapphire').strip() or 'Sapphire'

    return {
        "mem_mb": mem_mb,
        "threads": proc.num_threads(),
        "uptime_seconds": int(uptime_seconds),
        "uptime_str": _format_uptime(uptime_seconds),
        "disk_used_gb": round(du.used / 1024 ** 3, 1) if du else None,
        "disk_total_gb": round(du.total / 1024 ** 3, 1) if du else None,
        "disk_free_gb": round(du.free / 1024 ** 3, 1) if du else None,
        "disk_pct": round(du.percent, 1) if du else None,
        "backups_hour": backups_hour,
        "display_name": display_name,
    }


@router.get("/api/dashboard/component-status")
async def dashboard_component_status(_=Depends(require_login)):
    """Health pills for the dashboard hero — embeddings, TTS, STT, wakeword.
    Each returns: 'ok' (configured & alive), 'idle' (configured off / Null
    provider), 'warn' (configured but provider unhealthy), 'error' (system
    expects it but it's missing). Frontend mood-derives off this set."""
    system = get_system()

    def _tts_status() -> str:
        try:
            tts = getattr(system, 'tts', None)
            if tts is None:
                return 'idle' if not getattr(config, 'TTS_ENABLED', False) else 'error'
            provider_name = type(getattr(tts, '_provider', None)).__name__.lower()
            if 'null' in provider_name:
                return 'idle'
            return 'ok'
        except Exception:
            return 'warn'

    def _stt_status() -> str:
        try:
            if not getattr(config, 'STT_ENABLED', False):
                return 'idle'
            recorder = getattr(system, 'whisper_recorder', None)
            if recorder is None:
                return 'error'
            if 'null' in type(recorder).__name__.lower():
                return 'idle'
            return 'ok'
        except Exception:
            return 'warn'

    def _wakeword_status() -> str:
        try:
            # WAKE_WORD_ENABLED is the setting; 'WAKEWORD_ENABLED' never
            # existed, so this always said idle.
            if not getattr(config, 'WAKE_WORD_ENABLED', False):
                return 'idle'
            detector = getattr(system, 'wake_detector', None)
            if detector is None:
                return 'error'
            if 'null' in type(detector).__name__.lower():
                return 'error'      # it is ON and fell back to the null detector: she is deaf
            return 'ok'
        except Exception:
            return 'warn'

    def _embedding_status() -> str:
        try:
            provider = (getattr(config, 'EMBEDDING_PROVIDER', '') or '').lower()
            if not provider or provider == 'none':
                return 'idle'
            return 'ok'
        except Exception:
            return 'warn'

    return {
        'tts': _tts_status(),
        'stt': _stt_status(),
        'ww':  _wakeword_status(),
        'emb': _embedding_status(),
    }


# =============================================================================
# API TOKENS — named bearer tokens for external integrations
# =============================================================================
# Added 2026-05-21. Lets admins mint per-integration tokens (Valheim mod,
# scripts, etc.) instead of sharing the bcrypt password hash as an API key.
# Full token value is returned ONCE at creation; subsequent reads show only
# the name + last4. See core/api_tokens.py for the manager.


@router.get("/api/system/api-tokens")
async def list_api_tokens(request: Request, _=Depends(require_login)):
    """List API tokens (safe — full token values are MASKED, only last4 shown),
    each with the permissions it carries, and the ticks there are to give.
    An API token is shown its own row only: the list names every key, what
    each may do and which persona it speaks as."""
    from core.api_tokens import api_tokens
    from core import token_perms
    rows = api_tokens.list_safe()
    mine = getattr(request.state, 'token', None)
    if isinstance(mine, dict):
        rows = [r for r in rows if r['id'] == mine.get('id')]
    return {"tokens": rows,
            "ticks": [{"id": t, "label": label, "words": words} for t, label, words in token_perms.TICKS]}


@router.post("/api/system/api-tokens")
async def create_api_token(request: Request, _=Depends(require_browser)):
    """Mint a new API token. Returns the FULL token in the response body —
    this is the ONLY moment it's exposed. The frontend must show-and-copy
    it to the user; subsequent list_safe() calls only return last4."""
    from core.api_tokens import api_tokens, secret_of
    data = await request.json()
    name = (data.get('name') or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Token name required")
    # Optional: the persona this token speaks as at the MCP door (its voice
    # and its memory scope). A name that is no persona is refused, not dropped:
    # a token silently made plain would look bound and do nothing.
    persona = str(data.get('persona') or "").strip() or None
    if persona:
        from core.personas import persona_manager
        if not persona_manager.exists(persona):
            raise HTTPException(status_code=400, detail=f"There is no persona named '{persona}'")
    # What the key may do (core/token_perms.py). A persona key works at the MCP
    # door only, where its ticks say which tools it may use; given none here it
    # is made with "Talk to her", what a persona key is for.
    permissions = data.get('permissions')
    if permissions is not None and not isinstance(permissions, list):
        raise HTTPException(status_code=400, detail="permissions is a list of ticks")
    from core import token_perms
    unknown = sorted(str(p) for p in (permissions or []) if p not in token_perms.TICK_IDS)
    if unknown:
        raise HTTPException(status_code=400, detail=f"Unknown permission: {', '.join(unknown)}")
    try:
        entry = api_tokens.create(name, persona=persona, permissions=permissions)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except RuntimeError as e:
        raise server_error("save the new token", e)
    # Return the full token + metadata. Frontend MUST show-once.
    return {
        "id": entry["id"],
        "name": entry["name"],
        "token": secret_of(entry),          # <-- one-time reveal
        "persona": entry.get("persona"),
        "permissions": entry.get("permissions") or [],
        "created_at": entry["created_at"],
        "last_used_at": entry["last_used_at"],
    }


@router.put("/api/system/api-tokens/{token_id}")
async def set_api_token_permissions(token_id: str, request: Request, _=Depends(require_browser)):
    """Set what a key may do: `{permissions: [tick, ...]}`. From a signed-in
    browser only: a key that could tick its own boxes would have none."""
    from core.api_tokens import api_tokens
    data = await request.json()
    permissions = data.get('permissions') if isinstance(data, dict) else None
    if not isinstance(permissions, list):
        raise HTTPException(status_code=400, detail="permissions is a list of ticks")
    from core import token_perms
    unknown = sorted(str(p) for p in permissions if p not in token_perms.TICK_IDS)
    if unknown:
        raise HTTPException(status_code=400, detail=f"There is no such permission: {', '.join(unknown)}")
    try:
        row = api_tokens.set_permissions(token_id, permissions)
    except RuntimeError as e:
        raise server_error("save the key's permissions", e)
    if row is None:
        raise HTTPException(status_code=404, detail="Token not found")
    return {"token": row}


@router.delete("/api/system/api-tokens/{token_id}")
async def revoke_api_token(token_id: str, _=Depends(require_browser)):
    """Revoke a token by ID."""
    from core.api_tokens import api_tokens
    if api_tokens.revoke(token_id):
        return {"status": "revoked"}
    raise HTTPException(status_code=404, detail="Token not found")


@router.post("/api/system/password")
async def change_password(request: Request, _=Depends(require_browser)):
    """Change the login password (Settings › System › Login Password).

    Body {"current", "new"}. The current password is verified against the
    stored bcrypt hash BEFORE anything else — a valid session alone isn't
    enough to rotate it. Same 5-per-minute limiter as the auth pages so a
    hijacked tab can't brute-force the current one. Every OTHER session is
    logged out (require_login compares the cookie's salt stamp to the live
    hash); this tab re-stamps and stays in. Bearer tokens (API Keys, right
    below this card) are unaffected. 2026-09-08."""
    from core.auth import check_endpoint_rate, get_client_ip, LOGIN_PASSWORD_TRIES
    from core.setup import get_password_hash, verify_password, save_password_hash
    check_endpoint_rate(request, 'password', max_calls=5, window=60, identity=LOGIN_PASSWORD_TRIES)
    try:
        data = await request.json()
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    current = str(data.get('current') or '')
    new = str(data.get('new') or '')
    stored = get_password_hash()
    if not stored:
        raise HTTPException(status_code=409, detail="No password is set — run setup first")
    if not verify_password(current, stored):
        logger.warning(f"Password change refused — current password wrong (from {get_client_ip(request)})")
        raise HTTPException(status_code=403, detail="Current password is incorrect")
    if len(new) < 10:
        raise HTTPException(status_code=400, detail="New password must be at least 10 characters")
    if len(new.encode('utf-8')) > 72:
        # bcrypt's hard limit; 5.x raises past it where 4.x truncated silently (E4#4)
        raise HTTPException(status_code=400, detail="New password must be at most 72 bytes (bcrypt's limit)")
    if new == current:
        raise HTTPException(status_code=400, detail="New password must differ from the current one")
    new_hash = save_password_hash(new)
    if not new_hash:
        raise HTTPException(status_code=500, detail="Failed to save the new password")
    request.session['pw'] = new_hash[:29]   # this tab survives; every other cookie dies
    logger.info(f"Password changed (from {get_client_ip(request)})")
    return {"status": "success"}


@router.get("/api/system/integrity")
async def system_integrity(_=Depends(require_login)):
    """Verify the core install against the shipped manifest (SHA256). No git needed."""
    from core.integrity import verify
    return verify()


@router.post("/api/system/integrity/repair")
async def system_integrity_repair(_=Depends(require_browser)):
    """Restore files that don't match the manifest (git installs), with per-file status."""
    from core.integrity import repair
    return repair()


@router.put("/api/runtime/true-speech")
async def toggle_true_speech(request: Request, _=Depends(require_login), system=Depends(get_system)):
    """Enter/exit true speech mode (conversation mode — continuous listen, no wakeword).

    System-level + ephemeral. Local mic, headphone tier (open-speaker AEC = later).
    FAIL-SAFE: if the mic can't be acquired, wakeword is left intact and we report
    failure — true speech mode simply doesn't engage.
    """
    data = await request.json()
    enabled = bool(data.get("enabled", False))
    mgr = system.get_conversation_manager()
    if mgr.anothers_browser():
        # on or off: both would end another person's browser session
        return JSONResponse({"status": "failed", "active": False, "note": mgr.ANOTHERS}, status_code=409)
    if enabled:
        # Switching endpoints: an active BROWSER session yields to local (its
        # source close sends "bye" so the tab shuts down cleanly). Browser mode
        # itself engages via the WS connect (/ws/conversation), not this PUT.
        if system.conversation_mode_enabled and getattr(system, "conversation_source", None) == "browser":
            logger.info("[CONV] local mode requested — ending the browser session")
            await asyncio.to_thread(mgr.stop)      # opens/closes audio, joins threads: off the loop
        ok = await asyncio.to_thread(mgr.start_local)
        if ok:
            mgr.remember("local")
        return {
            "status": "ok" if ok else "failed",
            "active": mgr.active,
            "note": "" if ok else (getattr(mgr, "refused", "") or
                                   "Sapphire couldn't open the mic on the computer it runs on. Check that one "
                                   "is plugged in and picked in Settings › Audio."),
        }
    if mgr.active:
        logger.info(f"[CONV] Off requested over HTTP (source={getattr(system, 'conversation_source', None)})")
    await asyncio.to_thread(mgr.stop)
    mgr.remember("off")
    return {"status": "ok", "active": mgr.active}


@router.get("/api/runtime/true-speech")
async def get_true_speech(_=Depends(require_login), system=Depends(get_system)):
    """Current true speech mode state (system-level) — for UI load-state.
    `last_mode` is the switch's remembered choice: a tab that chose Browser resumes from it."""
    if system.get_conversation_manager().anothers_browser():
        # another person's browser session: this tab's switch reads off, and is told why it cannot be used now
        return {"enabled": False, "source": None, "last_mode": "off", "busy": True}
    return {"enabled": bool(getattr(system, "conversation_mode_enabled", False)),
            "source": getattr(system, "conversation_source", None),
            "last_mode": getattr(config, "CONVERSATION_LAST_MODE", "off")}
