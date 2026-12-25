"""Privacy seams in voice (post-2.18 stride 5).

Three things that read as "local" or "asked" and were not:
  - Kokoro is a local KIND of voice, wherever its servers are: a primary or a
    fallback on another network got a private chat's spoken words.
  - A hearing lane asks "may this chat's words be transcribed?" before it opens
    the microphone, then records for seconds to a minute. The wake word and the
    satellite's listen never asked again before handing the recording over.
  - A voice engine held beside her own was one flag for every holder.
"""
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import config
from core import voice_privacy as vp

ROOT = Path(__file__).parent.parent


class _Registry:
    def __init__(self, entry, key='kokoro'):
        self.entry, self.key = entry, key

    def get_active_key(self):
        return self.key

    def get_all(self):
        return []

    def get_entry(self, key):
        return self.entry


def _tts_gate(entry, private=True):
    return vp._gate({'private_chat': private}, lambda: _Registry(entry), 'TTS', 'the response text')


def _voice_at(*servers):
    return {'is_local': True, 'class': type('Voice', (), {'servers': staticmethod(lambda: list(servers))})}


PAIRED_FAR = 'https://voice.example.org:8443/#key=k&pin=' + 'a' * 64
PAIRED_LAN = 'https://192.168.1.40:8443/#key=k&pin=' + 'b' * 64


# --- a local kind of voice, pointed somewhere else ----------------------------------------

@pytest.mark.parametrize('servers', [
    ('http://localhost:5012',), ('http://127.0.0.1:5012', ''), ('http://192.168.1.40:5012',),
    ('http://gpu-box:5012',), ('http://voice.lan:5012',), ('http://100.101.102.103:5012',), ('localhost:5012',),
    (PAIRED_LAN,), (),
])
def test_a_voice_on_this_machine_or_its_network_speaks_for_a_private_chat(servers):
    assert _tts_gate(_voice_at(*servers)) == ''


@pytest.mark.parametrize('servers, named', [
    (('https://tts.example.com',), 'tts.example.com'),
    (('http://localhost:5012', 'http://8.8.8.8:5012'), '8.8.8.8'),              # the FALLBACK is far
    ((PAIRED_FAR,), 'voice.example.org'),
    (('http://localhost:5012', PAIRED_FAR), 'voice.example.org'),
])
def test_a_voice_pointed_off_the_network_is_refused_a_private_chat(servers, named):
    why = _tts_gate(_voice_at(*servers))
    assert 'not on this machine or its network' in why and named in why
    assert 'key=' not in why and 'pin=' not in why              # a pairing string's secret is never in the words
    assert _tts_gate(_voice_at(*servers), private=False) == ''  # an ordinary chat: nobody asked


@pytest.mark.parametrize('address', ['http://134744072:5012', 'http://0x08080808:5012', 'http://8。8。8。8:5012'])
def test_a_far_address_written_as_one_number_is_not_a_machine_on_the_lan(address):
    """8.8.8.8, three ways a socket still reads it. A host with no dot is taken
    as a machine's own name on the network: these had none."""
    from core.chat.llm_providers.openai_compat import near_host
    assert near_host(address) is False
    assert _tts_gate(_voice_at(address)) != ''
    assert near_host('http://2130706433:5012') is True          # 127.0.0.1 as one number
    assert near_host('http://gpu-box:5012') is True and near_host('http://voice.lan') is True


class _Local:
    pass


class _Cloud:
    pass


class _Both:
    """A registry with a local and a cloud provider; the setting names one."""

    def __init__(self, key):
        self.key = key
        self.entries = {'here': {'is_local': True, 'class': _Local}, 'cloud': {'is_local': False, 'class': _Cloud},
                        'none': {'is_local': True, 'class': type(None)}}

    def get_active_key(self):
        return self.key

    def get_all(self):
        return []

    def get_keys(self):
        return list(self.entries)

    def get_entry(self, key):
        return self.entries.get(key)


