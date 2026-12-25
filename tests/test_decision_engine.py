"""core/decisions: the wire (three dialects, from answers real servers gave in the
2026-12-19 spike), the door's promises (never raises, private turns never reach a
cloud decider, the caps), the registry's LLM-provider engines, and the log."""
import json

import pytest

import config
import core.decisions as dec
from core.decisions import base, guard, wire
from core.decisions.base import DecisionError


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError('not json')
        return self._body


@pytest.fixture
def net(monkeypatch):
    """Every post the wire makes, answered from a queue; the bodies are kept."""
    calls, queue = [], []

    def post(url, json=None, headers=None, timeout=None):
        calls.append({'url': url, 'json': json, 'headers': headers or {}})
        r = queue.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    import core.net
    monkeypatch.setattr(core.net, 'post', post)
    return calls, queue


@pytest.fixture
def cfg(monkeypatch):
    for k, v in {'DECISION_PROVIDER': 'systemone', 'DECISION_API_URL': 'http://127.0.0.1:1234/v1',
                 'DECISION_MODEL': 'd1-omni-2b', 'DECISION_API_KEY': '', 'DECISION_TIMEOUT': 5.0,
                 'DECISION_SOFT_CAP': 120, 'DECISION_HARD_CAP': 600, 'DECISION_LOG': False,
                 'LLM_PROVIDERS': {}, 'LLM_CUSTOM_PROVIDERS': {}}.items():
        monkeypatch.setattr(config, k, v, raising=False)
    monkeypatch.setattr(wire.ManualDecider, 'target', lambda self: {
        'base': config.DECISION_API_URL or (wire.GEMINI_HOST if self.DIALECT == 'gemini' else ''),
        'model': config.DECISION_MODEL, 'key': config.DECISION_API_KEY})
    monkeypatch.setattr(dec, '_private', lambda said=None: bool(said))      # a turn of an ordinary chat, unless the caller says
    said = []
    monkeypatch.setattr(guard, '_say', lambda *a, **k: said.append(a))
    guard._reset_for_tests()
    wire._BLIND.clear()
    dec._cached = (None, None)
    dec._stats.update(calls=0, errors=0, refused=0, ms_total=0.0, last_error='')
    yield said
    guard._reset_for_tests()


Q = {'act': {'type': 'choice', 'instructions': 'What next?',
             'options': {'eat': 'eat (hungry)', 'drink': 'a drink', 'flirt': 'flirt'}},
     'speak': {'type': 'noul', 'instructions': 'Say something?'},
     'warmth': {'type': 'score', 'instructions': 'How warm?', 'levels': ['cold', 'neutral', 'warm']}}

# what LM Studio's /v1/systemone gave (d1-omni-2b), trimmed
SO_ANSWER = {'model': 'd1-omni-2b', 'answers': {
    'act': {'type': 'choice', 'choice': 'flirt', 'probabilities': {'eat': 0.05, 'drink': 0.15, 'flirt': 0.80},
            'confidence': 0.80},
    'speak': {'type': 'noul', 'noul': 0.71},
    'warmth': {'type': 'score', 'score': 2, 'legend': {'0': 'cold', '1': 'neutral', '2': 'warm'},
               'probabilities': {'0': 0.1, '1': 0.3, '2': 0.6}, 'confidence': 0.6}}}
# what LM Studio's /v1/decisions gave (the OpenAI shape)
OA_ANSWER = {'model': 'd1-omni-2b', 'answers': [
    {'type': 'choice', 'name': 'act', 'choice': 'eat',
     'probabilities': [{'value': 'eat', 'probability': 0.9}, {'value': 'drink', 'probability': 0.06},
                       {'value': 'flirt', 'probability': 0.04}], 'confidence': 0.9},
    {'type': 'predicate', 'name': 'speak', 'probability': 0.2},
    {'type': 'score', 'name': 'warmth', 'score': 2.6,
     'probabilities': [{'value': 0, 'label': 'cold', 'probability': 0.1},
                       {'value': 1, 'label': 'neutral', 'probability': 0.2},
                       {'value': 2, 'label': 'warm', 'probability': 0.7}], 'confidence': 0.21}]}


