# core/decisions - the fifth provider system: decision engines (tmp/decisions/PLAN.md).
#
# A decision model answers closed questions about a state with calibrated
# probabilities in one forward pass: no text, no format to get wrong, 10-50 ms
# on a local GPU. This package is the ENGINE only: a provider registry like
# embeddings', a Settings tab, and one door any code calls. Nothing in core is
# wired to it yet (Krem, 2026-12-19); Sapphireville is its first caller.
#
# The door:
#   decide(state, questions, images=None, timeout=None, caller='', provider=None, private=None)
#       -> {id: Answer} or None.  NEVER raises: no provider, a dead server,
#       private words meeting a cloud decider, the hard cap - all None, and the
#       caller keeps its own fallback. ask() is the same call raising
#       DecisionError, for code that wants the reason (the Test button).
#
# WHOSE WORDS (private=): the state can hold a chat's words, and a private
# chat's never go to a far decider nor into the decision log. Inside one of her
# tool calls or a task's run the turn itself says whether it is private, so
# leave private=None. ANYWHERE ELSE - a plugin's own loop or thread, a hook, a
# route - nothing says it, and None is taken as PRIVATE: pass private=False
# when the words are nobody's private chat (a game's own state), private=True
# when they are, and the chat's own flag when you have it. (It used to be read
# off the calling thread alone, where a plugin's thread always said "not
# private": a private chat's words went to the cloud decider and the log.)
#   choice() / noul() / score()  one question, its Answer or None.
#   sample(answer, rng)          a pick drawn from the probabilities (the
#                                models are deterministic: variety is ours).
#   status()                     what the Settings tab shows.
#
# How to ask well (the 2026-12-19 eval): state in prose, not meters; name the
# job in the instructions; say when each option fits; real option keys, not
# letters; treat confidence under ~0.4 as "unsure". docs/DECISIONS.md.
#
# Providers: core ones (wire.CORE), plugin ones (manifest
# capabilities.providers.decision, a BaseDecider subclass), and one per LLM
# provider whose card has the Decisions tick (`llm:<key>`, built on demand).
# The active one is DECISION_PROVIDER, read at every call: a settings change
# is the next call, no switch job, no restart.
import logging
import random
import threading
import time

import config
from core.provider_registry import BaseProviderRegistry
from core.decisions.base import (BaseDecider, DecisionError, clean_questions, clean_images,
                                 state_text, well_formed)
from core.decisions import guard, wire

logger = logging.getLogger(__name__)

__all__ = ['BaseDecider', 'DecisionError', 'decide', 'ask', 'choice', 'noul', 'score', 'sample',
           'status', 'decision_registry', 'get_decider']

LLM_PREFIX = 'llm:'
DEFAULT_TIMEOUT = 5.0


class DecisionRegistry(BaseProviderRegistry):
    def __init__(self):
        super().__init__('decision', 'DECISION_PROVIDER')
        for key, cls, name, local, blurb in wire.CORE:
            self.register_core(key, cls, name, is_local=local, description=blurb)

    def register_plugin(self, key, provider_class, display_name, plugin_name, **metadata):
        if key.startswith(LLM_PREFIX) or not (isinstance(provider_class, type)
                                              and issubclass(provider_class, BaseDecider)):
            logger.error(f"[decision] plugin '{plugin_name}' provider '{key}' refused: "
                         f"it must subclass core.decisions.BaseDecider and not start with '{LLM_PREFIX}'")
            return False
        return super().register_plugin(key, provider_class, display_name, plugin_name, **metadata)

    # ── the LLM providers that carry the Decisions tick ──

    @staticmethod
    def _ticked():
        try:
            from core.chat.llm_providers.resolve import providers_config, is_local
            out = []
            for pk, conf in providers_config().items():
                if not isinstance(conf, dict):
                    continue
                cap = ((conf.get('capabilities') or {}).get('decisions') or {})
                if isinstance(cap, dict) and cap.get('enabled'):
                    try:
                        local = is_local(pk, conf)
                    except Exception:
                        local = False
                    out.append((pk, conf, cap, local))
            return out
        except Exception as e:
            logger.debug(f"[decision] LLM tick scan failed: {e}")
            return []

    def get_all(self):
        out = super().get_all()
        for pk, conf, cap, local in self._ticked():
            out.append({'key': LLM_PREFIX + pk,
                        'display_name': f"{conf.get('display_name') or pk} (LLM provider)",
                        'is_core': True, 'plugin_name': None, 'requires_api_key': False,
                        'api_key_env': '', 'is_local': local, 'llm_provider': pk,
                        'description': f"{cap.get('model') or 'no model named yet'} on this LLM provider's "
                                       f"server and key (its Decisions tick on the LLM page)."})
        return out

    def has_key(self, key):
        if key and key.startswith(LLM_PREFIX):
            return any(pk == key[len(LLM_PREFIX):] for pk, *_ in self._ticked())
        return super().has_key(key)

    def get_entry(self, key):
        if key and key.startswith(LLM_PREFIX):
            return {'class': wire.LLMHostDecider, 'display_name': key} if self.has_key(key) else None
        return super().get_entry(key)

    def create(self, key, **kwargs):
        if key and key.startswith(LLM_PREFIX):
            return wire.LLMHostDecider(key[len(LLM_PREFIX):])
        return super().create(key, **kwargs)


