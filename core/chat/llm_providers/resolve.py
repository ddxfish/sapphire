# core/chat/llm_providers/resolve.py
"""ONE provider resolver: per-chat pin → running provider (2026-09-21).

Before this file the same decision lived in six copies (web chat, continuity,
Discord side lanes, Discord vision, game room, compress) plus a display twin,
each drifting on its own day: the 60s health cache reached one of four auto
paths, 'none' meant five different things, the is_local rule had eight copies
(one a hardcoded name list) and the game room resolved through the operator's
open web chat. Record: tmp/provider-resolver-20260921.md.

Contract
  resolve(primary, model, *, private, prompt_name, timeout, health,
          require_images) -> Selection(key, provider, model)
  'none'        → LLMDisabled. Loud on every lane; a lane that can't show a
                  user the message logs it by name instead of going quiet.
  prompt gate   → PrivacyRefused when the named prompt (or, with
                  prompt_name=GLOBAL, the globally active prompt) is
                  privacy_required and the turn is not private. A check that
                  itself explodes BLOCKS. prompt_name=None = no gate: the
                  caller settled privacy (continuity) or sends no persona
                  prompt (vision, compress, distill).
  pinned        → a private turn refuses a provider not marked local (the
                  ONE is_local rule below); an unavailable or unhealthy pin
                  RAISES — never falls back to auto; timeout applies.
  auto          → fallback order, force_privacy=private, the module-level
                  health cache, timeout applies to auto too (Krem's ruling
                  2026-09-21 — the per-chat timeout used to reach the pinned
                  path only), and the override is dropped: auto never asks a
                  provider it picked for a model pinned for another.
  conversation  → the caller's chat/task name, stamped on the built provider
                  (provider.conversation) so session-affinity placeholders
                  ({session} in extra_headers / extra_body) hash to a stable
                  per-conversation id. Never sent raw. None = fallback id.
  never reads the active chat — the caller hands in the pin it read from its
  own settings, so a background lane cannot ride the browser tab's brain.

Every exception is a ConnectionError subclass: the engines' existing
`except ConnectionError` handlers keep working unchanged. Registry lookups
go through the module wrappers by attribute at call time so tests that patch
core.chat.llm_providers.get_provider_by_key / get_first_available_provider or
the registry instance's methods keep intercepting.
"""
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

GLOBAL = object()      # prompt_name sentinel: "the chat names no prompt" = the `default` outfit (what its turn wears)
HEALTH_TTL = 60.0
_HEALTH_CACHE: Dict[str, float] = {}   # {provider_key: trusted_until_epoch}; fails are never cached


class ProviderRefused(ConnectionError):
    """The turn cannot run. The message is the user-facing reason."""


class LLMDisabled(ProviderRefused):
    """llm_primary = 'none'."""


class PrivacyRefused(ProviderRefused):
    """Private prompt on a public turn, or private turn on a non-local provider."""


class ProviderUnavailable(ProviderRefused):
    """The pinned provider is unknown, disabled, unbuildable, blind or unhealthy."""


class NoProvidersAvailable(ProviderRefused):
    """Auto mode found nothing in the fallback order."""


def _lp():
    from core.chat import llm_providers
    return llm_providers


def providers_config() -> Dict[str, Dict[str, Any]]:
    """Core + custom provider map, custom keys winning. The one merge."""
    import config
    return {**(getattr(config, 'LLM_PROVIDERS', None) or {}),
            **(getattr(config, 'LLM_CUSTOM_PROVIDERS', None) or {})}


def is_local(key: str, conf: Optional[dict] = None) -> bool:
    """THE is_local rule: the provider's own config flag wins, core metadata
    fills in, unknown = cloud. Raises if metadata itself explodes so a privacy
    path can fail closed instead of guessing."""
    if conf is None:
        conf = providers_config().get(key) or {}
    meta = _lp().PROVIDER_METADATA.get(key, {})
    return bool(conf.get('is_local', meta.get('is_local', False)))


def read_by_cloud(chat_settings, cfg: Optional[dict] = None) -> bool:
    """Can a turn of this chat land on a model that is not ticked private?
    Then what is said or written into it (her own turns, a task's tool
    results and answer, an agent's report) is sent to that model on a later
    turn, whatever model wrote it. So private-model memory is read only in a
    chat that stays on private models: set to ONE private provider, or on
    Auto when every provider Auto can use is private (lands_on_private). A
    chat on Auto with a cloud provider in reach reads as cloud on every turn,
    the ones that land on a local model too. So does a chat set to None: it
    has no turns of its own, and a task in it brings any model. Cannot tell
    (no settings read, a check that fails) = yes."""
    try:
        return chat_settings is None or not lands_on_private(chat_settings, cfg)
    except Exception:
        return True


