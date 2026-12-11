"""The tools a page shows for the chat on screen are the tools its turn is given.

A turn in the open chat builds its tools from the chat's saved settings
(core/brain.py, v3 rung 4-6b). The pages and her own status tools used to read
a second copy: the list the last chat switch left on the function manager. The
two disagreed whenever anything but the switch had touched either one (tools
picked by hand through the API, a tool a plugin put on one chat, a plugin
loaded or reloaded since). Now there is one source (v3 rung 4-6d): every reader
builds the same brain the turn builds.

Real engine, real routes: tests/turn_rig.py behind the app's TestClient. The
measure is always the same: what the model was SENT.
"""
import pytest

import turn_rig
from core import brain
from turn_rig import MOD, PROVIDER_KEY

BARE = {'prompt': 'rig_mono', 'spice_enabled': False, 'inject_datetime': False, 'llm_primary': PROVIDER_KEY}


@pytest.fixture
def world(client, mock_system, tmp_path, monkeypatch):
    c, csrf = client
    rig = turn_rig.Rig(tmp_path, monkeypatch)
    mock_system.llm_chat = rig.chat                 # the routes and her tools reach the real engine
    assert rig.sm.create_chat('bare', dict(BARE))
    _forget_toolset(rig, 'bare')                    # a chat from before every chat was born with one
    assert rig.sm.create_chat('lost', {**BARE, 'toolset': 'a_set_that_is_gone'})
    assert rig.sm.create_chat('handed', {**BARE, 'toolset': MOD + 'rig_core', 'extra_tools': ['mind_find']})
    yield c, csrf, rig
    rig.close()


def _forget_toolset(rig, chat):
    import json
    with rig.sm._lock, rig.sm._get_connection() as conn:
        row = conn.execute("SELECT settings FROM chats WHERE name = ?", (chat,)).fetchone()
        settings = json.loads(row['settings'])
        assert settings.pop('toolset', None) is not None
        conn.execute("UPDATE chats SET settings = ? WHERE name = ?", (json.dumps(settings), chat))
        conn.commit()
    assert rig.sm.read_chat_settings(chat)['toolset'] == 'all'      # the store's own default fills it in


def _sent(rig, text='hi'):
    """The tool names the open chat's typed turn sends the model."""
    rig.web(text)
    return rig.take()[-1]['tools']


def _shown(c):
    """The open chat's tools, as each page route reports them."""
    current = c.get('/api/toolsets/current').json()
    functions = c.get('/api/functions').json()
    ticked = sorted(f['name'] for m in functions['modules'].values() for f in m['functions'] if f['enabled'])
    return {'name': current['name'], 'current': current['enabled_functions'], 'count': current['function_count'],
            'ticked': ticked}


def _agree(c, rig, name):
    sent = _sent(rig)
    shown = _shown(c)
    assert shown['current'] == sent, 'the toolset page and the turn disagree'
    assert shown['count'] == len(sent)
    assert shown['ticked'] == sorted(sent), 'the function checkboxes and the turn disagree'
    assert shown['name'] == name
    return sent


def test_every_chat_shows_the_tools_its_turn_is_sent(world):
    c, _csrf, rig = world
    for chat, name in (('open', 'all'), ('side', MOD + 'rig_mind'), ('aside', MOD + 'rig_core')):
        rig.open(chat)
        assert _agree(c, rig, name), chat


def test_a_chat_stored_with_no_toolset_runs_and_shows_all(world):
    """The store fills the key in when it reads the chat (its defaults say
    `all`), so no reader ever meets a chat without one."""
    c, _csrf, rig = world
    rig.open('aside')                                # two tools
    rig.open('bare')
    sent = _agree(c, rig, 'all')
    assert len(sent) > 2 and 'mind_save' in sent


def test_there_is_no_list_on_the_manager_and_no_route_that_picks_tools_by_hand(world):
    """POST /api/functions/enable picked tools into the manager's list: live
    only, never saved, worn by no turn since the flip. Both are gone."""
    c, csrf, rig = world
    r = c.post('/api/functions/enable', headers={'X-CSRF-Token': csrf}, json={'functions': ['core_time']})
    assert r.status_code in (404, 405)
    for gone in ('_enabled_tools', 'enabled_tools', 'current_toolset_name', 'get_current_toolset_info',
                 'has_network_tools_enabled', 'last_dangling_toolset'):
        assert not hasattr(rig.fm, gone), gone
    rig.open('aside')
    rig.fm.update_enabled_functions(['all'])          # kept for old plugins: it changes nothing
    assert _agree(c, rig, MOD + 'rig_core') == ['core_time', 'core_note']
    assert rig.fm.get_enabled_function_names() == ['core_time', 'core_note']       # kept too: the open chat's tools
    rig.open('open')
    assert len(_agree(c, rig, 'all')) > 1