decision_registry = DecisionRegistry()

# ── the active decider ──────────────────────────────────────────────────────

_lock = threading.Lock()
_cached = (None, None)           # (key, instance)
_stats = {'calls': 0, 'errors': 0, 'refused': 0, 'ms_total': 0.0, 'last_ms': None,
          'last_error': '', 'last_error_at': None, 'last_ok_at': None}


def _active_key():
    return (getattr(config, 'DECISION_PROVIDER', 'none') or 'none')


def get_decider(key=None):
    """The decider for `key` (default: the active one). A plugin reloaded into a
    new class is rebuilt on the next call. A key nothing answers to (its plugin
    is off or gone, its LLM provider lost the Decisions tick) is the Null one:
    the instance made while it was there is not kept answering."""
    global _cached
    key = key or _active_key()
    entry = decision_registry.get_entry(key)
    cls = (entry or {}).get('class')
    with _lock:
        k, inst = _cached
        if cls is None:
            if k == key:
                _cached = (None, None)
            return wire.NullDecider()
        if k == key and inst is not None and type(inst) is cls:
            return inst
        inst = decision_registry.create(key) or wire.NullDecider()
        if key == _active_key():
            _cached = (key, inst)
        return inst


def _private(said=None) -> bool:
    """Are the state's words a private chat's? What the caller said; with
    nothing said, the turn this runs in says it (a tool call, a task's run:
    they carry a tool context). Outside any turn nobody has said, and that is
    private. See the top of this file."""
    if said is not None:
        return bool(said)
    try:
        from core.chat.function_manager import scope_private, tool_context
        if tool_context.get() is None:
            return True
        return bool(scope_private.get())
    except Exception:
        return True                 # can't tell: treat as private (fail closed)


def _note(ok, ms=None, err=''):
    with _lock:
        _stats['calls'] += 1
        if ok:
            _stats['ms_total'] += ms
            _stats['last_ms'] = round(ms, 1)
            _stats['last_ok_at'] = time.time()
        else:
            _stats['errors'] += 1
            _stats['last_error'] = err
            _stats['last_error_at'] = time.time()


# ── the door ────────────────────────────────────────────────────────────────

