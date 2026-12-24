# core/plugins/claude-code/agent_kind.py - the `claude_code` agent kind: a Claude Code session
#
# One agent = one Claude Code session on the claude-agent-sdk, alive between
# turns (conversational). Sapphire spawns it with a mission; it works; its
# report lands in her chat through the inbox. When Claude Code hits a fork it
# asks with AskUserQuestion, and that - and only that - reaches her as a
# question she answers with agent_action(..., 'answer', ...). Permissions are
# never routed to her (Krem, 2026-10-06: "catastrophic for all of us"): the
# session runs in the CLI's `auto` mode, where a classifier approves or denies
# each tool call; what it does not approve is denied here with a reason.
#
# Proven live by scout D (tmp/agents-v2.md §19): the callback fires for
# AskUserQuestion under bypass AND auto; a 620 s pending answer reaches Claude;
# the session resumes by id after a disconnect; interrupt leaves it usable.
#
# Modes: project (a workspace under workspace_dir), plugin (user/plugins/<name>,
# with the plugin-author docs injected and a validation pass after), core (the
# Sapphire root itself). Replaces plugins/claude-code's headless workers and
# the Trinity tmux plugin.
#
# Connections (the `connection` setting, 2026-12-23): `signin` is the sealed
# one above - the Claude sign-in, nothing from the user's own Claude Code
# settings. `own` is the user's own Claude Code setup: a local model server
# (Magnitude, LM Studio, Ollama, llama.cpp) or a gateway. Such a setup lives
# in the user-level Claude Code settings file (Magnitude's "connect Claude
# Code" writes its endpoint, token and model there) or in the environment, so
# `own` loads the `user` setting source and lets the endpoint variables
# through; the Local endpoint setting covers a box where the CLI was never set
# up. Anthropic does not support non-Claude models behind Claude Code: it
# works as far as the server speaks the Messages protocol. The kind stays
# `cloud` either way - nothing here can prove where an endpoint is.
import asyncio
import json
import sys
import logging
import os
import queue
import threading
import time
import warnings
from collections import deque
from pathlib import Path

from core.agents.base import Agent as BaseAgent
from core import acting, paths

logger = logging.getLogger(__name__)

STORE = 'claude-code'
ASK_FORK_S = 600               # a fork waits this long for the director
REPORT_MAX = 12000             # characters of a report that enter the chat: its row is permanent in her history
STOP_GRACE_S = 20              # an interrupted session that has not ended by then is cancelled
STDERR_KEEP = 12               # the CLI's last stderr lines, for a failure report
NOTE_WAIT_S = 30               # a message into a running turn waits this long for the session's words
NEW_TURN_WAIT_S = 15           # a turn the CLI starts by itself (a message too late to fold) must begin by then
NOTE_REPLY_MAX = 4000          # characters of a reply that go back as the tool result
MANUAL_NOTE = ("auto permissions are not available on this model, so this session ran with no automatic approval and "
               "every call that needed approval was refused. To let it write files and run commands, the user "
               "switches Permissions to Bypass in Settings > Plugins > Claude Code.")
from core.paths import PROJECT_ROOT, SYSTEM_PLUGINS_DIR

_ROOT = str(PROJECT_ROOT)
_HELPERS = None


def _helpers():
    """The plugin's tool module (validation, CLAUDE.md, env, binary)."""
    global _HELPERS
    if _HELPERS is None:
        import importlib
        _HELPERS = importlib.import_module('plugins.claude-code.tools.claude_code_tools')
    return _HELPERS


def _settings():
    try:
        from core.plugin_loader import plugin_loader
        return plugin_loader.get_plugin_settings(STORE) or {}
    except Exception:
        return {}


def _sdk():
    try:
        import importlib
        importlib.invalidate_caches()           # a package pip just installed is not in the caches yet
        import claude_agent_sdk as sdk
        return sdk
    except ImportError:
        # the plugin's optional extra (plugin.json `extra`, core/extras.py):
        # one click on the plugin card installs it, no restart
        raise RuntimeError("The Claude Agent SDK is not installed yet. Ask the user to click Install on the "
                           "Claude Code card (Settings → Plugins) - about 250 MB, a minute or two - then spawn again.")


def _head(text, n=120):
    s = ' '.join(str(text or '').split())
    return s if len(s) <= n else s[:n - 1] + '…'


def _claude_exe():
    """The Claude Code binary on this computer: `claude` on PATH, else the one
    the SDK ships (241 MB, in its own package) - a box that never installed
    Claude Code still has a CLI to sign in with."""
    import shutil
    exe = shutil.which('claude')
    if exe:
        return exe
    try:
        import claude_agent_sdk
        cand = Path(claude_agent_sdk.__file__).parent / '_bundled' / ('claude.exe' if os.name == 'nt' else 'claude')
        if cand.is_file():
            return str(cand)
    except Exception:
        pass
    return 'claude'


def _not_signed_in(why):
    return 'not logged in' in why.lower() or '/login' in why


def _login_help():
    """What a run on a box with no Claude sign-in reports (verified 2026-10-08:
    the CLI answers "Not logged in · Please run /login", apiKeySource none,
    cost 0 - nothing ran, nothing was billed). Sapphire blanks ANTHROPIC_API_KEY
    for the CLI (helpers._cli_env), so the only way in is Claude Code's own
    sign-in, and this says how - and names the other connection, since a user
    whose Claude Code runs on a local model lands here on the default one."""
    exe = _claude_exe()
    if os.name == 'nt':
        # cmd wants the quotes, PowerShell wants `&` before a quoted path; a
        # Windows service has no "service environment" to edit
        cmd = f'"{exe}" auth login' if ' ' in exe else f"{exe} auth login"
        token = ("or set CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token` with `setx CLAUDE_CODE_OAUTH_TOKEN <token>`, "
                 "then close and reopen Sapphire and its launcher")
        if ' ' in exe:
            cmd += ' (in PowerShell put `& ` in front)'
    else:
        cmd = f"{exe} auth login"
        token = "or set CLAUDE_CODE_OAUTH_TOKEN from `claude setup-token` in her service environment"
    return (f"Claude Code has no working sign-in on this computer, so nothing ran and nothing was billed. "
            f"Sign in once, as the user Sapphire runs as: `{cmd}` (pick the Claude account "
            f"with your subscription, not the Console/API key), {token}. Sapphire never hands the CLI an API key. "
            f"If Claude Code runs on a local model or a gateway here instead, set Connection to "
            f"'My Claude Code setup' in Settings > Plugins > Claude Code.")


