"""ONE provider resolver — contract suite (2026-09-21).

core/chat/llm_providers/resolve.py replaced six hand-rolled copies of
"pin → running provider". Record: tmp/provider-resolver-20260921.md.
Every lane ports onto resolve() behind these tests; a row here is the
contract each copy used to keep (or drift from) on its own.
"""
import contextlib
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import core.api_fastapi  # noqa: F401 — settles the import order for route modules
import core.chat.llm_providers as lp
from core.chat.llm_providers import resolve as rz
from core.chat.llm_providers.resolve import (
    GLOBAL, LLMDisabled, NoProvidersAvailable, PrivacyRefused, ProviderRefused,
    ProviderUnavailable, Selection, resolve)

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    rz.clear_health_cache()
    import config
    monkeypatch.setattr(config, 'LLM_PROVIDERS', {'claude': {'enabled': True}}, raising=False)
    monkeypatch.setattr(config, 'LLM_CUSTOM_PROVIDERS',
                        {'lanbox': {'enabled': True, 'is_local': True, 'display_name': 'LAN Box'}},
                        raising=False)
    monkeypatch.setattr(config, 'LLM_FALLBACK_ORDER', ['claude', 'lanbox'], raising=False)
    monkeypatch.setattr(config, 'LLM_REQUEST_TIMEOUT', 240.0, raising=False)
    yield
    rz.clear_health_cache()


def _prov(model='m', healthy=True, sees=True):
    p = MagicMock()
    p.model = model
    p.health_check.return_value = healthy
    type(p).supports_images = property(lambda self: sees)
    return p


# ── exits ────────────────────────────────────────────────────────────────────

def test_every_refusal_is_a_connection_error():
    for cls in (LLMDisabled, PrivacyRefused, ProviderUnavailable, NoProvidersAvailable):
        assert issubclass(cls, ProviderRefused) and issubclass(cls, ConnectionError)


def test_none_is_loud_everywhere(monkeypatch):
    by_key = MagicMock(); first = MagicMock()
    monkeypatch.setattr(lp, 'get_provider_by_key', by_key)
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    with pytest.raises(LLMDisabled, match='set to None'):
        resolve('none')
    assert not by_key.called and not first.called


def test_primary_normalizes_blank_to_auto(monkeypatch):
    first = MagicMock(return_value=('claude', _prov()))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    for raw in ('', None, '  '):
        assert resolve(raw).key == 'claude'


# ── prompt gate ──────────────────────────────────────────────────────────────

def test_prompt_gate_blocks_private_prompt_on_public_turn(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock())
    with patch('core.prompts.get_prompt', return_value={'content': 'x', 'privacy_required': True}):
        with pytest.raises(PrivacyRefused, match='marked private'):
            resolve('lanbox', prompt_name='secret')


def test_prompt_gate_runs_before_the_none_sentinel():
    with patch('core.prompts.get_prompt', return_value={'privacy_required': True}):
        with pytest.raises(PrivacyRefused):
            resolve('none', prompt_name='secret')


def test_prompt_gate_passes_when_turn_is_private(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov()))
    with patch('core.prompts.get_prompt', return_value={'privacy_required': True}):
        assert resolve('lanbox', private=True, prompt_name='secret', health='skip').key == 'lanbox'


@contextlib.contextmanager
def _store(default_private, **named):
    """A prompt store: `default` (the outfit the person wears) and named ones.
    (Both names of the reader: the gate asks core.prompts, the outfit rule
    beside it asks core.prompt_crud.)"""
    def get_prompt(name):
        if name == 'default':
            return {'name': 'default', 'type': 'assembled', 'content': 'worn', 'privacy_required': default_private}
        return named.get(name)
    with patch('core.prompts.get_prompt', side_effect=get_prompt), \
         patch('core.prompt_crud.get_prompt', side_effect=get_prompt):
        yield


