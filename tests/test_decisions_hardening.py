"""core/decisions before its first caller (post-2.18 stride 5, hunt 8's H8-2).

What a plugin's own loop would have met: an answer with no probabilities read
as a pick, a decider that kept answering after its plugin was gone, "not
private" by default on any thread that was not a turn, a key sent to whatever
address the tab was switched to. The engine's happy paths are test_decision_engine.py.
"""
import contextvars
import json
import threading
import time
from pathlib import Path

import pytest

import config
import core.decisions as dec
from core.decisions import base, guard, wire
from core.decisions.base import BaseDecider, DecisionError

ROOT = Path(__file__).parent.parent
CLOUD = 'https://decide.example.com/v1'
LAN = 'http://192.168.1.50:1234/v1'


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError('not json')
        return self._body


class Keys:
    """The credential store's service keys, as the wire reads and writes them."""

    def __init__(self):
        self.held = {}

    def get_service_api_key(self, service):
        return self.held.get(service, '')

    def set_service_api_key(self, service, value):
        self.held[service] = value
        return True


@pytest.fixture
def rig(monkeypatch):
    for k, v in {'DECISION_PROVIDER': 'systemone', 'DECISION_API_URL': LAN, 'DECISION_MODEL': 'd1-omni-2b',
                 'DECISION_API_KEY': '', 'DECISION_TIMEOUT': 5.0, 'DECISION_SOFT_CAP': 0, 'DECISION_HARD_CAP': 0,
                 'DECISION_LOG': False, 'LLM_PROVIDERS': {}, 'LLM_CUSTOM_PROVIDERS': {}}.items():
        monkeypatch.setattr(config, k, v, raising=False)
    calls, queue, keys = [], [], Keys()

    def post(url, json=None, headers=None, timeout=None):
        calls.append({'url': url, 'json': json, 'headers': headers or {}})
        r = queue.pop(0) if queue else Resp(200, {'answers': {'q': {'type': 'noul', 'noul': 0.9}}})
        if isinstance(r, Exception):
            raise r
        return r
    import core.net
    import core.credentials_manager
    monkeypatch.setattr(core.net, 'post', post)
    monkeypatch.setattr(core.credentials_manager, 'credentials', keys)
    monkeypatch.setattr(guard, '_say', lambda *a, **k: said.append(a))
    said = []
    guard._reset_for_tests()
    wire._BLIND.clear()
    dec._cached = (None, None)
    yield type('Rig', (), {'calls': calls, 'queue': queue, 'keys': keys, 'said': said})
    guard._reset_for_tests()
    dec._cached = (None, None)


YESNO = {'q': {'type': 'noul', 'instructions': 'Say something?'}}
PICK = {'q': {'type': 'choice', 'instructions': 'What next?', 'options': {'eat': '', 'drink': '', 'flirt': ''}}}
LEVEL = {'q': {'type': 'score', 'instructions': 'How warm?', 'levels': ['cold', 'neutral', 'warm']}}


def _ask(questions, **kw):
    return dec.ask('the state', questions, private=False, **kw)


# --- no probabilities is no answer -------------------------------------------------------------

@pytest.mark.parametrize('questions, answer', [
    (YESNO, {'type': 'noul'}),                                              # no probability: was 0.5 = "yes"
    (YESNO, {'type': 'noul', 'noul': 'maybe'}),
    (YESNO, {'type': 'noul', 'noul': float('nan')}),
    (PICK, {'type': 'choice', 'choice': 'flirt', 'confidence': 0.9}),       # no probabilities: was the FIRST option at 0.9
    (PICK, {'type': 'choice', 'probabilities': {'A': 0.7, 'B': 0.3}}),      # keyed by other names
    (PICK, {'type': 'choice', 'probabilities': {'eat': 0, 'drink': 0, 'flirt': 0}}),
    (PICK, {'type': 'choice', 'probabilities': 'eat'}),
    (LEVEL, {'type': 'score', 'score': 2}),
    (LEVEL, {'type': 'score', 'probabilities': {'7': 1.0}}),
])
def test_an_answer_with_no_probabilities_is_no_answer_never_a_pick(rig, questions, answer):
    rig.queue.append(Resp(200, {'answers': {'q': answer}}))
    with pytest.raises(DecisionError, match='answered none'):
        _ask(questions)
    rig.queue.append(Resp(200, {'answers': {'q': answer}}))
    assert dec.decide('the state', questions, private=False) is None


