import sys
import os
import io
import tempfile
import time
import threading
import logging
import config
import re
import gc
import numpy as np
from core.audio.backend import sd
import soundfile as sf
from core.event_bus import publish, Events
from core import acting
from core.voice_privacy import is_private as _is_private

logger = logging.getLogger(__name__)


def get_temp_dir():
    """Get optimal temp directory. Prefers /dev/shm (Linux RAM disk) for speed."""
    if sys.platform == 'linux':
        shm = '/dev/shm'
        if os.path.exists(shm) and os.access(shm, os.W_OK):
            return shm
    return tempfile.gettempdir()


# render() reasons that mean "quiet on purpose", not a failure. The browser's
# whole-blob route turns these into 204 (nothing to play); the rest are 503.
NOTHING_TO_SAY = "There was nothing to say after cleanup."
CANCELLED_BY_PLUGIN = "Speech was cancelled by a plugin."
NOT_PLAYED_HERE = "Speech is not played on this computer (Settings > Voice > Play speech here is off)."
QUIET_REASONS = frozenset({NOTHING_TO_SAY, CANCELLED_BY_PLUGIN, NOT_PLAYED_HERE})


def local_playback_on() -> bool:
    """Settings > Voice > Play speech here. Off = speech is still made for
    plugins and devices (every TTS hook fires); nothing plays on this
    computer or in its browser. Satellites, phones and bots are elsewhere."""
    return bool(getattr(config, 'TTS_LOCAL_PLAYBACK', True))


