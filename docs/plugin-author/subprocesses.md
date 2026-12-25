# Subprocesses

Some plugins need to run an external program and keep it alive for the life of the plugin — a local model server, a media tool (mpv, ffmpeg), a protocol bridge, a helper binary in another language. Sapphire ships **`ProcessManager`** (`core/process_manager.py`) for exactly this: launch a child process, optionally supervise it, and kill it cleanly — including its whole process group — on unload, hot-reload, or shutdown.

Use it instead of calling `subprocess.Popen` yourself. Rolling your own teardown is where the orphaned-process and stuck-port bugs come from; `ProcessManager` already handles the cross-platform corner cases.

**Prefer declared services.** For the common case — a Python server that lives with the plugin — you no longer need to touch `ProcessManager` at all. Declare the service in `plugin.json` and core runs it for you, including an optional dedicated conda env for heavy dependencies. Hand-rolled `ProcessManager` (below) remains for binaries, custom argv, and anything the declarative form doesn't cover.

## Declared services (preferred for Python servers)

```json
{
    "environment": {
        "python": "3.11",
        "pip": ["torch", "some-tts-lib==1.2"],
        "conda": ["ffmpeg"],
        "channels": ["conda-forge"]
    },
    "capabilities": {
        "services": [{
            "name": "server",
            "entry": "server.py",
            "port_setting": "port",
            "health": "/health",
            "autostart": true,
            "restart": true
        }]
    }
}
```