def test_one_question_with_no_probabilities_does_not_take_the_others_with_it(rig):
    both = {'a': YESNO['q'], 'b': PICK['q']}
    rig.queue.append(Resp(200, {'answers': {'a': {'type': 'noul', 'noul': 0.2}, 'b': {'type': 'choice', 'choice': 'eat'}}}))
    out = _ask(both)
    assert set(out) == {'a'} and out['a']['pick'] is False


def test_some_of_the_options_given_a_probability_is_an_answer(rig):
    rig.queue.append(Resp(200, {'answers': {'q': {'type': 'choice', 'probabilities': {'drink': 0.6}}}}))
    a = _ask(PICK)['q']
    assert a['pick'] == 'drink' and a['probs'] == {'eat': 0.0, 'drink': 0.6, 'flirt': 0.0}


def test_confidence_is_the_top_probability_whatever_the_server_calls_confident(rig):
    rig.queue.append(Resp(200, {'answers': {'q': {'type': 'choice', 'confidence': 0.21,
                                                    'probabilities': {'eat': 0.9, 'drink': 0.06, 'flirt': 0.04}}}}))
    a = _ask(PICK)['q']
    assert a['top_p'] == a['confidence'] == 0.9
    rig.queue.append(Resp(200, {'answers': {'q': {'type': 'noul', 'noul': 0.3, 'confidence': 0.99}}}))
    a = _ask(YESNO)['q']
    assert a['pick'] is False and a['confidence'] == a['top_p'] == 0.7
    assert base.finish(YESNO['q'], p_true=0.8, confidence=0.1)['confidence'] == 0.8     # the argument is taken, not used


# --- whose words ---------------------------------------------------------------------------------

@pytest.fixture
def far(rig, monkeypatch):
    monkeypatch.setattr(config, 'DECISION_API_URL', CLOUD)
    return rig


def _in_a_thread(fn):
    out = {}

    def run():
        try:
            out['value'] = fn()
        except Exception as e:
            out['error'] = e
    t = threading.Thread(target=contextvars.Context().run, args=(run,))     # a plugin's own loop: no turn behind it
    t.start()
    t.join(5)
    return out


def test_a_plugins_own_thread_that_does_not_say_is_taken_as_private(far):
    out = _in_a_thread(lambda: dec.ask('words of some chat', YESNO))
    assert 'never go to a cloud decider' in str(out['error']) and far.calls == []
    assert _in_a_thread(lambda: dec.decide('words of some chat', YESNO)) == {'value': None}
    assert dec._stats['refused'] >= 2


def test_a_caller_that_says_whose_words_they_are_is_believed(far):
    assert 'value' in _in_a_thread(lambda: dec.ask('a game board', YESNO, private=False)) and len(far.calls) == 1
    out = _in_a_thread(lambda: dec.ask("a private chat's line", YESNO, private=True))
    assert 'error' in out and len(far.calls) == 1


def test_inside_a_turn_the_turn_says_it(far):
    from core.chat.function_manager import scope_private, tool_context

    def turn(private):
        tool_context.set({'chat': 'desk', 'channel': 'chat'})
        scope_private.set(private)
        return dec.decide('her words', YESNO)
    assert contextvars.Context().run(turn, False) is not None and len(far.calls) == 1
    assert contextvars.Context().run(turn, True) is None and len(far.calls) == 1

    def says_private_in_a_public_turn():
        tool_context.set({'chat': 'desk'})
        scope_private.set(False)
        return dec.decide("another chat's private words", YESNO, private=True)
    assert contextvars.Context().run(says_private_in_a_public_turn) is None and len(far.calls) == 1


def test_a_near_decider_answers_private_words_and_they_are_never_logged(rig, monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'DECISION_LOG', True)
    monkeypatch.setattr('core.paths.user', lambda name: tmp_path / name)
    assert _in_a_thread(lambda: dec.decide('a private line', YESNO)).get('value')       # not said = private: still answered here
    assert not (tmp_path / 'decisions').exists()
    assert dec.decide('a game board', YESNO, private=False, caller='ville')
    row = json.loads((tmp_path / 'decisions' / time.strftime('%Y-%m.jsonl')).read_text().strip())
    assert row['state'] == 'a game board' and row['caller'] == 'ville'


