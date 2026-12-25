# core/voice_privacy.py — private-chat gates for the voice path (vault v1.1,
# ruling D 2026-08-09; plan tmp/vault-stt-gate-plan.md).
"""A private chat refuses cloud LLMs — but SPOKEN input rides STT before the
chat ever sees text, and responses ride TTS after. With a cloud provider on
either leg, voice leaks where typing wouldn't. These gates consult the
provider registries' existing `is_local` metadata (declared in code for core
providers, in the manifest for plugin ones).

`is_local` says what KIND of provider it is, not where it is pointed. A
provider that sends to a server the person names (Kokoro's primary and
fallback, a paired worker) also says which: a `servers()` on its class, every
address it would send to. One of them off this machine and its network refuses
a private chat like a cloud provider does (far_servers; the same `near_host`
the LLM and embedder gates ask).

Failure posture, deliberately asymmetric:
- Chat-settings resolution failing → gate OPEN (a systemic settings error
  would break far more than voice; don't mute the whole app for it).
- Provider metadata absent or unreadable in a PRIVATE chat → gate CLOSED
  (an unlabeled provider is the attack surface — treated as cloud).

No enable/disable toggle by design: allowing cloud voice in a private chat
is the exact contradiction the gate exists to stop.
"""
import logging

from core import acting

logger = logging.getLogger(__name__)


def _judge(kind, what_leaks, key, entry) -> str:
    """Why a private chat may not use this provider, or ''."""
    if entry.get('is_local', False):
        far = far_servers(entry)
        if not far:
            return ''
        return (f"Private chat — the {kind} provider '{key}' is set to a server that is not on this "
                f"machine or its network ({', '.join(far)}), so {what_leaks} would leave. Point it at "
                f"a server here in Settings, or use text.")
    return (f"Private chat — {kind} provider '{key}' is not local, so "
            f"{what_leaks} would leave this machine. Switch to a local "
            f"{kind} provider in Settings, or use text.")


def _gate(chat_settings, get_registry, kind, what_leaks, live=None) -> str:
    """`live`: a callable giving the provider INSTANCE in use right now, or
    None. The setting names the provider; a switch swaps the instance first
    and writes the setting once the new one is ready, so for those seconds
    the setting still said "local" while a cloud provider did the work. Both
    are judged; an instance the registry does not know (a test double, the
    null provider) is nobody's."""
    try:
        if not (chat_settings or {}).get('private_chat'):
            return ''
    except Exception:
        return ''   # unreadable settings — systemic, fail open
    try:
        registry = get_registry()
        key = registry.get_active_key()
        registry.get_all()   # triggers lazy core registration
        if key and key != 'none':       # (disabled: nothing of the setting's to leak)
            why = _judge(kind, what_leaks, key, registry.get_entry(key) or {})
            if why:
                return why
        instance = live() if live is not None else None
        if instance is not None:
            for other in registry.get_keys():
                entry = registry.get_entry(other) or {}
                if other not in (key, 'none') and entry.get('class') is type(instance):
                    return _judge(kind, what_leaks, other, entry)
        return ''
    except Exception as e:
        logger.warning(f"[VOICE-PRIVACY] {kind} gate could not verify provider: {e}")
        return (f"Private chat — could not verify the {kind} provider is "
                f"local; voice is disabled (fail-closed).")


def _in_use(attr):
    """The live STT client or TTS provider, or None when there is no system
    to ask (boot, a test): then the setting is all there is to judge."""
    def read():
        try:
            from core.api_fastapi import get_system
            system = get_system()
            return system.whisper_client if attr == 'stt' else getattr(system.tts, '_provider', None)
        except Exception:
            return None
    return read


def far_servers(entry) -> list:
    """The hosts this provider would send to that are NOT this machine or its
    network (LAN, Tailscale). A provider with no `servers()` runs in this
    process: none. A server setting that cannot be read is named as far: the
    caller's except turns anything raised here into a refusal too."""
    where = getattr((entry or {}).get('class'), 'servers', None)
    if not callable(where):
        return []
    from urllib.parse import urlsplit
    from core import worker_door
    from core.chat.llm_providers.openai_compat import near_host
    far = []
    for server in where() or []:
        url = str(server or '').strip()
        if not url:
            continue
        if worker_door.is_pairing(url):
            url = worker_door.parse(url)[0]         # its address: the key and the pin stay out of any words
        elif '://' not in url:
            url = 'http://' + url
        if not near_host(url):
            far.append(urlsplit(url).hostname or 'an address that could not be read')
    return far


def stt_gate_reason(chat_settings) -> str:
    """Non-empty refusal string when this chat must not transcribe through
    the current STT provider. Empty string = proceed."""
    def _reg():
        from core.stt.providers import stt_registry
        return stt_registry
    return _gate(chat_settings, _reg, 'STT', 'your voice audio', live=_in_use('stt'))