class TTSClient:
    """TTS orchestrator — text processing, playback, hooks. Delegates audio generation to a provider."""

    def __init__(self, provider=None):
        """Initialize TTS client with an audio generation provider."""
        # No voice is kept here (v3 rung 4-6d). Speech is in the voice of the
        # chat it belongs to (_own); with no chat, the house voice (house()).
        # One call's own voice (speak_sync voice=): a task speaks as itself
        # without retuning the client every other lane reads (hunt 21).
        self._call = threading.local()
        self.temp_dir = get_temp_dir()

        # Provider handles audio generation (Kokoro, ElevenLabs, etc.)
        if provider is None:
            from core.tts.providers.kokoro import KokoroTTSProvider
            provider = KokoroTTSProvider()
        self._provider = provider
        
        self.lock = threading.Lock()
        self.should_stop = threading.Event()
        self._is_playing = False
        self._generation = 0  # epoch counter — prevents stale threads from playing
        self._playing_gen = None  # the generation that set _is_playing (only it may clear it)
        
        # Audio output device setup
        self.output_device = None
        self.output_device_name = None
        self.output_rate = None
        self.audio_available = False
        self._init_output_device()
        
        logger.info(f"TTS client initialized: {self._provider.__class__.__name__}")
        logger.info(f"Temp directory: {self.temp_dir}")
        
        if self.audio_available:
            logger.info(f"Audio playback: device={self.output_device}, rate={self.output_rate}Hz")
        else:
            logger.warning("Audio playback unavailable - TTS will be silent")
    
    _REPROBE_S = 30

    def _audio_ready(self):
        """Whether there is an output to play on, looking again at most every
        30 s while there isn't: a speaker lost at boot (Sapphire up before
        PipeWire) or mid-play (a Bluetooth or HDMI sink dropping) left her
        voice off until a restart (hunt 21)."""
        if self.audio_available:
            return True
        now = time.monotonic()
        if now - getattr(self, '_last_probe', 0.0) >= self._REPROBE_S:
            self._last_probe = now
            self._init_output_device()
            if self.audio_available:
                logger.info(f"[TTS] output device found again: {getattr(self, 'output_device_name', '?')}")
        return self.audio_available

    def _init_output_device(self):
        """Find a working output device via DeviceManager (respects AUDIO_OUTPUT_DEVICE setting)."""
        self.audio_available = False
        try:
            from core.audio import get_device_manager
            dm = get_device_manager()
            dev_idx, default_rate, dev_name = dm.find_output_device()
            if dev_idx is None:
                logger.error("No output devices found")
                return

            # Test sample rates on the resolved device
            dev_info = {'name': dev_name, 'default_samplerate': default_rate}
            if self._try_output_device(dev_idx, dev_info):
                self.output_device_name = dev_name
                return

            # If configured device fails, fall back to any working output
            logger.warning(f"Output device '{dev_name}' failed, trying all outputs")
            for dev in dm.get_output_devices():
                info = {'name': dev.name, 'default_samplerate': dev.default_samplerate}
                if self._try_output_device(dev.index, info):
                    self.output_device_name = dev.name
                    return

            logger.error("No compatible output device found")
        except Exception as e:
            logger.error(f"Output device init failed: {e}")

    def _try_output_device(self, device_index, dev_info):
        """Try to use an output device, testing sample rates.
        
        Returns True if device is usable.
        """
        device_name = dev_info['name']
        default_rate = int(dev_info['default_samplerate'])
        
        logger.info(f"Testing output device '{device_name}' (default_rate={default_rate})")
        
        # Common TTS output rates to test
        test_rates = [default_rate, 48000, 44100, 32000, 24000, 22050, 16000, 96000]
        # Remove duplicates while preserving order
        seen = set()
        test_rates = [r for r in test_rates if not (r in seen or seen.add(r))]
        
        for rate in test_rates:
            if self._test_output_rate(device_index, rate):
                self.output_device = device_index
                self.output_rate = rate
                self.audio_available = True
                logger.info(f"Output device '{device_name}' OK at {rate}Hz")
                return True
        
        logger.debug(f"Output device '{device_name}' failed all sample rate tests")
        return False

    def _test_output_rate(self, device_index, sample_rate):
        """Test if output device supports a given sample rate."""
        try:
            stream = sd.OutputStream(
                device=device_index,
                samplerate=sample_rate,
                channels=1,
                dtype=np.float32
            )
            stream.close()
            logger.info(f"  -> {sample_rate}Hz: OK")
            return True
        except Exception as e:
            logger.debug(f"  -> {sample_rate}Hz: FAIL ({e})")
            return False

    def _resample(self, audio_data, from_rate, to_rate):
        """Resample audio from one rate to another using linear interpolation."""
        if from_rate == to_rate:
            return audio_data
        
        ratio = to_rate / from_rate
        old_length = len(audio_data)
        new_length = int(old_length * ratio)
        
        if new_length == 0:
            return np.array([], dtype=audio_data.dtype)
        
        old_indices = np.arange(old_length)
        new_indices = np.linspace(0, old_length - 1, new_length)
        resampled = np.interp(new_indices, old_indices, audio_data.astype(np.float64))
        
        return resampled.astype(audio_data.dtype)

    def house(self):
        """{voice, speed, pitch} for speech that belongs to no chat
        (core/tts/utils.py house_voice): what a new chat would speak in."""
        from core.tts.utils import house_voice
        return house_voice(getattr(self, '_provider', None))

    # What these three names held was "the voice of the chat on screen", written
    # by the chat switch. They read the house voice now, and nothing sets them.
    @property
    def voice_name(self):
        return self.house()['voice']

    @property
    def speed(self):
        return self.house()['speed']

    @property
    def pitch_shift(self):
        return self.house()['pitch']

    def warm(self, voice_name):
        """A chat is about to speak in this voice (it was opened, or the voice
        was chosen in it): the engine may get it ready off the hot path (Piper
        fetches a voice it does not have). Nothing is set."""
        prov = getattr(self, '_provider', None)
        if not voice_name or prov is None or not hasattr(prov, "on_voice_selected"):
            return
        try:
            prov.on_voice_selected(voice_name)
        except Exception as e:
            logger.warning(f"provider on_voice_selected failed: {e}")

    def _no_voice_to_set(self, what):
        logger.warning(
            f"tts.{what}() sets nothing: the client holds no voice (v3). A chat's "
            f"voice is its saved setting (voice / speed / pitch); one line in a "
            f"voice of its own is speak(text, voice={{...}}).")
        try:
            from core import notify
            notify.retired_call(f'tts.{what}', "a chat's voice, speed and pitch are its own saved settings.")
        except Exception:
            pass
        return False

    def set_voice(self, voice_name):
        """Kept for plugins that call it. Sets nothing (see _no_voice_to_set)."""
        return self._no_voice_to_set('set_voice')

    def set_speed(self, speed):
        """Kept for plugins that call it. Sets nothing (see _no_voice_to_set)."""
        return self._no_voice_to_set('set_speed')

    def set_pitch(self, pitch):
        """Kept for plugins that call it. Sets nothing (see _no_voice_to_set)."""
        return self._no_voice_to_set('set_pitch')

    @property
    def provider(self):
        """The active TTS provider instance."""
        return self._provider

    @property
    def audio_content_type(self):
        """Content type of audio produced by the current provider."""
        return self._provider.audio_content_type

    def _process_text_for_tts(self, text):
        """Strip markdown/tags and normalize text for speech."""
        from core import think
        processed_text = think.strip(text)       # thinking out first (the one reader)

        # Remove block-level content entirely
        block_patterns = [
            r'<tools>.*?</tools>',           # Tools tags
            r'<tool_call>.*?</tool_call>',   # text-format tool calls: her input, not speech
            r'<function=.*?</function>',
            r'\b(?:https?://|www\.)\S+',      # bare web addresses (hunt 21)
            r'```[\s\S]*?```',               # Code blocks (fenced)
            r'`[^`]+`',                      # Inline code
            r'!\[.*?\]\(.*?\)',              # Image markdown ![alt](url)
            r'\|.*?\|(?:\n\|.*?\|)*',        # Markdown tables
            # Avatar display token BEFORE the HTML catch-all: `<[^>]+>` ate
            # `<<avatar: wave 2s>` and left a stray `>` that got SPOKEN on
            # every blob-lane speak (streaming.py had this order since
            # 2026-05-28; this cleaner never got it — broadsword M-C5).
            r'<<avatar:\s*[a-zA-Z0-9_]+(?:\s+(?:once|loop|\d+(?:\.\d+)?s))?>>',
            # HTML tags: a real tag opens with a letter (or / or !) and holds
            # no second '<'. The old `<[^>]+>` under DOTALL ate everything
            # from a stray '<' ("x < y") to the next '>' anywhere after it.
            r'</?[a-zA-Z!][^<>]*>',
        ]
        for pattern in block_patterns:
            processed_text = re.sub(pattern, ' ', processed_text, flags=re.DOTALL)

        # Transform markdown to speech-friendly punctuation
        processed_text = re.sub(r'\*\*([^*]+)\*\*', r'. \1. ', processed_text)
        processed_text = re.sub(r'__([^_]+)__', r'. \1. ', processed_text)
        if getattr(self._provider, "stage_cues", False):
            # a voice that acts: her directions reach it as bracket cues (see BaseTTSProvider.stage_cues)
            processed_text = re.sub(r'(?<!\w)\*([^*]+)\*(?!\w)', lambda m: f'[{m.group(1).strip()}]', processed_text)
            processed_text = re.sub(r'\(([^()]{1,200})\)', lambda m: f'[{m.group(1).strip()}]', processed_text)
        else:
            processed_text = re.sub(r'(?<!\w)\*([^*]+)\*(?!\w)', r', \1, ', processed_text)
        processed_text = re.sub(r'(?<!\w)_([^_]+)_(?!\w)', r', \1, ', processed_text)
        processed_text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', processed_text)
        processed_text = re.sub(r'^#+\s*(.+)$', r'\1.', processed_text, flags=re.MULTILINE)
        processed_text = re.sub(r'^[\-\*]\s+(.+)$', r'\1.', processed_text, flags=re.MULTILINE)
        processed_text = re.sub(r'^\d+[\.\)]\s+(.+)$', r'\1.', processed_text, flags=re.MULTILINE)
        processed_text = re.sub(r'[*_#]', '', processed_text)
        processed_text = re.sub(r'\n{2,}', '. ', processed_text)
        processed_text = re.sub(r'\n', '. ', processed_text)

        # An ellipsis is a pause. (This used to also delete the words Copy,
        # Copied!, Failed and Loading... wherever they stood - leftovers from
        # scraping the chat page - so "Failed to back up" was read "to back up".)
        processed_text = processed_text.replace('...', '. ')

        processed_text = re.sub(r'[.!?,]+\s*[.!?,]+', '. ', processed_text)
        processed_text = re.sub(r'\s+', ' ', processed_text).strip()
        return processed_text

    def speak(self, text, chat_settings=None, voice=None):
        """Send text to TTS server and play audio (non-blocking).

        chat_settings: the settings of the chat that PRODUCED the text. Pass
        it from any lane that speaks after its stream ended (cadence, the
        continuity executor) — by then the stream-brain override is gone and
        the self-gate below would read the operator's ACTIVE chat instead
        (broadsword H3: a private game session's reply reached a cloud TTS
        provider because the operator sat on a public chat). None = resolve
        the effective chat (mid-stream callers).
        The words are spoken in that chat's voice (_own).
        voice: {voice, speed, pitch} for this line only; a field it leaves
        out is the chat's."""
        # Voice privacy gate (vault v1.1): private chat + cloud TTS = the
        # response text leaves the machine as a synthesis request.
        from core.voice_privacy import tts_gate_reason
        _gate = tts_gate_reason(chat_settings)
        if _gate:
            logger.info(f"[TTS] {_gate} — speech skipped")
            return False

        if not self._audio_ready():
            logger.warning("Audio playback unavailable - skipping TTS")
            return False

        processed_text = self._process_text_for_tts(text)
        if not processed_text or len(processed_text) < 3:
            logger.warning(f"[TTS] speak: too short after processing ({len(processed_text) if processed_text else 0} chars), skipping")
            return False

        # pre_tts hook — plugins can alter or cancel TTS
        from core.hooks import hook_runner, HookEvent
        if hook_runner.has_handlers("pre_tts"):
            tts_event = HookEvent(tts_text=processed_text, config=config,
                                  metadata={'tts_client': self},
                                  chat_private=_is_private(chat_settings))     # the chat these words belong to, not the open one
            hook_runner.fire("pre_tts", tts_event)
            if tts_event.skip_tts:
                return False
            processed_text = tts_event.tts_text

        # After pre_tts on purpose: text consumers (an avatar plugin) still
        # hear what she would have said here.
        if not local_playback_on():
            logger.info("[TTS] speak: Play speech here is off - not played")
            return False

        self.stop()
        self._generation += 1
        gen = self._generation
        self.should_stop.clear()

        # Route to streaming variant when the provider supports it AND
        # TTS_STREAMING_ENABLED is on (the default since 2026-10-17). Falls back to
        # the existing blob path transparently otherwise. 2026-05-17.
        target = self._select_play_target()
        target = self._voiced(target, self._own(chat_settings, voice), _is_private(chat_settings))
        acting.spawn(
            target=target,
            args=(processed_text, gen),
            daemon=True
        ).start()

        return True

    def _own(self, chat_settings, given=None):
        """{voice, speed, pitch} for ONE call, all three: what the caller
        gave, else the voice of the chat the words belong to (chat_settings;
        with none given, the chat of the turn this is called in, the open
        chat's own turn included), else the house voice (no chat at all, or a
        chat that sets no such field). Nothing is read from the chat on
        screen unless the words are its own."""
        from core.tts.utils import voice_of, turn_settings
        if chat_settings is None:
            chat_settings = turn_settings()
        own = voice_of(chat_settings, getattr(self, '_provider', None))
        for field, value in (given or {}).items():
            if field in own and value not in (None, ''):
                own[field] = value
        if any(value is None for value in own.values()):
            house = self.house()
            own = {field: house[field] if value is None else value for field, value in own.items()}
        return own

    def _voiced(self, play, own, private=None):
        """play, run with this call's own voice on whichever thread runs it
        (_cur reads it there), and with whether its words are a private chat's
        (post_tts reads that there: the play thread has no chat of its own)."""
        def run(*args):
            self._call.voice, self._call.private = own, private
            mine = self._private_play_begins(private)
            try:
                return play(*args)
            finally:
                self._call.voice = self._call.private = None
                self._private_play_ends(mine)
        return run

    def _private_play_begins(self, private):
        """Mark that a private chat's words are playing here. A mark of its
        own for each play, taken off only by the play that put it on: one
        shared True/False was cleared by a play that had been stopped and was
        still unwinding, while the private reply that replaced it played on,
        and the lock found nothing to stop (the P4 re-check). Anything but a
        known ordinary chat counts as private."""
        if private is False:
            return None
        mine = object()
        self._private_play = mine
        return mine

    def _private_play_ends(self, mine):
        if mine is not None and getattr(self, '_private_play', None) is mine:
            self._private_play = None

    def stop_if_private(self) -> bool:
        """Stop what is playing here when it is a private chat's words. For
        the vault's lock: a reply spoken after its turn ended (the wake word's
        answer plays as one piece) held no lease, and went on playing on the
        house speakers after the lock (Blue hunt). An ordinary chat's speech
        is left alone. True when something was stopped."""
        if getattr(self, '_private_play', None) is None:
            return False
        self._private_play = None
        self.stop()
        return True

    def _select_play_target(self):
        """Pick streaming vs blob playback path. Streaming only when the
        provider declares supports_streaming AND the setting is enabled AND
        the provider self-reports available. Without the is_available check
        a dead Kokoro subprocess accepted a 200 OK queue, returned no audio,
        no error toast — user thinks Sapphire is mute. 2026-05-20."""
        if not getattr(config, 'TTS_STREAMING_ENABLED', True):
            return self._generate_and_play_audio
        if not getattr(self._provider, 'supports_streaming', False):
            return self._generate_and_play_audio
        # is_available() can be expensive (subprocess probe) — only call
        # when the streaming path would otherwise be selected. Fallback to
        # blob path is graceful: blob fetch will surface its own errors
        # cleanly via _fetch_audio's logging.
        try:
            if not self._provider.is_available():
                logger.warning(
                    "TTS streaming requested but provider is_available()=False; "
                    "falling back to blob path"
                )
                return self._generate_and_play_audio
        except Exception as e:
            logger.warning(f"provider is_available() raised: {e!r}; falling back to blob path")
            return self._generate_and_play_audio
        return self._generate_and_play_audio_stream

    def _cur(self, field):
        """This call's voice/speed/pitch (_own, put on the playing thread by
        speak and speak_sync); the house voice for a play with none."""
        v = (getattr(getattr(self, '_call', None), 'voice', None) or {}).get(field)
        if v is not None and v != '':
            return v
        return self.house()[field]

    def speak_sync(self, text, chat_settings=None, voice=None):
        """Send text to TTS server, play audio, and block until playback finishes.
        chat_settings: see speak() — the producing chat's settings for the gate.
        voice: {voice, speed, pitch} for this call only (a task's own), played
        on this thread. A field it leaves out is the producing chat's (_own)."""
        from core.voice_privacy import tts_gate_reason
        _gate = tts_gate_reason(chat_settings)
        if _gate:
            logger.info(f"[TTS] {_gate} — speech skipped")
            return False

        if not self._audio_ready():
            logger.warning("Audio playback unavailable - skipping TTS")
            return False

        processed_text = self._process_text_for_tts(text)
        if not processed_text or len(processed_text) < 3:
            logger.warning(f"[TTS] speak_sync: too short after processing ({len(processed_text) if processed_text else 0} chars), skipping")
            return False

        # pre_tts hook — plugins can alter or cancel TTS
        from core.hooks import hook_runner, HookEvent
        if hook_runner.has_handlers("pre_tts"):
            tts_event = HookEvent(tts_text=processed_text, config=config,
                                  metadata={'tts_client': self},
                                  chat_private=_is_private(chat_settings))     # the chat these words belong to, not the open one
            hook_runner.fire("pre_tts", tts_event)
            if tts_event.skip_tts:
                return False
            processed_text = tts_event.tts_text

        if not local_playback_on():
            logger.info("[TTS] speak_sync: Play speech here is off - not played")
            return False

        logger.debug(f"[TTS] speak_sync: {len(text)} chars raw -> {len(processed_text)} chars processed")
        self.stop()
        self.should_stop.clear()

        # Run synchronously on calling thread — no daemon, no race.
        # Same streaming-vs-blob dispatch as speak().
        target = self._select_play_target()
        self._call.voice, self._call.private = self._own(chat_settings, voice), _is_private(chat_settings)
        mine = self._private_play_begins(self._call.private)
        try:
            target(processed_text)
        finally:
            self._call.voice = self._call.private = None
            self._private_play_ends(mine)
        return True
        
    def _apply_pitch_shift(self, audio_data, samplerate, pitch=None):
        """Apply pitch shifting to audio data in memory"""
        pitch = pitch if pitch is not None else self.pitch_shift
        if pitch == 1.0:
            return audio_data, samplerate

        try:
            # Convert to mono if stereo for pitch processing
            if len(audio_data.shape) > 1:
                mono_data = audio_data.mean(axis=1)
            else:
                mono_data = audio_data

            # Resample to shift pitch
            original_length = len(mono_data)
            new_length = int(original_length / pitch)
            indices = np.linspace(0, original_length - 1, new_length)
            shifted_data = np.interp(indices, np.arange(original_length), mono_data)
            
            return shifted_data.astype(audio_data.dtype), samplerate
            
        except Exception as e:
            logger.error(f"Error applying pitch shift: {e}")
            return audio_data, samplerate

    def _fetch_audio(self, text):
        """Fetch audio from provider. Returns (audio_data, samplerate) or (None, None)."""
        temp_path = None
        try:
            kw = {"pitch": self._cur('pitch')} if getattr(self._provider, "supports_pitch", False) else {}
            audio_bytes = self._provider.generate(text, self._cur('voice'), self._cur('speed'), **kw)
            if not audio_bytes:
                return None, None

            # Save to temp file for soundfile to read
            ext_map = {'audio/mp3': '.mp3', 'audio/mpeg': '.mp3', 'audio/wav': '.wav', 'audio/ogg': '.ogg'}
            ext = ext_map.get(self._provider.audio_content_type, '.ogg')
            fd, temp_path = tempfile.mkstemp(suffix=ext, dir=self.temp_dir)
            os.close(fd)

            with open(temp_path, 'wb') as f:
                f.write(audio_bytes)

            if self.should_stop.is_set():
                return None, None

            # Load audio data
            audio_data, samplerate = sf.read(temp_path)

            # Legacy client-side pitch — ONLY for providers that can't shift at
            # synthesis time; supports_pitch providers already applied it
            # server-side (double-shift guard, 2026-08-08).
            if self._cur('pitch') != 1.0 and not getattr(self._provider, "supports_pitch", False):
                audio_data, samplerate = self._apply_pitch_shift(audio_data, samplerate, self._cur('pitch'))

            return audio_data, samplerate

        except Exception as e:
            logger.error(f"Error fetching audio: {e}")
            return None, None
        finally:
            if temp_path and os.path.exists(temp_path):
                for _attempt in range(3):
                    try:
                        os.unlink(temp_path)
                        break
                    except PermissionError:
                        time.sleep(0.1)
                    except Exception:
                        break
        
    def _generate_and_play_audio(self, text, gen=None):
        """Generate audio from server and play it using sounddevice OutputStream"""
        if not self._audio_ready():
            return

        def _stale():
            return gen is not None and gen != self._generation

        try:
            # Mark busy BEFORE fetch so wait() blocks across the whole
            # generate-and-play span. Pre-fix, _is_playing only became True
            # after fetch returned non-None — if fetch failed (Kokoro down,
            # 5xx, etc), _is_playing stayed False and any concurrent wait()
            # returned instantly. Wakeword's finally then re-opened the
            # InputStream while OutputStream might still be tearing down →
            # PortAudio device contention → 10 strikes → wakeword silently
            # dies. Chaos scout 2026-05-07 #2. The finally below clears
            # _is_playing on every exit path, including early-return.
            with self.lock:
                if self.should_stop.is_set() or _stale():
                    return
                self._is_playing = True
                self._playing_gen = gen

            audio_data, samplerate = self._fetch_audio(text)
            if _stale():
                logger.debug(f"[TTS] Stale generation {gen} (current {self._generation}), discarding")
                return
            if audio_data is None or self.should_stop.is_set():
                if audio_data is None and not self.should_stop.is_set():
                    logger.warning("[TTS] speak_sync: provider returned no audio (check provider logs)")
                else:
                    logger.debug(f"[TTS] Fetch stopped={self.should_stop.is_set()}")
                return

            # _is_playing was already set True before fetch. TTS_PLAYING fires
            # here so the UI signals real playback start, not the fetch span.
            with self.lock:
                if self.should_stop.is_set() or _stale():
                    return
                publish(Events.TTS_PLAYING, {"surface": "local"}, owner=acting.EVERYONE)

            # Convert stereo to mono if needed
            if len(audio_data.shape) > 1:
                audio_data = audio_data.mean(axis=1)

            # Resample to output device rate if different
            if samplerate != self.output_rate:
                logger.debug(f"Resampling audio from {samplerate}Hz to {self.output_rate}Hz")
                audio_data = self._resample(audio_data, samplerate, self.output_rate)
                samplerate = self.output_rate

            # Ensure float32 for sounddevice
            audio_data = audio_data.astype(np.float32)
            duration = len(audio_data) / samplerate
            logger.debug(f"[TTS] Playing {duration:.1f}s audio ({len(audio_data)} samples @ {samplerate}Hz) on device {self.output_device}")

            # Use OutputStream directly — avoids sd.play() global state
            # that can be stomped by other sd.play()/sd.stop() calls
            chunk_dur = 0.1  # 100ms chunks for interruptibility
            chunk_size = int(samplerate * chunk_dur)
            chunks_written = 0
            stopped_early = False

            def _play_stream():
                nonlocal chunks_written, stopped_early
                with sd.OutputStream(samplerate=samplerate, device=self.output_device,
                                     channels=1, dtype='float32') as stream:
                    for i in range(0, len(audio_data), chunk_size):
                        if self.should_stop.is_set() or _stale():
                            stopped_early = True
                            break
                        chunk = audio_data[i:i + chunk_size].reshape(-1, 1)
                        stream.write(chunk)
                        chunks_written += 1

            try:
                _play_stream()
            except sd.PortAudioError as pa_err:
                logger.warning(f"[TTS] Output device {self.output_device} failed: {pa_err} — re-probing")
                self._init_output_device()
                if self.audio_available:
                    if samplerate != self.output_rate:
                        audio_data = self._resample(audio_data, samplerate, self.output_rate)
                        samplerate = self.output_rate
                        chunk_size = int(samplerate * chunk_dur)
                    _play_stream()
                else:
                    raise

            if stopped_early:
                logger.info(f"[TTS] Stopped early at {chunks_written * chunk_dur:.1f}s / {duration:.1f}s")
            else:
                logger.debug(f"[TTS] Playback complete: {duration:.1f}s")

            # post_tts hook — plugins can react to completed/stopped playback
            from core.hooks import hook_runner, HookEvent
            if hook_runner.has_handlers("post_tts"):
                hook_runner.fire("post_tts", HookEvent(
                    tts_text=text, config=config,
                    metadata={"duration": duration, "stopped_early": stopped_early},
                    chat_private=getattr(self._call, 'private', None)
                ))

        except Exception as e:
            logger.error(f"Error in TTS playback: {e}", exc_info=True)
        finally:
            with self.lock:
                # Only the thread that owns the flag clears it. A stale thread
                # (an older utterance, unwinding late) used to clear it under
                # the one now speaking: wait() returned early and the mic
                # reopened onto her own voice.
                mine = self._playing_gen == gen
                was_playing = mine and self._is_playing
                if mine:
                    self._is_playing = False
            if was_playing:
                publish(Events.TTS_STOPPED, {"surface": "local"}, owner=acting.EVERYONE)
            gc.collect()

    def _generate_and_play_audio_stream(self, text, gen=None):
        """Streaming variant — pulls bytes from `provider.generate_stream()`,
        decodes each chunk as an independent OGG, plays in order through a
        single long-lived OutputStream. First chunk plays while later chunks
        are still being generated server-side.

        Same lifecycle as _generate_and_play_audio (lock, _is_playing,
        TTS_PLAYING/TTS_STOPPED, post_tts hook, stop responsiveness). Falls
        back transparently if the provider's generate_stream() yields just
        one blob (base-class default).
        """
        if not self._audio_ready():
            return

        def _stale():
            return gen is not None and gen != self._generation

        chunks_played = 0
        duration_total = 0.0
        stopped_early = False
        output_stream = None
        playing_started = False
        first_chunk_at = None
        t_start = time.time()

        try:
            with self.lock:
                if self.should_stop.is_set() or _stale():
                    return
                self._is_playing = True
                self._playing_gen = gen

            # Pitch parity with the blob path (_fetch_audio) and the SSE pump
            # (stream_pump._synth): supports_pitch providers shift server-side
            # via the payload. This call site was the ONE place that dropped
            # the kwarg — wake/voice blob replies spoke at pitch 1.0 while
            # browser turns honored the setting (found via Krem's 0.78 test,
            # 2026-08-17; broken since supports_pitch landed 2026-08-08).
            _provider_pitch = getattr(self._provider, "supports_pitch", False)
            kw = {"pitch": self._cur('pitch')} if _provider_pitch else {}
            chunk_iter = self._provider.generate_stream(text, self._cur('voice'), self._cur('speed'), **kw)

            for chunk_bytes in chunk_iter:
                if self.should_stop.is_set() or _stale():
                    stopped_early = True
                    break
                if not chunk_bytes:
                    continue

                try:
                    audio_data, samplerate = sf.read(io.BytesIO(chunk_bytes))
                except Exception as e:
                    logger.warning(f"[TTS-stream] decode failed: {e}")
                    continue

                if len(audio_data.shape) > 1:
                    audio_data = audio_data.mean(axis=1)
                # Legacy client-side shift for providers that can't pitch at
                # synthesis time — same double-shift guard as the blob path.
                # Before the output-rate resample: the shift works at the
                # chunk's native rate.
                if self._cur('pitch') != 1.0 and not _provider_pitch:
                    audio_data, samplerate = self._apply_pitch_shift(audio_data, samplerate, self._cur('pitch'))
                if samplerate != self.output_rate:
                    audio_data = self._resample(audio_data, samplerate, self.output_rate)
                    samplerate = self.output_rate
                audio_data = audio_data.astype(np.float32)
                duration_total += len(audio_data) / samplerate

                # Open OutputStream lazily on first decodable chunk so we
                # know the sample rate. Single stream across all chunks =
                # no gaps between sentences.
                # WASAPI on Win can refuse the first chunk's native rate
                # if the device endpoint is configured to a different rate
                # (Sound Control Panel) or in exclusive mode. Fall back to
                # the boot-validated self.output_rate and resample subsequent
                # chunks instead of silently failing the whole turn.
                # 2026-05-18 herring-table #19.
                if output_stream is None:
                    try:
                        output_stream = sd.OutputStream(
                            samplerate=samplerate, device=self.output_device,
                            channels=1, dtype='float32',
                        )
                        output_stream.start()
                    except sd.PortAudioError as pa_err:
                        logger.warning(
                            f"[TTS-stream] OutputStream open failed at {samplerate}Hz "
                            f"({pa_err}); falling back to {self.output_rate}Hz"
                        )
                        try:
                            output_stream = sd.OutputStream(
                                samplerate=self.output_rate, device=self.output_device,
                                channels=1, dtype='float32',
                            )
                            output_stream.start()
                            # Resample THIS chunk now; subsequent chunks at this
                            # samplerate will hit the same resample branch above.
                            audio_data = self._resample(audio_data, samplerate, self.output_rate)
                            samplerate = self.output_rate
                        except Exception as fallback_err:
                            logger.error(
                                f"[TTS-stream] Fallback OutputStream open also failed: "
                                f"{fallback_err}; aborting streaming playback"
                            )
                            stopped_early = True
                            break
                    with self.lock:
                        if self.should_stop.is_set() or _stale():
                            stopped_early = True
                            break
                        publish(Events.TTS_PLAYING, {"surface": "local"}, owner=acting.EVERYONE)
                        playing_started = True
                    first_chunk_at = time.time() - t_start
                    logger.debug(f"[TTS-stream] first chunk playing at +{first_chunk_at*1000:.0f}ms")

                # 100ms slices for interruptibility — matches the non-stream path
                slice_size = int(samplerate * 0.1)
                for i in range(0, len(audio_data), slice_size):
                    if self.should_stop.is_set() or _stale():
                        stopped_early = True
                        break
                    slice_audio = audio_data[i:i + slice_size].reshape(-1, 1)
                    try:
                        output_stream.write(slice_audio)
                    except sd.PortAudioError as pa_err:
                        logger.warning(f"[TTS-stream] output device error mid-stream: {pa_err}")
                        stopped_early = True
                        break

                chunks_played += 1
                if stopped_early:
                    break

            if output_stream is not None:
                try:
                    output_stream.stop()
                    output_stream.close()
                except Exception as e:
                    logger.debug(f"[TTS-stream] output close error: {e}")

            if stopped_early:
                logger.info(f"[TTS-stream] Stopped early after {chunks_played} chunks ({duration_total:.1f}s)")
            else:
                logger.debug(f"[TTS-stream] Complete: {chunks_played} chunks, {duration_total:.1f}s")

            from core.hooks import hook_runner, HookEvent
            if hook_runner.has_handlers("post_tts"):
                hook_runner.fire("post_tts", HookEvent(
                    tts_text=text, config=config,
                    chat_private=getattr(self._call, 'private', None),
                    metadata={
                        "duration": duration_total,
                        "stopped_early": stopped_early,
                        "chunks": chunks_played,
                        "first_chunk_ms": int(first_chunk_at * 1000) if first_chunk_at else None,
                        "streaming": True,
                    },
                ))
        except Exception as e:
            logger.error(f"Error in streaming TTS playback: {e}", exc_info=True)
        finally:
            with self.lock:
                mine = self._playing_gen == gen      # see _generate_and_play_audio
                was_playing = mine and self._is_playing
                if mine:
                    self._is_playing = False
            if was_playing and playing_started:
                publish(Events.TTS_STOPPED, {"surface": "local"}, owner=acting.EVERYONE)
            gc.collect()

    def stop(self):
        """Stop currently playing audio"""
        self.should_stop.set()
        was_playing = False
        with self.lock:
            if self._is_playing:
                # Playback runs on dedicated OutputStreams that poll
                # should_stop — sd.stop() couldn't reach them, it only
                # stomped OTHER components' sd.play (wake tone, test tone).
                self._is_playing = False
                was_playing = True
        if was_playing:
            publish(Events.TTS_STOPPED, {"surface": "local"}, owner=acting.EVERYONE)

    def wait(self, timeout=300):
        """Block until TTS playback finishes or timeout (seconds)."""
        import time as _time
        deadline = _time.monotonic() + timeout
        while self._is_playing and _time.monotonic() < deadline:
            _time.sleep(0.1)
        return not self._is_playing

    def render(self, text, chat_settings=None, voice=None, speed=None, pitch=None,
               plays_here=False):
        """Speech as audio bytes for a speaker other than speak()'s thread: a
        satellite, a persona at the MCP door, the browser's whole-blob
        playback. The same privacy gate, text cleanup and pre_tts hook as
        speak(), so what a device says is what these speakers would have said.

        chat_settings: the settings of the chat that PRODUCED the text; None
        resolves the effective chat (see speak()).
        voice, speed, pitch: another speaker's own (a persona at the MCP
        door), used for this render only; None is the producing chat's, and
        the house voice when that chat sets none (_own).
        plays_here: the bytes will play on this computer or in its browser,
        so Settings > Voice > Play speech here governs them (after pre_tts,
        so text consumers still hear it). False = elsewhere, never muted.
        Returns (bytes, content_type), or (None, the reason in plain words);
        a reason in QUIET_REASONS is silence on purpose, not a failure."""
        from core.voice_privacy import tts_gate_reason
        gate = tts_gate_reason(chat_settings)
        if gate:
            logger.info(f"[TTS] {gate} - not rendered")
            return None, gate
        processed = self._process_text_for_tts(text)
        if not processed or len(processed) < 3:
            return None, NOTHING_TO_SAY
        from core.hooks import hook_runner, HookEvent
        if hook_runner.has_handlers("pre_tts"):
            event = HookEvent(tts_text=processed, config=config, metadata={'tts_client': self},
                              chat_private=_is_private(chat_settings))
            hook_runner.fire("pre_tts", event)
            if event.skip_tts:
                return None, CANCELLED_BY_PLUGIN
            processed = event.tts_text
        if plays_here and not local_playback_on():
            return None, NOT_PLAYED_HERE
        own = self._own(chat_settings, {'voice': voice, 'speed': speed, 'pitch': pitch})
        audio = self.generate_audio_data(processed, voice=own.get('voice'), speed=own.get('speed'),
                                         pitch=own.get('pitch'))
        if not audio:
            return None, "The voice engine returned no audio."
        head = bytes(audio[:4])
        kind = ('audio/ogg' if head == b'OggS' else 'audio/wav' if head == b'RIFF'
                else 'audio/mpeg' if head[:3] == b'ID3' or head[:1] == b'\xff'
                else getattr(self._provider, 'audio_content_type', 'audio/ogg'))
        return audio, kind

    def generate_audio_data(self, text, voice=None, speed=None, pitch=None):
        """Generate audio and return raw bytes for file download.

        voice, speed, pitch: the caller's own; one left out is the house voice
        (this door knows no chat: render() is the one that does).
        """
        house = self.house() if (not voice or speed is None or pitch is None) else {}
        use_voice = voice or house['voice']
        use_speed = speed if speed is not None else house['speed']
        use_pitch = pitch if pitch is not None else house['pitch']
        temp_path = None
        try:
            provider_pitch = getattr(self._provider, "supports_pitch", False)
            kw = {"pitch": use_pitch} if provider_pitch else {}
            audio_bytes = self._provider.generate(text, use_voice, use_speed, **kw)
            if not audio_bytes:
                return None

            # Legacy decode → shift → re-encode — only when the provider
            # couldn't apply pitch at synthesis time (double-shift guard).
            if use_pitch != 1.0 and not provider_pitch:
                ext_map = {'audio/mp3': '.mp3', 'audio/mpeg': '.mp3', 'audio/wav': '.wav', 'audio/ogg': '.ogg'}
                ext = ext_map.get(self._provider.audio_content_type, '.ogg')
                fd, temp_path = tempfile.mkstemp(suffix=ext, dir=self.temp_dir)
                os.close(fd)

                with open(temp_path, 'wb') as f:
                    f.write(audio_bytes)

                audio_data, samplerate = sf.read(temp_path)
                audio_data, samplerate = self._apply_pitch_shift(audio_data, samplerate, pitch=use_pitch)
                # Re-encode as OGG regardless of input format (consistent output)
                sf.write(temp_path, audio_data, samplerate, format='OGG', subtype='OPUS')

                with open(temp_path, 'rb') as f:
                    return f.read()

            return audio_bytes

        except Exception as e:
            logger.error(f"Error generating audio data: {e}")
            return None
        finally:
            if temp_path and os.path.exists(temp_path):
                for _attempt in range(3):
                    try:
                        os.unlink(temp_path)
                        break
                    except PermissionError:
                        time.sleep(0.1)
                    except Exception:
                        break