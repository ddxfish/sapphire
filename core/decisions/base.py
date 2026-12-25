# core/decisions/base.py - what every decider is, and the shapes it speaks.
#
# A decision model does not write text. It reads a STATE (text, JSON, images
# on some models) and answers QUESTIONS in one forward pass with calibrated
# probabilities. Three kinds:
#   noul    yes/no                        -> P(true)
#   choice  one of 2-255 named options    -> a probability per option
#   score   where on 2-255 ordered levels -> a probability per level
#
# Callers write questions in ONE neutral shape (clean_questions below); each
# wire dialect (providers/) turns it into its server's body and its server's
# answers back into ONE Answer shape (finish below). A caller never sees a
# dialect. Spike + eval that shaped this: tmp/decisions/PLAN.md.
import base64
import json
import math
import re

ID_RE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
TYPES = ('noul', 'choice', 'score')
MAX_OPTIONS = 255


class DecisionError(Exception):
    """A decider could not answer. The words say why (the Test button and
    the status line show them); the door turns this into None for callers."""


# ── questions ───────────────────────────────────────────────────────────────

def clean_questions(questions: dict) -> dict:
    """The caller's questions in the one shape every dialect reads:
        {id: {'type': 'noul',   'instructions': str, 'true': str, 'false': str}}
        {id: {'type': 'choice', 'instructions': str, 'options': {key: description}}}
        {id: {'type': 'score',  'instructions': str, 'levels': [label, ...]}}
    `criteria` (the SystemOne/Gemini word) is taken for options/levels too, and
    a choice's options may be a plain list of keys. Raises ValueError on a
    question no server would take."""
    if not isinstance(questions, dict) or not questions:
        raise ValueError("questions must be a non-empty dict of {id: question}")
    out = {}
    for qid, q in questions.items():
        if not ID_RE.match(str(qid)):
            raise ValueError(f"question id {qid!r}: 1-64 letters, digits, - or _")
        if not isinstance(q, dict):
            raise ValueError(f"question {qid}: not a dict")
        t = q.get('type')
        if t not in TYPES:
            raise ValueError(f"question {qid}: type must be one of {TYPES}")
        instr = str(q.get('instructions') or '').strip()
        if not instr:
            raise ValueError(f"question {qid}: instructions are required")
        c = {'type': t, 'instructions': instr}
        if t == 'choice':
            opts = q.get('options', q.get('criteria'))
            if isinstance(opts, (list, tuple)):
                opts = {str(k): '' for k in opts}
            if not isinstance(opts, dict) or not 2 <= len(opts) <= MAX_OPTIONS:
                raise ValueError(f"question {qid}: a choice needs 2-{MAX_OPTIONS} options")
            for k in opts:
                if not 1 <= len(str(k)) <= 128:
                    raise ValueError(f"question {qid}: option keys are 1-128 characters")
            c['options'] = {str(k): str(v or '') for k, v in opts.items()}
        elif t == 'score':
            levels = q.get('levels', q.get('criteria'))
            if not isinstance(levels, (list, tuple)) or not 2 <= len(levels) <= MAX_OPTIONS:
                raise ValueError(f"question {qid}: a score needs 2-{MAX_OPTIONS} levels")
            c['levels'] = [str(x) for x in levels]
        else:
            crit = q.get('criteria') if isinstance(q.get('criteria'), dict) else {}
            c['true'] = str(q.get('true') or crit.get('true_description') or '')
            c['false'] = str(q.get('false') or crit.get('false_description') or '')
        out[str(qid)] = c
    return out


def state_text(state) -> str:
    """The state as the text a server reads: a dict or list goes as JSON."""
    if isinstance(state, str):
        return state
    try:
        return json.dumps(state, ensure_ascii=False, default=str)
    except Exception:
        return str(state)


# ── images ──────────────────────────────────────────────────────────────────

_MAGIC = ((b'\x89PNG', 'image/png'), (b'\xff\xd8\xff', 'image/jpeg'),
          (b'GIF8', 'image/gif'), (b'RIFF', 'image/webp'))


def clean_images(images) -> list:
    """[(mime, base64)] from bytes or data: URLs. Raises ValueError on
    anything else (a path or an http URL: no server here fetches those)."""
    out = []
    for img in images or []:
        if isinstance(img, (bytes, bytearray)):
            mime = next((m for sig, m in _MAGIC if bytes(img[:4]).startswith(sig)), None)
            if not mime:
                raise ValueError("an image must be PNG, JPEG, GIF or WebP bytes")
            out.append((mime, base64.b64encode(bytes(img)).decode('ascii')))
        elif isinstance(img, str) and img.startswith('data:image/') and ';base64,' in img:
            head, b64 = img.split(';base64,', 1)
            out.append((head[5:], b64))
        else:
            raise ValueError("an image is bytes or a data:image/...;base64 URL")
    return out


