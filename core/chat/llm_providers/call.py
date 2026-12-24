# core/chat/llm_providers/call.py - one call to a model, that can be stopped from outside
#
# Stop used to be a flag the turn read when a piece of the reply ARRIVED. A
# model that had not said its first word (a CPU chewing a long prompt) could
# not be stopped: the turn's thread sat inside the socket, the chat stayed
# "Processing", and the model went on working for nobody (Krem's field report
# from Red, 2026-12-14; the same in 2.16.9).
#
# Two pieces, and the turn and the provider never hold each other:
#
#   Pump   the provider's stream is read by a thread of its own, into a
#          queue. The turn waits on the queue a quarter second at a time, so
#          Stop ends the turn at once whatever the model is doing.
#   Call   what that thread's request is made of, reachable from another
#          thread: its sockets. hang_up() shuts them down, the model sees its
#          caller leave, and the reading thread ends.
#
# A provider finds its Call in a context variable (current()), so nothing in a
# provider's signature changes and a call made outside a pump (a health check,
# a blocking completion) is as it always was. Sockets come from httpcore's own
# trace extension and from the response's `network_stream`: public API, no
# private attribute of any library.
#
# shutdown(), not close(): closing a socket from one thread does not wake
# another thread blocked reading it (the read goes on until data or a
# timeout); shutting it down does, on Linux and on Windows.
import contextlib
import contextvars
import logging
import queue
import socket
import sys
import threading
import time

logger = logging.getLogger(__name__)

POLL = 0.25             # seconds between two looks at Stop while the model is silent
WAIT_SAID = 5.0         # seconds of silence before the page is told she is waiting, and between tellings
CONNECT = 10.0          # seconds to reach a server at all (as the shared pool's)
_SOCKETS = ('connection.connect_tcp.complete', 'connection.start_tls.complete',
            'connection.connect_unix_socket.complete')

_current = contextvars.ContextVar('llm_call', default=None)


class Stopped(Exception):
    """A blocking call was ended on purpose (run): there is no answer."""


def current():
    """The Call this thread's request belongs to, or None outside a pump."""
    return _current.get()


class Call:
    """One request to a model, as another thread can reach it."""

    def __init__(self):
        self._lock = threading.Lock()
        self._streams = []              # the network streams this call connected (httpcore's, by its trace)
        self._response = None           # the answer, once its headers are in
        self._owned = []                # what is closed when the call ends (an HTTP client of its own)
        self._over = False              # the call ended: nothing of it is reached from here on
        self.stopped = threading.Event()

    def trace(self, name, info):
        """httpcore's trace callback: keep each connection this call makes."""
        if name not in _SOCKETS:
            return
        stream = (info or {}).get('return_value')
        if stream is None:
            return
        with self._lock:
            self._streams.append(stream)
        if self.stopped.is_set():           # Stop came while it was still connecting
            self._shut()

    def got(self, response):
        """The server answered (its headers): its connection is reachable
        through the response too, which is all a pooled connection gives."""
        with self._lock:
            self._response = response
        if self.stopped.is_set():
            self._shut()
        return response

    def owns(self, closable):
        with self._lock:
            self._owned.append(closable)
        return closable

    def hang_up(self):
        """End the call from outside: the model sees its caller leave, and the
        thread reading it is woken. Safe to call twice, and before anything
        is connected (the connection is shut as soon as it exists)."""
        self.stopped.set()
        self._shut()

    def wait(self, seconds) -> bool:
        """Sleep that Stop ends. True when the call was stopped meanwhile."""
        return self.stopped.wait(max(0.0, seconds))

    def _shut(self):
        with self._lock:
            if self._over:
                return                      # the call ended: its connection may be back in the shared pool, in another call's hands
            streams, response = list(self._streams), self._response
        try:
            streams.append(response.extensions.get('network_stream'))
        except Exception:
            pass
        for stream in streams:
            try:
                sock = stream.get_extra_info('socket')
                if sock is not None:
                    sock.shutdown(socket.SHUT_RDWR)
            except (OSError, AttributeError, ValueError):
                pass                        # already closed, or the plain socket a TLS one took over

    def end(self):
        """The call is over, however it ended: what it owned is closed, and
        its sockets are let go of. A pooled connection goes back to the shared
        pool the moment its answer is read to the end, and the next call to
        that server (another chat's turn) may be on it already: a Stop that
        arrived a moment late shut THAT call's socket."""
        with self._lock:
            owned, self._owned = self._owned, []
            if self.stopped.is_set() and self._response is not None:
                owned.append(self._response)        # hung up mid-answer: its pooled connection is given back as closed
            self._over, self._streams, self._response = True, [], None
        for thing in owned:
            try:
                thing.close()
            except Exception:
                pass