# ── questions ──

def test_questions_are_checked_before_anything_is_sent():
    for bad in ({}, {'bad id!': {'type': 'noul', 'instructions': 'x'}},
                {'q': {'type': 'guess', 'instructions': 'x'}}, {'q': {'type': 'noul', 'instructions': ' '}},
                {'q': {'type': 'choice', 'instructions': 'x', 'options': ['only']}},
                {'q': {'type': 'score', 'instructions': 'x', 'levels': ['one']}}):
        with pytest.raises(ValueError):
            base.clean_questions(bad)
    q = base.clean_questions({'q': {'type': 'choice', 'instructions': 'x', 'criteria': ['a', 'b']}})
    assert q['q']['options'] == {'a': '', 'b': ''}            # the SystemOne word and a plain list both taken


def test_images_are_bytes_or_data_urls_only():
    png = b'\x89PNG\r\n\x1a\n' + b'0' * 10
    (mime, b64), = base.clean_images([png])
    assert mime == 'image/png' and base.clean_images([base.data_url(mime, b64)]) == [(mime, b64)]
    for bad in (['http://x/y.png'], ['/etc/passwd'], [b'not an image']):
        with pytest.raises(ValueError):
            base.clean_images(bad)


# ── the wire ──

@pytest.mark.parametrize('dialect,base_url,want', [
    ('systemone', 'http://127.0.0.1:1234/v1', 'http://127.0.0.1:1234/v1/systemone'),
    ('systemone', '127.0.0.1:11434', 'http://127.0.0.1:11434/v1/systemone'),
    ('systemone', 'http://h:8080/v1/systemone', 'http://h:8080/v1/systemone'),
    ('openai', 'https://api.openai.com/v1', 'https://api.openai.com/v1/decisions'),
    ('openai', 'https://openrouter.ai/api/v1', 'https://openrouter.ai/api/v1/decisions'),
    ('openai', 'http://127.0.0.1:1234', 'http://127.0.0.1:1234/v1/decisions'),
    ('gemini', 'https://generativelanguage.googleapis.com/v1beta/openai/',
     'https://generativelanguage.googleapis.com/v1beta/decisions'),
    ('gemini', '', 'https://generativelanguage.googleapis.com/v1beta/decisions'),
])
def test_endpoints_from_whatever_base_was_typed(dialect, base_url, want):
    assert wire.endpoint(dialect, base_url) == want


def test_systemone_round_trip(cfg, net):
    calls, queue = net
    queue.append(Resp(200, SO_ANSWER))
    a = dec.ask('Mira at the Tavern.', Q)
    body = calls[0]['json']
    assert calls[0]['url'] == 'http://127.0.0.1:1234/v1/systemone'
    assert body['state'] == 'Mira at the Tavern.' and body['model'] == 'd1-omni-2b'
    assert body['questions']['act']['criteria'] == Q['act']['options']
    assert body['questions']['warmth']['criteria'] == ['cold', 'neutral', 'warm']
    assert 'criteria' not in body['questions']['speak']
    assert a['act']['pick'] == 'flirt' and a['act']['probs']['flirt'] == 0.80
    assert a['speak']['pick'] is True and a['speak']['p_true'] == 0.71
    # ours from the probabilities, never the server's own summary
    assert a['warmth']['pick'] == 2 and a['warmth']['label'] == 'warm'
    assert a['warmth']['expected'] == pytest.approx(1.5)


