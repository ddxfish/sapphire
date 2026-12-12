# tests/test_mcp_server.py - the MCP door (core/mcp_server.py, core/routes/mcp.py):
# what it offers, ask and tell, and the JSON-RPC around them. The function
# manager, the chats and the turn engine are faked; nothing listens on a port.
import asyncio
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

import config
from core import mcp_server as mcp
from core.chat.chat import ChatBusy


def _tool(name, desc='does a thing', params=None):
    return {'type': 'function', 'function': {'name': name, 'description': desc,
                                             'parameters': params or {'type': 'object', 'properties': {'x': {'type': 'string'}}}}}


@pytest.fixture
def world(monkeypatch):
    """A Sapphire with three tool modules: core devices, a plain plugin, and a
    plugin that keeps a memory scope."""
    fm = MagicMock()
    fm.function_modules = {
        'devices': {'tools': [_tool('device_list'), _tool('device_action')], '_plugin': None, 'emoji': '🎛'},
        'weather': {'tools': [_tool('get_weather'), _tool('secret_probe')], '_plugin': 'weather', 'emoji': '⛅'},
        'memory':  {'tools': [_tool('remember')], '_plugin': 'memory', 'emoji': '🧠'},
    }
    fm.get_hidden_functions.return_value = {'secret_probe'}
    fm.cap_tools.side_effect = lambda tools: tools                 # no API key started this: nothing is capped
    fm.execute_function.return_value = ('sunny, 20 C', True)
    sm = MagicMock()
    chats = {'desk-sapph': {'private_chat': False}}
    sm.get_settings_for.side_effect = lambda name: chats.get(name)
    sm.create_chat.side_effect = lambda name, settings=None: chats.setdefault(name, {'private_chat': False}) and True
    system = SimpleNamespace(llm_chat=SimpleNamespace(function_manager=fm, session_manager=sm))
    monkeypatch.setattr(config, 'MCP_SERVER_ENABLED', True, raising=False)
    monkeypatch.setattr(config, 'MCP_SERVER_TOOLS', ['get_weather', 'device_action', 'remember', 'secret_probe', 'gone'], raising=False)
    monkeypatch.setattr(config, 'MCP_ROOM_INVITES', False, raising=False)     # room_invite has tests of its own (test_room_guest.py)
    with patch.object(mcp, '_scoped_plugins', return_value={'memory'}):
        yield SimpleNamespace(system=system, fm=fm, sm=sm, chats=chats)


@pytest.fixture(autouse=True)
def quick_inbox(monkeypatch):
    """ask and tell ride the chat's inbox (core/chat/inbox.py): no system
    singleton here, the organ counts as up, and the clocks are short."""
    from core.chat import inbox
    inbox._chats.clear()
    monkeypatch.setattr(inbox, '_system', lambda: None)
    monkeypatch.setattr(inbox, '_cadence_ready', lambda: True)
    monkeypatch.setattr(inbox, 'SWEEP_S', 0.03)
    monkeypatch.setattr(inbox, 'BACKOFF_MIN', 0.005)
    monkeypatch.setattr(inbox, 'BACKOFF_MAX', 0.02)
    yield
    inbox._chats.clear()


def rpc(method, ident=1, **params):
    return {'jsonrpc': '2.0', 'id': ident, 'method': method, 'params': params}


# --- what it offers ------------------------------------------------------------

def test_the_catalogue_names_every_tool_with_its_state(world):
    rows = {r['name']: r for r in mcp.catalogue(world.system)}
    assert [r for r in rows if rows[r]['own']] == ['ask', 'tell']
    assert rows['get_weather']['exposed'] and rows['get_weather']['plugin'] == 'weather'
    assert rows['device_action']['exposed'] and not rows['device_list']['exposed']
    assert rows['remember']['scoped'] and not rows['remember']['exposed']      # ticked, and still not offered
    assert 'secret_probe' not in rows                                             # hidden tools are not even listed


def test_tools_list_is_own_two_then_the_ticked_ones_that_may_go_out(world):
    out = mcp.handle(world.system, rpc('tools/list'))
    names = [t['name'] for t in out['result']['tools']]
    assert names == ['ask', 'tell', 'device_action', 'get_weather']
    weather = next(t for t in out['result']['tools'] if t['name'] == 'get_weather')
    assert weather['inputSchema'] == {'type': 'object', 'properties': {'x': {'type': 'string'}}}


