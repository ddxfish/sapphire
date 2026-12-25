# core/decisions/wire.py - the wire: three dialects, two kinds of decider.
#
# Dialects (verified 2026-12-19, tmp/decisions/PLAN.md):
#   systemone  POST {root}/v1/systemone  {model, state, questions: {id: ...}}
#              llama.cpp, Ollama, LM Studio, Kev serve, TypeSafe
#   gemini     POST {host}/v1beta/decisions  the same questions, `input` for `state`,
#              the x-goog-api-key header
#   openai     POST {base}/decisions  {model, input, questions: [{name, ...}]}
#              OpenAI, OpenRouter, LM Studio
#
# Deciders:
#   ManualDecider    the Decisions tab's own server: DECISION_API_URL / _MODEL / key
#   LLMHostDecider   an LLM provider with the Decisions tick (its `capabilities.decisions`):
#                    that provider's server, key and network lane, a decision model named
#                    on the tick. Decision models are their own models (no server answers a
#                    decision with a chat model), so the tick reuses the HOST, not the model.
import logging
import re
import time
from urllib.parse import urlparse

import config
from core.decisions.base import BaseDecider, DecisionError

logger = logging.getLogger(__name__)

DIALECTS = ('systemone', 'gemini', 'openai')
GEMINI_HOST = 'https://generativelanguage.googleapis.com'

# (url, model) -> when a server said it can't see: refused before the call for BLIND_S,
# then asked again (a model swapped on the same address can see).
_BLIND = {}
BLIND_S = 600.0
# What a server says when the MODEL takes no pictures. An error that only mentions an
# image (too large, a bad format, a rate limit on image input) is not that: reading
# any "image" as blindness switched a seeing model off until a restart.
_CANT_SEE = re.compile(r"(does ?n[o']t|do ?n[o']t|not|no|without|cannot|can[' ]?t)\b[^.:]{0,40}\b(support|accept)\w*"
                       r"[^.:]{0,30}\b(image|vision|picture|multimodal)(?!/)|\b(image|vision)s?(?!/)\b[^.:/]{0,30}\b(not|un)\s?supported"
                       r"|text[- ]only", re.I)


class WireError(DecisionError):
    def __init__(self, words, status=None, said=''):
        super().__init__(words)
        self.status, self.said = status, said


# ── endpoints ───────────────────────────────────────────────────────────────

def host_of(url) -> str:
    """host[:port] of an address, for words a person or a log reads: never the
    name and password a URL can carry in front of it."""
    try:
        p = urlparse(url if '://' in str(url or '') else f'http://{url}')
        return (p.hostname or '') + (f":{p.port}" if p.port else '')
    except ValueError:
        return ''


def _parts(base):
    base = (base or '').strip()
    if base and not base.startswith(('http://', 'https://')):
        base = 'http://' + base
    p = urlparse(base)
    return p.scheme, p.netloc, p.path.rstrip('/')


def endpoint(dialect, base) -> str:
    """The URL a dialect posts to, from whatever base the user typed
    (a server root, its /v1, or the full endpoint)."""
    if dialect == 'gemini':
        scheme, host, _ = _parts(base or GEMINI_HOST)
        return f"{scheme}://{host}/v1beta/decisions" if host else ''
    scheme, host, path = _parts(base)
    if not host:
        return ''
    if dialect == 'systemone':
        path = re.sub(r'(/v1)?/systemone$', '', path)
        path = re.sub(r'/v1$', '', path)
        return f"{scheme}://{host}{path}/v1/systemone"
    path = re.sub(r'/decisions$', '', path)
    if not re.search(r'/v\d+[a-z]*$', path):
        path += '/v1'
    return f"{scheme}://{host}{path}/decisions"


# ── the post ────────────────────────────────────────────────────────────────

def _said(r) -> str:
    try:
        j = r.json()
        e = j.get('error') if isinstance(j, dict) else None
        if isinstance(e, dict):
            return str(e.get('message') or e)[:300]
        if e:
            return str(e)[:300]
        if isinstance(j, dict) and j.get('detail'):
            return str(j['detail'])[:300]
    except Exception:
        pass
    return (r.text or '')[:300]


def _unreached(e) -> str:
    """Why a server was not reached, in a few words: the exception's own text
    is a library's object dump (seen live on the Test button)."""
    words, kind = str(e).lower(), type(e).__name__
    if 'refused' in words:
        return "nothing is listening there"
    if 'name or service not known' in words or 'getaddrinfo' in words or 'nodename' in words or 'name resolution' in words:
        return "that name was not found"
    if 'certificate' in words or 'ssl' in kind.lower():
        return "its certificate was not accepted"
    if 'unreachable' in words or 'no route' in words:
        return "the network has no way there"
    if 'proxy' in kind.lower() or 'socks' in words:
        return "the proxy did not let it through"
    return kind