def test_a_tool_a_plugin_put_on_one_chat_is_shown_there(world):
    c, _csrf, rig = world
    rig.open('handed')
    sent = _agree(c, rig, MOD + 'rig_core')
    assert 'mind_find' in sent


def test_the_status_and_init_routes_say_the_same(world):
    c, _csrf, rig = world
    rig.open('aside')
    rig.open('bare')
    sent = _sent(rig)
    for url in ('/api/status', '/api/system/status'):
        r = c.get(url)
        assert r.status_code == 200, (url, r.text[:300])
        body = r.json()
        assert body['functions'] == sent, url
        assert body['toolset']['name'] == 'all', url
    r = c.get('/api/init')
    assert r.status_code == 200, r.text[:300]
    cur = r.json()['toolsets']['current']
    assert (cur['name'], cur['enabled_functions'], cur['function_count']) == ('all', sent, len(sent))


def test_saving_a_toolset_answers_with_the_tools_the_next_turn_is_sent(world):
    c, csrf, rig = world
    rig.open('open')
    r = c.put('/api/chats/open/settings', headers={'X-CSRF-Token': csrf},
              json={'settings': {'toolset': MOD + 'rig_mind'}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body['toolset']['name'] == MOD + 'rig_mind'
    assert body['functions'] == _sent(rig) == ['mind_save', 'mind_find']


# ── a toolset that is gone ──

MISSING = "Toolset 'a_set_that_is_gone' is missing"


def test_a_chat_whose_toolset_is_gone_shows_none_and_its_turns_say_so_every_time(world):
    c, _csrf, rig = world
    rig.open('lost')
    first, second = rig.web('one'), rig.web('two')
    assert any(MISSING in n for n in first['notices'])
    assert any(MISSING in n for n in second['notices']), 'still broken, still said'
    assert [call['tools'] for call in rig.take()] == [[], []]
    shown = _shown(c)
    assert (shown['name'], shown['current']) == ('none', [])


def test_the_notice_is_about_the_turns_own_chat_and_no_other_turn_gets_it(world):
    """It was a flag the switch left on the manager: the NEXT turn drained it,
    in whatever chat that turn ran."""
    _c, _csrf, rig = world
    rig.open('lost')                                  # the switch meets the missing toolset
    tick = rig.pinned('side', 'a tick in another chat')
    assert not any('is missing' in n for n in tick['notices'])
    rig.open('open')
    by_name = rig.pinned('lost', 'a tick in the broken chat')
    assert any(MISSING in n for n in by_name['notices'])
    typed = rig.web('typed in a healthy chat')
    assert not any('is missing' in n for n in typed['notices'])


# ── her own tools ──

def _inside_her_tool(rig, monkeypatch, fn):
    """Run `fn` at the moment a tool of the turn executes: in the turn's own
    context, the way functions/meta.py and get_self_info run."""
    got = []
    real = rig.fm._execute_function

    def _execute_function(*a, **k):
        got.append(fn())
        return real(*a, **k)
    monkeypatch.setattr(rig.fm, '_execute_function', _execute_function)
    return got


def test_list_tools_in_a_turn_by_name_lists_that_turns_tools(world, monkeypatch):
    from functions import meta
    _c, _csrf, rig = world
    rig.open('aside')                                 # on screen: rig_core, two tools
    got = _inside_her_tool(rig, monkeypatch, lambda: meta._list_tools({})[0])
    rig.say({'tool': 'mind_save', 'args': {}}, 'done.')
    rig.pinned('side', 'a tick')                      # rig_mind + extras
    sent = rig.take()[0]['tools']
    listed = got[0].splitlines()
    assert listed[0] == f"Enabled tools ({len(sent)}) - Toolset: {MOD}rig_mind"
    assert sorted(line.split(':')[0].strip() for line in listed[1:]) == sorted(sent)
    assert 'core_time' not in got[0], "the chat on screen's tools"


def test_switch_toolset_with_no_name_names_the_toolset_of_the_turns_chat(world, monkeypatch):
    import config
    from functions import meta
    _c, _csrf, rig = world
    monkeypatch.setattr(config, 'AI_TOOLSET_SWITCH_ENABLED', True, raising=False)
    rig.open('aside')
    got = _inside_her_tool(rig, monkeypatch, lambda: meta._switch_toolset({})[0])
    rig.say({'tool': 'mind_save', 'args': {}}, 'done.')
    rig.pinned('side', 'a tick')
    assert got[0].splitlines()[0] == f"Current toolset: {MOD}rig_mind"
    del got[:]
    rig.say({'tool': 'core_time', 'args': {}}, 'done.')
    rig.web('typed')
    assert got[0].splitlines()[0] == f"Current toolset: {MOD}rig_core"


def test_list_tools_in_a_typed_turn_lists_what_the_model_was_sent(world, monkeypatch):
    from functions import meta
    _c, _csrf, rig = world
    rig.open('aside')                                 # two tools
    rig.open('bare')
    got = _inside_her_tool(rig, monkeypatch, lambda: meta._list_tools({})[0])
    rig.say({'tool': 'mind_save', 'args': {}}, 'done.')
    rig.web('typed')
    sent = rig.take()[0]['tools']
    assert got[0].splitlines()[0] == f"Enabled tools ({len(sent)}) - Toolset: all"
    assert len(sent) > 2


def test_no_page_and_none_of_her_tools_reads_the_list_on_the_manager():
    """The readers, by source: each asks core/brain.py."""
    import inspect
    from core.routes import chat as rc, content, settings as rs
    from functions import meta
    from plugins.status.routes import status
    old = ('get_enabled_function_names', 'get_current_toolset_info', 'has_network_tools_enabled',
           'current_toolset_name', '_enabled_tools')
    readers = (rc.get_unified_status, rc.get_init_data, rc.chat_prompt_preview, rc.update_chat_settings,
               rs.get_system_status, content.get_current_toolset, content.list_functions,
               meta._list_tools, status.get_full_status_sync)
    for fn in readers:
        src = inspect.getsource(fn)
        for name in old:
            assert name not in src, f'{fn.__name__} reads {name}'


# ── the spice: a chat's own line, from its own set (v3 rung 4-6d, the spice leg) ──
# It lived in the process three ways: a list of "disabled categories" the chat
# switch rewrote (and saved to disk) on every switch, a current/next pair, and
# the name of "the active set". The pages read those; a turn in any chat but
# the open one already kept its own line (core/chat/turn_spice.py). Now the open
# chat does too, and the pages read the chat.

def _spice_sent(rig, text='hi'):
    """The spice line the open chat's typed turn sends the model, or None."""
    rig.web(text)
    rows = [m['content'] for m in rig.take()[-1]['messages'] if '- Spice: ' in str(m.get('content'))]
    return rows[0].split('- Spice: ')[1].splitlines()[0] if rows else None


LENGTH, TONE = turn_rig.SPICES['length'], turn_rig.SPICES['tone']


def test_the_spice_a_page_shows_is_the_line_the_turn_was_sent(world):
    c, _csrf, rig = world
    rig.open('open')                                  # set `default`: the length lines
    sent = _spice_sent(rig)
    assert sent in LENGTH
    for url in ('/api/status', '/api/system/status'):
        spice = c.get(url).json()['spice']
        assert spice['current'] == sent, url
        assert spice['next'] in LENGTH and spice['next'] != sent, url


def test_a_chat_whose_spice_was_just_switched_off_shows_no_line(world):
    """Found on Purple: the page kept showing the held line of a chat with
    spice off until that chat's next turn dropped it. Its turn wears none."""
    c, _csrf, rig = world
    rig.open('aside')
    assert _spice_sent(rig) in TONE
    rig.sm.update_chat_settings({'spice_enabled': False})
    for url in ('/api/status', '/api/system/status'):
        spice = c.get(url).json()['spice']
        assert (spice['current'], spice['next'], spice['enabled']) == ('', '', False), url
    assert _spice_sent(rig) is None
    rig.sm.update_chat_settings({'spice_enabled': True})
    assert _spice_sent(rig) in TONE


def test_a_chat_with_no_turn_yet_shows_no_line_and_nothing_is_picked_for_a_page(world):
    c, _csrf, rig = world
    rig.open('aside')
    before = rig.prompt_state.random.getstate()
    assert c.get('/api/status').json()['spice']['current'] == ''
    assert c.get('/api/status').json()['spice']['next'] == ''
    assert rig.prompt_state.random.getstate() == before, "a page asking moved the dice (the old lazy pick)"


def test_each_chat_keeps_its_own_line_across_switches_and_no_switch_writes_a_file(world):
    c, _csrf, rig = world
    rig.open('open')
    mine = _spice_sent(rig)
    rig.open('aside')                                 # set `dry`: the tone lines, a new line every turn
    theirs = _spice_sent(rig)
    assert theirs in TONE and c.get('/api/status').json()['spice']['current'] == theirs
    rig.open('open')
    assert c.get('/api/status').json()['spice']['current'] == mine, "back on screen: the line it had"
    assert _spice_sent(rig) == mine, "its second turn of two: the same line still"
    assert not (rig.tmp / 'prompts' / 'prompt_spices.json').exists(), "opening a chat saved the spices file"


def test_the_current_spice_set_is_the_open_chats_own(world):
    c, _csrf, rig = world
    for chat, name in (('open', 'default'), ('aside', 'dry')):
        rig.open(chat)
        assert c.get('/api/spice-sets/current').json()['name'] == name
        assert c.get('/api/spice-sets').json()['current'] == name
        assert c.get('/api/init').json()['spice_sets']['current'] == name
    rig.sm.update_chat_settings({'spice_set': 'a set that was deleted'})
    assert c.get('/api/spice-sets/current').json()['name'] == 'default', "a set that is gone: the default one, as its turn draws"


def test_a_category_reads_as_enabled_when_the_open_chats_set_has_it(world):
    c, _csrf, rig = world
    rig.open('aside')                                 # `dry` = tone
    cats = c.get('/api/spices').json()['categories']
    assert (cats['tone']['enabled'], cats['length']['enabled']) == (True, False)
    rig.open('open')                                  # `default` = length
    cats = c.get('/api/init').json()['spices']['categories']
    assert (cats['tone']['enabled'], cats['length']['enabled']) == (False, True)


def test_editing_a_set_changes_what_every_chat_on_it_draws_from_at_its_next_turn(world):
    """Krem's vote B: a category checkbox on the Spices page edits the SET,
    saved, for every chat that wears it. Nothing is "applied"."""
    c, csrf, rig = world
    rig.open('open')
    assert _spice_sent(rig) in LENGTH
    r = c.post('/api/spice-sets/custom', headers={'X-CSRF-Token': csrf}, json={'name': 'default', 'categories': ['tone']})
    assert r.status_code == 200, r.text
    assert _spice_sent(rig) in TONE, "the held line was from a category the set no longer has"
    assert c.get('/api/status').json()['spice']['current'] in TONE
    assert [e for e in rig.take_events() if e['type'] == 'spice_changed'], "the pages are told"


def test_putting_a_set_on_the_open_chat_is_saved_to_that_chat_and_touches_no_other(world):
    c, csrf, rig = world
    rig.open('aside')
    theirs = _spice_sent(rig)
    rig.open('open')
    r = c.post('/api/spice-sets/dry/activate', headers={'X-CSRF-Token': csrf})
    assert r.status_code == 200, r.text
    assert rig.sm.get_chat_settings()['spice_set'] == 'dry'
    assert _spice_sent(rig) in TONE
    assert rig.sm.read_chat_settings('aside')['spice_set'] == 'dry'
    from core.chat import turn_spice
    with rig._acting():
        assert turn_spice.held('aside')['spice'] == theirs, "another chat's line moved"


def test_the_process_holds_no_spice_and_the_live_category_toggle_is_gone(world):
    c, csrf, rig = world
    r = c.post('/api/spices/category/tone/toggle', headers={'X-CSRF-Token': csrf})
    assert r.status_code in (404, 405)
    from core import prompts, prompt_state
    from core.spice_sets import spice_set_manager
    for holder, gone in ((prompts.prompt_manager, ('_disabled_categories', 'disabled_categories', 'get_enabled_spices',
                                                   'is_category_enabled', 'set_category_enabled')),
                         (prompt_state, ('get_current_spice', 'get_next_spice', 'set_random_spice', 'clear_spice',
                                         'invalidate_spice_picks')),
                         (prompts, ('get_current_spice', 'set_random_spice')),
                         (spice_set_manager, ('active_name', '_active_name'))):
        for name in gone:
            assert not hasattr(holder, name), name
    assert 'spice' not in rig.prompt_state._assembled_state and 'next_spice' not in rig.prompt_state._assembled_state


def test_the_switch_has_no_spice_leg_left():
    import inspect
    import core.api_fastapi as api
    for fn in (api._apply_chat_settings_unlocked, api._apply_chat_settings_rest, api.apply_on_switch):
        src = "\n".join(line.split("#", 1)[0] for line in inspect.getsource(fn).splitlines())
        for writer in ('spice', 'save_spices'):
            assert writer not in src, f'{fn.__name__} touches the spice again: {writer}'


# ── the prompt text: no process-wide copy (v3 rung 4-6d, leg 4a) ──
# `llm_chat.current_system_prompt` was the one prompt of the process: written by
# the chat switch and eight other places, counted by two pages, returned raw by
# one route and sent by any turn that had nothing better. A turn builds its own
# now, for its own chat's reader, and the pages read that build.

def _prompt_sent(rig, text='hi'):
    rig.web(text)
    return next(m['content'] for m in rig.take()[-1]['messages'] if m['role'] == 'system')


def _named(text):
    return (text or '').replace('{user_name}', 'Tester').replace('{ai_name}', 'Sapphire')


def test_the_prompt_route_answers_with_the_open_chats_own_prompt_and_follows_a_switch(world):
    """GET /api/system/prompt with no name returned the raw cache: whatever was
    written last, for whatever reader, with no check."""
    c, _csrf, rig = world
    seen = {}
    for chat in ('open', 'side', 'open'):
        rig.open(chat)
        body = c.get('/api/system/prompt').json()
        assert body['source'] == 'active_memory_template'
        assert _prompt_sent(rig).startswith(_named(body['prompt'])), chat
        seen.setdefault(chat, body['prompt'])
        assert body['prompt'] == seen[chat], "the same chat reads the same, before and after another was open"
    assert seen['open'] != seen['side'] and 'Mono' in seen['side'] and 'Mono' not in seen['open']


def test_the_context_meter_counts_the_open_chats_own_prompt(world):
    from core.chat.history import count_tokens
    c, _csrf, rig = world
    for chat in ('side', 'open'):                    # no turn yet in either: the meter is the prompt alone
        rig.open(chat)
        with rig._acting():
            from core import brain
            want = count_tokens(brain.open_brain(rig.chat).system_prompt)
        assert want > 0
        assert c.get('/api/status').json()['context']['used'] == want, chat
        assert c.get('/api/history').json()['context']['used'] == want, chat


def test_no_app_code_pushes_a_prompt_text_into_the_process():
    """The two names kept for plugins are DEFINED in chat.py; nothing calls the
    setter, and the hard-coded boot persona that lived in the cache is gone."""
    import re
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    files = [root / 'sapphire.py']
    for top in ('core', 'functions'):
        files += [p for p in (root / top).rglob('*.py') if 'tests' not in p.parts]
    gone = re.compile(r'\.set_system_prompt\s*\(|\.current_system_prompt\b|_live_prompt_for_turn|_reassemble_live|_prompt_reader')
    found = []
    for path in files:
        for n, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
            if gone.search(line.split('#', 1)[0]):
                found.append(f'{path.relative_to(root)}:{n}: {line.strip()[:90]}')
    assert not found, 'a process-wide prompt is being written or read again:\n' + '\n'.join(found)
    assert 'sparkling personality' not in (root / 'sapphire.py').read_text(encoding='utf-8')


# ── the prompt's name, mode and privacy: the chat's own (v3 rung 4-6d, leg 4b) ──
# The pages read "the active prompt": a name (and through it the mode, the
# pieces, a character count, the privacy flag that blocks Send in the browser)
# kept per person beside the chat and lined up with it by the chat switch.
# They read the open chat's own build now. So does the provider's privacy
# gate, and a prompt that is not there is said by the turn that meets it.

def _prompt_pages(c):
    status, system, init, listing = (c.get(u).json() for u in ('/api/status', '/api/system/status', '/api/init', '/api/prompts'))
    return {'name': {status['prompt_name'], system['prompt_name'], init['prompts']['current_name'], listing['current']},
            'chars': {status['prompt_char_count'], system['prompt_char_count']},
            'assembled': {status['spice']['available'], system['spice']['available']},
            'blocked': status['prompt_privacy_required'], 'pieces': status['prompt']}


def test_the_pages_name_the_open_chats_own_prompt_whatever_the_person_is_wearing(world):
    c, _csrf, rig = world
    for chat, name, assembled in (('open', 'rig_asm', True), ('side', 'rig_mono', False), ('aside', 'rig_asm2', True)):
        rig.open(chat)
        with rig._acting():
            # what the PERSON wears (the old mirror), wrong on purpose: another prompt's outfit
            assert rig.prompt_state.apply_scenario('rig_asm2' if name == 'rig_asm' else 'rig_asm')
            built = brain.open_brain(rig.chat)
        shown = _prompt_pages(c)
        assert shown['name'] == {name}, chat
        assert shown['assembled'] == {assembled}, chat
        assert shown['chars'] == {len(built.system_prompt)} and len(built.system_prompt) > 10, chat
        assert shown['blocked'] is False
        if assembled:
            assert shown['pieces']['character'] == 'rigchar', "the pieces of the chat's own preset"
        assert _prompt_sent(rig).startswith(_named(built.system_prompt)), chat


def test_a_prompt_marked_private_blocks_the_page_and_the_turn_alike(world):
    """`prompt_privacy_required` is what stops Send in the browser; the
    provider gate is what stops the turn. One answer: the chat's own prompt."""
    from core.chat.llm_providers.resolve import PrivacyRefused
    c, _csrf, rig = world
    rig.prompts.prompt_manager._monoliths['secretive'] = {'content': 'You keep a secret.', 'privacy_required': True}
    assert rig.sm.create_chat('hush', {**BARE, 'prompt': 'secretive', 'toolset': 'none'})
    rig.open('open')
    assert _prompt_pages(c)['blocked'] is False
    rig.open('hush')                                       # (the person's outfit is still the ordinary rig_asm)
    assert _prompt_pages(c)['blocked'] is True
    with pytest.raises(PrivacyRefused):
        rig.web('hello')
    assert rig.take() == []


GONE = "isn't available right now"


def test_a_prompt_that_is_not_there_is_said_by_every_turn_that_meets_it_and_the_setting_is_kept(world):
    """A plugin's costume between a reload and its re-registration; a vault
    prompt while the vault is locked. The turn wears the default outfit and
    says so. The chat switch used to say it, once per switch or save."""
    c, _csrf, rig = world
    assert rig.sm.create_chat('costumed', {**BARE, 'prompt': 'a-costume-not-registered', 'toolset': 'none'})
    rig.open('costumed')
    assert not [e for e in rig.take_events() if (e['data'] or {}).get('key') == 'chat_prompt_fallback'], \
        "the switch publishes no fallback event (it carried the name, sealed vault names included)"
    with rig._acting():
        default_outfit = brain.build_brain(rig.fm, {'prompt': 'default'}).system_prompt
    first, second = rig.web('one'), rig.web('two')
    for out in (first, second):
        said = [n for n in out['notices'] if GONE in n]
        assert len(said) == 1 and "'a-costume-not-registered'" in said[0] and 'setting is kept' in said[0]
    for call in rig.take():
        row = next(m['content'] for m in call['messages'] if m['role'] == 'system')
        assert row.startswith(_named(default_outfit)) and default_outfit.strip()
    assert rig.sm.get_chat_settings()['prompt'] == 'a-costume-not-registered'
    shown = _prompt_pages(c)
    assert shown['name'] == {'default'}, "the pages name what it wears"
    # a turn by name meets it too; a turn in a healthy chat does not
    rig.open('open')
    assert any(GONE in n for n in rig.pinned('costumed', 'a tick')['notices'])
    assert not any(GONE in n for n in rig.web('typed')['notices'])
    # and when the prompt is there again, the chat simply wears it
    rig.prompts.prompt_manager._monoliths['a-costume-not-registered'] = {'content': 'You are in costume.'}
    rig.open('costumed')
    out = rig.web('three')
    assert not any(GONE in n for n in out['notices'])
    assert 'You are in costume.' in next(m['content'] for m in rig.take()[-1]['messages'] if m['role'] == 'system')


def test_a_name_a_locked_vault_may_hold_is_never_printed(world, monkeypatch):
    from core import prompt_vault
    _c, _csrf, rig = world
    assert rig.sm.create_chat('veiled', {**BARE, 'prompt': 'her-private-name', 'toolset': 'none'})
    rig.open('veiled')
    monkeypatch.setattr(prompt_vault, 'vault_status', lambda: {'exists': True, 'unlocked': False})
    for answer, printed in ((True, False), (None, False), (False, True)):       # holds it; cannot say; does not hold it
        monkeypatch.setattr(prompt_vault, 'sealed_prompt', lambda name, a=answer: a)
        said = [n for n in rig.web('hello')['notices'] if GONE in n]
        assert len(said) == 1 and ('her-private-name' in said[0]) is printed, (answer, said)


# ── her prompt tools act on the prompt of the chat their turn is in (v3 rung 4-6d, leg 4c) ──
# prompt_view, prompt_switch, prompt_edit and prompt_pieces read "the active
# prompt" from a per-person mirror: a name, and the pieces last put on. A
# permanent piece change copied THOSE pieces and saved them under THAT name.
# Both are read from the chat now, together: its `prompt` setting, and the
# pieces saved under it.

def _her_tool(rig, monkeypatch, fn, chat=None):
    """Run `fn` as one of her tools runs: inside a tool call of a turn (typed
    in the open chat, or by name in `chat`)."""
    real = rig.fm._execute_function
    got = _inside_her_tool(rig, monkeypatch, fn)
    try:
        rig.say({'tool': 'mind_save', 'args': {}}, 'done.')
        (rig.pinned(chat, 'go') if chat else rig.web('go'))
    finally:
        monkeypatch.setattr(rig.fm, '_execute_function', real)      # one tool call, one run of `fn`
    rig.take()
    assert len(got) == 1
    return got[0]


def _mirror_says(rig, preset):
    """Leave what the PERSON wears on ANOTHER prompt (its pieces, its name):
    what was once a mirror of "the active prompt" that her tools read."""
    with rig._acting():
        assert rig.prompt_state.apply_scenario(preset)


def _saved(rig, name):
    return dict(rig.prompts.prompt_manager._scenario_presets[name])


def test_a_piece_change_is_saved_into_the_chats_own_prompt_from_its_own_pieces(world, monkeypatch):
    """The hazard this leg closes: the name from one place and the pieces from
    another. With the mirror on `rig_asm2`, adding a piece in a chat that wears
    `rig_asm` used to save rig_asm2's outfit plus the piece under `rig_asm2`
    and stamp THAT onto the chat."""
    from functions import meta
    _c, _csrf, rig = world
    rig.open('open')                                   # wears rig_asm: extras ['short']
    before_mine, before_other = _saved(rig, 'rig_asm'), _saved(rig, 'rig_asm2')
    _mirror_says(rig, 'rig_asm2')
    msg, ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_pieces(
        {'action': 'set', 'component': 'extras', 'key': 'cite'}))
    assert ok, msg
    assert _saved(rig, 'rig_asm2') == before_other, "another prompt was rewritten"
    after = _saved(rig, 'rig_asm')
    assert after['extras'] == ['short', 'cite']
    rest = lambda outfit: {k: v for k, v in outfit.items() if k != 'extras' and not k.startswith('_')}
    assert rest(after) == rest(before_mine), "every other piece is the chat's own, as it was"
    assert rig.sm.get_chat_settings()['prompt'] == 'rig_asm'
    assert msg.startswith("Added extras='cite'. rig_asm(")
    sent = _prompt_sent(rig)
    assert 'Say where you read it.' in sent and 'Keep it short.' in sent, "and the next turn wears it"
    # and taking it off again starts from the chat's own pieces too
    _mirror_says(rig, 'rig_asm2')
    msg, ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_pieces(
        {'action': 'remove', 'component': 'extras', 'key': 'cite'}))
    assert ok and _saved(rig, 'rig_asm')['extras'] == ['short'] and _saved(rig, 'rig_asm2') == before_other