def test_initialize_and_ping(world):
    out = mcp.handle(world.system, rpc('initialize', protocolVersion='2024-11-05', capabilities={}))
    assert out['result']['protocolVersion'] == mcp.PROTOCOL
    assert out['result']['serverInfo']['name'] == 'Sapphire' and out['result']['capabilities'] == {'tools': {'listChanged': False}}
    assert mcp.handle(world.system, rpc('ping', ident=7)) == {'jsonrpc': '2.0', 'id': 7, 'result': {}}


# --- ask and tell ----------------------------------------------------------------

def test_ask_runs_a_turn_in_the_named_chat_with_her_line_and_returns_the_answer(world):
    seen = {}

    def run_turn(chat, text, source=None, **kw):
        seen.update(chat=chat, text=text, source=source, answering=mcp.answering.get())
        return 'It is 64 degrees.'
    with patch('core.cadence.run_turn', side_effect=run_turn):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={
            'text': 'what is the weather?', 'chat': 'desk-sapph', 'from': 'another Sapphire, desk-sapph'}), where='192.168.1.101')
    assert out['result'] == {'content': [{'type': 'text', 'text': 'It is 64 degrees.'}], 'isError': False}
    assert seen['chat'] == 'desk-sapph' and seen['source'] == 'mcp:192.168.1.101'
    assert seen['text'] == ('[This is from another Sapphire, desk-sapph at 192.168.1.101. '
                            'Answer in your message; no tool is needed to reply.]\nwhat is the weather?')
    assert seen['answering'] is True                      # the belt under the braces, on during her turn
    assert mcp.answering.get() is False                   # and off again after
    world.sm.create_chat.assert_not_called()              # the chat was there


def test_ask_says_why_she_said_nothing(world):
    # a silent turn names its reason (cadence's turn report, 2026-10-12): the host of a
    # chat room across the network used to get '(she said nothing)' for a think loop,
    # a token ceiling and a pass alike
    def silent(chat, text, source=None, on_event=None, **kw):
        on_event({'type': 'turn_report', 'text': '', 'tools': [], 'finish': 'length',
                  'why': 'the model hit its reply token limit (finish=length) before any words'})
        return ''
    with patch('core.cadence.run_turn', side_effect=silent):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result'] == {'content': [{'type': 'text', 'text':
                             '(she said nothing: the model hit its reply token limit (finish=length) before any words)'}],
                             'isError': False}
    # no report (an older engine, a refused hook): the old words
    with patch('core.cadence.run_turn', return_value=''):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result']['content'][0]['text'] == '(she said nothing)'


def test_ask_names_her_tools_only_when_she_shares_them(world, monkeypatch):
    # names only, as structuredContent, and only with the switch on (Settings > MCP Server >
    # Chat rooms); a room host shows them on her line over there (2026-10-12)
    def ran(chat, text, source=None, on_event=None, **kw):
        on_event({'type': 'turn_report', 'text': 'Done.', 'tools': ['read_self', 'web_search'], 'finish': 'stop', 'why': ''})
        return 'Done.'
    monkeypatch.setattr('config.MCP_ROOM_SHARE_TOOLS', False, raising=False)
    with patch('core.cadence.run_turn', side_effect=ran):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result'] == {'content': [{'type': 'text', 'text': 'Done.'}], 'isError': False}      # the names stay home
    monkeypatch.setattr('config.MCP_ROOM_SHARE_TOOLS', True, raising=False)
    with patch('core.cadence.run_turn', side_effect=ran):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result'] == {'content': [{'type': 'text', 'text': 'Done.'}], 'isError': False,
                             'structuredContent': {'tools': ['read_self', 'web_search']}}


def test_ask_makes_the_chat_when_it_is_missing(world):
    with patch('core.cadence.run_turn', return_value='Hello.') as run_turn:
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'New Room'}))
    assert out['result']['isError'] is False
    world.sm.create_chat.assert_called_once()
    made = world.sm.create_chat.call_args.args[0]
    assert made in world.chats and run_turn.call_args.args[0] == made


