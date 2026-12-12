#!/usr/bin/env python3
# main.py - Sapphire Runner
# Manages sapphire.py lifecycle with restart support
#
# Exit codes from sapphire.py:
#   0  = Clean shutdown
#   42 = Restart requested
#   43 = Another Sapphire is running (instance lock or web port held) - not restarted
#   44 = Configuration error (web host, port or certificate), or a data folder a
#        newer version moved (core/layout.py) that nobody asked to be taken
#        back (core/rollback.py), or one that cannot be written
#        (core/paths.py unwritable) - not restarted
#   *  = Crash/error
#
# Signal exit codes (treated as clean shutdown):
#   -2, 130  = SIGINT (Ctrl+C)
#   -15, 143 = SIGTERM
#   -1, 129  = SIGHUP

import os
import sys
import subprocess
import signal
import time
import argparse
from pathlib import Path

IS_WINDOWS = sys.platform == 'win32'

# ANSI colors for terminal output
GREEN = '\033[92m'
YELLOW = '\033[93m'
RED = '\033[91m'
RESET = '\033[0m'

# Signal state
_runner_stopping = False
_child_process = None
_child_started = 0.0   # monotonic, set at spawn: a crash after a long healthy run is not the next strike
HEALTHY_SECONDS = 60
STOP_GRACE = 90        # seconds after a stop signal before the runner kills a child that will not end

# Exit codes that mean "user requested stop" not "crash"
CLEAN_EXIT_CODES = {
    0,          # Normal exit
    -2, 130,    # SIGINT (Ctrl+C) - negative on Unix, 128+sig on some systems
    -15, 143,   # SIGTERM
    -1, 129,    # SIGHUP
    3221225786, # STATUS_CONTROL_C_EXIT (0xC000013A) - Windows Ctrl+C termination
}


def log(msg, color=None):
    """Print with optional color."""
    # flush: with no terminal (a container, a service) the runner's lines sat
    # in a buffer until it exited, so a runner that stays up said nothing
    try:
        if IS_WINDOWS:
            # Windows doesn't handle ANSI well in all terminals
            print(f"[Runner] {msg}", flush=True)
        else:
            prefix = f"{color}" if color else ""
            suffix = f"{RESET}" if color else ""
            print(f"{prefix}[Runner] {msg}{suffix}", flush=True)
    except Exception:
        # A console that cannot show a character (a file name, on a cp1252 pipe) must not end what was
        # being said about: the restore's keep step raised here and was re-run at every start.
        try:
            print("[Runner] " + str(msg).encode('ascii', 'backslashreplace').decode('ascii'), flush=True)
        except Exception:
            pass


def handle_signal(signum, frame):
    """Handle termination signals - mark stopping and forward to child."""
    global _runner_stopping
    _runner_stopping = True

    if _child_process and _child_process.poll() is None:
        try:
            if IS_WINDOWS:
                # On Windows, Ctrl+C already sent CTRL_C_EVENT to entire console group.
                # Calling send_signal(SIGINT) would re-send CTRL_C_EVENT to the group
                # (including ourselves), causing double delivery. Skip it.
                pass
            else:
                _child_process.send_signal(signum)
        except (ProcessLookupError, OSError):
            pass  # Child already dead
    

def _wait_for_child(proc):
    """Wait for sapphire.py. Signals are forwarded by handle_signal(); after one,
    a child that does not end within STOP_GRACE seconds is killed, so a wedged
    shutdown cannot hang the runner (and the launcher) forever. sapphire.py's
    own teardown watchdog fires first, at 60 s, with the thread stacks."""
    deadline = None
    while True:
        try:
            return proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            if _runner_stopping and deadline is None:
                deadline = time.monotonic() + STOP_GRACE
            if deadline is not None and time.monotonic() > deadline:
                log(f"Sapphire did not stop within {STOP_GRACE}s, killing it", RED)
                proc.kill()
                return proc.wait()


def _not_ours() -> str:
    """Why this version does not open the data folder as it is (a newer
    Sapphire moved it to a newer layout, or keeps its files in a newer form),
    in the words for the person; '' when it is ours to open.

    THE RUNNER DECIDES NOTHING about such a folder. It asks, before every
    start, only to keep its OWN hands off it: its window below would build
    the settings object, and a pending restore would swap the whole folder.
    The app it starts is always the code on disk, and that is what refuses
    (or, on a go-ahead, takes the folder back). A runner that refused here
    by itself could never start the app that would have done that: in a
    container it is the only thing that ever starts. Standard library only."""
    try:
        from core import paths as _paths
        from core import layout as _layout
        from core import datastamp as _stamp
        from core import rollback as _rollback
        user = _paths.user()
        last = _rollback.last_refusal(user)
        half = _rollback.half_done(user)        # a taking-back the app goes on with (core/rollback.py)
        if half:
            return half + (f"\n\n{last}" if last else '')
        moved = _layout.moved_to(user)
        if moved:
            return _layout.refusal(moved) + (f"\n\n{last}" if last and moved > 0 else '')
        gen = _stamp.newer_generation(user)
        if gen:
            return _stamp.refusal(gen, str((_stamp.read(user) or {}).get('version') or ''))
    except Exception as e:
        return f"The data folder could not be looked at ({type(e).__name__}: {e})."
    return ''