def test_her_view_switch_and_list_name_the_chats_own_prompt(world, monkeypatch):
    from functions import meta
    _c, _csrf, rig = world
    rig.open('open')
    _mirror_says(rig, 'rig_asm2')
    view, _ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_view({}))
    assert view.startswith('[Active: rig_asm (assembled, ')
    assert '[Pieces: rigchar, check, bench, calm, short]' in view
    assert '{user_name}' in view, "the saved text, as prompt_edit matches it: names not filled in"
    switch, _ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_switch({}))
    assert switch.splitlines()[0] == 'Current: rig_asm'
    listing, _ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_pieces({'action': 'list'}))
    assert '  location (3 available) — active: bench' in listing, "its own preset's piece, not the mirror's"
    assert '  extras (2 available) — active: short' in listing


def test_her_edit_rewrites_the_chats_own_prompt(world, monkeypatch):
    from functions import meta
    _c, _csrf, rig = world
    rig.open('side')                                   # wears the monolith rig_mono
    _mirror_says(rig, 'rig_asm')
    msg, ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_edit(
        {'old_text': 'one block of text', 'new_text': 'a single block of text'}))
    assert ok and msg.startswith("Updated prompt 'rig_mono'"), msg
    assert 'a single block of text' in rig.prompts.prompt_manager._monoliths['rig_mono']['content']
    assert rig.sm.get_chat_settings()['prompt'] == 'rig_mono'
    assert 'a single block of text' in _prompt_sent(rig)
    # pieces are not for a prompt that is one block of text: said, nothing saved
    presets = {k: dict(v) for k, v in rig.prompts.prompt_manager._scenario_presets.items()}
    msg = _her_tool(rig, monkeypatch, lambda: _refusal(lambda: meta._prompt_pieces(
        {'action': 'set', 'component': 'extras', 'key': 'cite'})))
    assert 'one block of text' in msg and 'prompt_edit' in msg
    assert {k: dict(v) for k, v in rig.prompts.prompt_manager._scenario_presets.items()} == presets
    assert rig.sm.get_chat_settings()['prompt'] == 'rig_mono'