def test_prompt_gate_the_worn_outfit_never_refuses_an_ordinary_chats_turn(monkeypatch):
    """GLOBAL = the chat has no prompt of its own: its turn wears `default`
    (core/brain.py). While the person wears a private outfit, an ordinary
    chat's turn wears the factory one (prompts.default_for) and answers. It
    was refused: the kitchen speaker went quiet while they sat in a private
    chat (Krem 2026-12-09: "we wear the factory outfit")."""
    from core import prompt_crud
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov()))
    with _store(default_private=True):
        for name in (GLOBAL, 'default', 'gone'):          # no name, `default` by name, a name that is not there
            assert resolve('lanbox', prompt_name=name, health='skip').key == 'lanbox'
            assert resolve('lanbox', private=True, prompt_name=name, health='skip').key == 'lanbox'
        assert prompt_crud.default_for(False).get('factory') is True and not prompt_crud.default_for(False)['privacy_required']
        assert prompt_crud.default_for(True) == {'name': 'default', 'type': 'assembled', 'content': 'worn', 'privacy_required': True}
    with _store(default_private=False):
        assert resolve('lanbox', prompt_name=GLOBAL, health='skip').key == 'lanbox'
        assert prompt_crud.default_for(False)['content'] == 'worn', "an ordinary outfit is worn as it is"


def test_prompt_gate_a_named_private_prompt_still_refuses_an_ordinary_chat(monkeypatch):
    """Only `default` changed. A chat that NAMES a private preset says so itself."""
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov()))
    with _store(default_private=False, diary={'name': 'diary', 'type': 'assembled', 'content': 'd', 'privacy_required': True}):
        with pytest.raises(PrivacyRefused):
            resolve('lanbox', prompt_name='diary')
        assert resolve('lanbox', private=True, prompt_name='diary', health='skip').key == 'lanbox'


def test_prompt_gate_no_prompt_at_all_is_not_private(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov()))
    with patch('core.prompts.get_prompt', return_value=None):
        assert resolve('lanbox', prompt_name='gone', health='skip').key == 'lanbox'


def test_prompt_gate_internal_error_blocks():
    with patch('core.prompts.get_prompt', side_effect=RuntimeError('boom')):
        with pytest.raises(PrivacyRefused, match='blocked to be safe'):
            resolve('lanbox', prompt_name='secret')


def test_no_prompt_name_means_no_gate(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov()))
    with patch('core.prompts.get_prompt', side_effect=AssertionError('must not be called')):
        assert resolve('lanbox', health='skip').key == 'lanbox'


# ── pinned ───────────────────────────────────────────────────────────────────

def test_private_turn_refuses_cloud_pin_before_any_registry_touch(monkeypatch):
    by_key = MagicMock(); monkeypatch.setattr(lp, 'get_provider_by_key', by_key)
    with pytest.raises(PrivacyRefused, match='private'):
        resolve('claude', private=True)
    assert not by_key.called


def test_private_turn_allows_local_pin(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov()))
    assert resolve('lanbox', private=True, health='skip').key == 'lanbox'


def test_is_local_metadata_explosion_fails_closed(monkeypatch):
    class Boom:
        def get(self, *a, **k):
            raise RuntimeError('metadata exploded')
    monkeypatch.setattr(lp, 'PROVIDER_METADATA', Boom())
    with pytest.raises(PrivacyRefused, match='to be safe'):
        resolve('claude', private=True)


def test_unavailable_pin_raises_and_never_falls_back_to_auto(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=None))
    first = MagicMock(); monkeypatch.setattr(lp, 'get_first_available_provider', first)
    import config
    monkeypatch.setattr(config, 'LLM_PROVIDERS', {'claude': {'enabled': False}}, raising=False)
    with pytest.raises(ProviderUnavailable, match='turned off. Turn it on in Settings'):
        resolve('claude')
    with pytest.raises(ProviderUnavailable, match="isn't set up anymore"):
        resolve('nosuch')
    assert not first.called