def test_the_provider_doing_the_work_is_judged_not_only_the_one_the_setting_names():
    """A switch swaps the live provider first and writes the setting when it is
    ready: for those seconds the setting said local while the cloud one worked."""
    def gate(key, live):
        return vp._gate({'private_chat': True}, lambda: _Both(key), 'STT', 'your voice audio', live=lambda: live)
    assert gate('here', _Local()) == ''
    assert "provider 'cloud' is not local" in gate('here', _Cloud())
    assert "provider 'cloud' is not local" in gate('none', _Cloud())       # "disabled" in the setting, a cloud one live
    assert gate('here', object()) == '' and gate('here', None) == ''       # nobody's (a test double, no system yet)
    assert "provider 'cloud' is not local" in gate('cloud', _Local())      # the setting is judged first, as ever


def test_a_voice_whose_servers_cannot_be_asked_is_refused():
    def broken():
        raise RuntimeError('settings unreadable')
    entry = {'is_local': True, 'class': type('Voice', (), {'servers': staticmethod(broken)})}
    assert 'could not verify' in _tts_gate(entry)


def test_a_voice_that_runs_in_this_process_names_no_server():
    assert _tts_gate({'is_local': True, 'class': type('InProcess', (), {})}) == ''
    assert _tts_gate({'is_local': True}) == ''


def test_kokoro_names_both_its_servers_as_they_are_set_now(monkeypatch):
    from core.tts.providers import tts_registry
    tts_registry.get_all()
    kokoro = tts_registry.get_entry('kokoro')['class']
    monkeypatch.setattr(config, 'TTS_PRIMARY_SERVER', 'http://localhost:5012', raising=False)
    monkeypatch.setattr(config, 'TTS_FALLBACK_SERVER', '  ', raising=False)
    assert kokoro.servers() == ['http://localhost:5012']
    monkeypatch.setattr(config, 'TTS_FALLBACK_SERVER', 'https://far.example.net:5012', raising=False)
    assert kokoro.servers() == ['http://localhost:5012', 'https://far.example.net:5012']
    monkeypatch.setattr(config, 'TTS_PROVIDER', 'kokoro', raising=False)
    assert 'far.example.net' in vp.tts_gate_reason({'private_chat': True})
    monkeypatch.setattr(config, 'TTS_FALLBACK_SERVER', '', raising=False)
    assert vp.tts_gate_reason({'private_chat': True}) == ''


# --- the ask before the recording is handed over ------------------------------------------

def _ears():
    heard = []
    return SimpleNamespace(whisper_client=SimpleNamespace(transcribe_file=lambda path: heard.append(path) or 'the words')), heard


def test_the_recording_is_handed_over_only_when_the_gate_says_so_now():
    system, heard = _ears()
    assert vp.transcribe_for(system, '/tmp/a.wav', lambda: '') == 'the words' and heard == ['/tmp/a.wav']
    heard.clear()
    with pytest.raises(vp.HearingRefused, match='a private chat opened meanwhile'):
        vp.transcribe_for(system, '/tmp/a.wav', lambda: 'a private chat opened meanwhile')
    assert heard == []


def test_a_gate_that_cannot_be_asked_is_a_refusal():
    system, heard = _ears()

    def broken():
        raise RuntimeError('the chat store is locked')
    with pytest.raises(vp.HearingRefused, match='could not be checked'):
        vp.transcribe_for(system, '/tmp/a.wav', broken)
    assert heard == []


def test_the_transcribers_own_failure_is_not_dressed_as_a_refusal():
    from core.stt.providers.base import STTFailed

    def fail(path):
        raise STTFailed('the model is gone')
    system = SimpleNamespace(whisper_client=SimpleNamespace(transcribe_file=fail))
    with pytest.raises(STTFailed):
        vp.transcribe_for(system, '/tmp/a.wav', lambda: '')