def post(url, body, headers, timeout):
    from core import net
    host = host_of(url)
    try:
        r = net.post(url, json=body, headers=headers, timeout=timeout)
    except Exception as e:
        if 'timed out' in str(e).lower() or type(e).__name__.endswith('Timeout'):
            raise WireError(f"no answer from {host} in {timeout:g}s")
        raise WireError(f"could not reach {host}: {_unreached(e)}")
    if r.status_code != 200:
        said = re.sub(r'\x1b\[[0-9;]*m', '', _said(r))        # LM Studio colours its errors
        raise WireError(f"{host} said {r.status_code}: {said}", r.status_code, said)
    try:
        return r.json()
    except Exception:
        raise WireError(f"{host} did not answer in JSON")


# ── bodies and answers ──────────────────────────────────────────────────────

def _probs(x):
    """Probabilities as {key: p}, from a map or OpenAI's [{value, probability}]."""
    if isinstance(x, dict):
        return {str(k): v for k, v in x.items()}
    if isinstance(x, list):
        return {str(i.get('value')): i.get('probability') for i in x if isinstance(i, dict)}
    return {}


def _so_questions(qs):
    out = {}
    for qid, q in qs.items():
        w = {'type': q['type'], 'instructions': q['instructions']}
        if q['type'] == 'choice':
            w['criteria'] = q['options']
        elif q['type'] == 'score':
            w['criteria'] = q['levels']
        elif q['true'] or q['false']:
            w['criteria'] = {'true_description': q['true'], 'false_description': q['false']}
        out[qid] = w
    return out


def _so_answers(j, qs):
    from core.decisions.base import finish
    ans = (j or {}).get('answers') if isinstance(j, dict) else None
    out = {}
    for qid, q in qs.items():
        a = (ans or {}).get(qid)
        if not isinstance(a, dict) or a.get('type') == 'refusal':
            continue
        if q['type'] == 'noul':
            answer = finish(q, p_true=a.get('noul', a.get('probability')))
        else:
            answer = finish(q, probs=_probs(a.get('probabilities')))
        if answer is not None:              # no probabilities: no answer to this one
            out[qid] = answer
    return out


def _oa_questions(qs):
    out = []
    for qid, q in qs.items():
        if q['type'] == 'noul':
            out.append({'type': 'predicate', 'name': qid, 'instructions': q['instructions']})
        elif q['type'] == 'choice':
            out.append({'type': 'choice', 'name': qid, 'instructions': q['instructions'],
                        'choices': [{'value': k, 'description': d or k} for k, d in q['options'].items()]})
        else:
            out.append({'type': 'score', 'name': qid, 'instructions': q['instructions'],
                        'levels': [{'label': lv, 'description': lv} for lv in q['levels']]})
    return out


def _oa_answers(j, qs):
    from core.decisions.base import finish
    by = {a.get('name'): a for a in ((j or {}).get('answers') or []) if isinstance(a, dict)}
    out = {}
    for qid, q in qs.items():
        a = by.get(qid)
        if not a or a.get('type') == 'refusal':
            continue
        if q['type'] == 'noul':
            answer = finish(q, p_true=a.get('probability'))
        else:
            answer = finish(q, probs=_probs(a.get('probabilities')))
        if answer is not None:
            out[qid] = answer
    return out


def _blind(url, model, e):
    _BLIND[(url, model)] = time.monotonic()
    raise DecisionError(f"this model can't see images ({e.said or e})")


def _is_blind(url, model) -> bool:
    at = _BLIND.get((url, model))
    if at is None:
        return False
    if time.monotonic() - at > BLIND_S:
        _BLIND.pop((url, model), None)
        return False
    return True


def _says_blind(e) -> bool:
    return e.status == 501 or bool(_CANT_SEE.search(e.said or ''))


