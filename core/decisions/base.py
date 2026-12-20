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

def _f(x, default=0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def finish(q: dict, probs=None, p_true=None, confidence=None) -> dict:
    """One Answer from what a dialect read off the wire. Our numbers come from
    the probabilities, never from the server's own summary: the eval found
    kev-4b's `score` is an expected value and d1-omni's the top level, and
    kev's `confidence` is not its top probability.

      noul:   {'type', 'pick': bool, 'p_true', 'top_p', 'confidence'}
      choice: {'type', 'pick': key, 'probs': {key: p}, 'top_p', 'confidence'}
      score:  {'type', 'pick': level index, 'label', 'expected', 'probs': {index: p},
               'top_p', 'confidence'}
    """
    t = q['type']
    if t == 'noul':
        p = min(1.0, max(0.0, _f(p_true, 0.5)))
        top = max(p, 1 - p)
        return {'type': t, 'pick': p >= 0.5, 'p_true': p, 'top_p': top,
                'confidence': _f(confidence, top) if confidence is not None else top}
    if t == 'choice':
        p = {k: _f((probs or {}).get(k)) for k in q['options']}
        pick = max(p, key=p.get)
        return {'type': t, 'pick': pick, 'probs': p, 'top_p': p[pick],
                'confidence': _f(confidence, p[pick]) if confidence is not None else p[pick]}
    n = len(q['levels'])
    p = {i: _f((probs or {}).get(i, (probs or {}).get(str(i)))) for i in range(n)}
    pick = max(p, key=p.get)
    total = sum(p.values()) or 1.0
    return {'type': t, 'pick': pick, 'label': q['levels'][pick], 'probs': p, 'top_p': p[pick],
            'expected': sum(i * v for i, v in p.items()) / total,
            'confidence': _f(confidence, p[pick]) if confidence is not None else p[pick]}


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
        """Do the state's words leave this machine and its network? A private
        turn never reaches a far decider. No URL and no word = in-process;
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
