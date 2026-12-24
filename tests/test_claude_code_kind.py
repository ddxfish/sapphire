"""core/plugins/claude-code: the 2026-10-07 scout fixes to the kind and its helpers."""
import asyncio
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parent.parent
kind = importlib.import_module('plugins.claude-code.agent_kind')
helpers = importlib.import_module('plugins.claude-code.tools.claude_code_tools')


class TestHelpers:
    def test_windows_reserved_names_never_become_a_workspace(self):
        for bad in ('con', 'NUL', 'aux', 'com1', 'LPT9', 'prn'):
            assert helpers._safe_dir_name(bad) == f"{bad.lower()}-ws"
            assert helpers._slugify(f"{bad} please") != bad.lower()
        assert helpers._safe_dir_name('console') == 'console'          # a prefix is not a device
        assert helpers._safe_dir_name('') == 'project' and helpers._slugify('!!!') == 'project'

    def test_python_environment_guard_reads_windows_paths_too(self, tmp_path):
        root = tmp_path / 'sapphire'
        root.mkdir()
        env_ws = tmp_path / 'miniconda3' / 'envs' / 'x' / 'work'
        env_ws.mkdir(parents=True)
        err = helpers._sanity_check(str(env_ws), mode='project', root=str(root))
        assert err and 'Python environment' in err
        # the check compares '/'-shaped markers against the posix form of the path,
        # so a backslash path on Windows is caught the same way
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'tools' / 'claude_code_tools.py').read_text(encoding='utf-8')
        assert '.as_posix().lower()' in src

    def test_a_typed_binary_name_is_looked_up_as_typed(self, monkeypatch, tmp_path):
        seen = []
        monkeypatch.setattr(helpers.shutil, 'which', lambda n, path='': seen.append(n) or (f'/bin/{n}' if n == 'claude-dev' else None))
        path, err = helpers._resolve_claude_executable({'PATH': '/bin'}, name='claude-dev')
        assert err is None and path == '/bin/claude-dev' and seen == ['claude-dev']
        seen.clear()
        path, err = helpers._resolve_claude_executable({'PATH': '/bin'}, name='nope')
        assert path is None and err and seen == ['nope', 'claude']    # falls back to the plain name


class TestKind:
    def test_the_sdk_is_the_plugins_optional_extra_not_a_root_requirement(self):
        """250 MB nothing else uses: installed from the plugin card through core's
        one pip engine (core/extras.py `extra`), never by the main install (Krem, 2026-10-08)."""
        import json
        assert 'claude-agent-sdk' not in (ROOT / 'requirements.txt').read_text(encoding='utf-8')
        assert not (ROOT / 'install' / 'requirements-agents.txt').exists()
        m = json.loads((ROOT / 'core' / 'plugins' / 'claude-code' / 'plugin.json').read_text(encoding='utf-8'))
        assert m['extra']['pip'] == ['claude-agent-sdk>=0.2.163'] and m['extra']['modules'] == ['claude_agent_sdk']
        assert 'pip_dependencies' not in m                       # optional: the plugin loads without it
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        assert 'click Install on the' in src.split('def _sdk')[1].split('def _head')[0]

    def test_the_session_runs_on_its_own_loop_not_asyncio_run(self):
        """Windows: sapphire.py pins the Selector policy; a Selector loop cannot
        spawn the CLI. The kind builds a Proactor loop in its thread (as
        core/plugins/mcp_client does) and never calls asyncio.run()."""
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        assert 'asyncio.run(self._main' not in src           # the call that inherited the Selector policy
        assert "asyncio.ProactorEventLoop() if sys.platform == 'win32' else asyncio.new_event_loop()" in src

    def test_run_loop_runs_a_coroutine_and_leaves_no_loop_behind(self):
        a = object.__new__(kind.Agent)

        async def work():
            await asyncio.sleep(0)
            return 'ran'

        assert kind.Agent._run_loop(a, work()) == 'ran'
        assert asyncio._get_running_loop() is None      # nothing left running on this thread

    def test_a_stop_before_the_cli_connects_runs_nothing(self, monkeypatch):
        """The × in the first seconds used to let the whole mission run anyway
        while the UI said 'stopped' (race scout)."""
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        main = src.split('async def _main(')[1].split('def _next_say')[0]
        assert main.index('self._client = client') < main.index('if self._cancelled.is_set():\n                    return') < main.index('await self._turn(sdk, mission)')
        run = src.split('    def run(self, mission):')[1].split('def _run_loop')[0]
        assert 'if self._cancelled.is_set():\n            return' in run.split('settings = _settings()')[0]

    def test_a_wake_reuses_the_rows_workspace_name_and_the_idle_timeout_takes_a_late_say(self):
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        assert "row.get('wsname')" in src and 'self.remember(wsname=self.wsname, mode=self.mode, connection=self._conn)' in src
        main = src.split('async def _main(')[1]
        assert "self.status = 'resting'\n                        text = self._next_say(0)" in main
        assert 'self._end_question(None)' in main.split('finally:')[1]

    def test_the_kind_builds_from_a_row_with_a_remembered_name(self, monkeypatch):
        monkeypatch.setattr(kind, '_helpers', lambda: helpers)
        eng = SimpleNamespace(_row_update=lambda *a, **k: None)
        row = {'id': 'x1', 'name': 'Forge', 'kind': 'claude_code', 'chat': 'desk', 'mission': 'fix the tests please',
               'options': {'mode': 'project'}, 'wsname': 'my-site', 'resume_token': 'sess'}
        a = kind.Agent(row, eng)
        assert a.wsname == 'my-site', 'a wake must not re-derive the workspace from the say text'
        row2 = dict(row, wsname=None, options={'mode': 'project', 'name': 'aux'})
        assert kind.Agent(row2, eng).wsname == 'aux-ws'