def test_a_satellites_recording_is_asked_about_again_when_it_comes_back(monkeypatch):
    """Her listen on a satellite: asked before it listens (up to a minute), and
    the recording that comes back is asked about again, before any plugin is
    shown the voice."""
    from core.devices import voice
    system, heard = _ears()
    monkeypatch.setattr(voice, '_system', lambda: system)
    shown = []
    monkeypatch.setattr('core.stt.utterance.heard', lambda *a, **k: shown.append(k.get('lane')))
    answers = ['a private chat is open now']
    monkeypatch.setattr(voice, 'stt_refusal', lambda settings=None: answers[0])
    assert voice.transcribe(b'RIFF....') == ('', 'Not transcribed: a private chat is open now')
    assert heard == [] and shown == []
    answers[0] = ''
    said, problem = voice.transcribe(b'RIFF....')
    assert (said, problem) == ('the words', '') and len(heard) == 1 and shown == ['device']


def test_a_gate_that_turns_between_the_plugins_and_the_transcriber_still_stops_it(monkeypatch):
    from core.devices import voice
    system, heard = _ears()
    monkeypatch.setattr(voice, '_system', lambda: system)
    monkeypatch.setattr('core.stt.utterance.heard', lambda *a, **k: None)
    asked = []

    def gate():
        asked.append(1)
        return '' if len(asked) == 1 else 'the chat turned private'
    assert voice.transcribe(b'RIFF....', gate=gate) == ('', 'Not transcribed: the chat turned private')
    assert heard == [] and len(asked) == 2


def test_the_wake_word_asks_again_before_it_hands_the_recording_over():
    """Source order: the chat-moved check and the gated call both sit between
    the recording and the transcriber, ahead of the stt_audio hook."""
    src = (ROOT / 'core/wakeword/wake_detector.py').read_text(encoding='utf-8')
    recorded = src.index('audio_file = self.system.whisper_recorder.record_audio()')
    moved = src.index('if voice_moved(self.system, started_in):', recorded)
    plugins = src.index("utterance = heard(audio_file, chat=_landing, lane='wake')")
    handed = src.index('text = transcribe_for(self.system, audio_file, _hearing_gate)')
    assert recorded < moved < plugins < handed
    assert 'except HearingRefused' in src[handed:handed + 400]
    assert 'whisper_client.transcribe_file' not in src


# Every place core hands a recording to the transcriber. A lane is here either
# because it goes through voice_privacy.transcribe_for, or with the reason it
# may call the transcriber itself. A NEW lane fails this test until it is
# listed: decide then which of the two it is.
GATED = 'core/voice_privacy.py'
DIRECT = {
    'core/conversation/driver.py': "its only call follows the turn's own gate, a few lines above, with nothing recorded between",
    'core/setup_easy.py': "the setup test's take: gated two lines above its call, the audio already in hand",
    'core/stt/listen.py': "her own listen tool: it has the second ask written out beside its call (the unfiltered read)",
}
THROUGH_THE_GATE = {'core/wakeword/wake_detector.py', 'core/devices/voice.py', 'core/routes/tts.py'}


def test_every_hearing_lane_is_gated_or_says_why_not():
    hands_over = re.compile(r'\btranscribe_(file|segments|audio)\b|_transcribe_impl\b')     # called, passed on, or fetched by name
    found = set()
    for path in (ROOT / 'core').rglob('*.py'):
        rel = path.relative_to(ROOT).as_posix()
        if '/plugins/' in rel or rel.startswith(('core/stt/providers/', 'core/stt/stt_')) or rel == 'core/stt/utils.py':
            continue                    # a plugin's own lane (its audio came over its own network), and the transcribers
        code = '\n'.join(line.split('#', 1)[0] for line in path.read_text(encoding='utf-8').splitlines())
        if hands_over.search(code):                 # (comments name the call too: only code counts)
            found.add(rel)
    assert found == {GATED} | set(DIRECT), f"a hearing lane nobody has judged: {sorted(found - {GATED} - set(DIRECT))}"
    for rel in THROUGH_THE_GATE:
        assert re.search(r'import .*\btranscribe_for\b', (ROOT / rel).read_text(encoding='utf-8')), rel


# --- a voice engine held beside her own ----------------------------------------------------

