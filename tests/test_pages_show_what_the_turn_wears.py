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