class TestSecondWave:
    """The 2026-10-08 fixes (six-scout hunt)."""

    def test_the_cli_env_is_an_allowlist_and_everything_else_is_blanked(self, monkeypatch):
        """The SDK lays `env` OVER os.environ: a SOCKS credential in Sapphire's
        process reached the CLI's Bash (privacy scout). Every inherited variable
        not on the allowlist is blanked by name; the allowlist is copied clean."""
        monkeypatch.setenv('HTTPS_PROXY', 'socks5h://user:secret@host:1080')
        monkeypatch.setenv('SAPPHIRE_SECRET', 'x')
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-live')
        monkeypatch.setenv('LC_ALL', 'C.UTF-8')
        monkeypatch.setenv('CLAUDE_CODE_FOO', 'bar')
        monkeypatch.setenv('HOME', '/home/k')
        env = helpers._cli_env()
        assert env['HTTPS_PROXY'] == '' and env['SAPPHIRE_SECRET'] == '' and env['ANTHROPIC_API_KEY'] == ''
        assert 'LC_ALL' not in env and 'CLAUDE_CODE_FOO' not in env         # allowlisted: inherited as-is, not blanked
        assert env['HOME'] == '/home/k' and 'PATH' in env
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        assert 'env = h._cli_env(own=own)' in src.split('def _options(')[1]

    def test_the_workspace_name_comes_from_the_agent_never_the_mission(self, monkeypatch):
        """A slug of the mission's first words sat in agents.json (metadata-only
        by contract), in a directory name and in a replayed event (privacy scout)."""
        monkeypatch.setattr(kind, '_helpers', lambda: helpers)
        eng = SimpleNamespace(_row_update=lambda *a, **k: None)
        row = {'id': 'abcdef1234', 'name': 'Forge', 'kind': 'claude_code', 'chat': 'desk',
               'mission': 'Fix the export bug in my therapy notes diary', 'options': {'mode': 'project'}}
        a = kind.Agent(row, eng)
        assert a.wsname == 'forge-abcdef12'
        assert 'therapy' not in a.wsname and 'export' not in a.wsname
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'tools' / 'claude_code_tools.py').read_text(encoding='utf-8')
        assert "}, ephemeral=True)" in src.split('Events.WORKSPACE_READY')[1].split('except')[0]

    def test_windows_prefers_the_native_exe_and_refuses_the_npm_shim(self, monkeypatch):
        """`which('claude')` on an npm box returns claude.cmd - the one thing the
        SDK refuses to execute (windows scout)."""
        monkeypatch.setattr(helpers, '_IS_WINDOWS', True)
        table = {'claude.exe': r'D:\tools\claude\claude.exe', 'claude': r'D:\tools\npm\claude.cmd'}
        monkeypatch.setattr(helpers.shutil, 'which', lambda n, path='': table.get(n))
        path, err = helpers._resolve_claude_executable({'PATH': 'x'}, name='claude')
        assert err is None and path.endswith('claude.exe')
        table.pop('claude.exe')                                   # npm only: the shim is all there is
        path, err = helpers._resolve_claude_executable({'PATH': 'x'}, name='claude')
        assert path is None and 'batch shim' in err and 'EMPTY' in err
        path, err = helpers._resolve_claude_executable({'PATH': 'x'}, name='claude.cmd')
        assert path is None and 'batch shim' in err

    def test_workspace_dir_expands_vars_and_is_checked_before_it_is_made(self, monkeypatch, tmp_path):
        root = tmp_path / 'sapphire'
        root.mkdir()
        monkeypatch.setenv('MYWS', str(tmp_path / 'outside'))
        ws, err = helpers._resolve_workspace({'workspace_dir': '$MYWS/claude'}, 'thing', mode='project', root=str(root))
        assert err is None and ws == str(tmp_path / 'outside' / 'claude' / 'thing') and Path(ws).is_dir()
        # a refused path is NOT created first (it used to litter the repo root)
        ws, err = helpers._resolve_workspace({'workspace_dir': str(root / 'inside')}, 'thing', mode='project', root=str(root))
        assert ws is None and 'SAFETY' in err and not (root / 'inside').exists()

    def test_the_inside_sapphire_check_is_path_aware_not_a_string_prefix(self, tmp_path):
        root = tmp_path / 'sapphire'
        root.mkdir()
        sibling = tmp_path / 'sapphire-work'
        sibling.mkdir()
        assert helpers._sanity_check(str(sibling), mode='project', root=str(root)) is None
        assert 'SAFETY' in (helpers._sanity_check(str(root / 'x'), mode='project', root=str(root)) or '')

    def test_the_report_is_the_final_message_not_the_narration(self):
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        turn = src.split('async def _turn(')[1].split('# --- what the director does')[0]
        assert "final = (msg.result or '').strip() or body" in turn
        assert "self.report((final or '(no text)') + tail)" in turn
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'plugin.json').read_text(encoding='utf-8')
        assert 'READ access to user/logs' not in src