def client_for(client, base_url):
    """The SDK client (OpenAI's or Anthropic's) a request is sent with.

    Outside a pump: `client` itself. Inside one, to a server on this machine
    or its network: a copy with an HTTP client of its OWN, so its socket is
    known from the moment it connects. A local model answers nothing, not
    even headers, until its first word (llama.cpp), and that wait is where
    Stop is pressed; a pooled connection that is being reused cannot be
    reached until it answers. No wait limit on it either: a slow machine
    reading a long prompt takes what it takes, Stop works throughout, and the
    pump asks for the limit between pieces once she has begun.
    To any other server: `client` (the shared pool, its own timeout). It is
    reached through its response once the headers are in, which a cloud API
    sends at once."""
    call = current()
    if call is None:
        return client
    try:
        from .openai_compat import near_host
        if not near_host(base_url):
            return client
        import httpx

        class _Traced(httpx.HTTPTransport):
            def handle_request(self, request):
                request.extensions = {**request.extensions, 'trace': call.trace}
                return super().handle_request(request)

        waits = httpx.Timeout(None, connect=CONNECT)
        http = call.owns(httpx.Client(transport=_Traced(), trust_env=False, timeout=waits))    # near: never proxied
        return client.with_options(http_client=http, timeout=waits)
    except Exception as e:
        logger.warning(f"[LLM] this call could not be given a client of its own ({type(e).__name__}): "
                       f"Stop ends the turn, and hangs the call up only once the model answers")
        return client


def sdk(provider):
    """client_for, for a provider object: its SDK client and where it points."""
    return client_for(provider._client, getattr(provider, '_base_url', None) or getattr(provider, 'base_url', None))


@contextlib.contextmanager
def opened(make):
    """`with opened(lambda: client.messages.stream(...)) as stream:` for an SDK
    whose stream is a context manager (Anthropic's). The request is sent when
    the manager is ENTERED, not when it is made: wrapped around the making
    alone, the retry never saw a 429 or a 529 "overloaded", and with the
    SDK's own retries off (see base.retry_on_rate_limit) a Claude turn failed
    at the first one. Entered inside the retry here, and noted as answered."""
    from .base import retry_on_rate_limit
    held = {}

    def _open():
        held['ctx'] = make()
        return held['ctx'].__enter__()
    stream = retry_on_rate_limit(_open)
    try:
        yield answered(stream)
    except BaseException:
        if not held['ctx'].__exit__(*sys.exc_info()):
            raise
    else:
        held['ctx'].__exit__(None, None, None)


def answered(stream):
    """Note that the server answered: `stream` is what the SDK gave back (its
    `.response` is the HTTP answer). Returns `stream`."""
    call = current()
    if call is not None:
        response = getattr(stream, 'response', None)
        if response is not None:
            call.got(response)
    return stream