def data_url(mime, b64) -> str:
    return f"data:{mime};base64,{b64}"


# ── answers ─────────────────────────────────────────────────────────────────

def _p(x):
    """A probability off the wire as a float from 0 to 1, or None when it is
    not one (absent, text, NaN)."""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return min(1.0, max(0.0, v)) if math.isfinite(v) else None


def finish(q: dict, probs=None, p_true=None, confidence=None):
    """One Answer from what a dialect read off the wire, or None when the wire
    gave no probability for this question. None is "no answer": the question is
    left out, and a caller with nothing answered gets None from the door and
    uses its own fallback. It is never a pick: a yes/no with no probability
    used to be 0.5, which read as "yes", and a choice whose probabilities were
    missing or keyed by other names took its FIRST option.

    Our numbers come from the probabilities, never from the server's own
    summary: the eval found kev-4b's `score` is an expected value and d1-omni's
    the top level, and kev's `confidence` is not its top probability. So
    `confidence` here IS the top probability (the argument is taken and not
    used, for a plugin's dialect that still passes it).

      noul:   {'type', 'pick': bool, 'p_true', 'top_p', 'confidence'}
      choice: {'type', 'pick': key, 'probs': {key: p}, 'top_p', 'confidence'}
      score:  {'type', 'pick': level index, 'label', 'expected', 'probs': {index: p},
               'top_p', 'confidence'}
    """
    t = q['type']
    if t == 'noul':
        p = _p(p_true)
        if p is None:
            return None
        top = max(p, 1 - p)
        return {'type': t, 'pick': p >= 0.5, 'p_true': p, 'top_p': top, 'confidence': top}
    probs = probs if isinstance(probs, dict) else {}
    if t == 'choice':
        p = {k: _p(probs.get(k)) for k in q['options']}
    else:
        p = {i: _p(probs.get(i, probs.get(str(i)))) for i in range(len(q['levels']))}
    if not any(v for v in p.values()):          # none of OUR options or levels was given a probability
        return None
    p = {k: v or 0.0 for k, v in p.items()}
    pick = max(p, key=p.get)
    if t == 'choice':
        return {'type': t, 'pick': pick, 'probs': p, 'top_p': p[pick], 'confidence': p[pick]}
    return {'type': t, 'pick': pick, 'label': q['levels'][pick], 'probs': p, 'top_p': p[pick],
            'expected': sum(i * v for i, v in p.items()) / sum(p.values()), 'confidence': p[pick]}


def well_formed(q: dict, answer) -> bool:
    """Is this an Answer to `q` in the shape finish() makes? A plugin's decider
    hands back whatever it likes; a caller is only ever given these."""
    if not isinstance(answer, dict) or answer.get('type') != q.get('type'):
        return False
    if _p(answer.get('top_p')) is None or _p(answer.get('confidence')) is None:
        return False
    if q['type'] == 'noul':
        return isinstance(answer.get('pick'), bool) and _p(answer.get('p_true')) is not None
    probs = answer.get('probs')
    keys = set(q['options']) if q['type'] == 'choice' else set(range(len(q['levels'])))
    return (isinstance(probs, dict) and bool(probs) and set(probs) <= keys and answer.get('pick') in keys
            and all(_p(v) is not None for v in probs.values()))


# ── the decider ─────────────────────────────────────────────────────────────

class BaseDecider:
    """A decision provider. Subclass it (a plugin too: manifest
    capabilities.providers.decision) and implement decide().

    decide(state_text, questions, images, timeout) -> {id: Answer}
      questions are clean_questions() output, images clean_images() output.
      Raise DecisionError with honest words when it can't answer.
    """
    PROVIDER_ID = 'base'
    supports_images = None      # None = unknown (try); False = refuse before the call
    load_error = None

    def url(self) -> str:
        """Where its words go; '' for a decider that runs in this process."""
        return ''

    @property
    def is_far(self) -> bool:
        """Do the state's words leave this machine and its network? Private
        words never reach a far decider. No URL and no word = in-process;
        anything that cannot be told counts as far."""
        url = self.url()
        if not url:
            return False
        try:
            from core.chat.llm_providers.openai_compat import near_host
            return not near_host(url)
        except Exception:
            return True

    @property
    def available(self) -> bool:
        return True

    def describe(self) -> str:
        """One line for the status: what it is pointed at."""
        return self.PROVIDER_ID

    def decide(self, state, questions, images, timeout):
        raise NotImplementedError
