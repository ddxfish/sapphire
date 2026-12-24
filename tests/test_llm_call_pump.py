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
        with retry_on_rate_limit(lambda: own.messages.stream(model='m', max_tokens=8, messages=[{'role': 'user', 'content': 'hi'}])) as stream:
            C.answered(stream)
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


def test_a_call_the_server_never_took_is_asked_once_more(monkeypatch):
    monkeypatch.setattr('core.chat.llm_providers.base.time.sleep', lambda s: None)

    class APIConnectionError(Exception):
        pass

    class InternalServerError(Exception):
        status_code = 503
    for err in (APIConnectionError('Connection error.'), InternalServerError('upstream')):
        fn, calls = _failing(err)
        assert retry_on_rate_limit(fn) == 'answer' and len(calls) == 2
        fn, calls = _failing(err, err)
        with pytest.raises(type(err)):
            retry_on_rate_limit(fn)
        assert len(calls) == 2, "once more, not twice"

    class BadRequestError(Exception):
        status_code = 400
    fn, calls = _failing(BadRequestError('no such param'))
    with pytest.raises(BadRequestError):
        retry_on_rate_limit(fn)
    assert len(calls) == 1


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
