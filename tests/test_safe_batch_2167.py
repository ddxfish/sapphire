"""The safe batch from the post-2.16.7 list (2026-12): small faults nobody
sees until they bite. Each test names the line of the list it closes."""
import threading
import time
from unittest.mock import patch

import pytest

TEST_DEFAULTS = {"prompt": "default", "toolset": "none", "voice": "", "pitch": 1.0, "speed": 1.0}


@pytest.fixture
def mgr(tmp_path):
    with patch("core.chat.history.get_system_defaults", side_effect=lambda: dict(TEST_DEFAULTS)), \
         patch("core.chat.history.get_user_defaults", side_effect=lambda: dict(TEST_DEFAULTS)):
        from core.chat.history import ChatSessionManager
        yield ChatSessionManager(history_dir=str(tmp_path))


@pytest.fixture
def job(monkeypatch):
    """The compress job's slot, clean before and after."""
    from core.chat import compress
    monkeypatch.setattr(compress, '_job', {})
    monkeypatch.setattr(compress, '_job_owner', None)
    return compress


def _start(compress, mgr, chat='c1'):
    return compress.start_compress_job(mgr, chat, mode="whole", provider_key="mock", model="",
                                       target_tokens=5000, keep_last_turns=1, backup=False)


def _wait_done(compress):
    """The job's status once its THREAD has ended. `done` is set before the
    thread tells the bell and the bus: a test that returned at `done` let the
    tail of that thread run into the next test (found by the suite: one test
    here and one elsewhere passed only alone)."""
    for _ in range(60):
        s = compress.get_job_status()
        if s.get("done"):
            break
        time.sleep(0.05)
    for t in threading.enumerate():
        if t.name.startswith('compress-'):
            t.join(5)
    return compress.get_job_status()


# ── compress.py ──────────────────────────────────────────────────────────────

def test_the_job_slot_is_given_back_when_its_notice_cannot_start(job, mgr, monkeypatch):
    """293: `running` was set, then notify.begin raised outside any try: every
    later compress answered "already running" until a restart."""
    from core import notify
    monkeypatch.setattr(job, "_compress_chat", lambda *a, **kw: {"chat": "c1"})
    monkeypatch.setattr(notify, 'begin', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('notice store down')))
    ok, err = _start(job, mgr)
    assert not ok and "could not start" in err
    assert not job.get_job_status().get("running")
    monkeypatch.undo()                                   # the notice works again
    monkeypatch.setattr(job, "_compress_chat", lambda *a, **kw: {"chat": "c1"})
    ok, err = _start(job, mgr)
    assert ok, err                                       # and the next one starts
    assert _wait_done(job)["ok"]


def test_the_job_slot_is_given_back_when_its_thread_cannot_start(job, mgr, monkeypatch):
    from core import acting

    class Dead:
        def start(self):
            raise RuntimeError("can't start new thread")
    monkeypatch.setattr(acting, 'spawn', lambda **kw: Dead())
    ok, err = _start(job, mgr)
    assert not ok and "could not start" in err
    s = job.get_job_status()
    assert not s.get("running") and s.get("ok") is False


def test_a_rewrite_that_worked_is_not_reported_as_failed_by_its_own_notice(job, mgr, monkeypatch):
    """300: notify.finish and the event sat in the same try as the write."""
    from core import notify
    sent = []
    monkeypatch.setattr(job, "_compress_chat", lambda *a, **kw: {"chat": "c1", "messages_before": 9, "messages_after": 3})
    monkeypatch.setattr(notify, 'finish', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('bell broke')))
    monkeypatch.setattr(job, 'publish', lambda ev, data: sent.append(ev))
    ok, err = _start(job, mgr)
    assert ok, err
    s = _wait_done(job)
    assert s["ok"] is True and s["result"]["messages_after"] == 3
    assert sent, "the event still goes out when the notice failed"


def test_a_tool_call_whose_function_is_not_a_dict_does_not_raise(job):
    """302: an imported or hand-edited row: the job failed before any write, the dry run answered 500."""
    rows = [{"role": "user", "content": "do it"},
            {"role": "assistant", "content": "ok", "tool_calls": [
                {"id": "a", "function": "not-a-dict"}, {"id": "b"}, {"id": "c", "function": None},
                {"id": "d", "function": {"name": "look", "arguments": '{"private_key": "k"}'}}, "junk"]},
            {"role": "tool", "tool_call_id": "d", "name": "look", "content": "seen"}]
    text = job.render_transcript(rows)
    assert "[called tools: ?, ?, ?, look]" in text
    assert job._fn({"function": "x"}) == {} and job._fn("x") == {} and job._fn({"function": {"name": "n"}}) == {"name": "n"}
    assert job._keyed_calls(rows) == {"d"}