def test_pin_passes_model_override_and_timeout(monkeypatch):
    by_key = MagicMock(return_value=_prov()); monkeypatch.setattr(lp, 'get_provider_by_key', by_key)
    sel = resolve('claude', 'claude-opus-5', timeout=20, health='skip')
    assert sel.model == 'claude-opus-5' and sel.effective_model == 'claude-opus-5'
    assert by_key.call_args.args[2] == 20.0 and by_key.call_args.kwargs['model_override'] == 'claude-opus-5'
    resolve('claude', timeout=0, health='skip')
    assert by_key.call_args.args[2] == 240.0          # 0 / None → config default
    resolve('claude', timeout='junk', health='skip')
    assert by_key.call_args.args[2] == 240.0


def test_pinned_health_verdict_is_cached_and_shared(monkeypatch):
    p = _prov(); monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=p))
    resolve('claude'); resolve('claude')
    assert p.health_check.call_count == 1 and 'claude' in rz._HEALTH_CACHE
    rz._HEALTH_CACHE['claude'] = time.time() - 1            # expired
    resolve('claude')
    assert p.health_check.call_count == 2


def test_pinned_failed_probe_raises_and_is_never_cached(monkeypatch):
    p = _prov(healthy=False); monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=p))
    with pytest.raises(ProviderUnavailable, match='set to Claude only'):
        resolve('claude')
    assert 'claude' not in rz._HEALTH_CACHE


def test_health_modes(monkeypatch):
    p = _prov(); monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=p))
    resolve('claude', health='skip'); resolve('claude', health='skip')
    assert p.health_check.call_count == 0
    resolve('claude', health='probe'); resolve('claude', health='probe')
    assert p.health_check.call_count == 2


def test_pinned_blind_provider_refused_when_images_required(monkeypatch):
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov(sees=False)))
    with pytest.raises(ProviderUnavailable, match="can't see images"):
        resolve('claude', require_images=True, health='skip')
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov(sees=True)))
    assert resolve('claude', require_images=True, health='skip').key == 'claude'


# ── auto ─────────────────────────────────────────────────────────────────────

def test_auto_passes_privacy_cache_timeout_and_drops_the_override(monkeypatch):
    first = MagicMock(return_value=('claude', _prov('default-m')))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    for flag in (True, False):
        sel = resolve('auto', 'stale-model', private=flag, timeout=20)
        kw = first.call_args.kwargs
        assert kw['force_privacy'] is flag
        assert kw['health_cache'] is rz._HEALTH_CACHE
        assert first.call_args.args[2] == 20.0            # per-chat timeout reaches auto too
        assert sel.model == '' and sel.effective_model == 'default-m'


def test_auto_skip_health_passes_probe_false(monkeypatch):
    first = MagicMock(return_value=('claude', _prov()))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    resolve('auto', health='skip', require_images=True)
    kw = first.call_args.kwargs
    assert kw['probe'] is False and kw['health_cache'] is None and kw['require_images'] is True


def test_auto_nothing_available_raises(monkeypatch):
    monkeypatch.setattr(lp, 'get_first_available_provider', MagicMock(return_value=None))
    with pytest.raises(NoProvidersAvailable, match='No LLM is turned on'):
        resolve('auto')


def test_auto_uses_fallback_order_or_the_map(monkeypatch):
    first = MagicMock(return_value=('claude', _prov()))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    resolve('auto')
    assert first.call_args.args[1] == ['claude', 'lanbox']
    resolve('auto', fallback_order=['lanbox'])
    assert first.call_args.args[1] == ['lanbox']


# ── registry extensions the auto path relies on ──────────────────────────────

def test_registry_scan_skips_blind_candidates_when_images_required():
    blind, sighted = _prov(sees=False), _prov(sees=True)
    cfg = {'b': {'enabled': True}, 's': {'enabled': True}}
    with patch.object(lp.provider_registry, 'get_provider_by_key',
                      side_effect=lambda k, *a, **kw: {'b': blind, 's': sighted}[k]):
        assert lp.provider_registry.get_first_available_provider(cfg, ['b', 's'], 10.0, require_images=True)[0] == 's'
        assert lp.provider_registry.get_first_available_provider(cfg, ['b', 's'], 10.0)[0] == 'b'