def test_an_llm_card_is_near_by_its_private_tick_not_by_its_address(rig, monkeypatch):
    """127.0.0.1 with no tick is a relay or a tunnel to somewhere else."""
    card = {'template': 'openai', 'base_url': 'http://127.0.0.1:8080/v1',
            'capabilities': {'decisions': {'enabled': True, 'model': 'kev-4b'}}}
    monkeypatch.setattr(config, 'LLM_CUSTOM_PROVIDERS', {'relay': dict(card), 'mine': dict(card, is_local=True)})
    assert wire.LLMHostDecider('relay').is_far is True
    assert wire.LLMHostDecider('mine').is_far is False
    assert wire.LLMHostDecider('gone').is_far is True
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'llm:relay')
    assert 'error' in _in_a_thread(lambda: dec.ask('a private line', YESNO)) and rig.calls == []


def test_the_test_button_says_its_words_are_nobodys():
    src = (ROOT / 'core/routes/decisions.py').read_text(encoding='utf-8')
    assert src.count('private=False') == 2 and src.count("caller='settings-test'") == 2


# --- a decider that is gone ----------------------------------------------------------------------

class Mood(BaseDecider):
    PROVIDER_ID = 'mood'
    said = None

    def decide(self, state, questions, images, timeout):
        if self.said is not None:
            return self.said
        return {qid: base.finish(q, p_true=0.9) for qid, q in questions.items()}


def test_a_decider_whose_plugin_is_gone_stops_answering(rig, monkeypatch):
    assert dec.decision_registry.register_plugin('mood', Mood, 'Mood', 'moodplugin') is True
    try:
        monkeypatch.setattr(config, 'DECISION_PROVIDER', 'mood')
        assert _ask(YESNO)['q']['pick'] is True
        assert isinstance(dec._cached[1], Mood)
        dec.decision_registry.unregister_plugin('moodplugin')
        with pytest.raises(DecisionError, match='is not there'):
            _ask(YESNO)
        assert dec.decide('x', YESNO, private=False) is None
        assert dec._cached == (None, None), "the instance made while it was there is let go"
        assert dec.status()['known'] is False and dec.status()['available'] is False
    finally:
        dec.decision_registry.unregister_plugin('moodplugin')


def test_a_registration_that_was_refused_says_so(rig):
    assert dec.decision_registry.register_plugin('llm:sneaky', Mood, 'x', 'p') is False
    assert dec.decision_registry.register_plugin('notone', dict, 'x', 'p') is False
    assert dec.decision_registry.register_plugin('systemone', Mood, 'x', 'p') is False      # a core provider's key
    assert dec.decision_registry.get_entry('systemone')['class'] is wire.SystemOneDecider
    loader = (ROOT / 'core/plugin_loader.py').read_text(encoding='utf-8')
    assert ("if registry.register_plugin(prov_key, provider_class, display_name, name, **extra) is not False:\n"
            "                        registered.append((system_name, prov_key))") in loader


@pytest.mark.parametrize('junk', [
    None, [], 'yes', 42, {'q': None}, {'q': 'eat'}, {'q': {}}, {'q': {'type': 'choice', 'pick': 'eat'}},
    {'q': {'type': 'noul', 'pick': True, 'p_true': 0.9, 'top_p': 0.9, 'confidence': 0.9}},      # another type's answer
    {'q': {'type': 'choice', 'pick': 'pizza', 'probs': {'pizza': 1.0}, 'top_p': 1.0, 'confidence': 1.0}},
    {'other': {'type': 'choice', 'pick': 'eat', 'probs': {'eat': 1.0}, 'top_p': 1.0, 'confidence': 1.0}},
])
def test_a_plugins_junk_never_leaves_the_door(rig, monkeypatch, junk):
    dec.decision_registry.register_plugin('mood', Mood, 'Mood', 'moodplugin')
    try:
        monkeypatch.setattr(config, 'DECISION_PROVIDER', 'mood')
        monkeypatch.setattr(Mood, 'said', junk)
        assert dec.decide('x', PICK, private=False) is None
        assert dec.choice('x', 'What next?', ['eat', 'drink'], private=False) is None
    finally:
        dec.decision_registry.unregister_plugin('moodplugin')


def test_sample_draws_from_an_answer_and_gives_none_for_anything_else():
    answer = base.finish(PICK['q'], probs={'eat': 0.2, 'drink': 0.8})
    assert dec.sample(answer, rng=type('R', (), {'random': staticmethod(lambda: 0.5)})) == 'drink'
    for junk in (None, {}, {'type': 'choice'}, {'type': 'noul'}, 'eat', {'type': 'choice', 'probs': {'a': 'x'}, 'pick': 'a'}):
        assert dec.sample(junk) is None


# --- the Decisions tab's own key goes where it was saved for --------------------------------------