def test_openai_round_trip_and_its_list_shape(cfg, net, monkeypatch):
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'openai')
    calls, queue = net
    queue.append(Resp(200, OA_ANSWER))
    a = dec.ask({'who': 'Mira'}, Q)
    body = calls[0]['json']
    assert calls[0]['url'] == 'http://127.0.0.1:1234/v1/decisions'
    assert json.loads(body['input']) == {'who': 'Mira'}                 # a dict state goes as JSON
    by = {q['name']: q for q in body['questions']}
    assert by['speak']['type'] == 'predicate'
    assert [c['value'] for c in by['act']['choices']] == ['eat', 'drink', 'flirt']
    assert [lv['label'] for lv in by['warmth']['levels']] == ['cold', 'neutral', 'warm']
    assert a['act']['pick'] == 'eat' and a['speak']['pick'] is False
    assert a['warmth']['pick'] == 2 and a['warmth']['expected'] == pytest.approx(1.6)


def test_gemini_uses_input_and_its_own_key_header(cfg, net, monkeypatch):
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'gemini')
    monkeypatch.setattr(config, 'DECISION_API_URL', '')
    monkeypatch.setattr(config, 'DECISION_API_KEY', 'gk')
    monkeypatch.setattr(config, 'DECISION_MODEL', 'gemini-decision-2')
    calls, queue = net
    queue.append(Resp(200, SO_ANSWER))
    png = b'\x89PNG\r\n\x1a\n' + b'0' * 10
    dec.ask('A picture.', Q, images=[png])
    c = calls[0]
    assert c['url'] == 'https://generativelanguage.googleapis.com/v1beta/decisions'
    assert c['headers'] == {'x-goog-api-key': 'gk'}
    assert 'state' not in c['json']
    assert c['json']['input'][0] == {'type': 'text', 'text': 'A picture.'}
    assert c['json']['input'][1]['type'] == 'image' and c['json']['input'][1]['mime_type'] == 'image/png'


def test_systemone_images_go_as_data_urls_never_inside_state(cfg, net):
    """LM Studio answers 200 to image blocks inside `state` and is BLIND (spike)."""
    calls, queue = net
    queue.append(Resp(200, SO_ANSWER))
    dec.ask('A picture.', Q, images=[b'\x89PNG\r\n\x1a\n0000'])
    body = calls[0]['json']
    assert body['state'] == 'A picture.'
    assert body['images'][0].startswith('data:image/png;base64,')


def test_a_server_that_cannot_see_is_remembered(cfg, net):
    calls, queue = net
    queue.append(Resp(501, {'error': {'message': 'kev-4b: This server does not support image input for decisions.'}}))
    img = [b'\x89PNG\r\n\x1a\n0000']
    with pytest.raises(DecisionError, match="can't see images"):
        dec.ask('x', Q, images=img)
    with pytest.raises(DecisionError, match="can't see images"):
        dec.ask('x', Q, images=img)                                      # refused before the wire
    assert len(calls) == 1
    queue.append(Resp(200, SO_ANSWER))
    assert dec.ask('x', Q)                                               # text still goes


def test_server_errors_come_back_as_words(cfg, net):
    calls, queue = net
    queue.append(Resp(400, {'error': {'message': '\x1b[91mInvalid model identifier "qwen".\x1b[39m'}}))
    with pytest.raises(DecisionError) as e:
        dec.ask('x', Q)
    assert 'Invalid model identifier' in str(e.value) and '\x1b' not in str(e.value)
    queue.append(Resp(200, {'answers': {}}))
    with pytest.raises(DecisionError, match='none of the questions'):
        dec.ask('x', Q)


# ── the door ──

def test_decide_never_raises(cfg, net, monkeypatch):
    calls, queue = net
    queue.append(ConnectionError('refused'))
    assert dec.decide('x', Q) is None
    assert dec.decide('x', {'bad id!': {}}) is None                      # malformed: None too
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'none')
    assert dec.decide('x', Q) is None
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'a-plugin-that-is-not-loaded')
    assert dec.decide('x', Q) is None
    assert dec.status()['known'] is False