def test_summary_pairs_counts_summaries_not_todays_raw_turns():
    """307: four days summarized was reported and toasted as "6 summary pairs"."""
    from core.chat import compress
    pair = lambda: compress._summary_pair("a day", [{"role": "user", "content": "x", "timestamp": "2026-11-17T10:00:00"}])
    pairs = pair() + pair() + [{"role": "user", "content": "today"}, {"role": "assistant", "content": "raw"},
                               {"role": "user", "content": "more"}, {"role": "assistant", "content": "raw"}]
    assert len(pairs) // 2 == 4                                  # what was reported
    assert sum(1 for p in pairs if p.get("compressed")) // 2 == 2
    import inspect
    assert 'sum(1 for p in pairs if p.get("compressed")' in inspect.getsource(compress._compress_chat)


# ── voice ────────────────────────────────────────────────────────────────────

def test_a_paragraph_pause_of_zero_is_zero():
    """L107: `or 80` turned the documented "0 for gapless flow" back into 80."""
    from core.tts.stream_pump import _pause_ms
    assert [_pause_ms(v, 80) for v in (0, '0', 0.0, 120, '250', None, '', 'soon', -5)] == \
        [0, 0, 0, 120, 250, 80, 80, 80, 0]
    import inspect
    from core.tts import stream_pump
    src = inspect.getsource(stream_pump)
    assert '_pause_ms(getattr(config, "TTS_STREAMING_PAUSE_PARAGRAPH_MS", 80), 80)' in src
    assert '"TTS_STREAMING_PAUSE_PARAGRAPH_MS", 80) or 80' not in src


def test_audio_is_resampled_without_scipy(monkeypatch):
    """L112: scipy comes with openwakeword only. A minimal install raised at
    the import and a plugin on the stt_audio seam got nothing."""
    import builtins
    import numpy as np
    from core.stt import utterance
    real = builtins.__import__

    def no_scipy(name, *a, **kw):
        if name.startswith('scipy'):
            raise ImportError('No module named scipy')
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, '__import__', no_scipy)
    one_second = (np.sin(np.linspace(0, 440 * 2 * np.pi, 48000)) * 20000).astype('<i2').tobytes()
    out = utterance.to_16k(one_second, rate=48000)
    assert out.dtype == np.float32 and len(out) == 16000 and 0.3 < float(np.abs(out).max()) <= 1.0
    assert len(utterance.to_16k(b'', rate=8000)) == 0
    same = utterance.to_16k((np.zeros(1600, dtype='<i2')).tobytes(), rate=16000)
    assert len(same) == 1600                                  # already 16 kHz: untouched


# ── pictures from outside ────────────────────────────────────────────────────

def _png():
    import io
    from PIL import Image
    b = io.BytesIO()
    Image.new('RGB', (4, 4), (10, 20, 30)).save(b, 'PNG')
    return b.getvalue()


def test_only_picture_formats_are_opened():
    """334: Pillow tried every decoder it has on bytes from outside, EPS
    (which hands them to Ghostscript) included."""
    import io
    from PIL import Image
    from core import images, image_describe
    safe = images.safe_formats()
    assert {'PNG', 'JPEG', 'WEBP', 'GIF'} <= set(safe)
    assert not set(safe) & {'EPS', 'WMF', 'PSD', 'PDF', 'FITS', 'HDF5', 'GRIB', 'BUFR'}
    Image.init()
    assert all(f in Image.OPEN for f in safe)                 # a name Pillow lacks would raise KeyError on every open
    assert images._open(_png()).size == (4, 4)
    eps = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n%%EndComments\nshowpage\n%%EOF\n"
    with pytest.raises(images.ImageError):
        images._open(eps)
    with pytest.raises(Exception):
        image_describe.prepare(eps)
    data, media = image_describe.prepare(_png())
    assert media == 'image/png' and data == _png()
    xbm = b"#define im_width 8\n#define im_height 1\nstatic char im_bits[] = { 0xff };\n"
    with pytest.raises(images.ImageError):                   # a real Pillow format that is not on the list
        images._open(xbm)
    import inspect
    from core import vibes
    assert inspect.getsource(vibes).count('formats=safe_formats()') == 2


# ── a signed plugin and its cached bytecode ──────────────────────────────────

def test_a_stubborn_pycache_gets_a_second_try(tmp_path, monkeypatch):
    """L115: one cache that failed to delete on the first attempt refused the
    whole signed plugin. What is still there after two tries is still refused."""
    from core import plugin_verify, fs_utils
    plug = tmp_path / 'plug'
    cache = plug / 'tools' / '__pycache__'
    cache.mkdir(parents=True)
    (cache / 'x.cpython-311.pyc').write_bytes(b'\x00')
    real, calls = fs_utils.rmtree_robust, []

    def flaky(path):
        calls.append(path)
        if len(calls) == 1:
            raise PermissionError('held by a scanner for a moment')
        real(path)
    monkeypatch.setattr(fs_utils, 'rmtree_robust', flaky)
    assert plugin_verify._drop_bytecode(plug) == '' and len(calls) == 2 and not cache.exists()
    cache.mkdir()
    calls.clear()
    monkeypatch.setattr(fs_utils, 'rmtree_robust', lambda path: calls.append(path))    # it never goes
    assert plugin_verify._drop_bytecode(plug) == 'tools/__pycache__' and len(calls) == 2


# ── downloads, the embedder, devices ─────────────────────────────────────────