class TestWhatItRunsOn:
    """Krem, 2026-10-08: "will it pull from her system-wide API key? will it
    notify the user?" Verified against SDK 0.2.163 with an empty config dir: the
    bundled CLI runs, apiKeySource is 'none', the result is an error that reads
    "Not logged in · Please run /login", cost 0 - nothing ran, nothing billed."""

    def _kind(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('cc_kind', ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_the_cli_never_inherits_an_api_key(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-ant-should-never-reach-the-cli')
        monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'nor-this')
        monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'the-subscription-token-may')
        env = helpers._cli_env()
        assert env['ANTHROPIC_API_KEY'] == '' and env['ANTHROPIC_AUTH_TOKEN'] == ''
        assert 'CLAUDE_CODE_OAUTH_TOKEN' not in env      # not blanked: the SDK lays env over os.environ, so it passes through

    def test_a_box_with_no_sign_in_gets_told_how_not_a_cli_quirk(self):
        k = self._kind()
        assert k._not_signed_in('Not logged in · Please run /login')
        assert k._not_signed_in('Invalid API key · Please run /login')
        assert not k._not_signed_in('rate limited')
        help_text = k._login_help()
        assert 'auth login' in help_text and 'CLAUDE_CODE_OAUTH_TOKEN' in help_text and 'nothing was billed' in help_text
        exe = k._claude_exe()
        assert exe == 'claude' or Path(exe).is_file()       # PATH, or the SDK's bundled binary

    def test_every_report_names_what_it_ran_on(self):
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        turn = src.split('async def _turn(')[1].split('# --- what the director does')[0]
        assert "return 'your Claude sign-in · '" in turn, 'the login is named, not silent'
        assert 'billing an API key' in turn and 'no API key' in turn
        assert 'if _not_signed_in(why):' in turn and 'self.report(_endpoint_help(why) if own else _login_help())' in turn
        assert "'ended with an error' if msg.subtype == 'success'" in turn


# --- 2026-12-23: the user's own Claude Code setup (a local model, a gateway), Windows, a sloppier brain ---

class _Sdk:
    """The few SDK names the kind touches, as plain classes."""

    class SystemMessage:
        def __init__(self, subtype, data):
            self.subtype, self.data = subtype, data

    class TextBlock:
        def __init__(self, text):
            self.text = text

    class ToolUseBlock:
        pass

    class ToolResultBlock:
        pass

    class AssistantMessage:
        def __init__(self, content):
            self.content = content

    class UserMessage:
        content = None

    class ResultMessage:
        def __init__(self, **k):
            self.session_id, self.total_cost_usd, self.terminal_reason = 'sess1234abcd', None, None
            self.is_error, self.errors, self.result, self.subtype = False, None, 'all done', 'success'
            self.model_usage, self.permission_denials = None, None
            self.__dict__.update(k)

    class ProcessError(Exception):
        pass

    class CLIConnectionError(Exception):
        pass

    CanUseToolShadowedWarning = UserWarning
    ClaudeAgentOptions = staticmethod(lambda **k: k)
    PermissionResultDeny = staticmethod(lambda message: ('deny', message))
    PermissionResultAllow = staticmethod(lambda updated_input: ('allow', updated_input))


def _agent(monkeypatch, tmp_path, messages=(), conn='signin', **row):
    """A real kind Agent on a stand-in engine and a client that replays `messages`."""
    monkeypatch.setattr(kind, '_helpers', lambda: helpers)
    monkeypatch.setattr(kind, '_sdk', lambda: _Sdk)
    told, notes = [], []
    eng = SimpleNamespace(_row_update=lambda *a, **k: None, _shutting_down=False,
                          report_out=lambda agent, text: told.append(text), event_out=lambda agent, k: None)
    a = kind.Agent(dict({'id': 'abcdef1234', 'name': 'Forge', 'kind': 'claude_code', 'chat': 'desk',
                         'mission': 'm', 'options': {'mode': 'project'}}, **row), eng)
    a._conn, a.workspace = conn, str(tmp_path)

    async def query(text):
        return None

    async def receive_response():
        for m in messages:
            yield m

    a._client = SimpleNamespace(query=query, receive_response=receive_response)
    a.told = told
    a.notes = lambda: [e['data'] for e in a.transcript(0) if e['kind'] == 'note']
    return a


def _init(**data):
    return _Sdk.SystemMessage('init', dict({'session_id': 'sess1234abcd', 'apiKeySource': 'none',
                                            'model': 'claude-opus', 'permissionMode': 'auto'}, **data))


class TestOwnSetup:
    """Krem, 2026-12-23: a Windows user runs Claude Code on a local Qwen through
    Magnitude, whose "connect Claude Code" writes the endpoint into the USER-level
    Claude Code settings - the file project and plugin modes refused to load, on
    top of an environment that blanked every ANTHROPIC_* variable."""

    def test_the_own_connection_lets_the_endpoint_through_and_still_no_api_key(self, monkeypatch):
        monkeypatch.setenv('ANTHROPIC_BASE_URL', 'http://127.0.0.1:10100/inference/anthropic')
        monkeypatch.setenv('ANTHROPIC_AUTH_TOKEN', 'local')
        monkeypatch.setenv('ANTHROPIC_DEFAULT_HAIKU_MODEL', 'qwen')
        monkeypatch.setenv('ANTHROPIC_API_KEY', 'sk-ant-a-real-key')
        monkeypatch.setenv('HTTPS_PROXY', 'socks5h://user:secret@host:1080')
        own = helpers._cli_env(own=True)
        assert own['ANTHROPIC_BASE_URL'].startswith('http://127.0.0.1') and own['ANTHROPIC_AUTH_TOKEN'] == 'local'
        assert own['ANTHROPIC_DEFAULT_HAIKU_MODEL'] == 'qwen'
        assert own['ANTHROPIC_API_KEY'] == '' and own['HTTPS_PROXY'] == '', 'a key or a proxy secret never rides along'
        sealed = helpers._cli_env()
        assert sealed['ANTHROPIC_BASE_URL'] == '' and sealed['ANTHROPIC_AUTH_TOKEN'] == '', 'the sign-in stays sealed'

    def test_windows_machine_variables_are_kept_not_blanked(self, monkeypatch):
        """Blanked = present and empty to PowerShell, Python and make: worse than absent."""
        for k in ('PSMODULEPATH', 'PROCESSOR_ARCHITECTURE', 'NUMBER_OF_PROCESSORS', 'OS', 'PROGRAMW6432'):
            monkeypatch.setenv(k, 'value')
        env = helpers._cli_env()
        assert all(env.get(k) == 'value' for k in ('PSMODULEPATH', 'PROCESSOR_ARCHITECTURE', 'OS', 'PROGRAMW6432'))

    def test_a_pasted_openai_style_address_is_trimmed_to_the_server_root(self):
        assert helpers._endpoint('http://localhost:1234/v1/')[0] == 'http://localhost:1234'
        assert helpers._endpoint(' "http://localhost:1234/v1/messages" ')[0] == 'http://localhost:1234'
        url, note = helpers._endpoint('http://127.0.0.1:10100/inference/anthropic/proxies/claude-code')
        assert url.endswith('/proxies/claude-code') and note == ''
        assert helpers._endpoint('') == ('', '')
        url, note = helpers._endpoint('localhost:1234')
        assert url == '' and 'not an http' in note

    def test_a_typed_endpoint_aims_every_tier_at_the_one_model(self):
        env = helpers._endpoint_env('http://localhost:1234', 'qwen4')
        assert env['ANTHROPIC_BASE_URL'] == 'http://localhost:1234' and env['ANTHROPIC_AUTH_TOKEN'] == 'local'
        assert {env[k] for k in ('ANTHROPIC_MODEL', 'ANTHROPIC_DEFAULT_HAIKU_MODEL', 'ANTHROPIC_DEFAULT_SONNET_MODEL',
                                 'ANTHROPIC_DEFAULT_OPUS_MODEL', 'CLAUDE_CODE_SUBAGENT_MODEL')} == {'qwen4'}
        assert helpers._endpoint_env('http://x', token='mine')['ANTHROPIC_AUTH_TOKEN'] == 'mine'

    def test_the_session_options_follow_the_connection(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        o = a._options(_Sdk, {'max_budget_usd': 20})
        assert o['setting_sources'] == ['project'] and o['settings'] is None and o['max_budget_usd'] == 20.0
        assert o['env'].get('ANTHROPIC_API_KEY') == '' and callable(o['stderr'])
        a._conn = 'own'
        o = a._options(_Sdk, {'max_budget_usd': 20})
        assert o['setting_sources'] == ['user', 'project'], "her own Claude Code settings carry the endpoint"
        assert o['max_budget_usd'] is None, 'a list-price estimate must not end a free local session'
        assert o['settings'] is None
        o = a._options(_Sdk, {'endpoint_url': 'http://localhost:1234/v1', 'model': 'qwen4'})
        assert o['env']['ANTHROPIC_BASE_URL'] == 'http://localhost:1234' and o['model'] == 'qwen4'
        import json
        over = json.loads(o['settings'])['env']
        assert over['ANTHROPIC_BASE_URL'] == 'http://localhost:1234' and over['ANTHROPIC_DEFAULT_HAIKU_MODEL'] == 'qwen4'
        assert 'ANTHROPIC_AUTH_TOKEN' not in over, 'that value is on the command line'
        assert any('adds /v1 itself' in n for n in a.notes())

    def test_a_report_says_what_it_really_ran_on(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, [_init(), _Sdk.ResultMessage()])
        kind.Agent._run_loop(a, a._turn(_Sdk, 'go'))
        assert a.told[-1].endswith('(your Claude sign-in · session sess1234)')
        b = _agent(monkeypatch, tmp_path, [_init(model='anthropic-local/qwen4'), _Sdk.ResultMessage()], conn='own')
        kind.Agent._run_loop(b, b._turn(_Sdk, 'go'))
        assert 'your own Claude Code setup, model anthropic-local/qwen4 · session' in b.told[-1]
        assert 'sign-in' not in b.told[-1] and any('own Claude Code setup' in n for n in b.notes())
        # the sealed connection in core mode still loads user settings: the usage names a gateway
        c = _agent(monkeypatch, tmp_path, [_init(model='qwen4'), _Sdk.ResultMessage(
            model_usage={'qwen4': {'provider': 'gateway'}})])
        kind.Agent._run_loop(c, c._turn(_Sdk, 'go'))
        assert 'a gateway or local endpoint, model qwen4' in c.told[-1]

    def test_auto_that_fell_to_manual_is_said_with_the_way_out(self, monkeypatch, tmp_path):
        """`auto` needs a model the CLI knows as Claude. On another it starts in
        manual without a word and the gate refuses every write and command."""
        a = _agent(monkeypatch, tmp_path, [_init(permissionMode='default'), _Sdk.ResultMessage(
            permission_denials=[{'tool_name': 'Write', 'tool_input': {'file_path': 'a.py'}}])], conn='own')
        a._asked_mode = 'auto'
        kind.Agent._run_loop(a, a._turn(_Sdk, 'go'))
        assert 'Bypass' in a.told[-1] and 'Refused: Write a.py' in a.told[-1]
        assert 'permission classifier' not in a.told[-1], 'there was no classifier to blame'
        assert any("permission mode is 'default'" in n for n in a.notes())
        said = kind.Agent._run_loop(a, a._gate('Bash', {'command': 'ls'}, None))
        assert said[0] == 'deny' and 'Do not keep trying' in said[1]
        # a model the CLI does run auto on keeps the old words
        b = _agent(monkeypatch, tmp_path, [_init(), _Sdk.ResultMessage(
            permission_denials=[{'tool_name': 'Bash', 'tool_input': {'command': 'rm -rf x'}}])])
        b._asked_mode = 'auto'
        kind.Agent._run_loop(b, b._turn(_Sdk, 'go'))
        assert 'not allowed by the permission classifier: Bash rm -rf x' in b.told[-1]

    def test_a_refused_credential_on_a_local_server_is_not_told_to_pick_a_subscription(self, monkeypatch, tmp_path):
        bad = _Sdk.ResultMessage(is_error=True, result='Invalid API key · Please run /login')
        a = _agent(monkeypatch, tmp_path, [_init(), bad], conn='own')
        kind.Agent._run_loop(a, a._turn(_Sdk, 'go'))
        assert 'model server' in a.told[-1] and 'subscription' not in a.told[-1] and 'billed' not in a.told[-1]
        b = _agent(monkeypatch, tmp_path, [_init(), bad])
        kind.Agent._run_loop(b, b._turn(_Sdk, 'go'))
        assert 'auth login' in b.told[-1] and 'My Claude Code setup' in b.told[-1], 'the sealed one names the other door'

    def test_she_is_told_which_claude_code_she_is_spawning(self, monkeypatch):
        monkeypatch.setattr(kind, '_settings', lambda: {'connection': 'own', 'model': 'qwen4'})
        assert 'local model' in kind.describe() and 'qwen4' in kind.describe() and 'not a Claude subscription' in kind.describe()
        monkeypatch.setattr(kind, '_settings', lambda: {})
        assert 'Claude sign-in' in kind.describe()
        from core.agents import engine
        mgr = engine.AgentManager.__new__(engine.AgentManager)
        mgr._module = lambda spec: kind
        monkeypatch.setattr(kind, '_settings', lambda: {'connection': 'own'})
        assert 'local model' in mgr._kind_says({'kind': 'claude_code'})
        mgr._module = lambda spec: (_ for _ in ()).throw(engine.AgentError('off'))
        assert mgr._kind_says({'kind': 'claude_code'}) == ''
        # a tool RESULT, never the schema: a setting in get_tools text moves the front of the prompt cache
        import functions.agents as tools
        assert 'local model' not in str(tools.get_tools())


class TestSloppyBrain:
    """What a weaker model behind the session does to the path into her chat (chaos scout, 2026-12-23)."""

    def test_a_turn_that_ends_with_no_result_still_reports(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, [_init(), _Sdk.AssistantMessage([_Sdk.TextBlock('half a thought')])])
        a._on_stderr('  API Error: Connection error.  ')
        kind.Agent._run_loop(a, a._turn(_Sdk, 'go'))
        assert 'half a thought' in a.told[-1] and 'ended without a result' in a.told[-1]
        assert 'the CLI said: API Error: Connection error.' in a.told[-1]

    def test_a_report_is_cut_before_it_enters_her_history(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, [_init(), _Sdk.ResultMessage(result='x' * 50000)])
        kind.Agent._run_loop(a, a._turn(_Sdk, 'go'))
        assert len(a.told[-1]) < kind.REPORT_MAX + 400 and 'report cut here: 50,000 characters' in a.told[-1]

    def test_each_turn_starts_unreported_so_a_later_crash_reaches_the_chat(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, [_init(), _Sdk.ResultMessage()])
        kind.Agent._run_loop(a, a._turn(_Sdk, 'one'))
        assert a._reported is True
        a._client = SimpleNamespace(query=lambda text: (_ for _ in ()).throw(ValueError('odd output')))
        with pytest.raises(ValueError):
            kind.Agent._run_loop(a, a._turn(_Sdk, 'two'))
        assert a._reported is False, "the engine's failure notice looks at this"

    def test_a_restart_is_not_written_down_as_the_director_stopping_it(self, monkeypatch, tmp_path):
        aborted = _Sdk.ResultMessage(terminal_reason='aborted_tools')
        a = _agent(monkeypatch, tmp_path, [_init(), aborted])
        a._engine._shutting_down = True
        kind.Agent._run_loop(a, a._turn(_Sdk, 'go'))
        assert a.told == []
        b = _agent(monkeypatch, tmp_path, [_init(), aborted])
        kind.Agent._run_loop(b, b._turn(_Sdk, 'go'))
        assert b.told[-1] == '[stopped by the director]'

    def test_a_question_in_the_wrong_shape_is_sent_back_not_shown_empty(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        a.ask = lambda *x, **k: pytest.fail('an empty question must never reach the chat')
        for junk in ({'questions': 'Which one?'}, {'questions': ['A or B?']}, {'questions': {'question': 'x'}}, {}, 'text'):
            said = kind.Agent._run_loop(a, a._gate('AskUserQuestion', junk, None))
            assert said[0] == 'deny' and 'list of objects' in said[1]

    def test_a_resume_the_cli_cannot_find_becomes_a_fresh_session_in_the_same_workspace(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, resume_token='gone-session')
        runs = []

        def run_loop(coro):
            coro.close()
            runs.append(a.resume_token)
            if len(runs) == 1:
                raise RuntimeError('No conversation found with session ID gone-session')

        monkeypatch.setattr(a, '_run_loop', run_loop)
        monkeypatch.setattr(a, '_options', lambda sdk, settings: {})
        a._session(_Sdk, {}, 'fix the tests')
        assert runs == ['gone-session', None] and any('could not be resumed' in n for n in a.notes())
        # a session that DID answer and then died is not retried: its work may be half done
        b = _agent(monkeypatch, tmp_path, resume_token='live-session')
        b._live = True
        monkeypatch.setattr(b, '_run_loop', lambda coro: (coro.close(), (_ for _ in ()).throw(RuntimeError('died')))[1])
        monkeypatch.setattr(b, '_options', lambda sdk, settings: {})
        with pytest.raises(RuntimeError, match='died'):
            b._session(_Sdk, {}, 'go')

    def test_a_changed_connection_starts_fresh_and_keeps_the_plugin_folder(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, resume_token='claude-session', connection='signin')
        assert a._row_conn == 'signin' and a._continues is True
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        run = src.split('    def run(self, mission):')[1].split('def _session')[0]
        assert 'if self.resume_token and self._row_conn != self._conn:' in run
        # a wake whose token was dropped is still a wake: plugin mode must not call its own folder "already exists"
        assert 'if not self._continues and os.path.isdir(ws) and os.listdir(ws):' in src

    def test_a_stop_the_cli_ignores_is_cancelled_after_the_grace(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        monkeypatch.setattr(kind, 'STOP_GRACE_S', 0.05)
        asked = []

        async def interrupt():
            asked.append(1)                 # heard, and nothing ends

        async def session():
            a._loop, a._task = asyncio.get_running_loop(), asyncio.current_task()
            a._client = SimpleNamespace(interrupt=interrupt)
            a._interrupt()
            await asyncio.sleep(30)
            return 'never'

        assert kind.Agent._run_loop(a, session()) is None and asked == [1]

    def test_the_cli_child_is_started_with_no_console_window(self):
        calls = []

        class Inner:
            Lock = 'anyio.Lock'

            @staticmethod
            async def open_process(cmd, **k):
                calls.append(k)
                return 'proc'

        proxy = kind._windowless(Inner, 0x08000000)
        assert proxy.Lock == 'anyio.Lock' and proxy._sapphire_windowless is True

        async def go():
            return await proxy.open_process(['claude'], cwd='x')

        assert asyncio.new_event_loop().run_until_complete(go()) == 'proc'
        assert calls == [{'cwd': 'x', 'creationflags': 0x08000000}]

    def test_a_junk_manifest_is_a_named_failure_not_a_crash(self, tmp_path):
        import json
        ws = tmp_path / 'thing'
        (ws / 'tools').mkdir(parents=True)
        (ws / 'plugin.json').write_text(json.dumps({'name': 'thing', 'capabilities': ['tools']}), encoding='utf-8')
        v = helpers._validate_plugin(str(ws))
        assert v['capabilities_is_object'] is False
        outside = tmp_path / 'outside.py'
        outside.write_text('x = 1\n', encoding='utf-8')
        (ws / 'plugin.json').write_text(json.dumps(
            {'name': 'thing', 'capabilities': {'tools': [str(outside), '../outside.py']}}), encoding='utf-8')
        v = helpers._validate_plugin(str(ws))
        assert v['files_exist'] is False and len(v['_missing_files']) == 2, 'a tool file outside the plugin is not there'
        (ws / 'tools' / 'a.py').write_text('x = 1\n', encoding='utf-16')        # a PowerShell 5.1 redirect
        (ws / 'tools' / 'b.py').write_text('x = 1\n', encoding='utf-8-sig')     # a BOM: Python imports it
        (ws / 'plugin.json').write_text(json.dumps(
            {'name': 'thing', 'capabilities': {'tools': ['tools/a.py', 'tools/b.py']}}), encoding='utf-8')
        v = helpers._validate_plugin(str(ws))
        assert v['syntax_check'] is False and v['_not_utf8'] == ['a.py']

    def test_activate_plugin_takes_a_name_not_a_path(self, monkeypatch, tmp_path):
        monkeypatch.setattr(helpers, '_SAPPHIRE_ROOT', str(tmp_path))
        (tmp_path / 'user' / 'plugins').mkdir(parents=True)
        for bad in ('../..', '..', 'a/b', '../plugins/../../x'):
            text, ok = helpers._activate_plugin({'name': bad})
            assert not ok and 'not a plugin name' in text

    def test_a_junk_mode_is_said_and_a_junk_idle_timeout_does_not_fail_the_spawn(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path, options={'mode': 'plugins'})
        assert a.mode == 'project' and 'not project, plugin or core' in a._mode_note
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        assert 'except (TypeError, ValueError):\n            idle_s = 3600' in src

    def test_the_session_is_told_where_a_python_is(self):
        """The PATH scrub leaves a conda-only Windows box with the Store stub for `python`."""
        hint = kind._python_hint()
        assert sys.executable in hint and '-m venv .venv' in hint and 'Never install packages' in hint


class TestTheDoorsAround:
    def test_the_answer_tool_carries_the_question_id(self, monkeypatch):
        """The card sent it, the tool could not: a late answer landed on the agent's next question."""
        from core.agents import engine
        import functions.agents as tools
        text = engine._question_text(SimpleNamespace(name='Spark'), {'id': 'ab12cd34', 'text': 'tea or coffee?'})
        assert "agent_action('Spark', 'answer', '<a letter, a label, or your words>', question='ab12cd34')" in text
        assert engine._q_arg({}) == ''
        seen = {}

        class Mgr:
            def action_text(self, chat, name, action, value, question=None):
                seen.update(question=question)
                return 'ok', True

        monkeypatch.setattr(tools, '_manager', lambda: Mgr())
        monkeypatch.setattr(tools, '_chat', lambda: 'desk')
        tools.execute('agent_action', {'agent': 'Spark', 'action': 'answer', 'value': 'b', 'question': ' ab12cd34 '}, None)
        assert seen == {'question': 'ab12cd34'}
        tools.execute('agent_action', {'agent': 'Spark', 'action': 'answer', 'value': 'b'}, None)
        assert seen == {'question': None}
        props = {t['function']['name']: t['function'] for t in tools.TOOLS}['agent_action']['parameters']['properties']
        assert 'question' in props

    def test_the_open_and_run_routes_expand_the_folder_as_the_session_does(self, monkeypatch, tmp_path):
        from core.plugin_loader import plugin_loader
        import core.api_fastapi                      # first: the route module imports it back
        from core.routes import agents as routes
        monkeypatch.setenv('MYWS', str(tmp_path))
        monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {'workspace_dir': '$MYWS/claude'})
        assert routes._get_workspace_base() == str(tmp_path / 'claude')
        monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {'workspace_dir': ''})
        assert routes._get_workspace_base().endswith('claude-workspaces'), 'an emptied box is the default, not the cwd'
        src = (ROOT / 'core' / 'api_fastapi.py').read_text(encoding='utf-8')
        assert 'Path(os.path.expandvars(os.path.expanduser(str(ws_dir)))).resolve()' in src


# --- 2026-12-23: a message INTO a running turn, with its reply (measured live: tmp/claude-code-local/answerback.py) ---

class _Echo(_Sdk.UserMessage):
    """What --replay-user-messages sends back when a message leaves the CLI's queue."""
    def __init__(self, text):
        self.content = text


def _say(text):
    return _Sdk.AssistantMessage([_Sdk.TextBlock(text)])


def _scripted(a, script):
    """The agent's client replays `script`; a callable in it runs at that point of the stream."""
    async def query(text):
        a.queried.append(text)

    async def receive_response():
        for step in script:
            if callable(step):
                step()
                await asyncio.sleep(0)          # the scheduled query runs
            else:
                yield step

    a.queried = []
    a._client = SimpleNamespace(query=query, receive_response=receive_response)


def _note(a, text):
    import threading
    w = {'text': text, 'echoed': threading.Event(), 'replied': threading.Event(), 'reply': None}
    return w


class TestAMessageIntoARunningTurn:
    """Krem: "the message sapph sends may be a refinement from the user to claude, with a question return."
    The CLI queues a message sent mid-turn and hands it to the model at its next step."""

    def test_a_message_folded_into_the_turn_gets_the_next_words_as_its_reply(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        w = _note(a, 'tabs instead?')
        _scripted(a, [_init(), _Echo('go'), lambda: a._send_note(w), _say('before the echo: not the reply'),
                      _Echo('tabs  instead?'), _say('yes, switching to tabs'), _say('later words'), _Sdk.ResultMessage()])

        async def turn():
            a._loop = asyncio.get_running_loop()
            await a._turn(_Sdk, 'go')

        kind.Agent._run_loop(a, turn())
        assert a.queried == ['go', 'tabs instead?']
        assert w['reply'] == 'yes, switching to tabs' and w['echoed'].is_set() and w['replied'].is_set()
        assert a._sent == [] and a._awaiting == [] and a._more is False and len(a.told) == 1

    def test_a_message_too_late_to_fold_gets_a_turn_of_its_own_and_it_is_read(self, monkeypatch, tmp_path):
        """Sent during the turn's last model call: the turn ends, the CLI starts a
        new one by itself. A reader that stopped at the first result left it unread."""
        a = _agent(monkeypatch, tmp_path)
        w = _note(a, 'tabs instead?')
        _scripted(a, [_init(), _Echo('go'), lambda: a._send_note(w), _Sdk.ResultMessage(result='turn one')])

        async def turn(text):
            a._loop = asyncio.get_running_loop()
            await a._turn(_Sdk, text)

        kind.Agent._run_loop(a, turn('go'))
        assert a._more is True and not w['replied'].is_set(), 'the reader must go on to the next turn'
        _scripted(a, [_init(), _say('yes, tabs it is'), _Echo('tabs instead?'), _Sdk.ResultMessage(result='yes, tabs it is')])
        kind.Agent._run_loop(a, turn(None))
        assert a.queried == [], 'the CLI started that turn; nothing is sent again'
        assert w['reply'] == 'yes, tabs it is' and a._sent == [] and a._more is False
        assert [t.split('\n')[0] for t in a.told] == ['turn one', 'yes, tabs it is']
        src = (ROOT / 'core' / 'plugins' / 'claude-code' / 'agent_kind.py').read_text(encoding='utf-8')
        main = src.split('async def _main(')[1].split('def _next_say')[0]
        assert 'if self._more:' in main and 'await self._turn(sdk, None)' in main

    def test_a_cli_that_does_not_echo_never_holds_the_reader(self, monkeypatch, tmp_path):
        """An old binary without the replay flag: nothing tells a folded message from a queued one."""
        a = _agent(monkeypatch, tmp_path)
        w = _note(a, 'tabs instead?')
        _scripted(a, [_init(), lambda: a._send_note(w), _say('work'), _Sdk.ResultMessage()])

        async def turn():
            a._loop = asyncio.get_running_loop()
            await a._turn(_Sdk, 'go')

        kind.Agent._run_loop(a, turn())
        assert a._more is False and w['replied'].is_set() and w['reply'] is None and a._sent == []

    def test_a_turn_that_never_comes_is_given_up_on(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        monkeypatch.setattr(kind, 'NEW_TURN_WAIT_S', 0.05)
        w = _note(a, 'tabs instead?')
        a._sent, a._awaiting = [w], [w]

        async def never():
            await asyncio.sleep(30)
            yield None

        a._client = SimpleNamespace(receive_response=never)

        async def turn():
            a._loop = asyncio.get_running_loop()
            await a._turn(_Sdk, None)

        kind.Agent._run_loop(a, turn())
        assert a.told == [] and w['replied'].is_set() and a._sent == [] and a._more is False
        assert any('no turn of its own' in n for n in a.notes())

    def test_the_caller_is_told_which_of_three_things_happened(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        monkeypatch.setattr(kind, 'NOTE_WAIT_S', 0.05)
        a.status = 'running'

        def loop_that(does):
            return SimpleNamespace(call_soon_threadsafe=lambda fn, w: does(w))

        a._loop = loop_that(lambda w: (w.update(reply='yes, tabs'), w['echoed'].set(), w['replied'].set()))
        text, ok = a.note('tabs instead?')
        assert ok and text == 'Forge replies (it is still working): yes, tabs'
        a._loop = loop_that(lambda w: w['echoed'].set())
        text, ok = a.note('tabs instead?')
        assert ok and 'has your message and has not answered in words yet' in text
        a._loop = loop_that(lambda w: None)
        text, ok = a.note('tabs instead?')
        assert ok and 'your message is queued' in text and 'next report' in text
        a._loop = loop_that(lambda w: (w.update(failed='pipe closed'), w['replied'].set()))
        assert a.note('x') == ('Forge did not take the message: pipe closed', False)
        a._loop = loop_that(lambda w: pytest.fail('a caller that must not block'))
        a._client = None
        assert a.note('x', wait=0)[1] is False

    def test_a_message_that_arrives_between_turns_starts_the_next_one(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        a.status = 'idle'
        w = _note(a, 'one more thing')
        a._send_note(w)
        assert a._say_q.get_nowait() is w and a._sent == []
        _scripted(a, [_init(), _say('sure'), _Sdk.ResultMessage()])

        async def turn():
            a._loop = asyncio.get_running_loop()
            await a._turn(_Sdk, w)

        kind.Agent._run_loop(a, turn())
        assert a.queried == ['one more thing'] and w['reply'] == 'sure'

    def test_a_session_that_ends_lets_every_waiter_go(self, monkeypatch, tmp_path):
        a = _agent(monkeypatch, tmp_path)
        w1, w2 = _note(a, 'a'), _note(a, 'b')
        a._sent = [w1]
        a._say_q.put(w2)
        a._release_notes()
        assert w1['replied'].is_set() and w2['replied'].is_set() and w2.get('ended') and a._sent == []

    def test_the_cli_is_asked_to_echo(self, monkeypatch, tmp_path):
        o = _agent(monkeypatch, tmp_path)._options(_Sdk, {})
        assert o['extra_args'] == {'replay-user-messages': None}

    def test_the_engine_hands_a_say_on_a_running_agent_to_a_kind_that_takes_one(self, monkeypatch):
        from core.agents import engine
        mgr = engine.AgentManager.__new__(engine.AgentManager)
        monkeypatch.setattr(mgr, '_gate', lambda *a, **k: None, raising=False)
        seen = []

        class Talker:
            name, kind, id, status, pending_question = 'Forge', 'claude_code', 'x1', 'running', None

            def progress(self):
                return 'running 2m'

            def note(self, text, wait=None):
                seen.append((text, wait))
                return 'Forge replies (it is still working): yes', True

        t = Talker()
        monkeypatch.setattr(mgr, '_resolve', lambda chat, name: (t, {'id': 'x1', 'name': 'Forge'}), raising=False)
        assert mgr.action_text('desk', 'Forge', 'say', 'tabs instead?') == ('Forge replies (it is still working): yes', True)
        mgr.action_text('desk', 'Forge', 'say', 'again', wait=0)
        assert seen == [('tabs instead?', None), ('again', 0)]
        assert any(a.startswith('say') for a, _ in mgr._actions_for(t, {}))
        t.status = 'waiting'                                    # a question card is out: answer that first
        text, ok = mgr.action_text('desk', 'Forge', 'say', 'x')
        assert not ok and 'answer its question' in text

        class Mute(Talker):
            note = None                                         # a kind with no such door keeps the old refusal

        m = Mute()
        monkeypatch.setattr(mgr, '_resolve', lambda chat, name: (m, {'id': 'x1', 'name': 'Forge'}), raising=False)
        text, ok = mgr.action_text('desk', 'Forge', 'say', 'x')
        assert not ok and 'still working' in text
        # the route runs on the server's event loop: it sends and does not wait
        src = (ROOT / 'core' / 'routes' / 'agents.py').read_text(encoding='utf-8')
        assert "mgr.action_text(chat, agent_id, 'say', req.value, wait=0)" in src
