"""user/settings.json has ONE writer (v3 rung 2, step D).

Before: eleven places renamed a temp file onto it, in three modules, two of
them with no lock, one with another temp name and no fsync; and every process
that imported `config` wrote at start-up. These tests pin what each of those
writers left in the file, on a manager built on its own temp tree, so the
funnel can be proven to leave the same.

"Boot" here is what the app itself does: build the manager, load the
credentials store, then let the manager write what its migrations found.
"""
import json
import re
import shutil
import threading
from pathlib import Path

import pytest

from core.settings_manager import SettingsManager

ROOT = Path(__file__).resolve().parent.parent


def tree(tmp_path, nested=None, text=None):
    (tmp_path / 'core').mkdir(exist_ok=True)
    shutil.copy(ROOT / 'core' / 'settings_defaults.json', tmp_path / 'core' / 'settings_defaults.json')
    (tmp_path / 'user').mkdir(exist_ok=True)
    if nested is not None:
        (tmp_path / 'user' / 'settings.json').write_text(json.dumps(nested, indent=2), encoding='utf-8')
    if text is not None:
        (tmp_path / 'user' / 'settings.json').write_text(text, encoding='utf-8')
    return tmp_path


def on_disk(tmp_path):
    return json.loads((tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8'))


def boot(tmp_path):
    """Build a manager on the tree and let it write what the app's boot writes."""
    m = SettingsManager(base_dir=tmp_path)
    m.persist_boot()
    return m


# ── the five writers the manager always had ──

def test_a_saved_key_lands_in_its_category_and_the_rest_of_the_file_stays(tmp_path):
    tree(tmp_path, {'_comment': 'mine', 'tts': {'TTS_PROVIDER': 'kokoro'}, 'a_key_of_my_own': 7})
    m = boot(tmp_path)
    m.set('DEFAULT_USERNAME', 'Ada', persist=True)
    m.set('SOMETHING_NO_DEFAULT_KNOWS', 'x', persist=True)
    disk = on_disk(tmp_path)
    assert disk['identity']['DEFAULT_USERNAME'] == 'Ada' if 'identity' in disk else any(
        isinstance(v, dict) and v.get('DEFAULT_USERNAME') == 'Ada' for v in disk.values())
    assert disk['SOMETHING_NO_DEFAULT_KNOWS'] == 'x', "a key no category claims sits at the root"
    assert disk['_comment'] == 'mine' and disk['tts'] == {'TTS_PROVIDER': 'kokoro'}
    assert m._last_mtime == (tmp_path / 'user' / 'settings.json').stat().st_mtime, "the watcher knows this write is ours"
    assert not (tmp_path / 'user' / 'settings.json.tmp').exists()


def test_a_save_never_puts_a_secret_in_the_file(tmp_path):
    tree(tmp_path, {})
    m = boot(tmp_path)
    m.set('LLM_CUSTOM_PROVIDERS', {'mine': {'template': 'openai', 'base_url': 'http://x', 'api_key': 'sk-secret'}}, persist=True)
    m.set('TTS_ELEVENLABS_API_KEY', 'el-secret', persist=True)
    text = (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8')
    assert 'sk-secret' not in text and 'el-secret' not in text
    assert on_disk(tmp_path)['llm']['LLM_CUSTOM_PROVIDERS']['mine']['base_url'] == 'http://x'


def test_removing_an_override_takes_the_key_and_an_emptied_category_out(tmp_path):
    tree(tmp_path, {'tts': {'TTS_PROVIDER': 'kokoro'}, 'identity': {'DEFAULT_USERNAME': 'Ada'}})
    m = boot(tmp_path)
    assert m.get('DEFAULT_USERNAME') == 'Ada'
    assert m.remove_user_override('DEFAULT_USERNAME') is True
    assert on_disk(tmp_path) == {'tts': {'TTS_PROVIDER': 'kokoro'}}
    assert m.get('DEFAULT_USERNAME') != 'Ada'
    assert m.remove_user_override('DEFAULT_USERNAME') is False


def test_reset_leaves_only_the_comment(tmp_path):
    tree(tmp_path, {'tts': {'TTS_PROVIDER': 'kokoro'}})
    m = boot(tmp_path)
    assert m.reset_to_defaults() is True
    assert on_disk(tmp_path) == {"_comment": "Your custom settings - edit freely or use web UI"}
    assert m.get_user_overrides() == {}


def test_an_unreadable_file_is_never_written_over_until_a_reset(tmp_path):
    tree(tmp_path, text='{"tts": {"TTS_PROVIDER": "kokoro"')          # torn
    m = boot(tmp_path)
    assert m.corrupt_error and m.forced_defaults
    assert len(list((tmp_path / 'user').glob('settings.json.bad-*'))) == 1, "a copy for the person to fix, under a name of its own"
    assert m.save() is False
    m.set('DEFAULT_USERNAME', 'Ada', persist=True)
    m.remove_user_override('DEFAULT_USERNAME')
    assert (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8') == '{"tts": {"TTS_PROVIDER": "kokoro"'
    assert m.reset_to_defaults() is True and m.corrupt_error is None
    assert m.save() is True


def test_many_threads_saving_at_once_lose_nothing(tmp_path):
    tree(tmp_path, {'identity': {'DEFAULT_USERNAME': 'Ada'}})
    m = boot(tmp_path)
    keys = [f'STORM_KEY_{i}' for i in range(8)]
    threads = [threading.Thread(target=lambda k=k: [m.set(k, n, persist=True) for n in range(12)]) for k in keys]
    threads.append(threading.Thread(target=lambda: m.remove_user_override('DEFAULT_USERNAME')))
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    disk = on_disk(tmp_path)
    assert all(disk.get(k) == 11 for k in keys), disk
    assert 'DEFAULT_USERNAME' not in json.dumps(disk)


# ── the migrations that ran when the manager was built ──

def test_a_provider_from_before_custom_providers_moves_and_keeps_its_key_for_the_credentials_store(tmp_path):
    """The key is NOT stripped by this write: the credentials store reads it
    out of the file a moment later (its own sweep), and only then is it blanked."""
    tree(tmp_path, {'llm': {'LLM_PROVIDERS': {
        'claude': {'enabled': True},
        'groq': {'provider': 'openai', 'base_url': 'https://api.groq.example/v1', 'api_key': 'gsk-legacy', 'model': 'm'}}}})
    m = boot(tmp_path)
    llm = on_disk(tmp_path)['llm']
    assert 'groq' not in llm['LLM_PROVIDERS'] and 'claude' in llm['LLM_PROVIDERS']
    assert llm['LLM_CUSTOM_PROVIDERS']['groq']['template'] == 'openai'
    assert llm['LLM_CUSTOM_PROVIDERS']['groq']['api_key'] == 'gsk-legacy'
    assert 'groq' in m.get('LLM_CUSTOM_PROVIDERS') and 'groq' not in m.get('LLM_PROVIDERS')


def test_the_old_wizard_step_becomes_setup_complete(tmp_path):
    tree(tmp_path, {'setup': {'SETUP_WIZARD_STEP': 4, '_wizard_steps': 'words'}, 'tts': {'TTS_PROVIDER': 'kokoro'}})
    m = boot(tmp_path)
    disk = on_disk(tmp_path)
    assert disk['setup'] == {'SETUP_COMPLETE': True} and disk['tts'] == {'TTS_PROVIDER': 'kokoro'}
    assert m.get('SETUP_COMPLETE') is True


def test_a_frozen_full_copy_of_the_generation_profiles_is_thinned_once(tmp_path):
    stock = json.loads((ROOT / 'core' / 'settings_defaults.json').read_text(encoding='utf-8-sig'))

    def find(d):
        for k, v in d.items():
            if k == 'MODEL_GENERATION_PROFILES':
                return v
            if isinstance(v, dict) and not k.startswith('_'):
                got = find(v)
                if got is not None:
                    return got
    profiles = json.loads(json.dumps(find(stock)))
    profiles['_comment'] = profiles.get('_comment', 'the defaults carried this')
    model = next(k for k, v in profiles.items() if isinstance(v, dict))
    profiles[model] = {**profiles[model], 'max_tokens': 123456}
    tree(tmp_path, {'llm': {'MODEL_GENERATION_PROFILES': profiles}})
    boot(tmp_path)
    assert on_disk(tmp_path)['llm']['MODEL_GENERATION_PROFILES'] == {model: {'max_tokens': 123456}}


def test_the_example_file_is_written_at_boot(tmp_path):
    tree(tmp_path)
    boot(tmp_path)
    example = json.loads((tmp_path / 'user' / 'settings.example.json').read_text(encoding='utf-8'))
    assert 'auth' not in example and example['_comment'].startswith('Example settings')
    assert not (tmp_path / 'user' / 'settings.json').exists(), "no settings file is invented for a person who set nothing"


# ── what changed in step D ──

def _listing(folder):
    return sorted((p.relative_to(folder).as_posix(), p.stat().st_mtime_ns, p.stat().st_size)
                  for p in folder.rglob('*') if p.is_file())


def test_building_a_manager_writes_nothing(tmp_path):
    """Every process that imports `config` builds one: the runner with
    pre-update code, the Kokoro child beside the running app, a dev tool. Each
    used to write an example file and run the migrations' writes."""
    tree(tmp_path, {'setup': {'SETUP_WIZARD_STEP': 4}, 'stt': {'STT_ENABLED': True}, 'tts': {'TTS_ENABLED': True},
                    'llm': {'LLM_PROVIDERS': {'groq': {'provider': 'openai', 'base_url': 'https://g.example', 'api_key': 'k'}}}})
    before = _listing(tmp_path / 'user')
    m = SettingsManager(base_dir=tmp_path)
    assert _listing(tmp_path / 'user') == before
    # ...and it already READS the file as migrated
    assert m.get('SETUP_COMPLETE') is True and m.get('STT_PROVIDER') == 'faster_whisper' and m.get('TTS_PROVIDER') == 'kokoro'
    assert 'groq' in m.get('LLM_CUSTOM_PROVIDERS')
    assert m.persist_boot() is True
    disk = on_disk(tmp_path)
    assert disk['setup'] == {'SETUP_COMPLETE': True} and disk['stt'] == {'STT_PROVIDER': 'faster_whisper'}
    assert (tmp_path / 'user' / 'settings.example.json').exists()
    assert m.persist_boot() is False, "once"


def test_an_old_key_is_still_in_the_file_for_the_credentials_store_then_gone(tmp_path):
    """The order a boot keeps. A Fireworks provider from before custom
    providers, key in the file: one migration used to save (and a save strips
    keys) before the credentials store had read the file, and the key was
    lost. Now nothing is written until that store has it."""
    tree(tmp_path, {'llm': {'LLM_PROVIDERS': {'fireworks': {
        'provider': 'openai', 'base_url': 'https://api.fireworks.ai/inference/v1', 'api_key': 'fw-legacy'}}}})
    m = SettingsManager(base_dir=tmp_path)
    assert 'fw-legacy' in (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8'), "still there to be read"
    assert m.forget_secrets(llm=True) is True            # what the credentials store asks for once it holds the key
    m.persist_boot()
    text = (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8')
    assert 'fw-legacy' not in text
    fireworks = on_disk(tmp_path)['llm']['LLM_CUSTOM_PROVIDERS']['fireworks']
    assert fireworks['template'] == 'openai' and '{session}' in json.dumps(fireworks['extra_body'])
    assert 'fw-legacy' not in json.dumps(m.get('LLM_CUSTOM_PROVIDERS')) and 'fw-legacy' not in json.dumps(m.get_user_overrides())


@pytest.mark.parametrize('nested', [
    {'llm': {'LLM_PROVIDERS': {'claude': {'api_key': 'sk-1'}}, 'LLM_CUSTOM_PROVIDERS': {'mine': {'template': 'openai', 'api_key': 'sk-2'}}},
     'stt': {'STT_FIREWORKS_API_KEY': 'sk-3'}, 'tts': {'TTS_PROVIDER': 'kokoro', 'TTS_ELEVENLABS_API_KEY': 'sk-4'}},
    {'LLM_PROVIDERS': {'claude': {'api_key': 'sk-1'}}, 'LLM_CUSTOM_PROVIDERS': {'mine': {'template': 'openai', 'api_key': 'sk-2'}},
     'STT_FIREWORKS_API_KEY': 'sk-3', 'TTS_ELEVENLABS_API_KEY': 'sk-4'},                        # an old flat file
])
def test_forget_secrets_blanks_the_file_and_the_memory(tmp_path, nested):
    tree(tmp_path, nested)
    m = boot(tmp_path)
    assert m.forget_secrets(llm=True, services=('STT_FIREWORKS_API_KEY', 'TTS_ELEVENLABS_API_KEY', 'EMBEDDING_API_KEY')) is True
    text = (tmp_path / 'user' / 'settings.json').read_text(encoding='utf-8')
    assert not any(f'sk-{n}' in text for n in range(1, 5)), text
    assert 'mine' in text and 'claude' in text, "only the keys go"
    for layer in (m._config, m._user):
        assert not any(f'sk-{n}' in json.dumps(layer, default=str) for n in range(1, 5))
    assert m._last_mtime == (tmp_path / 'user' / 'settings.json').stat().st_mtime
    stamp = m._last_mtime
    assert m.forget_secrets(llm=True, services=('EMBEDDING_API_KEY',)) is False and m._last_mtime == stamp, "nothing left: no write"


def test_persist_thins_like_a_single_save_and_fires_nothing_twice(tmp_path):
    """The batch route used to edit the manager's layers itself: the raw
    merged map went into the file (every stock value frozen with it), which a
    single-key save has not done since 2026-10-26."""
    tree(tmp_path, {})
    m = boot(tmp_path)
    fired = []
    m.register_reload_callback('DEFAULT_USERNAME', fired.append)
    full = m.get('MODEL_GENERATION_PROFILES')
    model = next(k for k, v in full.items() if isinstance(v, dict))
    full[model] = {**full[model], 'max_tokens': 4321}
    m.set('MODEL_GENERATION_PROFILES', full, persist=False)
    m.set('DEFAULT_USERNAME', 'Ada', persist=False)
    assert fired == ['Ada'] and on_disk(tmp_path) == {}, "live, not saved yet"
    assert m.persist({'MODEL_GENERATION_PROFILES': full, 'DEFAULT_USERNAME': 'Ada'}) is True
    assert fired == ['Ada'], "the callback ran when the value went live, not again when it was saved"
    disk = on_disk(tmp_path)
    assert disk['llm']['MODEL_GENERATION_PROFILES'] == {model: {'max_tokens': 4321}}
    assert m.get('MODEL_GENERATION_PROFILES')[model]['max_tokens'] == 4321
    assert 'DEFAULT_USERNAME' not in m._runtime and m.get_user_overrides()['DEFAULT_USERNAME'] == 'Ada'


def test_the_credentials_store_blanks_the_settings_file_through_the_manager(tmp_path, monkeypatch):
    """Its two sweeps used to rewrite settings.json themselves: no lock, and
    the same temp file name a save uses."""
    import core.credentials_manager as cm
    from core.settings_manager import settings as live
    path = cm.paths.user('settings.json')
    had = path.read_text(encoding='utf-8') if path.exists() else None
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'llm': {'LLM_CUSTOM_PROVIDERS': {'mine': {'template': 'openai', 'api_key': 'sk-sweep'}}},
                                'tts': {'TTS_ELEVENLABS_API_KEY': 'el-sweep'}}), encoding='utf-8')
    writes = []
    real = type(live)._write
    monkeypatch.setattr(type(live), '_write', lambda self, change, **kw: writes.append(kw) or real(self, change, **kw))
    monkeypatch.setattr(cm, 'CONFIG_DIR', tmp_path)
    monkeypatch.setattr(cm, 'CREDENTIALS_FILE', tmp_path / 'credentials.json')
    try:
        store = cm.CredentialsManager()
        text = path.read_text(encoding='utf-8')
        assert 'sk-sweep' not in text and 'el-sweep' not in text and 'mine' in text
        assert len(writes) == 2, "one write per sweep, each through the settings manager"
        assert 'sk-sweep' in (tmp_path / 'credentials.json').read_text(encoding='utf-8') or \
            store._credentials.get('llm', {}).get('mine', {}).get('api_key') == 'sk-sweep'
        assert not path.with_suffix('.json.tmp').exists()
    finally:
        if had is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(had, encoding='utf-8')


# ── the rule: nobody else writes the file ──

_WRITES = {'write_text', 'write_bytes', 'replace_with_retry', 'replace', 'rename', 'unlink', 'copy2', 'copyfile',
           'move', 'dump', 'truncate'}


def _writers_of_the_settings_file():
    """Functions outside the manager that name settings.json AND write
    something. Crude on purpose: a new one has to be looked at by a person."""
    import ast
    found = []
    files = [ROOT / 'sapphire.py', ROOT / 'main.py'] + [p for top in ('core', 'functions', 'tools') for p in sorted((ROOT / top).rglob('*.py'))]
    for py in files:
        rel = py.relative_to(ROOT).as_posix()
        if '/tests/' in rel or '__pycache__' in rel or rel == 'core/settings_manager.py':
            continue
        try:
            tree_ = ast.parse(py.read_text(encoding='utf-8'))
        except SyntaxError:
            continue
        for fn in ast.walk(tree_):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            doc = ast.get_docstring(fn) or ''
            names = [n.value for n in ast.walk(fn) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                     and re.search(r"settings(\.example)?\.json", n.value) and n.value != doc and len(n.value) < 60]
            if not names:
                continue
            writes = False
            for call in ast.walk(fn):
                if not isinstance(call, ast.Call):
                    continue
                name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, 'id', '')
                mode = next((a.value for a in call.args[1:2] if isinstance(a, ast.Constant)), None) or \
                    next((k.value.value for k in call.keywords if k.arg == 'mode' and isinstance(k.value, ast.Constant)), None)
                if name in _WRITES or (name == 'open' and isinstance(mode, str) and any(c in mode for c in 'wax+')):
                    writes = True
            if writes:
                found.append(f"{rel}::{fn.name}")
    return sorted(found)


def test_nothing_but_the_manager_writes_the_settings_file():
    assert _writers_of_the_settings_file() == []


# ── an object is a value only where the file keeps it whole (hunt 2026-12-03) ──

def test_the_wizards_pending_picks_come_back_whole(tmp_path):
    """SETUP_PENDING is an object. The loader took every object apart unless
    its key was on a short list, and this one was not: after the restart it
    was written for, the picks were plain settings (a provider named with no
    switch run) and the resume found nothing."""
    m = boot(tree(tmp_path))
    pending = {'items': {'STT_PROVIDER': 'faster_whisper'}, 'tries': 1}
    m.set('SETUP_PENDING', pending, persist=True)
    again = SettingsManager(base_dir=tmp_path)
    assert again.get('SETUP_PENDING') == pending
    assert 'tries' not in again._user and 'STT_PROVIDER' not in again._user and 'items' not in again._user


def test_an_object_or_a_sections_name_is_not_a_setting(tmp_path):
    m = boot(tree(tmp_path))
    assert m.wrong_shape('DEFAULT_USERNAME', 'Sam') == '' and m.wrong_shape('LLM_PROVIDERS', {'a': {}}) == ''
    assert m.wrong_shape('PERSONA_FAVORITES', ['a']) == '' and m.wrong_shape('DEFAULT_USERNAME') == ''
    assert 'object' in m.wrong_shape('ANYTHING', {'ALLOW_UNSIGNED_PLUGINS': True})
    assert 'section' in m.wrong_shape('plugins', {'ALLOW_UNSIGNED_PLUGINS': True}) and 'section' in m.wrong_shape('backups')


def test_a_sections_name_saved_as_a_key_does_not_replace_the_section(tmp_path):
    m = boot(tree(tmp_path, {'plugins': {'ALLOW_UNSIGNED_PLUGINS': False}}))
    m.set('plugins', {'ALLOW_UNSIGNED_PLUGINS': True}, persist=True)        # a caller that got past the doors
    assert on_disk(tmp_path)['plugins'] == {'ALLOW_UNSIGNED_PLUGINS': False}
    assert SettingsManager(base_dir=tmp_path).get('ALLOW_UNSIGNED_PLUGINS') is False