def ask(state, questions, images=None, timeout=None, caller='', provider=None, private=None):
    """decide(), but raising DecisionError (or ValueError for a malformed
    question) with the reason. Returns {id: Answer}."""
    qs = clean_questions(questions)
    imgs = clean_images(images)
    text = state_text(state)
    d = get_decider(provider)
    if isinstance(d, wire.NullDecider):
        if (provider or _active_key()) not in ('none', ''):
            raise DecisionError("the chosen decision provider is not there (its plugin is off, or its LLM provider "
                                "lost the Decisions tick): Settings > Decisions")
        raise DecisionError("no decision provider is chosen (Settings > Decisions)")
    if imgs and d.supports_images is False:
        raise DecisionError(f"{d.describe()} can't see images")
    # A plugin's decider is far unless its manifest says it runs here (`is_local`), as a
    # plugin's voice is: one that calls a cloud API from decide() and names no url() looked
    # like it ran in this process.
    entry = decision_registry.get_entry(provider or _active_key()) or {}
    far = d.is_far or bool(entry.get('plugin_name') and not entry.get('is_local', False))
    private = _private(private)
    if private and far:
        with _lock:
            _stats['refused'] += 1
        logger.info("[decision] private words (or a caller that did not say): cloud decider skipped")
        raise DecisionError("a private chat's words never go to a cloud decider (a caller outside a turn says "
                            "private=False when the words are nobody's private chat)")
    try:
        guard.admit(far)
    except DecisionError:
        with _lock:
            _stats['refused'] += 1
        raise
    t = timeout if timeout else float(getattr(config, 'DECISION_TIMEOUT', DEFAULT_TIMEOUT) or DEFAULT_TIMEOUT)
    t0 = time.monotonic()
    try:
        given = d.decide(text, qs, imgs, t)
        # Only Answers in the one shape leave this door, whatever a decider handed back.
        answers = {qid: a for qid, a in (given.items() if isinstance(given, dict) else ())
                   if qid in qs and well_formed(qs[qid], a)}
        if not answers:
            raise DecisionError("the server answered none of the questions" if not given
                                else "the decider's answers were not in the shape an answer has")
    except DecisionError as e:
        _note(False, err=str(e))
        raise
    except Exception as e:
        _note(False, err=f"{type(e).__name__}: {e}")
        logger.warning(f"[decision] {d.describe()} failed: {e!r}")
        raise DecisionError(f"the decider failed: {e}")
    ms = (time.monotonic() - t0) * 1000
    _note(True, ms)
    if not private:
        guard.log(caller, provider or _active_key(), text, qs, answers, len(imgs))
    return answers


def decide(state, questions, images=None, timeout=None, caller='', provider=None, private=None):
    """{id: Answer}, or None when there is no answer to be had (see the top of
    this file). Never raises."""
    try:
        return ask(state, questions, images, timeout, caller, provider, private)
    except (DecisionError, ValueError) as e:
        logger.debug(f"[decision] {caller or 'caller'}: no answer ({e})")
        return None
    except Exception as e:
        logger.warning(f"[decision] {caller or 'caller'}: unexpected {e!r}")
        return None


def _one(q, state, kw):
    r = decide(state, {'q': q}, **kw)
    return r.get('q') if isinstance(r, dict) else None


def choice(state, instructions, options, **kw):
    """One choice. options: {key: when it fits} or a list of keys."""
    return _one({'type': 'choice', 'instructions': instructions, 'options': options}, state, kw)


def noul(state, instructions, true='', false='', **kw):
    """One yes/no. Answer['p_true'] is P(yes)."""
    return _one({'type': 'noul', 'instructions': instructions, 'true': true, 'false': false}, state, kw)


def score(state, instructions, levels, **kw):
    """One score on ordered levels. Answer['expected'] is the probability-weighted level."""
    return _one({'type': 'score', 'instructions': instructions, 'levels': levels}, state, kw)


def sample(answer, rng=None):
    """A pick drawn from an Answer's probabilities (the argmax is Answer['pick']).
    noul: True/False drawn at p_true. None for no answer."""
    if not isinstance(answer, dict):
        return None
    try:
        r = (rng or random).random()
        if answer['type'] == 'noul':
            return r < answer['p_true']
        probs = answer['probs']
        total = sum(probs.values())
        if total <= 0:
            return answer['pick']
        acc = 0.0
        for k, p in probs.items():
            acc += p / total
            if r < acc:
                return k
        return answer['pick']
    except (KeyError, TypeError, ValueError, AttributeError):
        return None                 # not an Answer of this door (a caller's own dict): nothing to draw from


def status():
    key = _active_key()
    d = get_decider()
    with _lock:
        s = dict(_stats)
    ok = s['calls'] - s['errors']
    s['avg_ms'] = round(s['ms_total'] / ok, 1) if ok else None
    s.pop('ms_total', None)
    entry = next((p for p in decision_registry.get_all() if p['key'] == key), None)
    return {'provider': key, 'name': (entry or {}).get('display_name') or key,
            'known': entry is not None, 'describe': d.describe(),
            'available': bool(getattr(d, 'available', False)), 'is_far': bool(d.is_far),
            'cloud_calls_last_minute': guard.rate(),
            'soft_cap': getattr(config, 'DECISION_SOFT_CAP', 120),
            'hard_cap': getattr(config, 'DECISION_HARD_CAP', 600),
            'log': bool(getattr(config, 'DECISION_LOG', False)), 'stats': s}