def call(dialect, target, state, qs, images, timeout):
    """One decision over the wire. target = {base, model, key}."""
    from core.decisions.base import data_url
    url = endpoint(dialect, target.get('base'))
    model = target.get('model') or ''
    if not url:
        raise DecisionError("no server address is set")
    if not model:
        raise DecisionError("no decision model is named")
    if images and _is_blind(url, model):
        raise DecisionError(f"{model} can't see images")
    key = target.get('key') or ''
    headers = {}
    if dialect == 'gemini':
        if key:
            headers['x-goog-api-key'] = key
    elif key and key != 'not-needed':
        headers['Authorization'] = f'Bearer {key}'

    if dialect == 'openai':
        inp = state
        if images:
            inp = [{'role': 'user', 'content': [{'type': 'input_text', 'text': state}]
                    + [{'type': 'input_image', 'image_url': data_url(m, b)} for m, b in images]}]
        body = {'model': model, 'input': inp, 'questions': _oa_questions(qs)}
        try:
            return _oa_answers(post(url, body, headers, timeout), qs)
        except WireError as e:
            if images and _says_blind(e):
                _blind(url, model, e)
            raise

    if dialect == 'gemini':
        inp = state if not images else (
            [{'type': 'text', 'text': state}] + [{'type': 'image', 'data': b, 'mime_type': m} for m, b in images])
        body = {'model': model, 'input': inp, 'questions': _so_questions(qs)}
        try:
            return _so_answers(post(url, body, headers, timeout), qs)
        except WireError as e:
            if images and _says_blind(e):
                _blind(url, model, e)
            raise

    # systemone. Images: LM Studio takes data: URLs, Ollama's docs say raw base64.
    # NEVER image blocks inside `state`: LM Studio answers 200 and is blind (spike).
    body = {'model': model, 'state': state, 'questions': _so_questions(qs)}
    if images:
        body['images'] = [data_url(m, b) for m, b in images]
    try:
        return _so_answers(post(url, body, headers, timeout), qs)
    except WireError as e:
        if not images:
            raise
        if _says_blind(e):
            _blind(url, model, e)
        if e.status == 400 and 'image' in e.said.lower():
            body['images'] = [b for _, b in images]           # the raw base64 form
            try:
                return _so_answers(post(url, body, headers, timeout), qs)
            except WireError:
                raise e
        raise


# ── deciders ────────────────────────────────────────────────────────────────

# ── the Decisions tab's own key: it goes where it was saved for ─────────────
# The three manual dialects share ONE address field and ONE saved key. Switch
# Gemini to a SystemOne server on the LAN and the Google key rode to the LAN
# address as a Bearer; type a new address and the old server's key went there.
# So the key is kept with the server it was saved for (KEY_FOR, beside it in the
# credential store) and is sent to that server only. Anywhere else the request
# goes out with no key, and the status says so.
KEY, KEY_FOR = 'decision', 'decision_for'


def manual_base(dialect=None) -> str:
    """The address the Decisions tab's own engine is pointed at (Gemini with
    none typed: Google's)."""
    if dialect is None:
        dialect = {'gemini': 'gemini', 'openai': 'openai'}.get(getattr(config, 'DECISION_PROVIDER', ''), 'systemone')
    return getattr(config, 'DECISION_API_URL', '') or (GEMINI_HOST if dialect == 'gemini' else '')


def _server(base) -> str:
    """What a key is tied to: the scheme and the host. https://h and http://h
    are not one server for a key (the second sends it in the clear)."""
    host = host_of(base)
    scheme = urlparse(base if '://' in str(base or '') else f'http://{base}').scheme.lower() if host else ''
    return f"{scheme}://{host}" if host else ''


def key_saved():
    """The saved key was just written: it belongs to the server the tab points
    at NOW (the settings routes call this once a save has landed)."""
    try:
        from core.credentials_manager import credentials
        credentials.set_service_api_key(KEY_FOR, _server(manual_base()))    # no address yet: the first one it is used at
    except Exception as e:
        logger.warning(f"[decision] the saved key could not be tied to its server: {type(e).__name__}")


def manual_key(base) -> tuple:
    """(the key to send to `base`, the server a held-back key belongs to or '').
    A key saved before this rule has no server yet: it is taken as saved for
    the address in use the first time it is asked for, as it was sent there."""
    try:
        from core.credentials_manager import credentials
        key = credentials.get_service_api_key(KEY) or getattr(config, 'DECISION_API_KEY', '') or ''
        if not key:
            return '', ''
        here, saved_for = _server(base), credentials.get_service_api_key(KEY_FOR)
        if not saved_for and here:
            credentials.set_service_api_key(KEY_FOR, here)
            saved_for = here
        return (key, '') if saved_for == here else ('', saved_for)
    except Exception as e:
        logger.warning(f"[decision] the saved key could not be read: {type(e).__name__}")
        return '', ''


class ManualDecider(BaseDecider):
    """The Decisions tab's own server (DECISION_API_URL, DECISION_MODEL, key in
    credentials). Read at every call: a settings change is the next call."""
    DIALECT = 'systemone'

    def target(self):
        base = manual_base(self.DIALECT)
        key, held_for = manual_key(base)
        return {'base': base, 'model': getattr(config, 'DECISION_MODEL', '') or '', 'key': key, 'key_held_for': held_for}

    def url(self):
        return endpoint(self.DIALECT, manual_base(self.DIALECT))

    @property
    def available(self):
        return bool(self.url() and getattr(config, 'DECISION_MODEL', ''))

    def describe(self):
        t = self.target()
        held = (f" (the saved key is not sent: it was saved for {t['key_held_for']}; enter this server's key, if it needs one)"
                if t.get('key_held_for') else '')
        return f"{t['model'] or '(no model)'} at {host_of(self.url()) or '(no server)'}{held}"

    def decide(self, state, questions, images, timeout):
        return call(self.DIALECT, self.target(), state, questions, images, timeout)