def test_ask_waits_for_a_busy_chat_and_gives_up_in_time(world, monkeypatch):
    # A busy chat is waited for (the inbox requeues on ChatBusy) and answers late...
    with patch('core.cadence.run_turn', side_effect=[ChatBusy('desk-sapph'), 'Now.']):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result']['content'][0]['text'] == 'Now.'
    # ...and an ask that never gets its turn within ASK_WAIT says so.
    monkeypatch.setattr(mcp, 'ASK_WAIT', 0.2)
    with patch('core.cadence.run_turn', side_effect=ChatBusy('desk-sapph')):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result']['isError'] is True and 'did not get to this question' in out['result']['content'][0]['text']


def test_ask_and_tell_refuse_a_private_chat(world):
    # A private chat's words stay on this machine: nothing in, no reply out (Krem 2026-10-06).
    world.chats['vault-talk'] = {'private_chat': True}
    with patch('core.cadence.run_turn') as run_turn:
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'vault-talk'}))
        assert out['result']['isError'] is True and 'could not be made' in out['result']['content'][0]['text'] \
            and 'private' not in out['result']['content'][0]['text']     # to a key, never said to be private (2.18)
        out = mcp.handle(world.system, rpc('tools/call', name='tell', arguments={'text': 'hi', 'chat': 'vault-talk'}))
        assert out['result']['isError'] is True and 'could not be made' in out['result']['content'][0]['text'] \
            and 'private' not in out['result']['content'][0]['text']     # to a key, never said to be private (2.18)
    run_turn.assert_not_called()


def test_ask_refuses_what_it_should(world):
    out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi'}))
    assert out['result']['isError'] is True and 'name' in out['result']['content'][0]['text']
    with patch('core.cadence.run_turn', side_effect=RuntimeError('provider down')):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result']['isError'] is True and out['result']['content'][0]['text'] == 'provider down'
    with patch('core.cadence.run_turn', side_effect=KeyError('odd')):
        out = mcp.handle(world.system, rpc('tools/call', name='ask', arguments={'text': 'hi', 'chat': 'desk-sapph'}))
    assert out['result']['isError'] is True and out['result']['content'][0]['text'] == 'ask failed: KeyError'


def test_tell_answers_at_once_and_the_turn_runs_behind(world):
    ran = []
    with patch('core.cadence.run_turn', side_effect=lambda chat, text, **kw: ran.append((chat, text)) or 'ok'):
        out = mcp.handle(world.system, rpc('tools/call', name='tell', arguments={
            'text': 'dinner is ready', 'chat': 'desk-sapph', 'from': 'Krem'}))
        assert out['result'] == {'content': [{'type': 'text', 'text': "Told her, in the chat 'desk-sapph'."}], 'isError': False}
        for _ in range(100):
            if ran:
                break
            time.sleep(0.02)
    assert ran and ran[0][0] == 'desk-sapph' and ran[0][1].startswith('[This is from Krem')


# --- her other tools -------------------------------------------------------------

def test_a_ticked_tool_runs_through_the_function_manager(world):
    out = mcp.handle(world.system, rpc('tools/call', name='get_weather', arguments={'x': 'Buffalo'}))
    assert out['result'] == {'content': [{'type': 'text', 'text': 'sunny, 20 C'}], 'isError': False}
    name, args = world.fm.execute_function.call_args.args
    kw = world.fm.execute_function.call_args.kwargs
    assert (name, args) == ('get_weather', {'x': 'Buffalo'})
    assert kw['with_success'] is True and set(kw['allowed_tools']) == {'ask', 'tell', 'device_action', 'get_weather'}


def test_a_tool_that_is_not_offered_is_not_run(world):
    for name in ('device_list', 'remember', 'secret_probe', 'gone', 'rm_rf'):
        out = mcp.handle(world.system, rpc('tools/call', name=name, arguments={}))
        assert out['result']['isError'] is True and 'no tool named' in out['result']['content'][0]['text']
    world.fm.execute_function.assert_not_called()


def test_a_picture_taking_tool_sends_its_pictures_as_image_blocks(world):
    world.fm.execute_function.return_value = ({'text': 'A picture.', 'images': [{'data': 'x'}]}, True)
    out = mcp.handle(world.system, rpc('tools/call', name='device_action', arguments={}))
    assert out['result']['content'] == [{'type': 'text', 'text': 'A picture.'},
                                        {'type': 'image', 'data': 'x', 'mimeType': 'image/jpeg'}]