class Pump:
    """A provider's stream of events, read on a thread of its own.

        pump = Pump(lambda: provider.chat_completion_stream(...), stopped=lambda: self.cancel_flag)
        for event in pump: ...

    Iterating gives the provider's events as they come. While the model is
    silent before its first one it gives {'type': 'waiting', 'seconds': n}
    every WAIT_SAID seconds: "waiting for her first word, 40 s" instead of a
    bare "Processing". The moment `stopped()` is true the call is hung up and
    the iteration ends: nothing more is given, whatever was on its way.
    `first` and `between`: seconds the model may take to its first event,
    and may go silent after it began, for a call that has no HTTP limit of
    its own (client_for's near call; near_limit below). Past either the call
    is hung up and TimeoutError is raised. `first` is None only for a turn a
    person typed: they are there, the wait is counted on their page, and
    Stop is the limit. A task, a phone call and her own turns keep the
    limit they always had: nobody is there to press Stop, and a model that
    never answers would hold the chat for good. close() hangs up a call that
    is still running: no stream is ever left open behind a turn."""

    def __init__(self, make, stopped=lambda: False, first=None, between=None, label='llm'):
        self._make, self._is_stopped, self._between, self._label = make, stopped, between, label
        self._first = first
        self.call = Call()
        self._q = queue.Queue()
        self._over = False
        self.handled = 0            # events the turn has taken AND come back from (it asked for the next)
        ctx = contextvars.copy_context()        # who is acting, the turn's brain, a private turn's mark: all ride
        self._thread = threading.Thread(target=ctx.run, args=(self._read,), daemon=True, name=f"pump-{label}")
        self._thread.start()

    def _read(self):
        _current.set(self.call)
        call, q = self.call, self._q
        try:
            for event in self._make():
                if call.stopped.is_set():
                    break
                q.put(('event', event))
            q.put(('end', None))
        except BaseException as e:              # (a generator's own exit included: the turn is told either way)
            q.put(('end', None) if call.stopped.is_set() else ('error', e))
        finally:
            call.end()

    def __iter__(self):
        began = last = time.monotonic()
        said, begun = 0.0, False
        while not self._over:
            if self._is_stopped():
                self.close()
                return
            try:
                kind, item = self._q.get(timeout=POLL)
            except queue.Empty:
                now = time.monotonic()
                if not begun:
                    if self._first and now - began > self._first:
                        self.close()
                        raise TimeoutError(f"The model did not answer in {self._first:g} s.")
                    if now - began - said >= WAIT_SAID:
                        said = now - began
                        yield {'type': 'waiting', 'seconds': int(said)}
                elif self._between and now - last > self._between:
                    self.close()
                    raise TimeoutError(f"The model went silent for {self._between:g} s in the middle of its reply.")
                continue
            if kind == 'event':
                begun, last = True, time.monotonic()
                # Stop while a piece was on its way: it is not given. What the turn was given before
                # Stop is what she had, and what is saved; a piece handed over after it would reach a
                # turn that is already leaving, and its words would be lost with it.
                if self._is_stopped():
                    self.close()
                    return
                yield item
                self.handled += 1
            elif kind == 'error':
                self._over = True
                raise item
            else:
                self._over = True

    def close(self):
        """Hang the call up if it is still running."""
        if not self._over:
            self._over = True
            self.call.hang_up()
            logger.info(f"[STOP] [{self._label}] the call to the model was hung up")


def near_limit(provider):
    """Seconds a call to this provider may wait, where the PUMP holds that
    limit: a near server, whose own client has none (client_for). None for
    any other: its HTTP client's timeout rules, as it always did."""
    url, limit = getattr(provider, 'base_url', None), getattr(provider, 'request_timeout', None)
    try:
        from .openai_compat import near_host
        if (isinstance(url, str) and isinstance(limit, (int, float)) and not isinstance(limit, bool)
                and limit > 0 and near_host(url)):
            return float(limit)
    except Exception:
        pass
    return None


def run(fn, stopped=lambda: False, label='llm', limit=None):
    """One BLOCKING call to a model (a task's round, an agent's), made so that
    Stop ends it: fn() runs on the pump's thread, and its answer is returned.
    Raises Stopped the moment `stopped()` is true, with the call hung up. The
    task lane looked at Stop only between rounds: a stopped task sat in its
    model call until the model answered, then wrote its rows after whatever
    turn had come since. `limit`: seconds for the whole call (near_limit):
    a task's own timeout still ends a call to a model that never answers."""
    def make():
        yield ('answer', fn())
    for item in Pump(make, stopped=stopped, first=limit, label=label):
        if isinstance(item, tuple) and item and item[0] == 'answer':
            return item[1]
    raise Stopped()