def _endpoint_help(why):
    """The `own` connection's version: the trouble is a model server, not a
    Claude account. The sign-in help said "pick the account with your
    subscription" to a user whose local server had only refused a token."""
    return (f"The model server behind this session refused it or could not be reached ({_head(why, 200)}), so nothing "
            f"ran. This session runs on the user's own Claude Code setup, not a Claude sign-in: check that the local "
            f"model server is running and that Claude Code is connected to it - or fill in Local endpoint (and Model) "
            f"in Settings > Plugins > Claude Code.")


def _connection(settings):
    """'own' = the user's own Claude Code setup (a local model server or a
    gateway); anything else = 'signin', the sealed Claude sign-in."""
    return 'own' if str((settings or {}).get('connection') or '').strip().lower() == 'own' else 'signin'


def describe():
    """What a session would run on right now, in one line: the engine adds it
    to this kind's screen, to agent_list and to the spawn reply. Those are tool
    RESULTS - a setting's value never goes into the tool schema, which is the
    front of the prompt cache. She reads it to know which Claude Code she is
    handing a mission to: Claude itself, or the user's local model."""
    s = _settings()
    if _connection(s) == 'own':
        model = str(s.get('model') or '').strip()
        return ("runs on the user's own Claude Code setup - a local model or a gateway"
                + (f", model {model}" if model else '') + ", not a Claude subscription")
    return "runs on the user's Claude sign-in (their subscription)"


def _python_hint():
    """Sapphire's own Python environment is scrubbed from the session's PATH on
    purpose (helpers._clean_env): a session must not pip-install into her. On a
    Windows box whose only Python lives in conda that leaves NONE - `python` is
    the Microsoft Store stub, "test your work by running it" cannot be done,
    and the session burns its turns hunting an interpreter (windows scout,
    2026-12-23). So it is told where one is, to build its own environment from."""
    exe = sys.executable or ''
    if os.name == 'nt' and os.path.basename(exe).lower() == 'pythonw.exe':
        exe = os.path.join(os.path.dirname(exe), 'python.exe')      # the console one beside it
    if not exe or not os.path.isfile(exe):
        return ''
    return (f"Python: Sapphire's own Python environment is kept off your PATH on purpose. If `python` is missing here, or "
            f"is not a real interpreter, make a virtual environment of your own inside the workspace - run the "
            f"interpreter at {exe} with the arguments `-m venv .venv` - and use the python inside .venv from then on. "
            f"Never install packages with the interpreter at that path itself.")


def _windowless(inner, flag):
    """`inner` (the anyio module) with open_process starting its child with
    `flag` added to the creation flags; everything else is anyio's own."""
    class _Anyio:
        _sapphire_windowless = True

        def __getattr__(self, name):
            return getattr(inner, name)

        async def open_process(self, *a, **k):
            k['creationflags'] = k.get('creationflags', 0) | flag
            return await inner.open_process(*a, **k)

    return _Anyio()


def _no_console_window():
    """Windows: the CLI is a console program and Sapphire runs windowless
    (pythonw). The SDK starts it with no creation flags (0.2.163 calls
    anyio.open_process without `creationflags`, and has no option for one), so
    every session got a black console window of its own, and closing that
    window killed the session (windows scout, 2026-12-23). CREATE_NO_WINDOW is
    what every other child of Sapphire's gets (core/process_manager.py). The
    SDK's transport module is given a wrapped `anyio`, once. An SDK that moved
    the call makes this do nothing; it never raises."""
    if sys.platform != 'win32':
        return
    try:
        import subprocess
        from claude_agent_sdk._internal.transport import subprocess_cli as mod
        inner = getattr(mod, 'anyio', None)
        if inner is None or getattr(inner, '_sapphire_windowless', False):
            return
        mod.anyio = _windowless(inner, subprocess.CREATE_NO_WINDOW)
    except Exception as e:
        logger.debug(f"[claude-code] the CLI may open a console window: {e}")