def test_registry_scan_probe_false_never_health_checks():
    p = _prov(healthy=False)
    cfg = {'a': {'enabled': True}}
    with patch.object(lp.provider_registry, 'get_provider_by_key', return_value=p):
        assert lp.provider_registry.get_first_available_provider(cfg, ['a'], 10.0, probe=False)[0] == 'a'
        assert lp.provider_registry.get_first_available_provider(cfg, ['a'], 10.0) is None
    assert p.health_check.call_count == 1


# ── helpers ──────────────────────────────────────────────────────────────────

def test_is_local_and_display_name():
    assert rz.is_local('lanbox') is True and rz.is_local('claude') is False and rz.is_local('nope') is False
    assert rz.display_name('lanbox') == 'LAN Box' and rz.display_name('nope') == 'nope'
    assert rz.display_name('auto') == 'auto' and rz.display_name('') == 'auto'
    assert rz.providers_config()['lanbox']['is_local'] is True


def test_selection_effective_model():
    p = _prov('provider-default')
    assert Selection('k', p, '').effective_model == 'provider-default'
    assert Selection('k', p, 'pin').effective_model == 'pin'
    assert Selection('lanbox', p).display_name == 'LAN Box'


# ── the web-chat door is a thin wrapper ──────────────────────────────────────

def _chat_skeleton(chat_settings):
    from core.chat.chat import LLMChat
    with patch.object(LLMChat, '__init__', lambda self: None):
        chat = LLMChat()
    chat.session_manager = MagicMock()
    chat.session_manager.get_chat_settings.return_value = chat_settings
    return chat


def test_chat_select_provider_hands_its_settings_to_resolve(monkeypatch):
    seen = {}

    def fake(primary, model='', **kw):
        seen.update(primary=primary, model=model, **kw)
        return Selection(primary, _prov(), model)
    monkeypatch.setattr(rz, 'resolve', fake)
    chat = _chat_skeleton({'llm_primary': 'lanbox', 'llm_model': 'q', 'private_chat': True,
                           'prompt': 'secret', 'llm_request_timeout': '20'})
    assert chat._select_provider()[0] == 'lanbox' and chat._select_provider()[2] == 'q'
    assert seen['private'] is True and seen['prompt_name'] == 'secret' and seen['timeout'] == 20.0
    chat = _chat_skeleton({'llm_primary': 'auto'})
    chat._select_provider()
    assert seen['prompt_name'] is GLOBAL and seen['timeout'] == 0.0


def test_chat_py_carries_no_copy_of_the_resolver():
    src = (ROOT / 'core/chat/chat.py').read_text(encoding='utf-8')
    for needle in ('get_first_available_provider(', 'get_provider_by_key(', '_pinned_health_cache',
                   'PROVIDER_METADATA'):
        assert needle not in src, needle


# ═════════════════════════════════════════════════════════════════════════════
# WAVE 2 — the ported lanes, behaviorally (not tripwires). Each lane hands its
# own pin + privacy answer to resolve() and never re-implements the rule.
# ═════════════════════════════════════════════════════════════════════════════

def _ctx(requires_privacy, task_settings):
    from core.continuity.execution_context import ExecutionContext
    ctx = ExecutionContext.__new__(ExecutionContext)
    ctx.task_settings = task_settings
    ctx._prompt_privacy_required = requires_privacy
    return ctx


def test_continuity_auto_drops_the_task_model_and_passes_the_chat_timeout(monkeypatch):
    first = MagicMock(return_value=('claude', _prov('claude-default')))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    ctx = _ctx(False, {'prompt': 'p', 'provider': 'auto', 'model': 'stale-qwen', 'llm_request_timeout': 20})
    key, prov, override = ctx._resolve_provider()
    assert key == 'claude' and override == ''                      # V4: no stale pin rides to auto's pick
    assert first.call_args.args[2] == 20.0                          # V5/D6: chat timeout reaches continuity
    assert first.call_args.kwargs['force_privacy'] is False