- **`environment`** (top-level, optional) — the plugin gets its own conda env named `sapphire-plugin-<name>`, built **only on explicit user consent** (enable prompt or the Build button on the plugin card; builds can be gigabytes). `python` defaults to `"3.11"`; `pip`, `conda`, `channels` optional. The env's packages come from the `channels` you name and from nowhere else (`--override-channels`): name every channel the env needs, `conda-forge` included. With none named it is `conda-forge` alone. The machine's own conda channel list (Anaconda's `defaults`) is never used, so a build is the same on every machine. A `pip` line may carry a platform marker (`pkg; sys_platform == "win32"`); lines for another platform are left out. Editing the spec flips the env to *stale* and the UI offers a rebuild. Backend: `core/plugin_envs.py`; a receipt file inside the env tracks the spec hash.
- **`platforms`** (top-level, optional) — the `sys.platform` names the plugin runs on, e.g. `["linux", "win32"]` for a CUDA-only one. Anywhere else the card says so plainly, the build is refused and services stay down, so nothing gigabytes-large is fetched where it cannot run.
- **Big downloads go in `user/models/<plugin>/`.** Model weights, fetched engines, anything that can be downloaded again: Sapphire's backups always skip `user/models/` (the cache floor in `core/backup.py`), whatever the user's exclude list says. Anything else under `user/` is backed up, so a model kept beside your plugin's data turns a 100 MB backup into gigabytes. Keep what can't be rebuilt (uploads, the user's own files) in `user/<plugin>/`.
- **`environment.client`** (optional) — `{setting, label, help}` for a plugin whose server can run on another computer. `setting` names a boolean plugin setting (declare it in `settings`); while it is `true` the env is never needed, the services never start here, and the plugin card says `label: help` instead of offering a build. The enable prompt grows a third button (`label`) that turns it on and opens the plugin's settings. A settings save that flips it stops or starts the services. Not part of the env's spec hash, so adding it never marks a built env stale.
- **Sharing a service with other computers** — `core/worker_door.py` (stdlib + `cryptography`, no Sapphire imports, so a server that also runs alone can carry a copy; core's tests fail if a plugin's `worker_door.py` drifts from core's). Server half: `serve(ThreadingHTTPServer, Handler, "0.0.0.0", port, folder)` opens a TLS door with a self-signed cert; in the handler, `admit(self)` names the computer (None = refuse) and records it for the panel's "last seen". Use `user/worker_door/<plugin>/` as the folder and declare `environment.client`: core's `/api/worker-door/<plugin>` routes and the `shared/worker-door.js` panel (`mountWorkerDoor(el, '<plugin>')`) then manage who is let in, reading the port from a `share_port` setting. Client half: `s, base = session(pairing_string)` gives a requests session pinned to that cert with the key on every call, and the server's base URL (it returns the pair, not a bare session: `s.get(base + "/health")`); `context(base, pin)` gives an `SSLContext` for httpx. FlashHead and Kokoro both use it.
- **`services`** (under `capabilities`) — each entry is spawned via `ProcessManager` using the plugin's env python (or Sapphire's own interpreter if no `environment` is declared). `entry` is a `.py` file inside the plugin dir. `port_setting` names a plugin setting holding the port; `port` is a fixed fallback used when there's no setting or it's empty. Before start the port is reclaimed from orphans (`kill_process_on_port`: only a listener whose command line contains Sapphire's root is killed — a stranger is logged and left alone, and your service then fails to bind). A port equal to one of Sapphire's own (`WEB_UI_PORT`, `TTS_SERVER_PORT`, `SOCKS_PORT`) refuses the service. `autostart` (default true) and `restart` (default true, supervision) round it out.
- **A voice plugin's services follow the voice.** When the plugin also declares a `tts` provider, its services are that voice's model server: they run only while that provider is the voice in use, are stopped when another voice takes over (the memory comes back), and start again when it is picked. `services_blocked` is `"idle"` meanwhile, so a status page of yours should have words for it.
- **`health`** (optional, a path like `/health`) — a running process isn't a ready one: a service that downloads or compiles at start can take minutes. With `health` set, core polls `GET http://127.0.0.1:<port><health>` (`core/service_health.py`) and keeps one notification-center row per start: "Starting <plugin>" with your phase words and a bar, ending "<plugin> ready" or failed with your error. A start ready within 3 s makes no row. Answer JSON: `status` (`"ready"`, `"error"`, anything else = still starting), `phase` (words for now, optional), `progress` (`{"done": n, "total": n}`, optional), `error` (with `"error"`). The plugins tab shows the phase on the card while it starts. Never import `core.notify` in the service itself: it is a subprocess, and the store belongs to Sapphire's process.
- The service process receives env vars: `SAPPHIRE_PLUGIN` (plugin name), `SAPPHIRE_ROOT` (project root), `SAPPHIRE_SERVICE_PORT` (if a port resolved), and `SAPPHIRE_PLUGIN_SETTINGS` (current plugin settings as JSON, fresh on every restart).
- Lifecycle is automatic: start after boot (or on enable), stop on disable/unload/shutdown, logs at `user/logs/<plugin>-<service>.log`. If the env isn't built yet the plugin still loads — services stay dormant and the card shows a Build button.
- Talk to your service over localhost HTTP from your in-process tool code (the Kokoro pattern). For one-shot scripts, `plugin_loader.get_env_python(name)` returns the right interpreter.

## Quick Start

Spawn the process when your plugin loads, tear it down when it unloads:

```python
# daemon.py — managing an external server process
from pathlib import Path
from core.paths import PROJECT_ROOT
from core.process_manager import ProcessManager

_proc = None


def start(plugin_loader, settings):
    global _proc
    base_dir = PROJECT_ROOT   # never count .parents — a short chain lands on a real folder and fails silently
    server = Path(__file__).parent / "bin" / "my-server"

    _proc = ProcessManager(
        script_path=server,
        log_name="my-plugin",        # → user/logs/my-plugin.log
        base_dir=base_dir,
        command_args=[str(server), "--port", "9876"],
    )
    _proc.start()
    _proc.monitor_and_restart(check_interval=10)   # optional: auto-restart if it dies


def stop():
    global _proc
    if _proc:
        _proc.stop()                  # SIGTERM the whole group, then SIGKILL
        _proc = None
```

That's the whole contract: `start()` in your plugin's `start()`, `stop()` in your plugin's `stop()`. Because daemons survive hot-reload (`stop()` then `start()` again), the child is rebuilt cleanly each reload instead of leaking.

## API

### `ProcessManager(script_path, log_name, base_dir, command_args=None, env_callback=None, python_exe=None)`

| Param | Type | Description |
|-------|------|-------------|
| `script_path` | `Path` | The script or binary to run. Point it at the actual file, not a bare PATH name. A `.py` path with no `command_args` is not checked: a wrong one still "starts" and the child exits at once, so read the log. |
| `log_name` | `str` | Log file name — output goes to `user/logs/{log_name}.log` (started fresh on each start; the run before it is kept as `{log_name}.log.prev`). |
| `base_dir` | `Path` | Project root, used for log placement. |
| `command_args` | `list` | Optional full command + args to run. If omitted, runs `script_path` directly. |
| `env_callback` | `callable` | Optional zero-arg callable returning an `env` dict. Called fresh on **every** start (including monitor restarts), so settings-derived env vars stay current. |
| `python_exe` | `str\|Path` | Interpreter used for `.py` scripts. Defaults to Sapphire's own interpreter; declared services with an `environment` get their env's python here. |

If `script_path` ends in `.py` and no `command_args` were given, the interpreter (`python_exe` or the current one) is prepended automatically. For any other file the executable bit is set (Unix) and it's run directly. Use `command_args` when you need flags or a specific argv.

### Methods

| Method | Returns | Description |
|--------|---------|-------------|
| `.start()` | `bool` | Spawn the process. Returns `False` if the file is missing or spawn fails. |
| `.stop()` | — | Stop the monitor and kill the process. **Unix:** `SIGTERM` the process group, wait 10s, then `SIGKILL`. **Windows:** `terminate()`, wait 10s, then `kill()`. |
| `.is_running()` | `bool` | Whether the child is currently alive. |
| `.monitor_and_restart(check_interval=10)` | — | Start a background thread that restarts the process if it exits. Call once, after `start()`. |

### `kill_process_on_port(port, owner=None)`

Module-level helper (`from core.process_manager import kill_process_on_port`) that frees a TCP port held by one of **your own** orphaned processes. It kills the listener only when its command line contains `owner` (default: Sapphire's folder), and never Sapphire herself or her parent. A stranger on the port is logged and left alone, so your service then fails to bind and says so. Returns `True` if it killed something; needs `psutil`, and kills nothing without it.

## Why ProcessManager and not raw Popen

It handles the things that bite you on teardown and reload:

- **Process-group kill (Unix).** The child is launched in a new session (`setsid`), and `stop()` kills the entire group — so a child that forks its own workers doesn't leave orphans.
- **Die-with-parent (Linux).** `PR_SET_PDEATHSIG` means the child receives `SIGTERM` if Sapphire itself dies unexpectedly — no zombies after a hard crash.
- **Cross-platform stop.** Process groups on Unix, `terminate()`→`kill()` on Windows.
- **Optional supervision.** `monitor_and_restart` brings the process back if it falls over.
- **Fresh env per spawn.** `env_callback` lets you inject current settings on every (re)start without monkey-patching.

## Advanced: async stdio streaming

If — and only if — your daemon needs to drive a child process over **async stdio pipes on its own event loop** (stream stdout turn-by-turn rather than launch-and-supervise), there is an advanced helper at `core/async_teardown.py` (`reap_subprocess`, `close_event_loop`) for tearing down an `asyncio` subprocess and its loop without leaking pipes or emitting `Event loop is closed` noise.

This path is advanced and currently **Linux/macOS-oriented** — `asyncio` subprocesses don't run under the `WindowsSelectorEventLoopPolicy` Sapphire sets at startup. Prefer `ProcessManager` for everything else; the async helper is expected to fold into `ProcessManager` as a supported mode later, so treat its API as not-yet-frozen.

## Reference for AI

SUBPROCESS MANAGEMENT:
- PREFERRED: declare Python servers in plugin.json — `capabilities.services` [{name, entry, port_setting, port (static fallback), health (optional GET path: JSON status ready|error|other + phase/progress{done,total}/error -> core/service_health.py notification row + plugins-card phase), autostart, restart}] (port reclaimed before start — only a listener carrying Sapphire's root is killed; a core port refuses the service) and optional top-level `environment` {python, pip, conda, channels, client} for a dedicated conda env (`client` {setting, label, help}: a boolean setting that, when true, keeps the services off for a server elsewhere) (`sapphire-plugin-<name>`, built on user consent, core/plugin_envs.py). A plugin that also declares a `tts` provider has its services run only while that provider is the voice in use (`services_blocked: "idle"` otherwise; core/plugin_loader.py `sync_voice_services`). Core handles spawn/supervise/stop; service gets SAPPHIRE_PLUGIN / SAPPHIRE_ROOT / SAPPHIRE_SERVICE_PORT / SAPPHIRE_PLUGIN_SETTINGS env vars.
- Downloads (weights, fetched code) go in `user/models/<plugin>/`: backups always skip `user/models/` (cache floor); the rest of `user/` is backed up. Optional manifest `platforms` ([sys.platform names]) refuses the env build and services elsewhere.
- Use `core.process_manager.ProcessManager` directly only for binaries, custom argv, or non-service shapes — do not call `subprocess.Popen` yourself.
- Construct with `ProcessManager(script_path, log_name, base_dir, command_args=None, env_callback=None, python_exe=None)`; `.py` paths get the interpreter (`python_exe` or current) prepended unless `command_args` is explicit, otherwise the file is run directly or via `command_args`.
- Methods: `.start() -> bool`, `.stop()` (Unix: process-group SIGTERM→SIGKILL; Windows: terminate→kill), `.is_running() -> bool`, `.monitor_and_restart(check_interval=10)` for auto-restart.
- `autostart: false` on a service = core never starts it at all (there is no start-on-demand call). `plugin_loader.restart_services(name)` restarts a plugin's running services.
- `kill_process_on_port(port, owner=None)` reclaims a TCP port from an orphaned process of ours (cmdline contains `owner`, default Sapphire's folder); a stranger's listener is left alone; needs psutil.
- Wire `.start()` into the plugin's `start()` and `.stop()` into `stop()`; the child is rebuilt cleanly across hot-reload.
- Unix safety: child runs in a new session (`setsid`) with `PR_SET_PDEATHSIG`, so process-group kill reaps children and the child dies if Sapphire dies.
- Logs go to `user/logs/{log_name}.log`, truncated each start. `env_callback` supplies a fresh env dict on every spawn.
- Advanced only: `core/async_teardown.py` (`reap_subprocess`, `close_event_loop`) tears down an asyncio subprocess + its loop for daemons that stream child stdio on their own event loop. Linux/macOS-oriented (asyncio subprocess is unavailable under the Windows Selector loop policy). Not-yet-frozen; prefer ProcessManager.