def lands_on_private(chat_settings, cfg: Optional[dict] = None) -> bool:
    """Is every model a turn with these settings can land on ticked private?
    ONE provider that is private; or Auto, with every provider Auto can use
    private: the ones switched on and not left out of Auto, and in a private
    chat only the private ones among them (the walk of _auto). Cannot tell,
    or nothing to land on = no."""
    try:
        s = chat_settings or {}
        key = normalize_pair(s.get('llm_primary'), s.get('llm_model'))[0]
        if key == 'none':
            return False
        if cfg is None:
            cfg = providers_config()
        if key != 'auto':
            return bool(is_local(key, cfg.get(key) or {}))
        local = [bool(is_local(k, c)) for k, c in cfg.items()
                 if isinstance(c, dict) and c.get('enabled') and c.get('use_as_fallback', True)]
        return any(local) if s.get('private_chat') else bool(local) and all(local)
    except Exception:
        return False


def continues_in_place(key: str, conf: Optional[dict] = None) -> bool:
    """Can this provider resume a reply from a trailing assistant message
    (Continue)? The provider's own `continues_in_place` wins. Else Anthropic-
    style APIs (native prefill; a model that refuses it 400s into llm_errors
    words) and local OpenAI-compat servers (llama.cpp, Ollama continue the
    final assistant turn) do. Hosted OpenAI-style APIs answer fresh or empty,
    and a fresh answer spliced on as a continuation corrupts the row, so
    they don't (Krem 2026-10-26: Continue fails with words, no fallback)."""
    if conf is None:
        conf = providers_config().get(key) or {}
    if 'continues_in_place' in conf:
        return bool(conf['continues_in_place'])
    tpl = conf.get('template') or conf.get('provider') or key
    if tpl in ('claude', 'anthropic'):
        return True
    if tpl != 'openai':
        return False
    # A server the person runs (this machine, the LAN, Tailscale) continues
    # the final assistant turn, ticked private or not: Continue used to ride
    # the privacy box, refusing every hand-added llama.cpp / vLLM (hunt 20).
    try:
        from core.chat.llm_providers.openai_compat import near_host
        return near_host(conf.get('base_url')) or is_local(key, conf)
    except Exception:
        return False


def display_name(key: str, conf: Optional[dict] = None) -> str:
    """Friendly name for a provider key ('auto'/'none' pass through)."""
    if key in ('auto', 'none', ''):
        return key or 'auto'
    if conf is None:
        conf = providers_config().get(key) or {}
    try:
        meta = _lp().PROVIDER_METADATA.get(key, {})
    except Exception:
        meta = {}
    return str(conf.get('display_name') or meta.get('display_name') or key)


# ── User words ──────────────────────────────────────────────────────────────
# Errors here are shown in chat AND spoken in voice: say what happened, where to
# click (the UI's own labels), fix first and detail last, never a class name.
# The trail strings stay as they are for the log; these read them.

def health_words(err, timeout=None) -> str:
    """A failed health probe as a clause: '{name} <this>'."""
    e = str(err or '').lower()
    if any(k in e for k in ('http 401', 'http 403', 'authentication', 'permissiondenied')):
        return "refused its API key (check the key in Settings › LLM)"
    if 'http 402' in e or 'credit' in e:
        return "says the account is out of credits"
    if 'http 404' in e:
        return "doesn't have that model (check the model name in Settings › LLM)"
    if 'timeout' in e:
        t = f" in {timeout} s" if timeout else ""
        return (f"didn't answer{t} (if it's just slow, raise its Health timeout in Settings › LLM)")
    if 'connect' in e:
        return "couldn't be reached (is it running?)"
    return "didn't answer"


def _sick_words(why) -> str:
    """The trail's 'not answering (APITimeoutError, 0.3s)' as user words."""
    m = re.match(r"not answering \((.*), ([\d.]+)s\)", why)
    return health_words(m.group(1), m.group(2)) if m else health_words(why)