def test_continuity_pinned_carries_model_and_task_privacy(monkeypatch):
    by_key = MagicMock(return_value=_prov()); monkeypatch.setattr(lp, 'get_provider_by_key', by_key)
    key, prov, override = _ctx(True, {'prompt': 'p', 'provider': 'lanbox', 'model': 'q'})._resolve_provider()
    assert (key, override) == ('lanbox', 'q') and by_key.call_args.kwargs['model_override'] == 'q'
    with pytest.raises(ConnectionError, match='requires privacy'):
        _ctx(True, {'prompt': 'p', 'provider': 'claude', 'model': ''})._resolve_provider()


def test_continuity_event_payload_override_is_retired(monkeypatch):
    # S0 doors 2026-09-21: the task's provider IS the brain. A daemon payload
    # carrying llm_primary/llm_model (Discord's Reply LLM) no longer beats the
    # task's dropdown — that override was the 1pm "good morning!" class.
    from core.continuity import executor as ex
    by_key = MagicMock(return_value=_prov()); monkeypatch.setattr(lp, 'get_provider_by_key', by_key)
    token = ex.current_event_data.set({'llm_primary': 'lanbox', 'llm_model': 'ev-model'})
    try:
        key, _, override = _ctx(False, {'prompt': 'p', 'provider': 'claude', 'model': 'task-model'})._resolve_provider()
    finally:
        ex.current_event_data.reset(token)
    assert (key, override) == ('claude', 'task-model')


def test_game_seat_never_reads_the_operators_web_chat(monkeypatch):
    import sys
    plugin_dir = str(ROOT / 'core' / 'plugins' / 'game-room')
    if plugin_dir not in sys.path:
        sys.path.insert(0, plugin_dir)
    import gameroom_core
    import core.api_fastapi as api
    system = MagicMock()
    monkeypatch.setattr(api, 'get_system', lambda: system)
    first = MagicMock(return_value=('claude', _prov()))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    assert gameroom_core._get_provider(None) is first.return_value[1]
    assert not system.llm_chat._select_provider.called
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=_prov('qwen')))
    info = gameroom_core.provider_info('lanbox', '')                 # dry run: friendly name + effective model
    assert info == {'provider': 'lanbox', 'display_name': 'LAN Box', 'model': 'qwen'}
    # a dead pin is terminal — no auto fallback, no web chat
    monkeypatch.setattr(lp, 'get_provider_by_key', MagicMock(return_value=None))
    first.reset_mock()
    assert gameroom_core._get_provider('claude') is None
    assert not first.called and not system.llm_chat._select_provider.called


# ── Auto works hardest (Teri's report, 2026-10-23) ──────────────────────────

def test_auto_tries_a_provider_missing_from_the_saved_order(monkeypatch):
    import config
    monkeypatch.setattr(config, 'LLM_FALLBACK_ORDER', ['claude'], raising=False)
    first = MagicMock(return_value=('lanbox', _prov()))
    monkeypatch.setattr(lp, 'get_first_available_provider', first)
    resolve('auto')
    assert first.call_args.args[1] == ['claude', 'lanbox']


def test_auto_finding_nothing_says_why_per_provider(monkeypatch):
    sick = _prov(healthy=False)
    sick.last_health_error = 'APITimeoutError'
    sick.health_check_timeout = 0.3
    monkeypatch.setattr(lp.provider_registry, 'get_provider_by_key', lambda k, *a, **kw: sick)
    import config
    monkeypatch.setattr(config, 'LLM_PROVIDERS', {'claude': {'enabled': False}}, raising=False)
    with pytest.raises(NoProvidersAvailable) as e:
        resolve('auto')
    msg = str(e.value)
    assert 'APITimeoutError' not in msg                    # class names stay in the log
    assert "LAN Box didn't answer in 0.3 s" in msg and 'Health timeout' in msg


# ── User words: the fix first, in the UI's own labels ───────────────────────
def test_auto_words_leads_with_the_one_fix():
    from core.chat.llm_providers.resolve import auto_words
    off = [('claude', 'off'), ('lmstudio', 'off')]
    assert auto_words(off).startswith('No LLM is turned on') and 'switch on the right' in auto_words(off)
    left = off + [('fw', 'left out of Auto')]
    assert 'Include in Auto fallback' in auto_words(left) and 'Settings › LLM › fw' in auto_words(left)
    priv = [('claude', 'not local (private chat)')]
    assert 'Local / private server' in auto_words(priv, private=True)
    sick = [('lmstudio', 'not answering (APIConnectionError, 0.3s)')]
    assert auto_words(sick) == "No LLM that's turned on answered: LM Studio couldn't be reached (is it running?)."