def test_a_private_turn_never_reaches_a_cloud_decider(cfg, net, monkeypatch):
    calls, queue = net
    monkeypatch.setattr(dec, '_private', lambda said=None: True)
    monkeypatch.setattr(config, 'DECISION_API_URL', 'https://openrouter.ai/api/v1')
    assert dec.decide('her private words', Q) is None
    assert calls == []
    monkeypatch.setattr(config, 'DECISION_API_URL', 'http://192.168.1.20:1234/v1')    # the LAN: allowed
    queue.append(Resp(200, SO_ANSWER))
    assert dec.decide('her private words', Q)


def test_a_private_turn_is_never_logged(cfg, net, monkeypatch, tmp_path):
    import core.paths
    monkeypatch.setattr(core.paths, 'user', lambda *p, **k: tmp_path.joinpath(*map(str, p)))
    monkeypatch.setattr(config, 'DECISION_LOG', True)
    calls, queue = net
    queue.append(Resp(200, SO_ANSWER))
    dec.ask('open words', Q, caller='ville')
    monkeypatch.setattr(dec, '_private', lambda said=None: True)
    queue.append(Resp(200, SO_ANSWER))
    dec.ask('private words', Q, caller='ville')
    rows = [json.loads(x) for f in (tmp_path / 'decisions').glob('*.jsonl') for x in f.read_text().splitlines()]
    assert [r['state'] for r in rows] == ['open words'] and rows[0]['caller'] == 'ville'


def test_the_log_is_off_by_default(cfg, net, monkeypatch, tmp_path):
    import core.paths
    monkeypatch.setattr(core.paths, 'user', lambda *p, **k: tmp_path.joinpath(*map(str, p)))
    calls, queue = net
    queue.append(Resp(200, SO_ANSWER))
    dec.ask('words', Q)
    assert not (tmp_path / 'decisions').exists()


def test_caps_count_cloud_calls_only(cfg, net, monkeypatch):
    said = cfg
    calls, queue = net
    monkeypatch.setattr(config, 'DECISION_SOFT_CAP', 2)
    monkeypatch.setattr(config, 'DECISION_HARD_CAP', 3)
    for _ in range(5):                                                   # local: never counted
        queue.append(Resp(200, SO_ANSWER))
        assert dec.decide('x', Q)
    assert said == []
    monkeypatch.setattr(config, 'DECISION_API_URL', 'https://openrouter.ai/api/v1')
    for _ in range(3):
        queue.append(Resp(200, SO_ANSWER))
        assert dec.decide('x', Q)
    assert [s[3] for s in said] == ['decision-soft-cap']                 # warned once, not per call
    assert dec.decide('x', Q) is None                                    # the hard cap refuses
    assert len(calls) == 8
    assert said[-1][3] == 'decision-hard-cap'
    assert dec.status()['stats']['refused'] == 1


def test_sample_follows_the_probabilities():
    import random
    a = base.finish({'type': 'choice', 'options': {'a': '', 'b': ''}}, probs={'a': 0.25, 'b': 0.75})
    rng = random.Random(7)
    picks = [dec.sample(a, rng) for _ in range(4000)]
    assert 0.70 < picks.count('b') / 4000 < 0.80
    assert dec.sample(None) is None
    n = base.finish({'type': 'noul'}, p_true=1.0)
    assert dec.sample(n, rng) is True


# ── the registry ──