def auto_words(trail, private=False) -> str:
    """Auto found nothing: lead with the one fix that matters most."""
    def named(test):
        return [display_name(k) for k, w in trail if test(w)]
    left_out = named(lambda w: w == 'left out of Auto')
    sick = [(k, w) for k, w in trail if w.startswith('not answering')]
    if private and named(lambda w: w == 'not local (private chat)'):
        return ("This chat is private, so Auto only uses providers marked \"Local / private server\". "
                "Tick that on a local provider in Settings › LLM, or turn off private chat.")
    if left_out:
        return (f"Auto skips {', '.join(left_out)} because \"Include in Auto fallback\" is unticked. "
                f"Tick it in Settings › LLM › {left_out[0]}, or pick it as this chat's provider.")
    # A server that answered with no model ready (llama-server loading, LM
    # Studio with none loaded) is the one to name: it is the brain, waiting.
    # Leading with the unreachable rows blamed a stock LM Studio the person
    # never installed while the launcher's model loaded (scout 2026-11-08).
    waiting = named(lambda w: w.startswith('has no model'))
    if waiting:
        return (f"{' and '.join(waiting)} answered, but {'has' if len(waiting) == 1 else 'have'} no model "
                f"ready yet (still loading, or none loaded). Give it a moment and send again, or set a "
                f"model on its card in Settings › LLM.")
    if sick:
        return "No LLM that's turned on answered: " + '; '.join(
            f"{display_name(k)} {_sick_words(w)}" for k, w in sick) + "."
    if all(w in ('off', 'not configured') for _, w in trail):
        return ("No LLM is turned on, so Auto has nothing to use. Open Settings › LLM and flip "
                "the switch on the right of a provider's row.")
    return ("Auto couldn't find an LLM to use. Check your providers in Settings › LLM ("
            + ' · '.join(f"{display_name(k)}: {w}" for k, w in trail if w != 'off') + ").")


def provider_sees(provider) -> bool:
    """supports_images is a @property on BaseProvider; a plain-method impl
    is tolerated. Anything odd = blind (the old TypeError-swallow class)."""
    try:
        seen = provider.supports_images
        if callable(seen):
            seen = seen()
        return bool(seen)
    except Exception:
        return False


@dataclass
class Selection:
    key: str
    provider: Any
    model: str = ''          # per-chat override; '' = the provider's own default

    @property
    def effective_model(self) -> str:
        return self.model or str(getattr(self.provider, 'model', '') or '')

    @property
    def display_name(self) -> str:
        return display_name(self.key)

    def as_tuple(self):
        return (self.key, self.provider, self.model)


# ─── The pair rule (2026-10-07) ──────────────────────────────────────────────
# A provider key and its model override are ONE value. The auto path below
# drops any model (an auto pick never asks the provider it chose for a model
# pinned for another), so a model stored beside 'auto' is dead on arrival —
# and every picker that reads it back shows a brain that will never run.
# Seven stores could write that shape (chat pin, persona, task, resident,
# agent spawn, Twilio rule) and the persona merge mixed one persona's model
# onto another provider. Every writer routes through here now: normalize at
# WRITE time, so storage never lies to the pickers.

def normalize_pair(provider, model) -> tuple:
    """(provider, model) → the coherent pair. Blank key = 'auto'; 'auto' and
    'none' carry no model; any other key keeps its model (stripped). Pure."""
    p = str(provider or 'auto').strip() or 'auto'
    m = str(model or '').strip()
    return (p, '') if p in ('auto', 'none') else (p, m)


def normalize_pair_patch(current, patch, key='llm_primary', model_key='llm_model') -> dict:
    """The pair rule over a PATCH onto a stored pair. Returns a NEW dict
    (`patch` is never mutated):
      - key in patch with a model: the pair rides, normalized.
      - key in patch, no model: a key CHANGE drops the stored model; an
        unchanged key keeps it — except auto/none, which clear a stale one.
      - model in patch, no key: the STORED key decides — auto/none drop it.
      - neither: untouched."""
    cur = current or {}
    out = dict(patch)
    old_key = normalize_pair(cur.get(key), '')[0]
    if key in out:
        new_key = str(out.get(key) or 'auto').strip() or 'auto'
        if model_key in out:
            out[model_key] = normalize_pair(new_key, out.get(model_key))[1]
        elif new_key != old_key or (new_key in ('auto', 'none') and cur.get(model_key)):
            out[model_key] = ''
    elif model_key in out:
        out[model_key] = normalize_pair(old_key, out.get(model_key))[1]
    return out