def test_health_words_never_shows_a_class_name():
    from core.chat.llm_providers.resolve import health_words
    assert 'API key' in health_words('AuthenticationError HTTP 401')
    assert 'out of credits' in health_words('APIStatusError HTTP 402')
    assert 'running' in health_words('APIConnectionError')
    assert health_words('') == "didn't answer"


def test_auto_skips_a_provider_that_cannot_name_a_model(monkeypatch):
    blank = _prov(model='')
    blank.ensure_model.return_value = False
    monkeypatch.setattr(lp.provider_registry, 'get_provider_by_key', lambda k, *a, **kw: blank)
    # 2026-11-08: a server that answered with no model is named first, as waiting
    with pytest.raises(NoProvidersAvailable, match='no model ready yet'):
        resolve('auto')


def _blank_compat(base='http://127.0.0.1:1235/v1'):
    from core.chat.llm_providers import openai_compat as oc
    with patch.object(oc.OpenAICompatProvider, '__init__', lambda self, *a, **kw: None):
        p = oc.OpenAICompatProvider()
    p.base_url, p.model, p.config, p.api_key = base, '', {}, ''
    p.health_check_timeout = 0.3
    p._client = MagicMock()
    oc._FOUND_MODEL.clear()
    return oc, p


def test_blank_model_takes_the_one_lm_studio_has_loaded():
    oc, p = _blank_compat()
    resp = MagicMock(status_code=200)
    resp.json.return_value = {'data': [
        {'id': 'big-70b', 'type': 'llm', 'state': 'not-loaded'},
        {'id': 'nomic-embed', 'type': 'embeddings', 'state': 'loaded'},
        {'id': 'qwen-8b', 'type': 'llm', 'state': 'loaded'}]}
    with patch.object(oc, '_shared_http_client', return_value=MagicMock(get=MagicMock(return_value=resp))):
        assert p.ensure_model() is True
    assert p.model == 'qwen-8b'


def test_blank_model_falls_back_to_the_first_chat_model_listed():
    oc, p = _blank_compat('http://box:11434/v1')
    with patch.object(oc, '_shared_http_client', side_effect=RuntimeError('no native list')), \
         patch.object(oc.OpenAICompatProvider, 'list_models',
                      return_value=[{'id': 'all-minilm-embed', 'name': 'a'}, {'id': 'llama3', 'name': 'l'}]):
        assert p.ensure_model() is True
    assert p.model == 'llama3'
    p.model = ''
    assert p.ensure_model(fetch=False) is True and p.model == 'llama3'     # remembered: no second ask


def test_blank_model_with_nothing_served_is_refused_and_not_remembered():
    oc, p = _blank_compat()
    with patch.object(oc, '_shared_http_client', side_effect=RuntimeError('down')), \
         patch.object(oc.OpenAICompatProvider, 'list_models', return_value=None):
        assert p.ensure_model() is False
    assert not oc._FOUND_MODEL


def test_a_busy_anthropic_probe_is_not_dead_and_a_refused_key_says_so():
    """Hunt 20: the pinned Claude probe took a 429/529 as dead (a real turn's
    retries would have worked) and named every failure 'didn't answer'."""
    from types import SimpleNamespace as NS
    from core.chat.llm_providers.base import probe_failed
    from core.chat.llm_providers.resolve import health_words

    class Err(Exception):
        def __init__(self, msg, code):
            super().__init__(msg)
            self.status_code = code
    p = NS(last_health_error='')
    assert probe_failed(p, Err('overloaded', 529)) and probe_failed(p, Err('rate', 429))
    assert not probe_failed(p, Err('invalid x-api-key', 401))
    assert 'API key' in health_words(p.last_health_error)
    assert not probe_failed(p, Err('Your credit balance is too low', 400))
    assert 'credits' in health_words(p.last_health_error)
