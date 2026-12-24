# tests/test_llm_call_pump.py - Stop must let go (core/chat/llm_providers/call.py; built 2026-12-24).
#
# A model that takes the request and says NOTHING is a real socket here, with the real openai and
# anthropic SDKs talking to it: what is proved is that the turn ends at once, that the model SEES its
# caller hang up, and that nothing is asked a second time. No network beyond 127.0.0.1.
import json
import select
import socket
import threading
import time
import types

import pytest

from core.chat.llm_providers import call as C
from core.chat.llm_providers.base import retry_on_rate_limit


class Silent:
    """A model server that reads the request and answers nothing (llama.cpp reading a long prompt), or
    answers its headers and one piece and then goes silent. Notes when each caller hangs up."""

    def __init__(self, speak=b''):
        self.speak, self.arrived, self.hung_up = speak, [], []
        self.sock = socket.socket()
        self.sock.bind(('127.0.0.1', 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.url = f'http://127.0.0.1:{self.port}/v1'
        self._open = True
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while self._open:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _serve(self, conn):
        try:
            data = b''
            while b'\r\n\r\n' not in data:
                part = conn.recv(65536)
                if not part:
                    return
                data += part
            began = time.monotonic()
            self.arrived.append(began)
            if self.speak:
                conn.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nTransfer-Encoding: chunked\r\n\r\n')
                conn.sendall(b'%x\r\n%s\r\n' % (len(self.speak), self.speak))
            while time.monotonic() - began < 60:
                ready, _, _ = select.select([conn], [], [], 0.05)
                if ready:
                    try:
                        more = conn.recv(65536)
                    except OSError:
                        more = b''
                    if not more:
                        self.hung_up.append(round(time.monotonic() - began, 2))
                        return
        finally:
            conn.close()

    def close(self):
        self._open = False
        self.sock.close()


@pytest.fixture
def silent():
    made = []

    def make(speak=b''):
        made.append(Silent(speak))
        return made[-1]
    yield make
    for s in made:
        s.close()


def _until(what, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if what():
            return True
        time.sleep(0.02)
    return False


def _openai_stream(server, client=None):
    from openai import OpenAI
    client = client or OpenAI(base_url=server.url, api_key='not-real', timeout=240, max_retries=0)

    def make():
        stream = C.answered(retry_on_rate_limit(
            C.client_for(client, server.url).chat.completions.create,
            model='m', messages=[{'role': 'user', 'content': 'hi'}], stream=True))
        for chunk in stream:
            yield {'type': 'content', 'text': chunk.choices[0].delta.content or ''}
    return make


# ── the two things Stop must do ──

def test_stop_before_her_first_word_ends_the_turn_at_once_and_the_model_sees_its_caller_leave(silent):
    server = silent()
    stop = threading.Event()
    pump = C.Pump(_openai_stream(server), stopped=stop.is_set)
    got = []
    done = threading.Event()

    def turn():
        for event in pump:
            got.append(event)
        done.set()
    threading.Thread(target=turn, daemon=True).start()
    assert _until(lambda: server.arrived), "the request never reached the model"
    time.sleep(0.4)
    began = time.monotonic()
    stop.set()                                              # Stop
    assert done.wait(2), "the turn did not end"
    assert time.monotonic() - began < 1.0, "Stop must end the turn within a second, whatever the model is doing"
    assert _until(lambda: server.hung_up, 2), "the model never saw its caller hang up: it works on for nobody"
    assert got == [] and len(server.arrived) == 1, "asked a second time"
    assert _until(lambda: not pump._thread.is_alive(), 3), "the reading thread was left behind"


def test_stop_in_the_middle_of_a_reply_hangs_the_call_up_too(silent):
    piece = b'data: ' + json.dumps({'id': 'x', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'm',
                                    'choices': [{'index': 0, 'delta': {'content': 'Hel'}, 'finish_reason': None}]}).encode() + b'\n\n'
    server = silent(piece)
    stop = threading.Event()
    pump = C.Pump(_openai_stream(server), stopped=stop.is_set)
    got = []
    for event in pump:
        got.append(event)
        stop.set()                                          # Stop, the moment the first piece is in
    assert got == [{'type': 'content', 'text': 'Hel'}]
    assert _until(lambda: server.hung_up, 2), "the model was left writing a reply nobody reads"
    assert len(server.arrived) == 1


def test_a_pooled_connection_is_hung_up_through_its_response(silent):
    """A far server's call rides the shared pool: its socket is reached once the headers are in."""
    piece = b'data: ' + json.dumps({'id': 'x', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'm',
                                    'choices': [{'index': 0, 'delta': {'content': 'Hel'}, 'finish_reason': None}]}).encode() + b'\n\n'
    server = silent(piece)
    from openai import OpenAI
    client = OpenAI(base_url=server.url, api_key='not-real', timeout=240, max_retries=0)
    stop = threading.Event()

    def make():                                             # no client of its own: as a cloud call is made
        stream = C.answered(client.chat.completions.create(model='m', messages=[{'role': 'user', 'content': 'hi'}], stream=True))
        for chunk in stream:
            yield {'type': 'content', 'text': chunk.choices[0].delta.content or ''}
    pump = C.Pump(make, stopped=stop.is_set)
    for event in pump:
        stop.set()
    assert _until(lambda: server.hung_up, 2)


def test_the_anthropic_client_is_hung_up_the_same_way(silent):
    server = silent()
    import anthropic
    client = anthropic.Anthropic(base_url=f'http://127.0.0.1:{server.port}', api_key='not-real', timeout=240, max_retries=0)
    stop = threading.Event()

    def make():
        own = C.client_for(client, f'http://127.0.0.1:{server.port}')
        with C.opened(lambda: own.messages.stream(model='m', max_tokens=8, messages=[{'role': 'user', 'content': 'hi'}])) as stream:
            for event in stream:
                yield {'type': 'content', 'text': ''}
    pump = C.Pump(make, stopped=stop.is_set)
    done = threading.Event()
    threading.Thread(target=lambda: (list(pump), done.set()), daemon=True).start()
    assert _until(lambda: server.arrived)
    stop.set()
    assert done.wait(2) and _until(lambda: server.hung_up, 2) and len(server.arrived) == 1


# ── what the page is told meanwhile, and what a call outside a pump is ──

def test_a_silent_model_is_said_as_waiting_with_its_count(monkeypatch):
    monkeypatch.setattr(C, 'WAIT_SAID', 0.2)
    monkeypatch.setattr(C, 'POLL', 0.05)
    release = threading.Event()

    def make():
        release.wait(5)
        yield {'type': 'content', 'text': 'at last'}
    got = []
    for event in C.Pump(make):
        got.append(event)
        if len([e for e in got if e['type'] == 'waiting']) == 3:
            release.set()
    kinds = [e['type'] for e in got]
    assert kinds[:3] == ['waiting'] * 3 and kinds[-1] == 'content' and got[-1]['text'] == 'at last'
    assert [e['seconds'] for e in got[:3]] == sorted(e['seconds'] for e in got[:3])
    assert 'waiting' not in kinds[kinds.index('content'):], "once she has begun, nothing more is said of waiting"


def test_a_model_that_goes_silent_mid_reply_is_given_up_on_when_the_pump_holds_the_limit(monkeypatch):
    monkeypatch.setattr(C, 'POLL', 0.05)
    forever = threading.Event()

    def make():
        yield {'type': 'content', 'text': 'one'}
        forever.wait(10)
    pump = C.Pump(make, between=0.3)
    got = []
    with pytest.raises(TimeoutError) as e:
        for event in pump:
            got.append(event)
    forever.set()
    assert got == [{'type': 'content', 'text': 'one'}] and 'went silent' in str(e.value)
    assert pump.call.stopped.is_set()


def test_an_error_of_the_model_reaches_the_turn_as_it_was_raised_and_a_stopped_one_does_not():
    class Refused(Exception):
        pass

    def make():
        yield {'type': 'content', 'text': 'a'}
        raise Refused('HTTP 400: nope')
    got = []
    with pytest.raises(Refused):
        for event in C.Pump(make):
            got.append(event)
    assert got == [{'type': 'content', 'text': 'a'}]

    stop = threading.Event()

    def dies_when_hung_up():
        yield {'type': 'content', 'text': 'a'}
        stop.wait(5)
        raise ConnectionError('the socket was shut under it')
    out = []
    for event in C.Pump(dies_when_hung_up, stopped=stop.is_set):
        out.append(event)
        stop.set()
    assert out == [{'type': 'content', 'text': 'a'}]       # no error row for a Stop


def test_the_reading_thread_carries_what_the_turn_carries():
    import contextvars
    who = contextvars.ContextVar('who_for_the_test', default='nobody')
    who.set('this turn')
    seen = []

    def make():
        seen.append((who.get(), C.current() is not None))
        yield {'type': 'content', 'text': ''}
    list(C.Pump(make))
    assert seen == [('this turn', True)] and C.current() is None, "the call must not leak into the turn's own thread"


def test_outside_a_pump_a_call_is_made_as_it_always_was():
    marker = object()
    assert C.current() is None and C.client_for(marker, 'http://127.0.0.1:1/v1') is marker and C.answered(marker) is marker


def test_a_far_server_keeps_the_shared_client_and_a_near_one_gets_its_own():
    made = []

    class SDK:
        def with_options(self, **kw):
            made.append(kw)
            return 'a client of its own'
    out = []

    def make():
        out.append(C.client_for(SDK(), 'https://api.example-cloud.test/v1'))
        out.append(C.client_for(SDK(), 'http://192.168.1.20:1234/v1'))
        yield {'type': 'content', 'text': ''}
    pump = C.Pump(make)
    list(pump)
    assert isinstance(out[0], SDK) and out[1] == 'a client of its own' and len(made) == 1
    assert made[0]['timeout'].read is None, "a near model's first word has no wait limit: Stop is the limit"
    assert made[0]['http_client'].is_closed, "the call's own client is closed when the call ends"


# ── what is asked again ──

class _Err(Exception):
    def __init__(self, name, status=None):
        super().__init__(name)
        self.status_code = status
        type(self).__name__ = name


def _failing(*errors):
    calls = []

    def fn():
        calls.append(1)
        if len(calls) <= len(errors):
            raise errors[len(calls) - 1]
        return 'answer'
    return fn, calls


def test_a_timeout_is_never_asked_again(monkeypatch):
    """The SDK's own two retries meant a silent model was asked three times, a request timeout apart."""
    monkeypatch.setattr('core.chat.llm_providers.base.time.sleep', lambda s: None)
    for name in ('APITimeoutError', 'ReadTimeout', 'ConnectTimeout'):
        class E(Exception):
            pass
        E.__name__ = name
        fn, calls = _failing(E('Request timed out.'))
        with pytest.raises(E):
            retry_on_rate_limit(fn)
        assert len(calls) == 1, name


def _caused(outer, inner):
    """An SDK error (by its class name) raised from a transport error (by its class name)."""
    Outer, Inner = type(outer, (Exception,), {}), type(inner, (Exception,), {})
    try:
        try:
            raise Inner('transport')
        except Inner as e:
            raise Outer('Connection error.') from e
    except Outer as e:
        return e


def _status(n):
    return type('APIStatusError', (Exception,), {'status_code': n})(f'HTTP {n}')


def test_a_call_the_server_never_took_is_asked_once_more(monkeypatch):
    monkeypatch.setattr('core.chat.llm_providers.base.time.sleep', lambda s: None)
    for err in (_caused('APIConnectionError', 'ConnectError'), _status(500), _status(502), _status(503)):
        fn, calls = _failing(err)
        assert retry_on_rate_limit(fn) == 'answer' and len(calls) == 2, repr(err)
        fn, calls = _failing(err, err)
        with pytest.raises(type(err)):
            retry_on_rate_limit(fn)
        assert len(calls) == 2, "once more, not twice"


def test_a_call_the_server_took_is_not_sent_again(monkeypatch):
    """The re-check of 2026-12-24: "asked once more" was any connection error and any 5xx. A server that took
    the call and then dropped the connection (a local model that fell over reading the prompt) was sent the
    same prompt again, and so was a gateway that had only stopped waiting (504)."""
    monkeypatch.setattr('core.chat.llm_providers.base.time.sleep', lambda s: None)
    for err in (_caused('APIConnectionError', 'RemoteProtocolError'), _caused('APIConnectionError', 'ReadError'),
                _caused('APIConnectionError', 'WriteError'), type('APIConnectionError', (Exception,), {})('Connection error.'),
                ConnectionError('down'), _status(504), _status(408), _status(400), _status(401), _status(404)):
        fn, calls = _failing(err)
        with pytest.raises(type(err)):
            retry_on_rate_limit(fn)
        assert len(calls) == 1, repr(err)


def test_an_overloaded_answer_at_the_opening_of_a_stream_is_tried_again(monkeypatch):
    """Anthropic's SDK sends the request when its stream manager is ENTERED. The retry stood around the making
    of the manager, so it never saw a 429 or a 529; the SDK's own retries did that work until they were turned
    off, and then a Claude turn failed at the first "overloaded" (the re-check of 2026-12-24)."""
    monkeypatch.setattr('core.chat.llm_providers.base.time.sleep', lambda s: None)
    log = []

    class Manager:
        def __init__(self, n):
            self.n = n

        def __enter__(self):
            log.append(f'enter {self.n}')
            if self.n < 3:
                raise _status(529)
            return types.SimpleNamespace(response=None, events=['a', 'b'])

        def __exit__(self, *exc):
            log.append(f'exit {self.n} {exc[0].__name__ if exc[0] else "clean"}')
            return False
    made = []

    def make():
        made.append(1)
        return Manager(len(made))
    with C.opened(make) as stream:
        assert stream.events == ['a', 'b']
    assert log == ['enter 1', 'enter 2', 'enter 3', 'exit 3 clean']
    made.clear()
    log.clear()
    with pytest.raises(ValueError):
        with C.opened(lambda: Manager(3)) as stream:
            raise ValueError('the turn failed while reading it')
    assert log == ['enter 3', 'exit 3 ValueError'], "the stream was not closed behind a failed read"


# ── a limit where nobody is there to press Stop, and nothing reached after a call ends ──

def test_a_model_that_never_answers_is_given_up_on_unless_a_person_is_waiting(monkeypatch):
    """A near model has no HTTP wait limit of its own (Stop is the limit for a turn a person typed). A task, a
    phone call and her own turns have nobody at a Stop button: a wedged local server held the chat for good,
    and the phone's silent second try never started (the re-check of 2026-12-24)."""
    monkeypatch.setattr(C, 'POLL', 0.05)
    forever = threading.Event()

    def silent():
        forever.wait(10)
        yield {'type': 'content', 'text': 'never'}
    pump = C.Pump(silent, first=0.3)
    began = time.monotonic()
    with pytest.raises(TimeoutError) as e:
        list(pump)
    assert 0.3 <= time.monotonic() - began < 2 and 'did not answer in 0.3 s' in str(e.value)
    assert pump.call.stopped.is_set() and 'timeout' in type(e.value).__name__.lower()    # what the engine's retry looks for
    with pytest.raises(TimeoutError):                                                    # a task's blocking call
        C.run(lambda: forever.wait(10), limit=0.3)
    stop = threading.Event()
    waited = []
    threading.Timer(0.8, stop.set).start()
    for event in C.Pump(silent, stopped=stop.is_set):       # typed: no limit, and Stop ends it
        waited.append(event)
    assert time.monotonic() - began > 0.8
    forever.set()


def test_which_calls_the_pump_holds_the_limit_for():
    near = types.SimpleNamespace(base_url='http://192.168.1.20:1234/v1', request_timeout=240)
    assert C.near_limit(near) == 240.0
    assert C.near_limit(types.SimpleNamespace(base_url='http://127.0.0.1:8080/v1', request_timeout=30.5)) == 30.5
    for other in (types.SimpleNamespace(base_url='https://api.example-cloud.test/v1', request_timeout=240),
                  types.SimpleNamespace(base_url='http://192.168.1.20:1234/v1', request_timeout=None),
                  types.SimpleNamespace(base_url='http://192.168.1.20:1234/v1', request_timeout=0),
                  types.SimpleNamespace(base_url=None, request_timeout=240), object()):
        assert C.near_limit(other) is None
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core' / 'chat' / 'chat_streaming.py').read_text(encoding='utf-8')
    assert src.count('first=None if getattr(self, "operator_lane", False) else near_limit(provider),') == 2
    task = (Path(__file__).resolve().parent.parent / 'core' / 'continuity' / 'execution_context.py').read_text(encoding='utf-8')
    assert 'limit=_llm_call.near_limit(self.provider)' in task


def test_a_stop_that_comes_after_the_call_ended_reaches_no_socket():
    """A pooled connection is back in the shared pool the moment its answer is read to the end, and another
    chat's turn may be on it. A Stop a moment late shut that turn's socket."""
    shut = []
    sock = types.SimpleNamespace(shutdown=lambda how: shut.append(how))
    stream = types.SimpleNamespace(get_extra_info=lambda what: sock)
    call = C.Call()
    call.trace('connection.connect_tcp.complete', {'return_value': stream})
    call.got(types.SimpleNamespace(extensions={'network_stream': stream}, close=lambda: None))
    call.end()                                               # the answer was read to its end
    call.hang_up()                                           # ... and then Stop
    assert shut == [], "a socket that is no longer this call's was shut down"
    live = C.Call()
    live.trace('connection.connect_tcp.complete', {'return_value': stream})
    live.hang_up()
    assert len(shut) == 1                                    # a live call is still hung up


def test_a_rate_limit_still_backs_off_and_a_stop_ends_the_wait():
    class RateLimitError(Exception):
        status_code = 429
    stop = threading.Event()
    calls, out = [], []

    def make():
        def fn():
            calls.append(time.monotonic())
            raise RateLimitError('slow down')
        try:
            retry_on_rate_limit(fn)
        except RateLimitError:
            out.append('raised')
        yield {'type': 'content', 'text': ''}
    pump = C.Pump(make, stopped=stop.is_set)
    done = threading.Event()
    threading.Thread(target=lambda: (list(pump), done.set()), daemon=True).start()
    assert _until(lambda: calls)
    began = time.monotonic()
    stop.set()                                              # Stop, during the back-off (1 s or more)
    assert done.wait(2) and _until(lambda: out == ['raised'], 2)
    assert time.monotonic() - began < 1.0 and len(calls) == 1, "the back-off could not be stopped"


# ── a blocking call (the task lane) ──

def test_a_blocking_call_gives_its_answer_and_carries_its_error():
    assert C.run(lambda: {'type': 'waiting'}) == {'type': 'waiting'}        # whatever the answer is, it is the answer
    assert C.run(lambda: None) is None

    class Refused(Exception):
        pass

    def fails():
        raise Refused('HTTP 400')
    with pytest.raises(Refused):
        C.run(fails)


def test_stop_ends_a_blocking_call_to_a_silent_model_and_hangs_it_up(silent):
    """A stopped task sat in its model call until the model answered, then wrote its rows after whatever
    turn had come since (checklist A2)."""
    from openai import OpenAI
    server = silent()
    client = OpenAI(base_url=server.url, api_key='not-real', timeout=240, max_retries=0)
    stop, out = threading.Event(), []

    def task_round():
        try:
            C.run(lambda: retry_on_rate_limit(C.client_for(client, server.url).chat.completions.create,
                                              model='m', messages=[{'role': 'user', 'content': 'hi'}]),
                  stopped=stop.is_set, label='task')
            out.append('answered?!')
        except C.Stopped:
            out.append('stopped')
    t = threading.Thread(target=task_round, daemon=True)
    t.start()
    assert _until(lambda: server.arrived)
    began = time.monotonic()
    stop.set()
    t.join(2)
    assert out == ['stopped'] and time.monotonic() - began < 1.0
    assert _until(lambda: server.hung_up, 2) and len(server.arrived) == 1


# ── the page, and the five clients ──

def test_the_page_counts_the_wait_and_the_sdk_retries_are_off_everywhere():
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    api = (root / 'interfaces' / 'web' / 'static' / 'api.js').read_text(encoding='utf-8')
    assert "if (data.type === 'waiting') {" in api and "Waiting for the first word" in api and "waited(data.seconds)" in api
    built = 0
    for name in ('openai_compat', 'openai_responses', 'claude', 'anthropic_compat'):
        src = (root / 'core' / 'chat' / 'llm_providers' / f'{name}.py').read_text(encoding='utf-8')
        for made in re.finditer(r'= (?:OpenAI|anthropic\.Anthropic)\((.*?)\n\s*\)', src, re.S):
            built += 1
            assert 'max_retries=0' in made.group(1), f"{name}: a client that asks a silent model three times"
    assert built == 5