class Agent(BaseAgent):
    """A Claude Code session. run(mission) opens it and takes the first turn;
    say(text) sends another; stop() interrupts and closes it. Idle past
    idle_timeout_min it rests - the row keeps the session id, and the next
    say() wakes it with --resume."""

    def __init__(self, row, engine):
        super().__init__(row, engine)
        h = _helpers()
        o = self.options
        # mode is metadata a wake needs (the cwd the session resumes in): it
        # rides the row beside wsname, not only the stored options
        self.mode = str(row.get('mode') or o.get('mode') or 'project').strip().lower()
        self._mode_note = None
        if self.mode not in ('project', 'plugin', 'core'):
            # said, not silent: "plugins" or "plugin mode" built in a project
            # workspace and nobody knew why the plugin never appeared
            self._mode_note = f"mode {self.mode[:24]!r} is not project, plugin or core - running in project mode"
            self.mode = 'project'
        # The workspace name sticks to the ROW once chosen: a wake passes the
        # say text as the mission, and re-deriving the name from it moved a
        # project-mode session into a fresh empty folder (two scouts, 2026-10-07).
        # Without a `name` option it is minted from the agent's own name and id
        # - NEVER from the mission: a slug of its first words landed in the
        # metadata file, a directory name and a replayed event, three places
        # the vault never touches (privacy scout, 2026-10-07).
        self.wsname = (str(row.get('wsname') or '').strip()
                       or h._safe_dir_name(o.get('name') or '', default='')
                       or h._safe_dir_name(f"{self.name}-{str(self.id)[:8]}", default='project'))
        if o.get('context'):
            self.mission = f"{self.mission}\n\n---\n\nContext:\n{o['context']}"
        self._say_q = queue.Queue()
        self._loop = None
        self._client = None
        self._cost = 0.0
        self._api_key = None            # apiKeySource when a key is billed; None = the login
        self._auth_noted = False        # the transcript says once what this session runs on
        self.workspace = None
        self._conn = 'signin'           # the connection this run is on (run() reads the setting)
        self._row_conn = str(row.get('connection') or 'signin')   # the one its session was made on
        self._continues = bool(self.resume_token)   # a wake: the workspace is its own, whatever becomes of the token
        self._model = None              # what the CLI says it runs (its init message)
        self._gateway = False           # its usage says a gateway or local endpoint served it
        self._asked_mode = None         # the permission mode asked for
        self._got_mode = None           # the one the CLI says it is in
        self._refused = 0               # calls the gate refused this turn
        self._stderr = deque(maxlen=STDERR_KEEP)
        self._live = False              # the CLI answered in this run
        self._task = None
        # Messages handed to the CLI and not yet echoed back (--replay-user-messages
        # echoes one when it LEAVES the CLI's queue), and the mid-run ones whose
        # reply is awaited. Both are touched on the session's loop only.
        self._sent = []
        self._awaiting = []
        self._echo_ok = False           # this CLI echoes at all
        self._more = False              # a turn the CLI starts by itself is coming
        self._no_turn = False

    # --- the thread -----------------------------------------------------------

    def run(self, mission):
        sdk = _sdk()
        warnings.filterwarnings('ignore', category=sdk.CanUseToolShadowedWarning)  # wrong for AskUserQuestion (verified)
        if self._cancelled.is_set():
            return                                   # stopped before it began: no CLI is ever spawned
        settings = _settings()
        self._conn = _connection(settings)
        if self.resume_token and self._row_conn != self._conn:
            # A session's history belongs to the model that wrote it: Claude's
            # signed thinking blocks replayed to a local server (or the other
            # way round) are refused. The workspace carries over; the memory
            # of earlier turns does not, and the transcript says so.
            self.event('note', 'the Connection setting changed since this session rested: a fresh session '
                               'in the same workspace, with no memory of the earlier turns')
            self.resume_token = None
        self.workspace = self._workspace(settings)
        # the row keeps what a wake must reuse
        self.remember(wsname=self.wsname, mode=self.mode, connection=self._conn)
        self._prepare_workspace(settings)
        _no_console_window()
        if self._mode_note:
            self.event('note', self._mode_note)
        self.event('note', f"{self.mode} mode in {self.workspace}" + (' (resumed)' if self.resume_token else ''))
        try:
            self._session(sdk, settings, mission)
        except (sdk.ProcessError, sdk.CLIConnectionError) as e:
            self.error = str(e)
            self.status = 'failed'
            hint = (' This session runs on your own Claude Code setup: check that the model server is running.'
                    if self._conn == 'own' else '')
            self.report(f"[{self.name} stopped: {_head(e, 300)}{self._cli_said()}]{hint}")
            return
        except Exception as e:
            # anything else ends in the base class (failed, and the engine tells
            # the chat); what the CLI printed as it died goes with it
            said = self._cli_said()
            if said:
                raise RuntimeError(f"{_head(e, 300)}{said}") from e
            raise
        if self._cancelled.is_set():
            return
        # the loop ended on the idle timeout: rest, with the session to pick up
        self.status = 'resting' if self.resume_token else 'done'

    def _session(self, sdk, settings, mission):
        """The session, and one second try when a RESUME never got an answer
        from the CLI: the session id no longer exists for this workspace (the
        workspace folder moved, Claude Code's own files were cleaned, the
        machine changed). That failure wrote the same dead id back to the row,
        the engine offered "wake it, its session is still there", and every
        say failed the same way (chaos scout, 2026-12-23). The say still gets
        done: a fresh session in the same workspace, and the transcript says
        it remembers nothing."""
        try:
            return self._run_loop(self._main(sdk, self._options(sdk, settings), mission))
        except Exception as e:
            if not self.resume_token or self._live or self._cancelled.is_set():
                raise
            self.event('note', f"the earlier session could not be resumed ({_head(e, 120)}): a fresh session "
                               f"in the same workspace, with no memory of the earlier turns")
            self.resume_token = None
            self._stderr.clear()
        return self._run_loop(self._main(sdk, self._options(sdk, settings), mission))

    def _on_stderr(self, line):
        line = str(line or '').strip()
        # `[claude-code:unrecognized_model] {...}` comes on every call to a model
        # the CLI has no entry for (seen live against a local endpoint,
        # 2026-12-23): a diagnostic, and in a failure report it reads as the cause
        if line and not line.startswith('[claude-code:unrecognized_model]'):
            self._stderr.append(line)

    def _cli_said(self):
        """The CLI's last stderr lines, for a failure report. No callback was
        registered before, so a bad endpoint, a model the server does not have
        or a session id it cannot find all read "exit code 1, check stderr"."""
        lines = list(self._stderr)[-3:]
        return (' | the CLI said: ' + _head(' / '.join(lines), 400)) if lines else ''

    def _run_loop(self, coro):
        """The session's own event loop on this thread. On Windows sapphire.py
        pins the Selector policy process-wide, and a Selector loop cannot spawn
        a subprocess - asyncio.run() inherited it and the SDK could not start
        the CLI at all (windows scout, 2026-10-07). A Proactor loop built here
        needs no signal handling; the global policy stays untouched - the same
        pattern as plugins/mcp_client. No asyncio.run() either: its executor
        shutdown waited on a blocked ask() for the full fork timeout."""
        loop = asyncio.ProactorEventLoop() if sys.platform == 'win32' else asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            return loop.run_until_complete(coro)
        except asyncio.CancelledError:
            # stop()'s last resort (_interrupt) cancelled a session that did
            # not end on the interrupt: that is a stop, not a failure
            return None
        finally:
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            asyncio.set_event_loop(None)
            loop.close()

    async def _main(self, sdk, options, mission):
        self._loop = asyncio.get_running_loop()
        self._task = asyncio.current_task()
        try:
            idle_s = max(60, int(float(_settings().get('idle_timeout_min') or 60) * 60))
        except (TypeError, ValueError):
            idle_s = 3600                    # "abc" in the box failed every spawn and every wake
        try:
            async with sdk.ClaudeSDKClient(options) as client:
                self._client = client
                # Stop arrived while the CLI was starting (the × in the first
                # seconds): the mission must not run anyway (race scout).
                if self._cancelled.is_set():
                    return
                await self._turn(sdk, mission)
                while not self._cancelled.is_set():
                    if self._more:
                        # a message that came too late to fold into the turn:
                        # the CLI starts a turn of its own for it - read that one
                        self._more = False
                        await self._turn(sdk, None)
                        continue
                    self.status = 'idle'
                    text = await self._loop.run_in_executor(None, self._next_say, idle_s)
                    if text is None:
                        # the idle timeout: from here on say() is refused, so a say
                        # that slipped in meanwhile is taken, not lost on a queue
                        # nothing reads (race scout, 2026-10-07)
                        self.status = 'resting'
                        text = self._next_say(0)
                        if text is None or self._cancelled.is_set():
                            break
                    await self._turn(sdk, text)
        finally:
            self._client = None
            self._task = None
            # a fork question still waiting when the session dies would hold
            # its thread for the whole timeout; the answer is None now
            self._end_question(None)
            self._release_notes()

    def _next_say(self, idle_s):
        try:
            return self._say_q.get(timeout=idle_s) if idle_s > 0 else self._say_q.get_nowait()
        except queue.Empty:
            return None

    async def _turn(self, sdk, text):
        self.status = 'running'
        self.begin_turn()               # the chat has not heard about THIS turn (core/agents/base.py)
        self._refused = 0
        buf = []
        got_result = False
        own = self._conn == 'own'
        self._no_turn = False
        self._more = False              # the turn being read now is the one that was coming
        # `text`: the turn's first message (a str; or a mid-run message's own
        # record, when it arrived between turns after all), or None for a turn
        # the CLI starts by itself for a message that was queued too late.
        entry = text if isinstance(text, dict) else ({'text': text} if text is not None else None)
        if entry is not None:
            entry['starts'] = True
            self._sent.append(entry)
            if entry.get('replied') is not None and entry not in self._awaiting:
                entry['echoed'].set()               # its reply is this turn's first words
                self._awaiting.append(entry)
            await self._client.query(entry['text'])
        async for msg in self._stream(None if entry is not None else NEW_TURN_WAIT_S):
            if isinstance(msg, sdk.SystemMessage) and msg.subtype == 'init':
                data = msg.data if isinstance(msg.data, dict) else {}
                self._live = True
                self.resume_token = data.get('session_id') or self.resume_token
                self._model = str(data.get('model') or '') or self._model
                # The mode the CLI is REALLY in. `auto` needs a model it knows
                # as Claude; on any other it starts in manual without a word,
                # and every call that needs approval then lands in _gate, which
                # refuses all but a question: a session that can read and
                # nothing else, with no reason given (verified in the docs and
                # the CLI's init schema, 2026-12-23). A server that answers
                # for Claude's model names (Magnitude's proxy) keeps auto.
                got = str(data.get('permissionMode') or '')
                if got and got != self._got_mode and self._asked_mode == 'auto' and got != 'auto':
                    self.event('note', f"permission mode is '{got}', not auto: {MANUAL_NOTE}")
                self._got_mode = got or self._got_mode
                src = data.get('apiKeySource')
                if src not in (None, 'none'):
                    self._api_key = src
                    if own:
                        if not self._auth_noted:
                            self.event('note', f"on your own Claude Code setup, with its key ({src})")
                    else:
                        self.event('note', f"billing an API key ({src}), not the login")
                elif not self._auth_noted:
                    # apiKeySource is 'none' for the sign-in AND for a bearer
                    # token to a local server: only the connection tells them apart
                    self.event('note', f"on your own Claude Code setup: model {self._model or 'its default'}" if own
                               else 'on the Claude Code sign-in (your subscription), no API key')
                self._auth_noted = True
            elif isinstance(msg, sdk.AssistantMessage):
                for b in msg.content:
                    if isinstance(b, sdk.TextBlock) and b.text:
                        buf.append(b.text)
                        self.event('text', _head(b.text, 200))
                        if self._awaiting:
                            # the first words after a mid-run message left the queue: its reply
                            w = self._awaiting.pop(0)
                            w['reply'] = b.text
                            w['replied'].set()
                    elif isinstance(b, sdk.ToolUseBlock):
                        self.event('tool_use', {'name': b.name, 'input': _input_head(b.input)})
            elif isinstance(msg, sdk.UserMessage):
                if isinstance(msg.content, str):
                    self._echo_ok = True                # the replay form (--replay-user-messages)
                    self._echoed(msg.content)
                else:
                    for b in (msg.content or []):
                        if isinstance(b, sdk.ToolResultBlock):
                            self.event('tool_result', {'id': b.tool_use_id, 'is_error': bool(b.is_error)})
                        elif isinstance(b, sdk.TextBlock) and b.text:
                            self._echoed(b.text)
            elif isinstance(msg, sdk.ResultMessage):
                got_result = True
                self._turn_done()
                self.resume_token = msg.session_id or self.resume_token
                if msg.total_cost_usd is not None:
                    self._cost = float(msg.total_cost_usd)
                self._note_usage(msg)
                body = self._capped('\n'.join(buf).strip())
                if getattr(msg, 'terminal_reason', None) in ('aborted_streaming', 'aborted_tools'):
                    # At shutdown the engine interrupts every session: that is a
                    # restart, not the director. The row said "[stopped by the
                    # director]" for good, and started a turn in a chat that
                    # was closing (chaos scout, 2026-12-23). The session rests.
                    if not getattr(self._engine, '_shutting_down', False):
                        self.report((body + '\n\n' if body else '') + '[stopped by the director]')
                elif msg.is_error:
                    why = ('; '.join(str(x) for x in (getattr(msg, 'errors', None) or []))
                           or str(msg.result or msg.subtype or 'error'))
                    if _not_signed_in(why):
                        self.report(_endpoint_help(why) if own else _login_help())
                    else:
                        # the CLI's subtype is 'success' even for a failed result
                        label = 'ended with an error' if msg.subtype == 'success' else f"ended: {msg.subtype}"
                        hint = (' This session runs on your own Claude Code setup: check that the model server is '
                                'running and serves this model.' if own else '')
                        self.report((body + '\n\n' if body else '') + f"[{label} — {_head(why, 300)}]{hint}")
                else:
                    tail = f"\n\n({self._ran_on()}session {str(self.resume_token or '')[:8]})"
                    denied = _denials(msg)
                    if self._manual() and (denied or self._refused):
                        # asked for auto, got manual: nothing approved a single
                        # call, and the director needs the way out, not a riddle
                        tail = f"\n\n[{MANUAL_NOTE}" + (f" Refused: {denied}" if denied else '') + ']' + tail
                    elif denied:
                        # auto mode's classifier said no to these; the director was not
                        # asked (by rule) - but should know what was refused
                        tail = f"\n\n[not allowed by the permission classifier: {denied}]" + tail
                    # The report is the FINAL message (msg.result), not every
                    # narration line of the turn ("Let me check…", "Now the
                    # tests…"): with keep_prompt the report row is permanent in
                    # her history and re-enters her context every turn (chaos
                    # scout, 2026-10-07). The narration is in the transcript
                    # ring, where agent_peek shows it; it is the body only when
                    # the CLI gave no result text.
                    final = (msg.result or '').strip() or body
                    final = self._capped(final)
                    if self.mode == 'plugin':
                        final = (final or '') + self._plugin_check()
                    self.report((final or '(no text)') + tail)
                    if self.mode == 'project':
                        self._workspace_ready()
        if self._no_turn:
            # no turn came for the queued message: it folded after all, or this
            # CLI never queued it. Nothing to report; the waiters are let go.
            self.event('note', 'no turn of its own came for the queued message')
            self._release_notes()
            return
        if not got_result:
            self._turn_done()
        if not got_result and not self._cancelled.is_set():
            # The stream closed with no result (the CLI died mid-turn, a local
            # server dropped the connection). Nothing was reported, the agent
            # went back to idle, and the director waited on a turn that was over.
            body = self._capped('\n'.join(buf).strip())
            self.report((body + '\n\n' if body else '')
                        + f"[the session's turn ended without a result{self._cli_said()}]")

    async def _stream(self, first_wait=None):
        """The turn's messages. `first_wait`: how long the FIRST one may take, for
        a turn the CLI is expected to start by itself; past it this just ends
        (and `_no_turn` says why), so a session can never sit "running" on a
        turn that is not coming."""
        it = self._client.receive_response().__aiter__()
        first = True
        while True:
            try:
                if first and first_wait:
                    msg = await asyncio.wait_for(it.__anext__(), first_wait)
                else:
                    msg = await it.__anext__()
            except StopAsyncIteration:
                return
            except asyncio.TimeoutError:
                self._no_turn = True
                return
            first = False
            yield msg

    def _echoed(self, text):
        """The CLI echoed a message: it has left the CLI's queue (measured on
        2.1.286: a message folded into a running turn is echoed at the step
        boundary, just before the model call that sees it). A mid-run message
        now waits for the session's next words."""
        said = ' '.join(str(text or '').split())
        for e in self._sent:
            if ' '.join(e['text'].split()) == said:
                self._echo_ok = True
                self._sent.remove(e)
                if e.get('replied') is not None and not e['replied'].is_set() and e not in self._awaiting:
                    e['echoed'].set()
                    self._awaiting.append(e)
                return

    def _turn_done(self):
        """A turn's result is in. A mid-run message still waiting for words gets
        none from this turn. One that was never echoed did not fold into it
        (sent during the turn's last model call): the CLI starts a turn of its
        own for it right away, whose first words are its reply - so the reader
        goes on (`_more`) instead of resting on a turn nobody reads. Only on a
        CLI that echoes at all: without echoes nothing tells a folded message
        from a queued one, and the reader must not wait."""
        for w in self._awaiting:
            w['replied'].set()
        self._awaiting = []
        self._sent = [e for e in self._sent if not e.get('starts')]
        if not self._sent:
            return
        if not self._echo_ok:
            self._release_notes()
            return
        for e in self._sent:
            if e.get('replied') is not None and not e['replied'].is_set():
                e['echoed'].set()
                self._awaiting.append(e)
        self._more = True

    def _release_notes(self, ended=False):
        """Let every waiting mid-run message go (the session ended, or no turn
        came): its caller gets "delivered, no words yet", never a hang."""
        for w in self._sent + self._awaiting:
            if w.get('replied') is not None:
                w['echoed'].set()
                w['replied'].set()
        self._sent, self._awaiting, self._more = [], [], False
        while True:                                  # one that was parked for the next turn
            try:
                w = self._say_q.get_nowait()
            except queue.Empty:
                break
            if isinstance(w, dict) and w.get('replied') is not None:
                w['ended'] = True
                w['replied'].set()

    def _note_usage(self, msg):
        """The CLI names who served each model in its usage: 'gateway' is any
        endpoint that is not Anthropic's own, a local server included."""
        try:
            for u in (getattr(msg, 'model_usage', None) or {}).values():
                if isinstance(u, dict) and u.get('provider') == 'gateway':
                    self._gateway = True
        except Exception:
            pass

    def _ran_on(self):
        """What every report says it ran on. total_cost_usd is the CLI's
        estimate at API list price, computed whether or not anyone is billed.
        On the login (Pro/Max) it is not a bill, so it only shows when a key
        is (verified 2026-10-07); the login is NAMED instead. A local model or
        a gateway is named with its model: no dollar figure means anything
        there, and "your Claude sign-in" would be false."""
        if self._conn == 'own' or self._gateway:
            what = 'your own Claude Code setup' if self._conn == 'own' else 'a gateway or local endpoint'
            return f"{what}, model {self._model} · " if self._model else f"{what} · "
        if self._api_key:
            return f"cost so far ${self._cost:.2f} ({self._api_key}) · "
        return 'your Claude sign-in · '

    def _manual(self):
        """auto was asked for and the CLI says it is in another mode."""
        return self._asked_mode == 'auto' and bool(self._got_mode) and self._got_mode != 'auto'

    def _capped(self, text):
        """A report's row is permanent in her history and comes back every turn.
        Nothing cut it: a model that ends its turn by pasting a whole file put
        100 KB there, and a report bigger than her window could not be answered
        at all (chaos scout, 2026-12-23)."""
        text = text or ''
        if len(text) <= REPORT_MAX:
            return text
        return (text[:REPORT_MAX].rstrip() + f"\n\n[report cut here: {len(text):,} characters in all. Ask {self.name} for "
                f"a short summary (agent_action say), or read the files in its workspace.]")

    # --- what the director does -------------------------------------------------

    def say(self, text):
        if self._client is None or self.status != 'idle':
            return f"{self.name} is {self.status}; it takes a say only while idle.", False
        self._say_q.put(text)
        return f"{self.name} took your message.", True

    def note(self, text, wait=None):
        """A message INTO the running turn: the director refining the work, or
        asking something, without stopping it. Built into the CLI: a message
        sent while a turn runs is queued and handed to the model at its next
        step, and the session's next words are its reply. Waits up to `wait`
        seconds (NOTE_WAIT_S) for those words and says honestly which of three
        things happened: it replied; it has the message and said nothing yet;
        the message is still queued behind the step it is in (one model call on
        a slow local model can outlast any wait). Nothing is lost in any case:
        a message too late to fold starts a turn of its own, reported as usual."""
        loop = self._loop
        if loop is None or self._client is None:
            return f"{self.name} is {self.status}; there is no running turn to speak into.", False
        w = {'text': str(text), 'echoed': threading.Event(), 'replied': threading.Event(), 'reply': None}
        try:
            loop.call_soon_threadsafe(self._send_note, w)
        except RuntimeError:
            return f"{self.name} is winding down - a moment, then say it again.", False
        w['replied'].wait(NOTE_WAIT_S if wait is None else max(0, wait))
        if w.get('failed'):
            return f"{self.name} did not take the message: {w['failed']}", False
        if w['reply']:
            reply = w['reply'] if len(w['reply']) <= NOTE_REPLY_MAX else w['reply'][:NOTE_REPLY_MAX].rstrip() + ' […]'
            return f"{self.name} replies (it is still working): {reply}", True
        if w.get('ended'):
            return f"{self.name} ended before it took the message.", False
        if w['echoed'].is_set():
            return (f"{self.name} has your message and has not answered in words yet. Its answer will be in its "
                    f"next report; agent_peek({self.name!r}) shows what it is doing."), True
        return (f"{self.name} is in the middle of a step: your message is queued and it sees it at its next step. "
                f"Its answer will be in its next report; agent_peek({self.name!r}) shows what it is doing."), True

    def _send_note(self, w):
        """On the session's loop."""
        client = self._client
        if client is None:
            w['ended'] = True
            w['replied'].set()
            return
        if self.status != 'running':
            self._say_q.put(w)              # between turns after all: it starts the next one
            return
        self.event('note', f"the director, into the running turn: {_head(w['text'], 160)}")
        self._sent.append(w)
        asyncio.ensure_future(self._query_note(client, w))

    async def _query_note(self, client, w):
        try:
            await client.query(w['text'])
        except Exception as e:
            if w in self._sent:
                self._sent.remove(w)
            w['failed'] = _head(e, 160)
            w['replied'].set()

    def stop(self):
        super().stop()
        loop = self._loop
        if loop is not None and self._client is not None:
            try:
                loop.call_soon_threadsafe(self._interrupt)
            except Exception as e:
                logger.debug(f"[claude-code] interrupt not sent: {e}")
        self._say_q.put(None)

    def _interrupt(self):
        """On the session's own loop: ask the CLI to end the turn - and, if the
        session has not ended STOP_GRACE_S later, cancel it. The interrupt was
        fire-and-forget: a CLI that never answered it (a local server holding a
        request open) left the thread alive, the agent "still winding down"
        to every say, and its name taken, for good (chaos scout, 2026-12-23).
        Cancelling closes the client, which ends the process."""
        client, task, loop = self._client, self._task, self._loop
        if client is not None:
            asyncio.ensure_future(client.interrupt())
        if task is not None and loop is not None:
            loop.call_later(STOP_GRACE_S, task.cancel)      # a finished task ignores it

    # --- the gate: AskUserQuestion to her, nothing else -------------------------

    async def _gate(self, name, inp, ctx):
        sdk = _sdk()
        if name != 'AskUserQuestion':
            # auto mode's classifier did not approve this call. The director is
            # never asked per command (Krem's ruling): say no, with a reason.
            self._refused += 1
            if self._manual():
                # no classifier at all on this model: "take another route" sent
                # the session round in circles, since every route is refused
                return sdk.PermissionResultDeny(
                    message="This session has no automatic approval on this model, and the director is not asked "
                            "per command, so calls that need approval are all refused. Do not keep trying: finish "
                            "with a report of what you could not do. The user can switch the Claude Code plugin's "
                            "Permissions setting to Bypass.")
            return sdk.PermissionResultDeny(
                message="This call was not approved automatically, and the director is not asked "
                        "per command. Take another route, or report what you need and why.")
        questions = inp.get('questions') if isinstance(inp, dict) else None
        questions = [q for q in questions if isinstance(q, dict)] if isinstance(questions, list) else []
        if not questions:
            # a string, a dict, a list of strings: the chat was shown an empty
            # question and every answer to it raised (chaos scout, 2026-12-23)
            return sdk.PermissionResultDeny(
                message="AskUserQuestion needs `questions`: a list of objects, each with `question`, `header` and "
                        "`options` (a list of objects with `label` and `description`). Ask again in that shape.")
        # run_in_executor copies NO context: the question would be queued, and the
        # turn that asks it would run, with nobody acting. Carry the person (not
        # this thread's stream override: the question is a turn of her own) and
        # the API key this agent was started under: her "agent asks" turn ran
        # with every tool, on text a key-driven agent wrote (hunt, v3 rung 4).
        from core import token_perms
        answers = await self._loop.run_in_executor(None, acting.carry(token_perms.keep(self.ask)),
                                                   {'questions': questions}, ASK_FORK_S)
        if not answers:
            return sdk.PermissionResultDeny(
                message="No answer from the director in time; choose the safe default and continue.")
        if isinstance(answers, str):
            answers = {q.get('question', ''): answers for q in questions}
        # the CLI's answers are strings per question: a multi-select pick list
        # goes as "A, B" (chaos scout, 2026-10-07)
        answers = {k: (', '.join(str(x) for x in v) if isinstance(v, (list, tuple)) else str(v))
                   for k, v in dict(answers).items()}
        return sdk.PermissionResultAllow(updated_input={'questions': questions, 'answers': answers})

    # --- setup ------------------------------------------------------------------------

    def _workspace(self, settings):
        h = _helpers()
        if self.mode == 'core':
            ws = _ROOT
        elif self.mode == 'plugin':
            if not self.wsname:
                raise RuntimeError("plugin mode needs a name: the plugin's directory under user/plugins.")
            from core.plugin_loader import core_name_collision
            clash = core_name_collision(self.wsname)
            if clash:
                raise RuntimeError(f"{clash}. Pick a unique name.")
            base = paths.user('plugins', base=_ROOT)
            ws_path = (base / self.wsname).resolve()
            try:
                ws_path.relative_to(base.resolve())
            except ValueError:
                raise RuntimeError(f"Invalid plugin name (path escape rejected): {self.wsname!r}")
            ws = str(ws_path)
            if not self._continues and os.path.isdir(ws) and os.listdir(ws):
                # Chaos #5: never silently build over an existing plugin
                raise RuntimeError(f"Plugin directory '{self.wsname}' already exists with contents. "
                                   f"Pick a unique name, or say() to the agent that built it.")
            os.makedirs(ws, exist_ok=True)
        else:
            ws, err = h._resolve_workspace(settings, self.wsname or 'project', mode=self.mode, root=_ROOT)
            if err:
                raise RuntimeError(err)
        err = h._sanity_check(ws, mode=self.mode, root=_ROOT)
        if err:
            raise RuntimeError(err)
        return ws

    def _prepare_workspace(self, settings):
        """project/plugin: a CLAUDE.md from the textareas if the workspace has
        none. core: the root's own CLAUDE.md stays; the core textarea rides
        the system prompt's append instead."""
        h = _helpers()
        if self.mode == 'core' or self._continues:
            return
        base = settings.get('coder_instructions', '')
        if self.mode == 'plugin':
            caps = self.options.get('capabilities') or []
            addendum = h._build_plugin_addendum(self.wsname, self.mission, caps, None)
            h._write_claude_md(self.workspace, base, settings.get('plugin_instructions', ''),
                               self.wsname, addendum=addendum)
        else:
            h._write_claude_md(self.workspace, base, settings.get('project_instructions', ''), self.wsname)

    def _options(self, sdk, settings):
        h = _helpers()
        clean = h._clean_env()
        # The SDK LAYS `env` OVER os.environ, it does not replace it (verified
        # in 0.2.163): every variable of Sapphire's process reached the CLI and
        # every Bash call it made - a SOCKS proxy's `socks5h://user:pass@…`, a
        # systemd unit's secrets - one `env` away from a tool result bound for
        # Anthropic (privacy scout, 2026-10-07; Krem's V5). So the CLI gets an
        # ALLOWLIST (h.CLI_ENV_KEEP), and everything else in the process
        # environment is blanked by name - the SDK removes only keys it finds
        # in `env`. ANTHROPIC_API_KEY is blanked there too: the login, never a key.
        own = self._conn == 'own'
        env = h._cli_env(own=own)
        cli_path = None
        wanted = str(settings.get('claude_binary') or '').strip().strip('"').strip("'")   # Explorer's "Copy as path" quotes
        wanted = os.path.expandvars(os.path.expanduser(wanted))     # %USERPROFILE%\.local\bin\claude.exe, as workspace_dir takes
        if wanted:
            # a full path to npm's claude.cmd is a file too, and went straight to
            # the SDK, which refuses a batch shim with its own less helpful words
            shim = os.name == 'nt' and wanted.lower().endswith(('.cmd', '.bat'))
            if os.path.isfile(wanted) and not shim:
                cli_path = wanted
            else:
                # a command NAME ('claude', 'claude.exe') is looked up as typed; the
                # setting used to ignore the value and always look up 'claude'
                resolved, err = h._resolve_claude_executable(clean, name=os.path.basename(wanted) or 'claude')
                if err:
                    raise RuntimeError(err)
                cli_path = resolved
        append = ''
        if self.mode == 'core':
            parts = [str(settings.get('coder_instructions') or '').strip(),
                     str(settings.get('core_instructions') or '').strip()]
            append = '\n\n'.join(p for p in parts if p)
        add_dirs = []
        if self.mode in ('plugin', 'core'):
            # docs for both; the logs only in core mode (ruled unrestricted). A
            # plugin-mode session is the narrower one, and the logs carry chat
            # names and exception text (privacy scout, 2026-10-07).
            dirs = [os.path.join(_ROOT, 'docs')]
            if self.mode == 'core':
                dirs.append(str(paths.user('logs', base=_ROOT)))
            for d in dirs:
                if os.path.isdir(d):
                    add_dirs.append(d)
            if self.mode == 'plugin':
                ref = str(SYSTEM_PLUGINS_DIR / 'elevenlabs')
                if os.path.isdir(ref):
                    add_dirs.append(ref)
        model = str(self.options.get('model') or settings.get('model') or '').strip() or None
        effort = str(self.options.get('effort') or settings.get('effort') or '').strip().lower() or None
        if effort not in (None, 'low', 'medium', 'high', 'xhigh', 'max'):
            # the SDK types it as a Literal: a stray value ("High", "2") failed every session
            self.event('note', f"effort {effort!r} is not one of low/medium/high/xhigh/max - using the default")
            effort = None
        try:
            budget = float(settings.get('max_budget_usd') or 0) or None
        except (TypeError, ValueError):
            budget = None
        cli_settings = None
        if own:
            # No dollars are spent on a local model, and the CLI's figure is a
            # list-price estimate: a server that answers under a Claude model
            # name (Magnitude's proxy) would end a free session at "$20".
            budget = None
            url, note = h._endpoint(settings.get('endpoint_url'))
            if note:
                self.event('note', note)
            if url:
                over = h._endpoint_env(url, model or '', env.get('ANTHROPIC_AUTH_TOKEN') or '')
                env.update(over)
                # A settings file's env block beats the process environment in
                # Claude Code, so a typed endpoint would lose to an older one in
                # the user's own settings. `--settings` outranks that file. The
                # token stays out of it: this value is on the command line.
                cli_settings = json.dumps({'env': {k: v for k, v in over.items() if k != 'ANTHROPIC_AUTH_TOKEN'}})
        mode = str(settings.get('permission_mode') or 'auto')
        if mode not in ('auto', 'bypassPermissions'):
            mode = 'auto'
        self._asked_mode = mode
        if self.mode != 'core':
            hint = _python_hint()
            append = '\n\n'.join(p for p in (append, hint) if p)
        system_prompt = {'type': 'preset', 'preset': 'claude_code'}
        if append:
            system_prompt['append'] = append
        if self.mode == 'core':
            sources = None                   # core mode: everything, the root's own CLAUDE.md included
        else:
            # signin: not the operator's ~/.claude. own: the user's Claude Code
            # setup IS in their user settings, so that source loads too.
            sources = ['user', 'project'] if own else ['project']
        return sdk.ClaudeAgentOptions(
            cwd=self.workspace,
            permission_mode=mode,
            can_use_tool=self._gate,
            system_prompt=system_prompt,                       # None would mean an EMPTY prompt (scout D)
            setting_sources=sources,
            settings=cli_settings,
            add_dirs=add_dirs,
            model=model,
            effort=effort,
            max_budget_usd=budget,
            resume=self.resume_token or None,
            cli_path=cli_path,
            env=env,
            stderr=self._on_stderr,
            # the CLI echoes each message as it leaves its queue: how a message
            # sent into a running turn is known to have been handed to the model
            extra_args={'replay-user-messages': None},
            strict_mcp_config=(self.mode != 'core'),
            mcp_servers={} if self.mode != 'core' else {},
        )

    def _workspace_ready(self):
        """Project mode: an index.html or a runnable .py in the workspace gets the
        Open/Run pill above the chat (WORKSPACE_READY), as the old worker did."""
        try:
            _helpers()._publish_workspace_ready(self.wsname or 'project', self.workspace)
        except Exception as e:
            logger.debug(f"[claude-code] workspace_ready not published: {e}")

    def _plugin_check(self):
        """Plugin mode: the structural validation after a turn, as report lines."""
        h = _helpers()
        try:
            v = h._validate_plugin(self.workspace)
        except Exception as e:
            return f"\n\nValidation did not run: {e}"
        public = {k: x for k, x in v.items() if not k.startswith('_')}
        lines = ['', '', 'Validation:'] + [f"  {'✓' if ok else '✗'} {k}" for k, ok in public.items()]
        if all(public.values()):
            lines.append(f"Next: activate_plugin({self.wsname!r}) to enable it.")
        else:
            missing = v.get('_missing_files') or []
            if missing:
                lines.append(f"Missing files: {', '.join(missing)}")
            if v.get('_not_utf8'):
                lines.append(f"Not UTF-8: {', '.join(v['_not_utf8'])} (rewrite as UTF-8)")
            lines.append(f"Say the failures back to {self.name} (agent_action('{self.name}', 'say', ...)).")
        return '\n'.join(lines)


def _denials(msg):
    """The tool calls auto mode's classifier refused this turn, as one short line."""
    try:
        items = list(getattr(msg, 'permission_denials', None) or [])
    except Exception:
        return ''
    names = []
    for d in items[:6]:
        name = d.get('tool_name') if isinstance(d, dict) else getattr(d, 'tool_name', None)
        inp = d.get('tool_input') if isinstance(d, dict) else getattr(d, 'tool_input', None)
        names.append(f"{name or '?'} {_input_head(inp)}".strip())
    more = f" (+{len(items) - 6} more)" if len(items) > 6 else ''
    return ', '.join(n for n in names if n) + more


def _input_head(inp):
    if not isinstance(inp, dict):
        return _head(inp, 100)
    for k in ('file_path', 'command', 'path', 'pattern', 'query', 'url', 'description'):
        if inp.get(k):
            return _head(inp[k], 100)
    return ''