def _prompt_gate(prompt_name, private: bool) -> None:
    """Refuse a prompt marked private in a chat that is not. Judges the prompt
    the turn WEARS, by the rule its build uses (core/brain.py): the chat's own
    prompt name, and `default` when it names none (GLOBAL) or one that is not
    there. `default` is the outfit the person wears; an ordinary chat's turn
    wears it only while it is ordinary, else the factory outfit
    (prompts.default_for), so `default` itself is never what refuses a turn.
    A NAMED private preset or a vault prompt on an ordinary chat still is."""
    try:
        from core import prompts as _prompts
        worn = prompt_name is GLOBAL or prompt_name == 'default'
        data = _prompts.get_prompt('default' if worn else prompt_name)
        if not isinstance(data, dict):
            worn, data = True, _prompts.get_prompt('default')
        if worn:
            data = _prompts.default_for(private, data)
        required = bool(isinstance(data, dict) and data.get('privacy_required', False))
        if required and not private:
            raise PrivacyRefused(
                "This prompt is marked private — unlock the vault and "
                "make this chat private (the picker opens when you send), "
                "or use Chat Manager's \U0001F5DD on it first.")
    except ProviderRefused:
        raise
    except Exception as e:
        logger.error(f"Prompt-privacy check failed (defaulting to BLOCK): {e}")
        raise PrivacyRefused("Couldn't check whether this chat's prompt is private, so the reply was "
                             "blocked to be safe. Try again; if it keeps happening, re-save the prompt.")


def resolve(primary, model: str = '', *, private: bool = False, prompt_name=None,
            timeout=None, health: str = 'cached', require_images: bool = False,
            fallback_order=None, cfg: Optional[Dict[str, Dict[str, Any]]] = None,
            conversation: Optional[str] = None) -> Selection:
    """See the module docstring. health: 'cached' (60s TTL, the default),
    'probe' (always ask), 'skip' (never ask — per-image lanes, dry runs)."""
    import config
    primary = str(primary or 'auto').strip() or 'auto'
    model = str(model or '').strip()
    if cfg is None:
        cfg = providers_config()
    try:
        _t = float(timeout or 0)
    except (TypeError, ValueError):
        _t = 0.0
    timeout = _t if _t > 0 else float(getattr(config, 'LLM_REQUEST_TIMEOUT', 240.0) or 240.0)

    if prompt_name is not None:
        _prompt_gate(prompt_name, private)

    if primary == 'none':
        raise LLMDisabled("This chat's provider is set to None, so there's no LLM to answer. "
                          "Pick Auto or a provider in the chat sidebar.")

    if primary != 'auto':
        return _pinned(primary, model, cfg, private, timeout, health, require_images, conversation)
    return _auto(cfg, fallback_order, private, timeout, health, require_images, conversation)


def _pinned(key, model, cfg, private, timeout, health, require_images, conversation=None) -> Selection:
    conf = cfg.get(key) or {}
    name = display_name(key, conf)
    if private:
        try:
            local = is_local(key, conf)
        except Exception as e:
            logger.error(f"Privacy check failed (defaulting to BLOCK): {e}")
            raise PrivacyRefused(f"Couldn't confirm {name} is local, so it's blocked in this private chat "
                                 f"to be safe. Pick a provider marked \"Local / private server\" in Settings › LLM.")
        if not local:
            raise PrivacyRefused(
                f"{name} isn't marked \"Local / private server\", so it's blocked in this private chat. "
                f"Tick that box in Settings › LLM › {name}, or turn off private chat.")
    provider = _lp().get_provider_by_key(key, cfg, timeout, model_override=model)
    if not provider:
        if key not in cfg:
            raise ProviderUnavailable(
                f"This chat uses '{name}', which isn't set up anymore. "
                f"Pick another provider in the chat sidebar.")
        if not conf.get('enabled', False):
            raise ProviderUnavailable(
                f"This chat uses {name}, which is turned off. Turn it on in Settings › LLM "
                f"(the switch on the right of its row), or pick another provider in the chat sidebar.")
        raise ProviderUnavailable(
            f"{name} couldn't be started. Check its API key and URL in Settings › LLM › {name}.")
    provider.conversation = conversation or None
    if require_images and not provider_sees(provider):
        raise ProviderUnavailable(f"{name} can't see images. Pick a vision model for this chat, "
                                  f"or tick \"Vision model\" in Settings › LLM › {name} if it can.")
    if health != 'skip':
        # A pinned provider has no fallback — it just raises — so the probe
        # is pure added latency on every turn; a pass is trusted for
        # HEALTH_TTL and the completion call itself is the health signal
        # between checks (2026-07-15). Fails are never cached.
        now = time.time()
        healthy = health == 'cached' and now < _HEALTH_CACHE.get(key, 0)
        if not healthy:
            try:
                healthy = bool(provider.health_check())
            except Exception:
                healthy = False
            if healthy:
                _HEALTH_CACHE[key] = now + HEALTH_TTL
        if not healthy:
            why = getattr(provider, 'last_health_error', '') or 'no answer'
            logger.warning(f"Pinned '{key}' for '{conversation or '?'}' not answering ({why}, {getattr(provider, 'health_check_timeout', '?')}s)")
            raise ProviderUnavailable(
                f"{name} {health_words(why, getattr(provider, 'health_check_timeout', None))}. "
                f"This chat is set to {name} only, so nothing else was tried. Pick Auto in the "
                f"chat sidebar to fall back to your other providers.")
    ensure = getattr(provider, 'ensure_model', None)
    if ensure and not ensure(fetch=health != 'skip'):
        why = getattr(provider, 'no_model', '')
        if isinstance(why, str) and why:
            raise ProviderUnavailable(f"{name} {why}")
        if health != 'skip':
            logger.warning(f"Pinned '{key}' has no model set and its server named none: sending without one")
    logger.info(f"Using chat-specific provider '{key}' ({getattr(provider, 'model', '') or 'no model'}) for '{conversation or '?'}'")
    return Selection(key, provider, model)


