"""TTS voice validation with plugin-extensible provider registry.

Voice validation is now driven by a registry of `(provider_key, matcher,
default)` entries. Core registers kokoro + elevenlabs at import time;
plugin providers (qwen3-tts, f5-tts, etc.) register their own shapes
when the plugin loads. `validate_voice` catches cross-provider voice IDs
and substitutes the correct default — works for any registered provider,
not just the two hardcoded ones. 2026-04-21 refactor (Wolf-Claude finding).
"""
import config


class _VoiceRegistry:
    """Plugin-extensible map of provider_key → voice shape + default.

    Entries: {provider_key: {'matcher': callable(voice)->bool, 'default': str|callable}}

    Plugins call `voice_registry.register(...)` on load and `unregister(...)`
    on unload. Validation logic uses the registry to answer:
      - Does this voice belong to this provider?
      - Does it belong to a DIFFERENT registered provider (→ cross-contamination)?
      - Neither (→ unknown shape, passthrough for legacy compat)
    """

    def __init__(self):
        self._entries = {}

    def register(self, provider_key, matcher, default):
        """Register a provider's voice shape.

        matcher: callable(voice:str) -> bool
        default: str or callable() -> str — default voice for this provider.
        """
        self._entries[provider_key] = {'matcher': matcher, 'default': default}

    def unregister(self, provider_key):
        self._entries.pop(provider_key, None)

    def is_registered(self, provider_key):
        return provider_key in self._entries

    def matches(self, voice, provider_key):
        entry = self._entries.get(provider_key)
        if not entry:
            return False
        try:
            return bool(entry['matcher'](voice))
        except Exception:
            return False

    def default_for(self, provider_key):
        entry = self._entries.get(provider_key)
        if not entry:
            return ''
        d = entry['default']
        try:
            return d() if callable(d) else d
        except Exception:
            return ''

    def provider_for_voice(self, voice):
        """Reverse lookup — which registered provider claims this voice shape?
        Returns provider_key or None."""
        for key in self._entries:
            if self.matches(voice, key):
                return key
        return None


voice_registry = _VoiceRegistry()


# ─── Core provider matchers ──────────────────────────────────────────────────

def is_elevenlabs_voice(voice: str) -> bool:
    """Check if a voice string looks like an ElevenLabs voice ID (20+ alphanumeric).
    Kept as a module-level function because plugins import it directly."""
    return bool(voice) and len(voice) >= 20 and voice.isalnum()


def _is_kokoro_voice(voice: str) -> bool:
    """Kokoro voices use a 2-letter-lowercase locale prefix + underscore + name,
    e.g. af_heart, am_adam, bf_emma, jf_sakura. Permissive on locale so new
    Kokoro languages land without a code change."""
    if not voice or '_' not in voice:
        return False
    prefix, _, rest = voice.partition('_')
    return len(prefix) == 2 and prefix.isalpha() and prefix.islower() and bool(rest)


# Core registrations. Plugins add more via voice_registry.register() on load.
voice_registry.register(
    'elevenlabs',
    is_elevenlabs_voice,
    lambda: getattr(config, 'TTS_ELEVENLABS_VOICE_ID', '') or '21m00Tcm4TlvDq8ikWAM',
)
voice_registry.register(
    'kokoro',
    _is_kokoro_voice,
    'af_heart',
)


# ─── Public API (signatures unchanged) ──────────────────────────────────────

def default_voice(provider: str = None) -> str:
    """Return the default voice for a TTS provider."""
    if provider is None:
        provider = getattr(config, 'TTS_PROVIDER', 'none')
    return voice_registry.default_for(provider)


def validate_voice(voice: str, provider: str = None) -> str:
    """Detect voice/provider mismatch and substitute the correct default.

    Substitutes ONLY when the voice clearly belongs to a DIFFERENT registered
    provider (cross-contamination). Unknown shapes passthrough — preserves the
    pre-registry behavior of not punishing legacy or custom voices.

    Unknown providers (not registered — e.g. plugin hasn't loaded yet) also
    passthrough, so plugin voices aren't blocked during boot.
    """
    if not voice:
        return voice
    if provider is None:
        provider = getattr(config, 'TTS_PROVIDER', 'none')
    if not voice_registry.is_registered(provider):
        return voice
    if voice_registry.matches(voice, provider):
        return voice
    # Voice doesn't match requested provider — is it claimed by another?
    for other_key in list(voice_registry._entries):
        if other_key != provider and voice_registry.matches(voice, other_key):
            return voice_registry.default_for(provider)
    # Unknown shape — passthrough (legacy compat).
    return voice


def voice_of(settings, provider=None) -> dict:
    """{voice, speed, pitch} the chat with these settings speaks in. A field
    the chat does not set (or sets to nonsense) is None: the caller's own
    fallback. The one reader of a chat's voice for every door that speaks.

    The voice is checked against the engine in use (validate_voice), speed is
    held to the engine's range when `provider` (the engine object) is given,
    pitch to 0.5-2.0: what the chat switch does when it writes them onto the
    shared client. `tts_voice` (a phone rule's, a Discord call's) beats `voice`."""
    s = settings if isinstance(settings, dict) else {}

    def num(value, lo, hi):
        if isinstance(value, bool):
            return None
        try:
            value = float(value)
        except (TypeError, ValueError):
            return None
        if not value > 0:
            return None
        return max(lo, min(hi, value))

    voice = s.get('tts_voice') or s.get('voice')
    voice = validate_voice(voice.strip()) if isinstance(voice, str) and voice.strip() else None
    lo, hi = getattr(provider, 'SPEED_MIN', None), getattr(provider, 'SPEED_MAX', None)
    plain = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
    lo, hi = (lo if plain(lo) else 0.1), (hi if plain(hi) else 10.0)
    return {'voice': voice or None, 'speed': num(s.get('speed'), lo, hi), 'pitch': num(s.get('pitch'), 0.5, 2.0)}


def turn_settings():
    """Settings of the chat of the turn this is called in: a turn in a chat
    by name carries them (its stream-brain override, so a voice she sets
    mid-reply is in it); the open chat's own turn reads the store's live ones.
    None outside any turn."""
    try:
        from core.chat import stream_brain
        named = (stream_brain.get_override() or {}).get('settings')
        if isinstance(named, dict):
            return named
        if stream_brain.get_own() is not None:
            from core.api_fastapi import get_system
            return get_system().llm_chat.session_manager.get_chat_settings()
    except Exception:
        pass
    return None


_HOUSE = {'voice': 'af_heart', 'speed': 1.3, 'pitch': 0.98}


def house_voice(provider=None) -> dict:
    """{voice, speed, pitch} for speech that belongs to NO chat (the TTS test
    button, a setup line, a task with no chat and no voice of its own): what
    a new chat of the person acting would speak in (their new-chat defaults,
    the default persona included), held to the engine in use. Read when it is
    asked, kept nowhere, and never the voice of the chat on screen: the chat
    switch used to write that one onto the shared client, and everything that
    named no chat spoke in it (v3 rung 4-6d)."""
    try:
        from core.chat.history import get_user_defaults
        mine = get_user_defaults() or {}
    except Exception:
        mine = {}
    asked = dict(_HOUSE)
    asked.update({k: mine[k] for k in _HOUSE if mine.get(k) not in (None, '')})
    own = voice_of(asked, provider)
    return {k: own[k] if own[k] is not None else _HOUSE[k] for k in _HOUSE}