class SystemOneDecider(ManualDecider):
    PROVIDER_ID = 'systemone'
    DIALECT = 'systemone'


class GeminiDecider(ManualDecider):
    PROVIDER_ID = 'gemini'
    DIALECT = 'gemini'


class OpenAIDecider(ManualDecider):
    PROVIDER_ID = 'openai'
    DIALECT = 'openai'


class NullDecider(BaseDecider):
    PROVIDER_ID = 'none'

    @property
    def available(self):
        return False

    def describe(self):
        return 'off'

    def decide(self, state, questions, images, timeout):
        raise DecisionError("no decision provider is chosen (Settings > Decisions)")


def guess_dialect(provider_key, conf) -> str:
    """Which dialect an LLM provider's server speaks, from what it is. '' = none
    known (Anthropic has no decision API)."""
    kind = (conf.get('template') or conf.get('provider') or '').lower()
    base = (conf.get('base_url') or '').lower()
    if kind == 'gemini' or 'generativelanguage.googleapis.com' in base:
        return 'gemini'
    if kind in ('claude', 'anthropic', 'anthropic_compat'):
        return ''
    if 'api.openai.com' in base or 'openrouter.ai' in base or (kind in ('openai', 'openai_responses') and not base):
        return 'openai'
    return 'systemone'


class LLMHostDecider(BaseDecider):
    """An LLM provider with the Decisions tick: its server and key, the decision
    model on the tick. Key `llm:<provider_key>` in the Decisions dropdown."""
    PROVIDER_ID = 'llm'

    def __init__(self, provider_key):
        self.provider_key = provider_key

    def _conf(self):
        from core.chat.llm_providers.resolve import providers_config
        return providers_config().get(self.provider_key) or {}

    def _cap(self, conf=None):
        conf = conf if conf is not None else self._conf()
        cap = (conf.get('capabilities') or {}).get('decisions') or {}
        return cap if isinstance(cap, dict) else {}

    def dialect(self, conf=None):
        conf = conf if conf is not None else self._conf()
        return self._cap(conf).get('dialect') or guess_dialect(self.provider_key, conf)

    def target(self):
        conf = self._conf()
        key = ''
        try:
            from core.chat.llm_providers import provider_registry
            key = provider_registry.get_api_key(self.provider_key, conf)
        except Exception:
            pass
        base = conf.get('base_url') or ''
        if self.provider_key == 'sapphire_launcher':
            try:
                from core.launcher_llm import live_url
                base = live_url(base)
            except Exception:
                pass
        return {'base': base, 'model': self._cap(conf).get('model') or '', 'key': key}

    def url(self):
        d = self.dialect()
        return endpoint(d, self.target()['base']) if d else ''

    @property
    def is_far(self):
        """By the provider's own Private tick (THE is_local rule, as its chat
        turns are judged), never by its address alone: a card on 127.0.0.1
        that is not ticked private is a relay or a tunnel to somewhere else.
        Cannot tell = far."""
        if not self.url():
            return True
        try:
            from core.chat.llm_providers.resolve import is_local
            return not is_local(self.provider_key, self._conf())
        except Exception:
            return True

    @property
    def available(self):
        return bool(self._cap().get('enabled') and self.url() and self._cap().get('model'))

    def describe(self):
        t = self.target()
        return f"{t['model'] or '(no model)'} on LLM provider {self.provider_key}"

    def decide(self, state, questions, images, timeout):
        conf = self._conf()
        if not conf:
            raise DecisionError(f"LLM provider {self.provider_key!r} is gone")
        if not self._cap(conf).get('enabled'):
            raise DecisionError(f"the Decisions tick is off on LLM provider {self.provider_key!r}")
        d = self.dialect(conf)
        if not d:
            raise DecisionError(f"{self.provider_key!r} has no decision API (pick a dialect on its card)")
        return call(d, self.target(), state, questions, images, timeout)


CORE = (
    ('none', NullDecider, 'Disabled', True, 'No decision engine. Callers use their own fallback.'),
    ('systemone', SystemOneDecider, 'SystemOne server', True,
     'LM Studio, llama.cpp, Ollama or Kev serve, at the address below (/v1/systemone).'),
    ('openai', OpenAIDecider, 'OpenAI-style Decisions', False,
     'OpenAI, OpenRouter, or LM Studio\'s /v1/decisions, at the address below.'),
    ('gemini', GeminiDecider, 'Gemini Decisions', False,
     'Google\'s Decisions API (gemini-decision-2) with its own key.'),
)