def _adopt_launcher():
    try:
        from core import launcher_llm
        return launcher_llm.adopt()
    except Exception as e:
        logger.debug(f"launcher LLM not adopted: {e}")
        return None


def _auto(cfg, order, private, timeout, health, require_images, conversation=None) -> Selection:
    import config
    own_order = order is None

    def scan(cfg, order):
        if own_order:
            order = getattr(config, 'LLM_FALLBACK_ORDER', None) or list(cfg.keys())
            # A provider missing from the saved order (a deleted default the
            # settings merge brought back, an order saved before it existed) is
            # still tried, last: Auto is the mode meant to work most.
            order = list(order) + [k for k in cfg if k not in order]
        trail = []
        return _lp().get_first_available_provider(
            cfg, order, timeout,
            force_privacy=bool(private),
            health_cache=_HEALTH_CACHE if health == 'cached' else None,
            probe=(health != 'skip'),
            require_images=bool(require_images),
            trail=trail), trail

    result, trail = scan(cfg, order)
    if not result:
        # No brain at all. The Sapphire Launcher's LLM is looked for at boot
        # and on the wizard's Brain step only: one that came up after both was
        # never found, and a launcher install answered "No LLM" until a
        # restart (scout hunt 2026-11-13). adopt() is once-only by its own
        # marker and costs one loopback probe; when it adds the provider,
        # look again.
        added = _adopt_launcher()
        if added:
            result, trail = scan(providers_config(), order if own_order else list(order) + [added])
    why = ' · '.join(f"{display_name(k)}: {w}" for k, w in trail)
    if not result:
        logger.warning(f"Auto found no LLM for '{conversation or '?'}' (private={bool(private)}): {why or 'nothing configured'}")
        raise NoProvidersAvailable(auto_words(trail, private))
    key, provider = result
    provider.conversation = conversation or None
    try:        # a brain answers: setup's "She has no LLM yet" row stopped being true (core/routes/setup.py)
        from core import notify
        notify.forget('setup-no-llm')
    except Exception as e:
        logger.debug(f"setup row not cleared: {e}")
    logger.info(f"Auto mode: using '{key}' ({getattr(provider, 'model', '') or 'no model'}) for '{conversation or '?'}'"
                + (f", passed over: {why}" if why else ""))
    return Selection(key, provider, '')


def clear_health_cache(key: Optional[str] = None) -> None:
    """Forget a trusted verdict (all of them with no key). Provider edits and
    tests call this; the registry's settings watcher may too."""
    if key is None:
        _HEALTH_CACHE.clear()
    else:
        _HEALTH_CACHE.pop(key, None)


__all__ = ['resolve', 'Selection', 'GLOBAL', 'providers_config', 'is_local', 'display_name',
           'provider_sees', 'clear_health_cache', 'health_words', 'auto_words', 'normalize_pair', 'normalize_pair_patch',
           'ProviderRefused', 'LLMDisabled',
           'PrivacyRefused', 'ProviderUnavailable', 'NoProvidersAvailable']