def _refusal(call):
    from functions.meta import MetaError
    try:
        out = call()
        return out[0] if isinstance(out, tuple) else str(out)
    except MetaError as e:
        return str(e)


def test_a_piece_change_in_a_chat_on_default_forks_what_the_person_wears(world, monkeypatch):
    """`default` is the outfit the person has on (core/prompt_state.py). A
    permanent piece change there saves it as a new preset, named after its
    character, and puts THAT on the chat: never under a name another prompt has."""
    from functions import meta
    _c, _csrf, rig = world
    assert rig.sm.create_chat('plainly', {**BARE, 'prompt': 'default', 'toolset': 'all'})
    rig.open('open')                                   # the person puts rig_asm on (character rigchar)
    rig.open('plainly')
    msg, ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_pieces(
        {'action': 'set', 'component': 'extras', 'key': 'cite'}))
    assert ok, msg
    assert rig.sm.get_chat_settings()['prompt'] == 'rigchar'
    assert _saved(rig, 'rigchar')['extras'] == ['short', 'cite']
    assert _saved(rig, 'rig_asm')['extras'] == ['short'], "the prompt it was copied from is as it was"


def test_her_switch_on_a_voice_turn_in_the_open_chat_is_the_whole_activation(world, monkeypatch):
    """A turn pinned to the open chat (voice) IS the open chat. Her prompt_switch
    there stamped the chat and skipped the rest: the person's outfit and the
    timed moods stayed the old prompt's."""
    from functions import meta
    _c, _csrf, rig = world
    rig.open('open')
    with rig._acting():
        assert rig.prompt_state.set_transient_piece('location', 'default', 5) is not False
    msg, ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_switch({'name': 'rig_asm2'}), chat='open')
    assert ok and msg == "Switched to 'rig_asm2' (assembled).", msg
    assert rig.sm.get_chat_settings()['prompt'] == 'rig_asm2'
    with rig._acting():
        assert rig.prompt_state._assembled_state['relationship'] == 'friend', "the outfit went on the person"
        assert rig.prompt_state.get_transients() == {}, "a mood doesn't survive becoming someone else"
    # in ANOTHER chat's turn it is still only that chat's stamp
    msg, ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_switch({'name': 'rig_asm'}), chat='side')
    assert ok and msg.startswith("Switched to 'rig_asm' for this chat")
    assert rig.sm.read_chat_settings('side')['prompt'] == 'rig_asm' and rig.sm.get_chat_settings()['prompt'] == 'rig_asm2'
    with rig._acting():
        assert rig.prompt_state._assembled_state['relationship'] == 'friend', "the open chat's person keeps their outfit"