def test_a_key_saved_for_google_does_not_ride_to_the_lan_server_switched_to(rig, monkeypatch):
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'gemini')
    monkeypatch.setattr(config, 'DECISION_API_URL', '')
    rig.keys.held['decision'] = 'google-key'
    wire.key_saved()                                        # as the settings route does once the save has landed
    assert rig.keys.held['decision_for'] == 'https://generativelanguage.googleapis.com'
    rig.queue.append(Resp(200, {'answers': {'q': {'type': 'noul', 'noul': 0.9}}}))
    _ask(YESNO)
    assert rig.calls[-1]['headers'] == {'x-goog-api-key': 'google-key'}

    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'systemone')
    monkeypatch.setattr(config, 'DECISION_API_URL', LAN)
    dec._cached = (None, None)
    _ask(YESNO)
    assert rig.calls[-1]['url'].startswith('http://192.168.1.50:1234/') and rig.calls[-1]['headers'] == {}
    assert 'the saved key is not sent: it was saved for https://generativelanguage.googleapis.com' in dec.status()['describe']

    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'gemini')       # and back: it is still its key
    monkeypatch.setattr(config, 'DECISION_API_URL', '')
    dec._cached = (None, None)
    _ask(YESNO)
    assert rig.calls[-1]['headers'] == {'x-goog-api-key': 'google-key'}


def test_a_key_saved_before_this_rule_is_taken_as_saved_for_the_address_in_use(rig):
    rig.keys.held['decision'] = 'old-key'
    _ask(YESNO)
    assert rig.calls[-1]['headers'] == {'Authorization': 'Bearer old-key'}
    assert rig.keys.held['decision_for'] == 'http://192.168.1.50:1234'


def test_a_new_address_typed_over_the_old_one_does_not_get_the_old_servers_key(rig, monkeypatch):
    rig.keys.held.update({'decision': 'lan-key', 'decision_for': 'http://192.168.1.50:1234'})
    monkeypatch.setattr(config, 'DECISION_API_URL', CLOUD)
    _ask(YESNO)
    assert rig.calls[-1]['url'].startswith('https://decide.example.com/') and rig.calls[-1]['headers'] == {}
    assert wire.manual_key('http://192.168.1.50:1234/v1/systemone') == ('lan-key', '')
    # the same host over https is the same server; a key saved for https never rides over http
    rig.keys.held['decision_for'] = 'https://decide.example.com'
    assert wire.manual_key('http://decide.example.com/v1') == ('', 'https://decide.example.com')
    assert wire.manual_key('https://DECIDE.example.com/v1/decisions') == ('lan-key', '')


class Cloudy(BaseDecider):
    PROVIDER_ID = 'cloudy'              # calls a cloud API from decide(), names no url()

    def decide(self, state, questions, images, timeout):
        return {qid: base.finish(q, p_true=0.9) for qid, q in questions.items()}


def test_a_plugins_decider_is_far_unless_its_manifest_says_it_runs_here(rig, monkeypatch):
    dec.decision_registry.register_plugin('cloudy', Cloudy, 'Cloudy', 'cloudplugin')
    dec.decision_registry.register_plugin('homey', Cloudy, 'Homey', 'homeplugin', is_local=True)
    try:
        monkeypatch.setattr(config, 'DECISION_PROVIDER', 'cloudy')
        assert 'never go to a cloud decider' in str(_in_a_thread(lambda: dec.ask('a private line', YESNO))['error'])
        assert dec.decide('a game board', YESNO, private=False)
        monkeypatch.setattr(config, 'DECISION_PROVIDER', 'homey')
        assert _in_a_thread(lambda: dec.ask('a private line', YESNO)).get('value')
    finally:
        dec.decision_registry.unregister_plugin('cloudplugin')
        dec.decision_registry.unregister_plugin('homeplugin')


def test_the_settings_routes_tie_the_key_once_the_whole_save_has_landed():
    src = (ROOT / 'core/routes/settings.py').read_text(encoding='utf-8')
    batch = src[src.index('service_keys_saved = set()'):]
    assert batch.index('settings.persist(persisted_keys)') < batch.index('_decision_key_saved(service_keys_saved)')
    assert "_decision_key_saved({key})" in src
    detect = (ROOT / 'core/routes/decisions.py').read_text(encoding='utf-8')
    assert 'wire.manual_key(base)[0]' in detect and "get_service_api_key('decision')" not in detect


# --- words a person reads --------------------------------------------------------------------------

