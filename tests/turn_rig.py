"""What a turn sends to the model, captured at the provider.

v3 rung 4 changes where a turn's prompt, tools and voice come from (a brain
built per turn, per person, instead of the state the chat switch leaves in
the process). Every step of it has to show that, for one person, the request
that reaches the model is the same as before. This rig is how that is shown.

It is the REAL engine, not a mock of it:
  - a real ChatSessionManager on a temp folder, with real chats and settings;
  - the real chat switch (core.api_fastapi.apply_on_switch), which puts the
    chat's outfit on the person;
  - the real prompt store, with prompts and pieces made here;
  - a real FunctionManager whose registry holds only the tool files made here
    (the shipped tools would make the picture differ per machine and per day);
  - the real resolver (core.chat.llm_providers.resolve) choosing a provider,
    which is a recorder registered under its own template.
What is frozen: the clock, the dice, the budget's memory between turns, the
plugin hooks, and the config values a turn reads.

`rig.calls` is what arrived at the provider, call by call. A turn that never
reached the provider leaves no call: that is recorded too, by its absence.
tests/test_turn_golden.py holds the pictures.
"""
import copy
import json
import random
import threading
import types
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from core.chat.llm_providers.base import BaseProvider, LLMResponse

T0 = datetime(2026, 11, 20, 15, 0, 0, tzinfo=timezone.utc)
TEMPLATE = 'turn_rig_stub'
PROVIDER_KEY = 'rigstub'

TOOL_FILE = '''
ENABLED = True
{extra}
TOOLS = [{{"type": "function", "is_local": True,
           "function": {{"name": n, "description": "rig tool " + n,
                        "parameters": {{"type": "object", "properties": {{"what": {{"type": "string"}}}}}}}}}}
         for n in {names!r}]
AVAILABLE_FUNCTIONS = list({names!r})


def execute(function_name, arguments, config):
    return f"{{function_name}} ran with {{sorted((arguments or {{}}).items())}}", True
'''

# The registry, in load order. `rig_core` loads first and `rig_story` after
# `rig_mind`, so a chat whose base toolset is the later module and whose extras
# are the earlier one shows the two tool orders the lanes produce today.
TOOL_MODULES = (
    ('rig_core', ('core_time', 'core_note'), ''),
    ('rig_story', ('story_act', 'story_look'), ''),
    ('rig_mind', ('mind_save', 'mind_find'), ''),
    # one mode-filtered module, the shape of functions/meta.py
    ('rig_mode', ('edit_whole', 'edit_pieces'),
     "MODE_FILTER = {'monolith': ['edit_whole'], 'assembled': ['edit_pieces']}"),
)