class HearingRefused(Exception):
    """A recording may not be transcribed for the chat its words are for.
    str() is why, in words for the person."""


def transcribe_for(system, path, gate):
    """THE call to the transcriber for a hearing lane: the wake word, the mic
    button, a satellite, her listen tools. `gate` is the lane's own privacy
    ask (which chat are these words for?), a callable giving '' or why not.

    It is asked HERE, the moment before the audio is handed over, whatever the
    lane asked before it opened the microphone. Seconds to a minute and a half
    pass between the two: the person finishing a sentence, her own voice
    ending first. A private chat opened meanwhile, or a cloud transcriber
    switched to, and the recording went out (the wake lane and the satellite's
    listen had only the first ask; her own listen tool had both). A check that
    cannot be made is a refusal. Raises HearingRefused; the transcriber's own
    errors (STTFailed) pass through."""
    try:
        why = gate()
    except Exception as e:
        logger.warning(f"[VOICE-PRIVACY] the check before transcribing failed: {type(e).__name__}")
        why = "the privacy of the chat these words are for could not be checked"
    if why:
        raise HearingRefused(why)
    return system.whisper_client.transcribe_file(path)


def tts_gate_reason(chat_settings=None) -> str:
    """Non-empty refusal string when this chat must not speak through the
    current TTS provider. chat_settings=None resolves the EFFECTIVE chat
    (stream-brain aware) — lets the TTS client self-gate with no caller
    knowledge. Empty string = proceed."""
    if chat_settings is None:
        try:
            from core.api_fastapi import get_system
            chat_settings = get_system().llm_chat.session_manager.get_chat_settings()
        except acting.NobodyActing:
            # Whose chat this is could not be asked: the gate has nothing to
            # judge, and "proceed" would speak a private chat's words through
            # a cloud voice. A refusal stays a refusal (hunt, v3 rung 4-11b).
            return "Speech was refused: it was asked for with nobody acting, so its chat's privacy could not be checked."
        except Exception:
            return ''   # no system yet (boot/tests) — don't mute
    def _reg():
        from core.tts.providers import tts_registry
        return tts_registry
    return _gate(chat_settings, _reg, 'TTS', "the response text", live=_in_use('tts'))


def is_private(chat_settings=None):
    """For a speech HOOK's event (`chat_private`): are these words a private
    chat's? True or False from the settings of the chat they belong to (the
    ones the gate above just judged); with none given, the effective chat's,
    read HERE, in the caller's own context. None when it cannot be said: the
    hook runner then judges for itself and fails closed.

    A speech hook that carried no stamp was judged on the OPEN chat by the
    runner: a private room speaking through a tab while the pointer sat on an
    ordinary chat, a private task's spoken reply after its turn had ended, a
    replay asked by name, and their text and audio went to plugins that are
    not privacy_aware (Blue hunt, 2026-12-08: four scouts). Every core
    listener is aware, so only store and user plugins were exposed."""
    if isinstance(chat_settings, dict):
        return bool(chat_settings.get('private_chat'))
    try:
        from core.api_fastapi import get_system
        return bool((get_system().llm_chat.session_manager.get_chat_settings() or {}).get('private_chat'))
    except Exception:
        return None


# ── voice belongs to the chat it was started in (Krem, 2026-11-26) ──
# Speech takes seconds: the wake word, the sentence, the transcription. The
# chat it was meant for used to be read only when the turn started, so if the
# vault idle-locked (or the person was moved) in between, words spoken to a
# PRIVATE chat ran in the ordinary chat the pointer had been moved to, on that
# chat's model, and were stored in plaintext. Now voice remembers where it
# started, and if that is not where it would land any more it is dropped:
# never sent, never stored, and the person is told.

VOICE_MOVED_MSG = "The chat changed while you were speaking, so that was not sent."
VOICE_SESSION_OVER_MSG = ("Conversation mode stopped: the private chat it was started in is no longer open. "
                          "Turn it on again to talk here.")


def voice_lands(system):
    """(chat, private) for where the person's voice would land right now: the
    landing chat (a room on the screen, else the open chat). (None, True) when
    it cannot be told."""
    try:
        from core.chat.history import landing_chat
        sm = system.llm_chat.session_manager
        name = landing_chat(sm)
        if not name:
            return None, True
        s = sm.get_settings_for(name)
        return name, (True if s is None else bool(s.get('private_chat')))
    except Exception:
        return None, True


def voice_moved(system, started) -> bool:
    """Is the chat this voice was started in (`started`, from voice_lands) no
    longer where it would land? Cannot tell, then or now = yes."""
    try:
        was = started[0] if started else None
        now = voice_lands(system)[0]
        return not was or not now or was != now
    except Exception:
        return True