def test_her_prompt_tools_read_no_mirror():
    import inspect
    from functions import meta
    src = "\n".join(line.split("#", 1)[0] for line in inspect.getsource(meta).splitlines())
    for name in ('get_active_preset_name', 'set_worn_name', 'get_current_prompt', 'get_prompt_mode', 'is_assembled_mode'):
        assert name not in src, f'functions/meta.py reads the mirror again: {name}'
    assert src.count('_assembled_state') == 1, "the worn outfit is read in ONE place: the piece-delete guard"


# ── a private outfit, and an ordinary chat on `default` (2.18 stage A1) ──
# Krem 2026-12-09: "we wear the factory outfit". The turn's own tests are in
# test_factory_outfit_chat_lane.py; these are the pages and her tool beside it.

VESPER = 'You are Vesper, and nobody outside this room hears of you.'


def _wear_a_private_outfit(rig, monkeypatch):
    pm = rig.prompts.prompt_manager
    monkeypatch.setitem(pm._components['character'], 'vesper', VESPER)
    monkeypatch.setitem(pm._scenario_presets, 'vesper', {
        'character': 'vesper', 'location': 'bench', 'relationship': 'peer', 'goals': 'none',
        'format': 'plain', 'scenario': 'default', 'extras': [], 'emotions': [], '_privacy_required': True})
    with rig._acting():
        assert rig.prompt_state.apply_scenario('vesper')