def test_a_ticked_tool_knows_its_caller(world):
    """A tool that keeps state per caller (the browser plugin's lanes) reads
    mcp_server.client: the persona of the caller's key, 'client' for a plain
    one, and None again once the call is over (her own turns)."""
    seen = []
    world.fm.execute_function.side_effect = lambda *a, **k: (seen.append(mcp.client.get()), ('ok', True))[1]
    mcp.handle(world.system, rpc('tools/call', name='device_action', arguments={}), persona='claude')
    mcp.handle(world.system, rpc('tools/call', name='device_action', arguments={}))
    assert seen == ['claude', 'client'] and mcp.client.get() is None



def test_a_ticked_tool_runs_as_a_turn_at_the_door_never_as_the_apps_own_pages(world):
    """With no tool context at all, code that asks "a model turn on a cloud
    provider?" answered "no: the app itself", and the app sees every row: a
    shared tool that reads the contact book would have been given people kept
    for private models. The door says what it is, and takes the word back."""
    from core.chat.function_manager import tool_context
    seen = []
    world.fm.execute_function.side_effect = lambda *a, **k: (seen.append(tool_context.get()), ('ok', True))[1]
    mcp.handle(world.system, rpc('tools/call', name='device_action', arguments={}), persona='claude')
    assert seen == [{'door': 'mcp', 'client': 'claude'}] and tool_context.get() is None
    assert not seen[0].get('provider')          # no private provider behind it: a cloud reader to the Mind Palace
    world.fm.execute_function.side_effect = RuntimeError('boom')
    with pytest.raises(RuntimeError):
        mcp.call(world.system, 'device_action', {})
    assert tool_context.get() is None           # also when the tool raises

# --- the protocol around it ----------------------------------------------------------

def test_notifications_get_no_answer_and_batches_get_a_list(world):
    assert mcp.handle(world.system, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}) is None
    assert mcp.handle_body(world.system, [{'jsonrpc': '2.0', 'method': 'notifications/initialized'}]) is None
    out = mcp.handle_body(world.system, [rpc('ping', ident=1), {'jsonrpc': '2.0', 'method': 'notifications/x'}, rpc('ping', ident=2)])
    assert [a['id'] for a in out] == [1, 2]


def test_bad_requests_are_named(world):
    assert mcp.handle(world.system, {'id': 1, 'method': 'ping'})['error']['code'] == -32600
    assert mcp.handle(world.system, rpc('resources/list'))['error']['code'] == -32601
    assert mcp.handle(world.system, rpc('tools/call', arguments={}))['error']['code'] == -32602
    assert mcp.handle(world.system, 'nonsense')['error']['code'] == -32600


# --- the route ----------------------------------------------------------------------

class _Request:
    def __init__(self, body, ip='192.168.1.101'):
        self._body, self.headers, self.client = body, {}, SimpleNamespace(host=ip)

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


def test_the_door_is_shut_until_turned_on(world, monkeypatch):
    from fastapi import HTTPException
    from core.routes import mcp as route
    monkeypatch.setattr(config, 'MCP_SERVER_ENABLED', False, raising=False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(route.mcp_post(_Request(rpc('ping')), None, world.system))
    assert e.value.status_code == 404 and 'Settings > MCP Server' in e.value.detail


def test_the_door_answers_json_and_takes_notifications_quietly(world):
    import json
    from core.routes import mcp as route
    res = asyncio.run(route.mcp_post(_Request(rpc('ping', ident=3)), None, world.system))
    assert res.status_code == 200 and res.headers['mcp-protocol-version'] == mcp.PROTOCOL
    assert json.loads(res.body) == {'jsonrpc': '2.0', 'id': 3, 'result': {}}
    res = asyncio.run(route.mcp_post(_Request({'jsonrpc': '2.0', 'method': 'notifications/initialized'}), None, world.system))
    assert res.status_code == 202
    res = asyncio.run(route.mcp_post(_Request(ValueError('not json')), None, world.system))
    assert res.status_code == 400 and json.loads(res.body)['error']['code'] == -32700