def test_the_download_reader_takes_only_the_workers_own_messages():
    """439: a stray `1` on the pipe is valid JSON; `'host' in 1` raised out of the fetch."""
    import queue
    import types
    from core import hf_fetch
    inbox = queue.Queue()
    proc = types.SimpleNamespace(stdout=['{"host": "hf.co"}\n', '1\n', 'not json\n', '"text"\n', '[1, 2]\n', '{"n": 5}\n'])
    hf_fetch._pump(proc, inbox)
    got = []
    while not inbox.empty():
        got.append(inbox.get())
    assert got == [{"host": "hf.co"}, {"n": 5}, None]


def test_a_file_held_for_a_moment_is_not_a_fatal_download_error():
    """439: on Windows a scanner or a sync client holds a file for an instant
    (winerror 32, 33). A second try works; a real "access denied" stays fatal."""
    from core.hf_fetch_worker import _held_for_a_moment

    class Held(PermissionError):
        def __init__(self, code):
            super().__init__(13, 'in use')
            self.winerror = code
    assert _held_for_a_moment(Held(32)) and _held_for_a_moment(Held(33))
    assert not _held_for_a_moment(Held(5)) and not _held_for_a_moment(PermissionError('denied'))
    wrapped = RuntimeError('download failed')
    wrapped.__cause__ = Held(32)
    assert _held_for_a_moment(wrapped)


def test_the_embedder_loads_once_and_a_second_caller_does_not_wait():
    """457: two first callers both loaded: two downloads, one row."""
    import threading
    from core.embeddings import LocalEmbedder
    e = LocalEmbedder()
    e._load_lock = threading.Lock()    # its own: the class's one is shared with any embedder another test left loading
    started, release, calls = threading.Event(), threading.Event(), []

    def slow_load():
        calls.append(1)
        started.set()
        release.wait(2)
        e.session = object()
    e._load_once = slow_load
    first = threading.Thread(target=e._load)
    first.start()
    assert started.wait(2)
    t0 = time.monotonic()
    e._load()                                                  # the second caller, while the first is loading
    assert time.monotonic() - t0 < 0.5 and e.session is None   # it did not wait, and found no session yet
    release.set()
    first.join(2)
    assert calls == [1] and e.session is not None
    e._load()                                                  # loaded: nothing more to do
    assert calls == [1]


def test_no_device_may_be_named_like_a_route():
    """519: a device with the id `face-feed` shadowed GET /api/devices/face-feed."""
    from core.devices import engine
    assert 'face-feed' in engine.RESERVED
    assert {'found', 'firmware', 'provision', 'here', 'flash'} <= set(engine.RESERVED)


# ── pages ────────────────────────────────────────────────────────────────────

def test_the_account_editors_result_box_is_text():
    """L58: a server's own words (a mail host's error, a site's refusal) were
    written as HTML. The two plugins that escaped first no longer do, or their
    entities would show as typed."""
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    am = (root / 'interfaces/web/static/shared/account-manager.js').read_text(encoding='utf-8')
    box = am[am.index('function _showResult('):am.index('return {', am.index('function _showResult('))]
    assert 'innerHTML' not in box and 'div.textContent = ' in box and 'more.textContent = ' in box
    import re
    for plugin in ('email', 'bitcoin', 'github', 'wordpress', 'twilio-voice', 'social'):
        src = (root / 'core/plugins' / plugin / 'web/index.js').read_text(encoding='utf-8')
        assert not re.search(r'showResult\([^)]*\besc\(', src), plugin
        assert not re.search(r'showResult\([^)]*<[a-z]', src), f"{plugin} hands markup to a box that now writes text"


# ── the tools_filter seam ────────────────────────────────────────────────────

@pytest.fixture
def rig(tmp_path, monkeypatch):
    import turn_rig
    r = turn_rig.Rig(tmp_path, monkeypatch)
    yield r
    r.close()


def _tools_sent_with(rig, monkeypatch, handler):
    from core.chat import chat_streaming
    real_fire = chat_streaming.hook_runner.fire

    def fire(name, event, *a, **kw):
        if name == 'tools_filter':
            handler(event)
            return event
        return real_fire(name, event, *a, **kw)
    monkeypatch.setattr(chat_streaming.hook_runner, 'fire', fire)
    rig.open('open')
    rig.web('hello')
    return rig.take()[0]['tools']


def test_a_filter_that_forgot_to_hand_the_list_back_does_not_take_every_tool(rig, monkeypatch):
    """527a: `event.tools = None` removed every tool for the turn (`None or []`)."""
    rig.open('open')
    rig.web('first')
    normal = rig.take()[0]['tools']
    assert normal                                               # this chat has tools
    assert _tools_sent_with(rig, monkeypatch, lambda ev: setattr(ev, 'tools', None)) == normal


def test_a_filter_may_still_take_tools_away(rig, monkeypatch):
    rig.open('open')
    rig.web('first')
    normal = rig.take()[0]['tools']
    kept = _tools_sent_with(rig, monkeypatch, lambda ev: setattr(ev, 'tools', ev.tools[:1]))
    assert kept == normal[:1]
    monkeypatch.undo()