def _cannot_write() -> str:
    """Why the data folder cannot be written, '' when it can (core/paths.py).
    Asked only after the app has ended with 44: the app decided, this is the
    reason for the page. Standard library only."""
    try:
        from core import paths as _paths
        return _paths.unwritable()
    except Exception:
        return ''


_refusal = ''       # what _not_ours() said before the last start: the refusal page's words


def _in_container() -> bool:
    return bool(os.environ.get('SAPPHIRE_DOCKER') or os.environ.get('SAPPHIRE_MANAGED')) or os.path.exists('/.dockerenv')


def _serve_refusal():
    """In a container, a start that was refused (exit 44) is not left to the
    restart policy: `restart: unless-stopped` started it again at once, for
    ever, with the reason scrolling past in a log nobody was reading. The
    runner stays up instead and answers every request on the web port with
    one page that says why, as "unavailable" (so the health check reads
    unhealthy), until the container is stopped."""
    try:
        from core import refusal_page
        from core import paths as _paths
        refusal_page.serve(_refusal, user_dir=_paths.user(), stop=lambda: _runner_stopping,
                           log=lambda m: log(m, YELLOW))
    except Exception as e:
        log(f"The page that says why could not be served ({type(e).__name__}: {e})", RED)


def _version_on_disk() -> str:
    try:
        return (Path(__file__).parent / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        return ''


def _start_again_on_new_code():
    """After its own steps: if the code on disk is now another version (an
    update was just applied, or pulled by hand), this runner is OLD code in
    memory and would stay so for as long as the service runs, applying later
    updates and restores, and judging the data folder, by rules the new
    version may have changed. So it replaces itself with the runner on disk,
    in the same process (the same pid: systemd, Docker and a terminal see no
    change). Not on Windows: there this is a new process, which the launcher
    and the job that ties the children to the runner would lose. Whatever goes
    wrong, the runner carries on as it always did."""
    mine, disk = os.environ.get('SAPPHIRE_RUNNER_VERSION', ''), _version_on_disk()
    if IS_WINDOWS or _runner_stopping or not disk or mine in ('', '?') or disk == mine:
        return
    log(f"The code is now Sapphire {disk} and this runner is {mine}: starting the runner again on the new code", YELLOW)
    try:
        sys.stdout.flush()
        sys.stderr.flush()
        os.execv(sys.executable, [sys.executable] + sys.argv)
    except Exception as e:
        log(f"The runner could not start itself again ({type(e).__name__}: {e}); it goes on as it is", RED)


def _prestart():
    """The runner's own steps before a start: a pending update, a pending
    restore, a queued GPU install, the integrity check. Not run on a data
    folder this version does not open (_not_ours). Returns an exit code to
    stop this start with, or None."""
    global _child_started

    # The runner's own downloads (git fetch, pip, the GPU wheels) go where the app's go. Only the app
    # applied the proxy setting, so with "SOCKS for everything" on the update was fetched from the
    # person's own address, minutes after the app had checked for it through the proxy.
    try:
        from core.socks_proxy import apply_proxy_env
        apply_proxy_env()
    except Exception as e:
        log(f"The proxy setting could not be read for the runner's own downloads ({type(e).__name__}: {e})", YELLOW)

    # Apply a pending update BEFORE spawning sapphire.py. This is the only
    # point where no Python process holds files open, so git pull can
    # overwrite `.py` files safely on Windows. Pip sync runs here too, so
    # new dependencies are installed before the import cascade fires.
    # Never blocks boot: any failure is written to user/last_update_result.json
    # and surfaced to the UI on next load, then we boot the previous version.
    try:
        from core.updater import apply_pending_update
        apply_pending_update()
    except Exception as e:
        log(f"Pending-update apply raised: {e}", RED)

    # Apply a pending RESTORE (swap user/) in this same safe window — nothing
    # holds user/ open before sapphire.py spawns (the instance lock lives in
    # the config dir for exactly this reason). Preserves the old user/ as
    # user.old for rollback; a broken restore never loops.
    if _runner_stopping:
        return None                     # a stop that came during the update: nothing more is begun
    _stranded = ''
    try:
        from core.restore import apply_pending_restore
        apply_pending_restore(log=lambda m: log(m, YELLOW))
    except Exception as e:
        log(f"Pending-restore apply raised: {e}", RED)
    try:                                # asked whatever the step above did, or failed to do
        from core.restore import stranded
        _stranded = stranded()
    except Exception as e:
        log(f"The data folder could not be looked at after the restore step: {e}", RED)
    if _stranded:
        # The data folder is set aside and nothing is under its name: a start
        # now would make an empty one there. Counted as a failed start, so it
        # is tried again (the restore goes on from its journal) and then given up.
        log(_stranded, RED)
        _child_started = 0.0
        return 1
    if _runner_stopping:
        return None                     # (a queued GPU install can take three quarters of an hour)

    # A queued GPU torch install runs in this same window: nothing holds torch's
    # DLLs before sapphire.py spawns, the only time pip can swap them on Windows.
    # Never blocks boot; the result goes to user/last_gpu_install.json.
    try:
        from core.gpu_install import apply_pending as apply_pending_gpu_install
        apply_pending_gpu_install(log=lambda m: log(m, YELLOW))
    except Exception as e:
        log(f"GPU install apply raised: {e}", RED)

    # Core integrity check (~22ms) — runs after any pending update applies, so it
    # catches a partial/half-applied update at boot instead of at crash-time. Logs via
    # the logging module (visible in journalctl) rather than the buffered launcher print.
    try:
        from core.integrity import log_boot_status
        log_boot_status()
    except Exception as e:
        log(f"Integrity boot check raised: {e}", YELLOW)
    return None


def run_sapphire():
    """Run sapphire.py and return its exit code."""
    global _child_process, _child_started, _refusal

    script_path = Path(__file__).parent / "sapphire.py"

    if not script_path.exists():
        log(f"ERROR: sapphire.py not found at {script_path}", RED)
        return 1

    _start_again_on_new_code()          # (the code changed under a runner that could not replace itself before)
    _refusal = _not_ours()
    if _refusal:
        log("The data folder is not one this version opens, so the runner's own steps (a pending update, a "
            "restore, a GPU install) are skipped. The app decides what to do with it:", YELLOW)
        mine, disk = os.environ.get('SAPPHIRE_RUNNER_VERSION', ''), _version_on_disk()
        if disk and mine not in ('', '?', disk):
            # This runner is the code it was started with; the app it starts is the code on disk.
            log(f"(This runner is Sapphire {mine} and the code is now {disk}: its own look at the folder may be "
                f"out of date. If the app starts normally, stop Sapphire completely and start it again.)", YELLOW)
    else:
        code = _prestart()
        if code is not None:
            return code
        _start_again_on_new_code()

    # A stop that arrived during the window above (Ctrl+C mid-pip) used to be
    # followed by a full boot anyway. Honour it here.
    if _runner_stopping:
        log("Stop requested during the pre-start window; not starting Sapphire", YELLOW)
        return 0

    try:
        _child_started = time.monotonic()
        _child_process = subprocess.Popen(
            [sys.executable, str(script_path)],
            stdin=sys.stdin,
            stdout=sys.stdout,
            stderr=sys.stderr
        )

        exit_code = _wait_for_child(_child_process)
        _child_process = None
        return exit_code

    except KeyboardInterrupt:
        # Windows: KeyboardInterrupt can bypass custom signal handler during wait()
        if _child_process and _child_process.poll() is None:
            try:
                _child_process.wait(timeout=15)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                try:
                    _child_process.kill()
                except OSError:
                    pass
        _child_process = None
        return 0  # Treat Ctrl+C as clean exit

    except Exception as e:
        log(f"ERROR: Failed to run sapphire.py: {e}", RED)
        _child_process = None
        return 1


def main():
    global _runner_stopping
    
    parser = argparse.ArgumentParser(description='Sapphire Voice Assistant Runner')
    parser.add_argument('--once', action='store_true', 
                        help='Run once without restart loop (for debugging)')
    parser.add_argument('--max-crashes', type=int, default=5,
                        help='Max consecutive crashes before giving up (default: 5)')
    args = parser.parse_args()
    
    # Register signal handlers
    signal.signal(signal.SIGINT, handle_signal)
    if hasattr(signal, 'SIGTERM'):
        signal.signal(signal.SIGTERM, handle_signal)
    if hasattr(signal, 'SIGHUP'):
        signal.signal(signal.SIGHUP, handle_signal)
    if hasattr(signal, 'SIGBREAK'):
        # Windows: a graceful stop from the launcher is CTRL_BREAK to our process
        # group (the console group gets it, sapphire.py included), never taskkill
        signal.signal(signal.SIGBREAK, handle_signal)
    
    log("Sapphire Runner starting", GREEN)

    # A data folder this version does not open (moved by a newer Sapphire, or
    # kept in a newer form) is NOT refused here any more: see _not_ours(). The
    # runner keeps its hands off it and starts the app, which decides.
    # Which version THIS runner is. It applies updates and restores with the
    # code it started with, for as long as it lives; its child may be newer
    # after an update, and has to be able to tell.
    try:
        os.environ['SAPPHIRE_RUNNER_VERSION'] = (Path(__file__).parent / 'VERSION').read_text(encoding='utf-8').strip()
    except OSError:
        os.environ['SAPPHIRE_RUNNER_VERSION'] = '?'

    # One Sapphire per user/. The second runner stops HERE, before the update
    # window and before any core import touches settings; the lock dies with
    # this process and the child is told the runner holds it (2026-10-16).
    from core.single_instance import acquire_or_exit, ENV_HELD, EXIT_ANOTHER_INSTANCE, EXIT_CONFIG
    _instance_lock = acquire_or_exit(Path(__file__).parent, who='The runner', log=lambda m: log(m, RED))
    os.environ[ENV_HELD] = f"v2:{os.getpid()}"   # v2: this runner holds the config-dir lock
    from core.single_instance import tie_children_to_me
    _job = tie_children_to_me(log=lambda m: log(m, YELLOW))   # Windows: no child outlives this runner
    
    if args.once:
        log("Running in single-run mode (--once)", YELLOW)
        exit_code = run_sapphire()
        log(f"Exited with code {exit_code}")
        sys.exit(0 if exit_code in CLEAN_EXIT_CODES or exit_code == 42 else exit_code)
    
    consecutive_crashes = 0
    backoff_seconds = 2
    
    while True:
        # (_runner_stopping is never put back to False here: every path that sees it ends the runner,
        #  and a stop that arrived between two starts was lost to that reset)
        exit_code = run_sapphire()
        
        # Check if runner itself was signaled to stop
        if _runner_stopping:
            log("Interrupted, exiting", YELLOW)
            sys.exit(0)
        
        # Check for clean exit codes (including signal-based exits)
        if exit_code in CLEAN_EXIT_CODES:
            log("Clean shutdown, exiting runner", GREEN)
            sys.exit(0)
        
        # Another instance, or a configuration that cannot work: restarting
        # would only repeat the same line five times and then give up anyway.
        if exit_code in (EXIT_ANOTHER_INSTANCE, EXIT_CONFIG):
            log("Not restarting: " + ("another Sapphire holds the instance lock or the web port"
                                      if exit_code == EXIT_ANOTHER_INSTANCE else
                                      "configuration error (web host, port or certificate), or a data folder "
                                      "this version cannot use (a newer version moved it, or it cannot be "
                                      "written): see the lines above"), RED)
            # In a container, a data folder this version does not open is not
            # left to the restart policy (see _serve_refusal). Asked again NOW:
            # the runner's own steps before this start may have changed the
            # folder (a restore), and exit 44 is also a web server that did
            # not come up, which a restart can heal and a page would only hide.
            if exit_code == EXIT_CONFIG and _in_container():
                global _refusal
                _refusal = _not_ours() or _cannot_write()
                if _refusal:
                    _serve_refusal()        # until the container is stopped
                    sys.exit(0 if _runner_stopping else exit_code)
            sys.exit(exit_code)

        # Restart requested
        if exit_code == 42:
            log("Restart requested, restarting in 1 second...", YELLOW)
            consecutive_crashes = 0
            time.sleep(1)
            
            # Double-check we weren't interrupted during sleep
            if _runner_stopping:
                log("Interrupted during restart delay, exiting", YELLOW)
                sys.exit(0)
            continue
        
        # Crash or error
        if _child_started and time.monotonic() - _child_started >= HEALTHY_SECONDS:
            consecutive_crashes = 0   # it ran healthy for a while: a new story, not strike N
        consecutive_crashes += 1
        hint = " - no traceback above means it was ended from outside (taskkill, launcher Stop, Task Manager)" if exit_code == 1 else ""
        log(f"Crashed with exit code {exit_code} (crash {consecutive_crashes}/{args.max_crashes}){hint}", RED)
        
        if consecutive_crashes >= args.max_crashes:
            log(f"Too many consecutive crashes, giving up", RED)
            sys.exit(1)
        
        # Exponential backoff: 2, 4, 8, 16, 32 seconds (capped)
        wait_time = min(backoff_seconds * (2 ** (consecutive_crashes - 1)), 32)
        log(f"Restarting in {wait_time} seconds... (Ctrl+C to exit)", YELLOW)
        
        # Sleep in small increments so Ctrl+C is responsive
        for _ in range(wait_time * 10):
            if _runner_stopping:
                log("Interrupted during backoff, exiting", YELLOW)
                sys.exit(0)
            time.sleep(0.1)


if __name__ == "__main__":
    main()