def test_a_name_and_password_in_the_address_are_never_shown(rig, monkeypatch):
    monkeypatch.setattr(config, 'DECISION_API_URL', 'http://admin:hunter2@192.168.1.50:1234/v1')
    assert 'hunter2' not in dec.status()['describe'] and '192.168.1.50:1234' in dec.status()['describe']
    rig.queue.append(Resp(500, 'boom'))
    with pytest.raises(DecisionError) as e:
        _ask(YESNO)
    assert 'hunter2' not in str(e.value) and '192.168.1.50:1234 said 500' in str(e.value)
    rig.queue.append(ConnectionError('HTTPConnectionPool(host=...): Max retries exceeded (Caused by NewConnectionError('
                                     "'<urllib3.connection.HTTPConnection object at 0x7f>: Failed: [Errno 111] Connection refused'))"))
    with pytest.raises(DecisionError) as e:
        _ask(YESNO)
    assert str(e.value) == 'could not reach 192.168.1.50:1234: nothing is listening there'


@pytest.mark.parametrize('error, words', [
    (OSError('[Errno -2] Name or service not known'), 'that name was not found'),
    (type('SSLError', (Exception,), {})('certificate verify failed'), 'its certificate was not accepted'),
    (OSError('Network is unreachable'), 'the network has no way there'),
    (RuntimeError('<object at 0x7f3>'), 'RuntimeError'),
])
def test_why_a_server_was_not_reached_is_a_few_words(error, words):
    assert wire._unreached(error) == words


# --- a model that cannot see -----------------------------------------------------------------------

PNG = b'\x89PNG\r\n\x1a\n' + b'0' * 10


@pytest.mark.parametrize('said', ['image too large (max 4 MB)', 'rate limit reached for image input',
                                  'could not decode the image you sent', 'Cannot process this image: too large',
                                  'image/gif not supported, send PNG or JPEG'])
def test_an_error_that_only_mentions_an_image_does_not_blind_the_model(rig, monkeypatch, said):
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'openai')
    rig.queue.append(Resp(400, {'error': {'message': said}}))
    with pytest.raises(DecisionError):
        _ask(PICK, images=[PNG])
    assert wire._BLIND == {}
    rig.queue.append(Resp(200, {'answers': [{'name': 'q', 'type': 'choice',
                                             'probabilities': [{'value': 'eat', 'probability': 1.0}]}]}))
    assert _ask(PICK, images=[PNG])['q']['pick'] == 'eat'


def test_a_model_that_says_it_cannot_see_is_not_asked_again_for_a_while(rig, monkeypatch):
    monkeypatch.setattr(config, 'DECISION_PROVIDER', 'openai')
    rig.queue.append(Resp(400, {'error': {'message': 'This model does not support image input.'}}))
    with pytest.raises(DecisionError, match="can't see images"):
        _ask(PICK, images=[PNG])
    sent = len(rig.calls)
    with pytest.raises(DecisionError, match="can't see images"):
        _ask(PICK, images=[PNG])
    assert len(rig.calls) == sent
    (key,) = wire._BLIND
    wire._BLIND[key] -= wire.BLIND_S + 1                    # ten minutes on: a model swapped on that address may see
    rig.queue.append(Resp(200, {'answers': [{'name': 'q', 'type': 'choice',
                                             'probabilities': [{'value': 'drink', 'probability': 1.0}]}]}))
    assert _ask(PICK, images=[PNG])['q']['pick'] == 'drink' and wire._BLIND == {}


# --- the log and the caps --------------------------------------------------------------------------

def test_a_months_log_stops_at_its_cap_and_says_so_once_a_row(rig, monkeypatch, tmp_path):
    monkeypatch.setattr(config, 'DECISION_LOG', True)
    monkeypatch.setattr('core.paths.user', lambda name: tmp_path / name)
    monkeypatch.setattr(guard, 'LOG_MAX_MB', 0.0005)        # about 500 bytes
    for _ in range(12):
        dec.decide('a game board ' * 10, YESNO, private=False)
    path = tmp_path / 'decisions' / time.strftime('%Y-%m.jsonl')
    assert 500 <= path.stat().st_size < 1200
    assert [row[0] for row in rig.said] == ["Decisions: this month's log is full"], "said once, not at every call past it"
    assert all(len(json.loads(line)) for line in path.read_text().splitlines())      # every line whole


def test_the_caps_are_set_from_a_signed_in_browser_only():
    homes = json.loads((ROOT / 'core/settings_homes.json').read_text(encoding='utf-8'))
    assert {'DECISION_SOFT_CAP', 'DECISION_HARD_CAP', 'DECISION_LOG', 'DECISION_API_URL'} <= set(homes['browser_only'])