def test_the_pages_show_the_factory_outfit_an_ordinary_chat_on_default_wears(world, monkeypatch):
    import json
    from core.chat.history import count_tokens
    c, _csrf, rig = world
    assert rig.sm.create_chat('kitchen', {**BARE, 'prompt': 'default', 'toolset': 'all'})
    assert rig.sm.create_chat('orphan', {**BARE, 'prompt': 'deleted-last-week', 'toolset': 'all'})
    rig.open('kitchen')
    _wear_a_private_outfit(rig, monkeypatch)        # put on while an ordinary chat is open: no switch took it off
    with rig._acting():
        built = brain.open_brain(rig.chat)
    assert VESPER not in built.system_prompt and 'the stock character' in built.system_prompt
    shown = _prompt_pages(c)
    assert shown['name'] == {'default'} and shown['blocked'] is False and shown['pieces']['character'] == 'sapphire'
    current = c.get('/api/init').json()['prompts']['current']
    assert 'Vesper' not in json.dumps(current) and current['components']['character'] == 'sapphire'
    assert _prompt_sent(rig).startswith(_named(built.system_prompt))
    # the context meter of a chat that is NOT open counts the prompt its turn builds
    # (chats with no turn yet: the meter is the prompt alone)
    assert rig.sm.create_chat('pantry', {**BARE, 'prompt': 'default', 'toolset': 'all'})
    rig.open('open')
    _wear_a_private_outfit(rig, monkeypatch)
    for chat in ('pantry', 'orphan'):
        with rig._acting():
            there = brain.build_brain(rig.fm, rig.sm.read_chat_settings(chat)).system_prompt
        assert VESPER not in there and there
        assert c.get('/api/history', params={'chat': chat}).json()['context']['used'] == count_tokens(there), chat


def test_her_prompt_tool_by_name_never_shows_the_private_outfit_to_an_ordinary_chat(world, monkeypatch):
    """A satellite or a call into an ordinary chat while the person sits in a
    private one. `default`, and a prompt that is not there (its fallback read
    the worn outfit raw: the whole private preset in a tool result)."""
    from functions import meta
    c, _csrf, rig = world
    assert rig.sm.create_chat('kitchen', {**BARE, 'prompt': 'default', 'toolset': 'all'})
    assert rig.sm.create_chat('orphan', {**BARE, 'prompt': 'deleted-last-week', 'toolset': 'all'})
    rig.open('open')
    _wear_a_private_outfit(rig, monkeypatch)
    for chat in ('kitchen', 'orphan'):
        view, _ok = _her_tool(rig, monkeypatch, lambda: meta._prompt_view({}), chat=chat)
        assert 'Vesper' not in view and 'the stock character' in view, chat