def test_llm_providers_with_the_tick_become_engines(cfg, net, monkeypatch):
    monkeypatch.setattr(config, 'LLM_PROVIDERS', {
        'gemini': {'provider': 'gemini', 'base_url': 'https://generativelanguage.googleapis.com/v1beta/openai/',
                   'display_name': 'Gemini', 'capabilities': {'decisions': {'enabled': True, 'model': 'gemini-decision-2'}}},
        'claude': {'provider': 'claude', 'capabilities': {'decisions': {'enabled': False}}}})
    monkeypatch.setattr(config, 'LLM_CUSTOM_PROVIDERS', {
        'lmstudio': {'template': 'openai', 'base_url': 'http://127.0.0.1:1234/v1', 'is_local': True,
                     'capabilities': {'decisions': {'enabled': True, 'model': 'kev-4b'}}}})
    from core.chat.llm_providers import provider_registry
    monkeypatch.setattr(provider_registry, 'get_api_key', lambda k, c=None: {'gemini': 'gk'}.get(k, 'not-needed'))
    keys = {p['key']: p for p in dec.decision_registry.get_all()}
    assert 'llm:gemini' in keys and 'llm:lmstudio' in keys and 'llm:claude' not in keys
    assert keys['llm:lmstudio']['is_local'] is True and keys['llm:gemini']['is_local'] is False

    calls, queue = net
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'llm:gemini')
    queue.append(Resp(200, SO_ANSWER))
    assert dec.decide('x', Q)
    assert calls[-1]['url'] == 'https://generativelanguage.googleapis.com/v1beta/decisions'
    assert calls[-1]['headers'] == {'x-goog-api-key': 'gk'} and calls[-1]['json']['model'] == 'gemini-decision-2'

    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'llm:lmstudio')
    queue.append(Resp(200, SO_ANSWER))
    assert dec.decide('x', Q)
    assert calls[-1]['url'] == 'http://127.0.0.1:1234/v1/systemone' and calls[-1]['headers'] == {}

    # the tick taken off: no answer, nothing sent
    monkeypatch.setattr(config, 'LLM_CUSTOM_PROVIDERS', {
        'lmstudio': {'template': 'openai', 'base_url': 'http://127.0.0.1:1234/v1',
                     'capabilities': {'decisions': {'enabled': False, 'model': 'kev-4b'}}}})
    n = len(calls)
    with pytest.raises(DecisionError, match='lost the Decisions tick'):
        dec.ask('x', Q)
    assert len(calls) == n


def test_dialect_guess():
    g = wire.guess_dialect
    assert g('gemini', {'provider': 'gemini'}) == 'gemini'
    assert g('claude', {'provider': 'claude'}) == ''
    assert g('openai', {'provider': 'openai', 'base_url': 'https://api.openai.com/v1'}) == 'openai'
    assert g('or', {'template': 'openai', 'base_url': 'https://openrouter.ai/api/v1'}) == 'openai'
    assert g('lmstudio', {'template': 'openai', 'base_url': 'http://127.0.0.1:1234/v1'}) == 'systemone'


def test_a_plugin_provider_must_be_a_decider():
    reg = dec.DecisionRegistry()

    class NotOne:
        pass

    class Mine(base.BaseDecider):
        def decide(self, state, questions, images, timeout):
            return {}
    reg.register_plugin('nope', NotOne, 'Nope', 'p')
    reg.register_plugin('llm:sneaky', Mine, 'Sneaky', 'p')
    reg.register_plugin('mine', Mine, 'Mine', 'p')
    assert not reg.has_key('nope') and not reg.has_key('llm:sneaky') and reg.has_key('mine')
    reg.unregister_plugin('p')
    assert not reg.has_key('mine')


def test_detect_never_probes_a_cloud_host(monkeypatch):
    from core.decisions import detect
    import core.net
    touched = []
    monkeypatch.setattr(core.net, 'post', lambda *a, **k: touched.append(a))
    monkeypatch.setattr(core.net, 'get', lambda *a, **k: touched.append(a))
    assert detect.detect('https://api.example.com/v1')['dialects'] == []
    assert detect.detect('https://generativelanguage.googleapis.com/v1beta/openai/')['dialects'] == ['gemini']
    assert touched == []


def test_detect_reads_lm_studio(monkeypatch):
    from core.decisions import detect
    import core.net
    monkeypatch.setattr(core.net, 'get', lambda url, **k: Resp(200, {'data': [
        {'id': 'd1-omni-2b', 'type': 'decision', 'state': 'loaded'}, {'id': 'qwen', 'type': 'vlm'}]}))
    monkeypatch.setattr(core.net, 'post', lambda url, **k: Resp(400, {'error': {'message': 'bad model'}}))
    d = detect.detect('http://127.0.0.1:1234/v1')
    assert d['models'] == ['d1-omni-2b'] and d['dialects'] == ['systemone', 'openai']
