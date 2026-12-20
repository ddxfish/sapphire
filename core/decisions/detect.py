# core/decisions/detect.py - what decision engine a server offers (the Detect button).
#
# Only ever on a click, never at boot. A cloud host is never probed: the hosts
# we know (Gemini, OpenAI, OpenRouter) are answered from what we know; any
# other cloud host gets "pick the dialect by hand". A server on this machine or
# its network is asked:
#   LM Studio  GET {root}/api/v0/models    lists `"type": "decision"` models
#   Ollama     GET {root}/api/tags          names (no decision flag we trust)
#   any        POST {root}/v1/systemone and {root}/v1/decisions with no model:
#              404 = not spoken here; anything else = the endpoint exists
import logging
import re
from urllib.parse import urlparse

from core.decisions import wire

logger = logging.getLogger(__name__)

KNOWN = {
    'generativelanguage.googleapis.com': ('gemini', ['gemini-decision-2', 'gemini-decision-1']),
    'api.openai.com': ('openai', ['gpt-6-luna']),
    'openrouter.ai': ('openai', ['jaredpalmer/kev-4b']),
}
PROBE_S = 3.0


def _root(base):
    scheme, host, path = wire._parts(base)
    path = re.sub(r'(/v1)?/(systemone|decisions)$', '', path)
    path = re.sub(r'/v1$', '', path)
    return f"{scheme}://{host}{path}" if host else ''


def detect(base, key='') -> dict:
    """{'dialects': [...], 'models': [...], 'note': str} for a server address."""
    from core import net
    host = (urlparse(base if '://' in (base or '') else f'http://{base}').hostname or '').lower()
    if not host:
        return {'dialects': [], 'models': [], 'note': 'No server address to look at.'}
    for known, (dialect, models) in KNOWN.items():
        if host == known or host.endswith('.' + known):
            return {'dialects': [dialect], 'models': models,
                    'note': f"{known} speaks the {dialect} dialect; its decision models are listed."}
    from core.chat.llm_providers.openai_compat import near_host
    if not near_host(base):
        return {'dialects': [], 'models': [],
                'note': 'A cloud server we do not know: not probed. Pick the dialect and model by hand.'}
    root = _root(base)
    headers = {'Authorization': f'Bearer {key}'} if key and key != 'not-needed' else {}
    models, dialects, notes = [], [], []
    try:
        r = net.get(f"{root}/api/v0/models", headers=headers, timeout=PROBE_S)
        if r.status_code == 200:
            data = r.json().get('data') or []
            models = [m.get('id') for m in data if isinstance(m, dict) and m.get('type') == 'decision']
            notes.append(f"LM Studio: {len(models)} decision model(s) downloaded"
                         + (f", {sum(1 for m in data if m.get('type') == 'decision' and m.get('state') == 'loaded')} loaded"
                            if models else ''))
    except Exception as e:
        logger.debug(f"[decision] detect: no LM Studio list at {root}: {e}")
    for dialect, path, body in (('systemone', '/v1/systemone', {'model': '', 'state': '',
                                                                 'questions': {'q': {'type': 'noul', 'instructions': 'ok?'}}}),
                                ('openai', '/v1/decisions', {'model': '', 'input': '', 'questions': [
                                    {'type': 'predicate', 'name': 'q', 'instructions': 'ok?'}]})):
        try:
            r = net.post(root + path, json=body, headers=headers, timeout=PROBE_S)
            if r.status_code not in (404, 405):
                dialects.append(dialect)
                if not models and r.status_code == 400:      # LM Studio names the valid models in its 400
                    said = wire._said(r)
                    m = re.search(r'\(e\.g\.,?\s*([^)]+)\)', said)
                    if m:
                        models = [x.strip() for x in m.group(1).split(',') if x.strip()]
        except Exception as e:
            logger.debug(f"[decision] detect: {root}{path}: {e}")
    if not dialects:
        notes.append('No decision endpoint answered here.')
    elif not models:
        notes.append('The endpoint is there; name the decision model by hand.')
    return {'dialects': dialects, 'models': models, 'note': ' '.join(notes) or 'Done.'}