class Recorder(BaseProvider):
    """The provider every lane reaches through the real resolver. It writes
    down what it was sent and answers from a script."""
    calls = []          # one list for the rig that is alive (set by the rig)
    script = []         # replies still to give: str, or {'tool': name, 'args': {...}}

    def health_check(self):
        return True

    def _record(self, how, messages, tools, generation_params):
        type(self).calls.append({
            'how': how,
            'model': self.model,
            'conversation': getattr(self, 'conversation', None),
            'messages': copy.deepcopy(messages),
            'tools': copy.deepcopy(tools),
            'generation_params': copy.deepcopy(generation_params),
        })
        return type(self).script.pop(0) if type(self).script else 'ok.'

    def chat_completion(self, messages, tools=None, generation_params=None):
        reply = self._record('whole', messages, tools, generation_params)
        if isinstance(reply, dict):
            from core.chat.llm_providers.base import ToolCall
            call = ToolCall(id='call_1', name=reply['tool'], arguments=json.dumps(reply.get('args') or {}))
            return LLMResponse(content='', tool_calls=[call], finish_reason='tool_calls',
                               usage={'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2})
        return LLMResponse(content=reply, finish_reason='stop',
                           usage={'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2})

    def chat_completion_stream(self, messages, tools=None, generation_params=None):
        reply = self._record('stream', messages, tools, generation_params)
        usage = {'prompt_tokens': 1, 'completion_tokens': 1, 'total_tokens': 2}
        if isinstance(reply, dict):
            if reply.get('say'):                 # her words before the tool call
                yield {'type': 'content', 'text': reply['say']}
            yield {'type': 'tool_call', 'index': 0, 'id': 'call_1', 'name': reply['tool'],
                   'arguments': json.dumps(reply.get('args') or {})}
            yield {'type': 'done', 'response': LLMResponse(content='', finish_reason='tool_calls', usage=usage)}
            return
        yield {'type': 'content', 'text': reply}
        yield {'type': 'done', 'response': LLMResponse(content=reply, finish_reason='stop', usage=usage)}


class _Voice:
    """The speakers' client, as far as a turn and the switch touch it: the
    house voice to read, and the engine's warm-up (it keeps no voice)."""
    def __init__(self):
        self.voice_name, self.pitch_shift, self.speed = 'af_heart', 0.98, 1.3
        self.warmed = []

    def warm(self, v):
        self.warmed.append(v)


def _frozen_datetime():
    class Frozen(datetime):
        @classmethod
        def now(cls, tz=None):
            return T0.astimezone(tz) if tz else T0.replace(tzinfo=None)
    return Frozen


MOD = 'plugin_rigtools_'         # how the manager names a plugin's tool module; a module name is a toolset

PIECES = {
    'character': {'none': '', 'rigchar': 'You are Rig, a test persona. You are talking with {user_name}.',
                  'sapphire': 'You are the stock character.'},
    'location': {'none': '', 'bench': 'You are at the workbench.', 'default': 'You are nowhere in particular.'},
    'relationship': {'none': '', 'peer': 'You two are peers.', 'friend': 'You two are friends.'},
    'goals': {'none': '', 'check': 'Your goal is to be checked.'},
    'format': {'none': '', 'plain': 'Answer plainly.', 'conversational': 'Answer as in talk.'},
    'scenario': {'none': '', 'default': ''},
    'extras': {'short': 'Keep it short.', 'cite': 'Say where you read it.'},
    'emotions': {'calm': 'You feel calm.'},
}
PRESETS = {
    'rig_asm': {'character': 'rigchar', 'location': 'bench', 'relationship': 'peer', 'goals': 'check',
                'format': 'plain', 'scenario': 'default', 'extras': ['short'], 'emotions': ['calm']},
    'rig_asm2': {'character': 'rigchar', 'location': 'default', 'relationship': 'friend', 'goals': 'none',
                 'format': 'conversational', 'scenario': 'default', 'extras': ['cite'], 'emotions': []},
}
MONOLITHS = {'rig_mono': {'content': 'You are Mono, one block of text. The person is {user_name}.'}}
SPICES = {'tone': ['Be dry.', 'Be warm.', 'Be brisk.'], 'length': ['Shorter than last time.', 'Longer than last time.']}
# Two sets with nothing in common: a line from 'tone' in the open chat can only have come from another chat's turn.
SPICE_SETS = {'default': {'categories': ['length'], 'emoji': ''}, 'dry': {'categories': ['tone'], 'emoji': ''}}

CHATS = {
    # the chat on screen: an assembled prompt, spice on, the date in the ghost row
    'open': {'prompt': 'rig_asm', 'toolset': 'all', 'spice_enabled': True, 'spice_turns': 2, 'spice_set': 'default',
             'inject_datetime': True, 'custom_context': 'Context written for the open chat.'},
    # another chat: a monolith, a base toolset that sits LATE in the registry and an extra that sits early
    'side': {'prompt': 'rig_mono', 'toolset': MOD + 'rig_mind', 'extra_toolsets': [MOD + 'rig_story', MOD + 'rig_mode'],
             'spice_enabled': False,
             'spice_set': 'dry', 'inject_datetime': False},
    # a third, with spice on, its own rhythm and its own set
    'aside': {'prompt': 'rig_asm2', 'toolset': MOD + 'rig_core', 'spice_enabled': True, 'spice_turns': 1, 'spice_set': 'dry',
              'inject_datetime': False},
}


class Rig:
    def __init__(self, tmp_path, monkeypatch):
        self.tmp, self.mp = Path(tmp_path), monkeypatch
        self.calls = []
        self._put_back = []
        self._build()

    def _hold(self, table):
        """An in-memory table of the app, emptied for this rig and given back
        as it was at close(). In place: other modules hold the same object."""
        # (a per-person view, core/prompt_state.py, is a mapping and not a dict)
        was = copy.deepcopy(dict(table)) if hasattr(table, 'keys') else set(table)
        self._put_back.append((table, was))
        table.clear()

    def close(self):
        for table, was in reversed(self._put_back):
            table.clear()
            table.update(was)

    # ── the world ──
    def _build(self):
        import config
        import core.api_fastapi as api
        from core import prompts, prompt_state, ghost_messages, idle, memory_waiting, documents, metrics
        from core.chat import budget
        from core.chat.chat import LLMChat
        from core.chat.chat_tool_calling import ToolCallingEngine
        from core.chat.function_manager import FunctionManager
        from core.chat.history import ChatSessionManager
        from core.chat.llm_providers import provider_registry
        from core.chat.llm_providers import resolve as rz
        from core.hooks import hook_runner
        from core.spice_sets.spice_set_manager import spice_set_manager
        mp = self.mp

        # the recorder, reached through the real resolver
        Recorder.calls, Recorder.script = self.calls, []
        provider_registry.register_plugin_provider(TEMPLATE, 'Turn rig', Recorder, 'turn-rig', required_fields=[])
        # config a turn reads: in the settings table itself, so `config.X` and
        # `settings.get('X')` agree (the live prompt asks the second, the chat lane the first)
        from core.settings_manager import settings
        for key, value in (('LLM_PROVIDERS', {}),
                           ('LLM_CUSTOM_PROVIDERS', {PROVIDER_KEY: {
                               'enabled': True, 'template': TEMPLATE, 'is_local': True, 'model': 'stub-1',
                               'display_name': 'Rig stub'}}),
                           ('DEFAULT_USERNAME', 'Tester'), ('SPICE_DELIVERY', 'ghost'), ('IDLE_NOTICE_MINUTES', 0),
                           ('MAX_TOOL_ITERATIONS', 6), ('USER_TIMEZONE', 'UTC'), ('TTS_ENABLED', False),
                           ('CONTEXT_LIMIT', 0)):
            mp.setitem(settings._config, key, value)
        mp.setattr(rz, '_HEALTH_CACHE', {}, raising=False)

        # the clock and the dice. A module's own `time` and `random`, never the process's.
        epoch = T0.timestamp()
        still = types.SimpleNamespace(time=lambda: epoch, monotonic=lambda: epoch)
        mp.setattr(ghost_messages, 'datetime', _frozen_datetime(), raising=False)
        from core import clock          # her time line reads the person's clock (core/clock.py): held still too
        mp.setattr(clock, 'now', lambda: T0)
        mp.setattr(ghost_messages, '_time', still, raising=False)
        for module in (prompt_state, budget, idle):
            mp.setattr(module, 'time', still, raising=False)
        mp.setattr(prompt_state, 'random', random.Random(0), raising=False)

        # what the app remembers between turns
        for table in (budget._watermark, budget._ratio, budget._boost, budget._last, budget._sent, budget._sender,
                      ghost_messages._last, idle._any, idle._person, idle._seeded,
                      prompt_state._transient_overlay):
            self._hold(table)
        mp.setattr(idle, '_hw', {}, raising=False)
        mp.setattr(memory_waiting, 'waiting', lambda: None)
        mp.setattr(documents, '_tabs', lambda chat: [])
        mp.setattr(metrics.metrics, 'record', lambda *a, **k: None)
        mp.setattr(hook_runner, '_hooks', {})          # no plugin adds to the prompt or takes tools away
        mp.setattr(hook_runner, '_sorted', {})

        # Every event the turn publishes, kept and NOT delivered: no tab is open
        # here, and a listener another test left on the bus must not hear this turn.
        from core import event_bus
        self.events = []
        self.owners = []        # (event type, whose the bus says it is), beside the picture and not in it

        def publish(bus, event_type, data=None, ephemeral=False, owner=event_bus._UNSET):
            whose = event_bus.whose(event_type, owner, count=False)
            self.events.append({'type': event_type, 'data': copy.deepcopy(data), 'ephemeral': bool(ephemeral),
                                'hidden': event_bus._names_hidden_chat(data, event_type, whose)})
            self.owners.append((event_type, whose))
        mp.setattr(event_bus.EventBus, 'publish', publish)

        # the prompt store: this rig's own prompts, pieces and spices, on its own folder
        pm = prompts.prompt_manager
        (self.tmp / 'prompts').mkdir()
        mp.setattr(pm, 'USER_DIR', self.tmp / 'prompts')         # anything that saves prompts or spices: never the install's
        mp.setattr(pm, '_components', copy.deepcopy(PIECES))
        mp.setattr(pm, '_scenario_presets', copy.deepcopy(PRESETS))
        mp.setattr(pm, '_monoliths', copy.deepcopy(MONOLITHS))
        mp.setattr(pm, '_spices', copy.deepcopy(SPICES))
        mp.setattr(pm, '_spice_meta', {})
        mp.setattr(pm, '_load_failed', {'pieces': False, 'monoliths': False, 'spices': False})
        mp.setattr(spice_set_manager, '_sets', copy.deepcopy(SPICE_SETS))
        self._hold(prompt_state._assembled_state)
        from core.chat import turn_spice
        self._hold(turn_spice._held)             # the spice of each chat
        prompt_state._assembled_state.update(
            {**{k: (list(v) if isinstance(v, list) else v) for k, v in prompt_state._STATE_DEFAULTS.items()},
             'active_preset': 'default'})

        # tools: a real manager whose registry is only what is made here
        mp.setattr(FunctionManager, '_load_function_modules', lambda self: None)
        fm = FunctionManager()
        plug = self.tmp / 'rigtools'
        (plug / 'tools').mkdir(parents=True)
        for name, names, extra in TOOL_MODULES:
            (plug / 'tools' / f'{name}.py').write_text(TOOL_FILE.format(names=names, extra=extra), encoding='utf-8')
        fm.register_plugin_tools('rigtools', plug, [f'tools/{name}.py' for name, _n, _e in TOOL_MODULES])
        self.fm = fm

        # the chat store and the engine
        self.sm = ChatSessionManager(history_dir=self.tmp / 'history')
        with patch.object(LLMChat, '__init__', lambda self: None):
            chat = LLMChat()
        chat._provider_cache = {}
        chat.session_manager = self.sm
        chat.function_manager = fm
        chat.pending_notices = []
        chat.tool_engine = ToolCallingEngine(fm)
        chat._streams_by_id, chat._streams_by_chat, chat._streams_lock = {}, {}, threading.Lock()
        self.chat = chat
        self.system = types.SimpleNamespace(llm_chat=chat, tts=_Voice())
        chat.system = self.system
        self.sm.on_switched = lambda name, snapshot, gen: api.apply_on_switch(self.system, name, snapshot, gen)
        self.prompts, self.prompt_state, self.budget = prompts, prompt_state, budget

        for name, settings in CHATS.items():
            assert self.sm.create_chat(name, {**settings, 'llm_primary': PROVIDER_KEY}), name
        self.open('open')
        del self.events[:]                 # building the world is not part of any picture

    # ── driving it ──
    def open(self, chat):
        """The person opens a chat: the switch runs, as the activate route runs it."""
        assert self.sm.set_active_chat(chat), chat

    def say(self, *replies):
        """What the model answers next, in order: text, or {'tool': name, 'args': {...}}
        (with 'say': her words before that tool call)."""
        Recorder.script.extend(replies)

    def _acting(self):
        from core import acting
        return acting.as_(acting.ONE, 'test')

    def _drain(self, stream, sid, chat, text, **kw):
        try:
            events = [ev for ev in stream.chat_stream(text, **kw)]
        finally:
            self.chat.end_stream(sid, chat)
        final = next((e for e in events if isinstance(e, dict) and e.get('type') == 'final'), None)
        return {'final': final and {k: final.get(k) for k in ('text', 'cancelled', 'error')},
                'notices': [e.get('message') for e in events if isinstance(e, dict) and e.get('type') == 'notice']}

    def web(self, text, **kw):
        """A typed turn on the open chat: the pointer-bound lane."""
        with self._acting():
            stream, sid, chat = self.chat.begin_stream(exclusive=True)
            return self._drain(stream, sid, chat, text, **kw)

    def blocking(self, text):
        """REST /api/chat and the wake word: LLMChat._chat_turn, the reply returned whole."""
        with self._acting():
            return {'text': self.chat._chat_turn(text)}

    def pinned(self, chat, text):
        """A turn named for a chat, with no brain handed in: a satellite, the
        cadence tick, an MCP ask, an agent's report (cadence.run_turn's core)."""
        with self._acting():
            stream, sid, name = self.chat.begin_stream(chat, exclusive=True)
            return self._drain(stream, sid, name, text)

    def task(self, settings, text, history=None):
        """A scheduled task, a heartbeat, a webhook: the second pipeline."""
        from core.continuity.execution_context import ExecutionContext
        with self._acting():
            ctx = ExecutionContext(self.fm, self.chat.tool_engine, {**settings, 'llm_primary': PROVIDER_KEY},
                                   session_manager=self.sm)
            return {'text': ctx.run(text, history)}

    # ── what to look at ──
    def take(self):
        """The provider calls since the last take, as they go into a golden."""
        out = []
        for c in self.calls:
            out.append({
                'how': c['how'], 'model': c['model'], 'conversation': c['conversation'],
                'generation_params': c['generation_params'],
                'messages': [_plain(m) for m in c['messages']],
                'tools': [t['function']['name'] for t in (c['tools'] or [])],
                'tool_schemas': _sha(c['tools']),
            })
        del self.calls[:]
        return out

    def take_events(self):
        """The events published since the last take, in order."""
        out = [dict(e, data=_plain(e['data']) if isinstance(e['data'], dict) else e['data']) for e in self.events]
        del self.events[:]
        return out

    def live(self):
        """The process-wide brain as the switch and the turns have left it.
        The tools have no process-wide copy (v3 rung 4-6d): `toolset` and
        `tools` are what a page shows for the open chat, built from its
        settings. The pictures taken while there was a copy did not move."""
        from core import brain
        from core.chat import turn_spice
        with self._acting():
            built = brain.open_brain(self.chat)
            spice = turn_spice.held(self.sm.get_active_chat_name())     # the open chat's own line (it has no process-wide copy)
        shown = brain.tools_shown(self.fm, built)
        # `prompt`: the text the open chat's next turn builds. It was a hash of the process-wide
        # prompt cache (v3 rung 4-6d: there is none); the golden's hashes were retaken ONCE for that,
        # and nothing else in a picture moved (tests/test_turn_golden.py says how that was shown).
        # `preset`: the prompt the open chat wears, as a page names it (it was the per-person
        # "active name" beside the chat, which is gone: the pictures taken then did not move)
        return {'preset': brain.prompt_shown(built)['name'], 'spice': spice['spice'],
                'next_spice': spice['next'], 'prompt': _sha(built.system_prompt),
                'toolset': shown['name'],
                'tools': shown['enabled_functions'],
                'voice': self.system.tts.voice_name}


def _sha(obj):
    import hashlib
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:12]


def _plain(message):
    """A message as sent, keys in a fixed order, nothing left out."""
    return {k: message[k] for k in sorted(message)}