@pytest.fixture
def holds(monkeypatch):
    from sapphire import VoiceChatSystem
    from core.plugin_loader import plugin_loader
    s = VoiceChatSystem.__new__(VoiceChatSystem)
    s._voices_held, s._voice_holds = {}, threading.RLock()
    s._kokoro_gen, s._kokoro_lock, s._kokoro_server = 0, threading.Lock(), threading.RLock()
    s.tts, s.tts_server_manager = SimpleNamespace(_provider=object()), None
    log = []
    monkeypatch.setattr(s, '_start_kokoro_server', lambda base: log.append('start'))
    monkeypatch.setattr(VoiceChatSystem, '_stop_kokoro_server',
                        lambda self: None if 'kokoro' in self._voices_held else log.append('stop'))
    monkeypatch.setattr(plugin_loader, 'hold_voice', lambda key, on=True: log.append((key, on)))
    return s, log


def test_one_holder_letting_go_does_not_take_the_engine_from_another(holds):
    s, log = holds
    s.hold_voice('kokoro', holder='videomaker')
    s.hold_voice('kokoro', holder='audiobook')
    log.clear()
    s.hold_voice('kokoro', False, holder='videomaker')
    assert log == ['start', ('kokoro', True)]           # still held: nothing stops
    s.hold_voice('kokoro', False, holder='audiobook')
    assert log[-2:] == ['stop', ('kokoro', False)] and s._voices_held == {}


def test_a_hold_with_no_name_is_one_holder_as_it_always_was(holds):
    s, log = holds
    s.hold_voice('audio8')
    s.hold_voice('audio8')
    s.hold_voice('audio8', False)
    assert s._voices_held == {} and log[-1] == ('audio8', False)


def test_a_plugin_that_is_switched_off_lets_go_of_what_it_held(holds):
    s, log = holds
    s.hold_voice('kokoro', holder='videomaker')
    s.hold_voice('audio8', holder='videomaker')
    s.hold_voice('audio8', holder='audiobook')
    s.release_voices('videomaker')
    assert s._voices_held == {'audio8': {'audiobook'}}
    assert 'stop' in log and ('audio8', True) == log[-1]
    s.release_voices('')                                # nobody: never the nameless hold
    assert s._voices_held == {'audio8': {'audiobook'}}


def test_letting_go_with_the_plugin_is_for_a_plugin_that_goes_away_not_one_that_reloads():
    src = (ROOT / 'core/plugin_loader.py').read_text(encoding='utf-8')
    unload = src[src.index('def unload_plugin(self, name: str, forget: bool = False):'):]
    release = unload.index("release = getattr(get_system(), 'release_voices', None)")
    assert unload.rindex('if forget:', 0, release) > 0 and release - unload.rindex('if forget:', 0, release) < 200


def test_two_starts_of_the_kokoro_worker_at_once_make_one_worker(monkeypatch, tmp_path):
    """A hold from a plugin's thread beside a switch to Kokoro: both found no
    manager and each started one."""
    import sapphire
    from sapphire import VoiceChatSystem
    s = VoiceChatSystem.__new__(VoiceChatSystem)
    s._voices_held, s._voice_holds = {}, threading.RLock()
    s._kokoro_gen, s._kokoro_lock, s._kokoro_server = 0, threading.Lock(), threading.RLock()
    s.tts_server_manager, s.kokoro_why = None, None
    (tmp_path / 'core' / 'tts').mkdir(parents=True)
    (tmp_path / 'core' / 'tts' / 'tts_server.py').write_text('')
    made, gate = [], threading.Barrier(2, timeout=5)

    class Manager:
        def __init__(self, **kw):
            made.append(self)
            self.up = False

        def start(self):
            self.up = True

        def monitor_and_restart(self, check_interval=2):
            pass

        def is_running(self):
            return self.up

        def stop(self):
            self.up = False
    monkeypatch.setattr(sapphire, 'ProcessManager', Manager)
    monkeypatch.setattr(sapphire, 'kill_process_on_port', lambda *a, **k: False)
    monkeypatch.setattr(sapphire.time, 'sleep', lambda s_: None)
    monkeypatch.setattr('core.tts.kokoro_files.missing', lambda: [])

    def start():
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass
        s._start_kokoro_server(tmp_path)
    threads = [threading.Thread(target=start) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(made) == 1 and s.tts_server_manager is made[0]
