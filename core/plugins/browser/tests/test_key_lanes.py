"""A browser lane per API key, signed in to this Sapphire only with the browser tick (v3 rung 4T-3e).

A lane was named for the persona a key speaks as: two keys of one persona
shared a profile, cookies and tabs, every plain key shared one lane, and with
"Log in to this Sapphire" on every persona lane held a session that IS the
person. A turn of hers that a key started browsed in her OWN lane. Now each key
has a lane of its own at the MCP door (`mcp-k-<id>`) and one she drives in a
turn it started (`her-k-<id>`, railed as her own), and neither is signed in
unless the key holds the `browser` tick.

No Chromium here: names, rules and folders. The plugin's own test file drives
the real browser.
"""
import contextvars
import importlib.util
from pathlib import Path

import pytest

import core.api_tokens as tokens_mod
import core.mcp_server as mcp
from core import token_perms
from plugins.browser import engine

HERE = Path(__file__).absolute().parent.parent
A, B = 'aaaaaaaa-1111-2222-3333-444444444444', 'bbbbbbbb-1111-2222-3333-444444444444'


def _tools():
    spec = importlib.util.spec_from_file_location('browser_tools_k', HERE / 'tools' / 'browser.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def keys(monkeypatch):
    """The store answers these records, as it holds them now."""
    records = {}
    monkeypatch.setattr(tokens_mod.api_tokens, 'get', lambda key_id: records.get(key_id))
    monkeypatch.setattr(tokens_mod.api_tokens, 'list_safe',
                        lambda: [{'id': k, 'persona': r.get('persona')} for k, r in records.items()])
    monkeypatch.setattr(engine, '_key_of', {})
    return records


def _as(key_id, fn, client=None):
    def inner():
        if key_id:
            token_perms.arrive({'id': key_id})
        token = mcp.client.set(client) if client else None
        try:
            return fn()
        finally:
            if token:
                mcp.client.reset(token)
    return contextvars.Context().run(inner)


def test_each_key_has_a_lane_of_its_own_and_one_she_drives_for_it():
    assert engine.key_lane(A) == 'mcp-k-aaaaaaaa1111' and engine.key_lane(B) == 'mcp-k-bbbbbbbb1111'
    assert engine.key_lane(A, hers=True) == 'her-k-aaaaaaaa1111'
    assert engine.key_lane('../Evil Id') == 'mcp-k-evilid', "a lane names a folder: letters and digits only"
    assert engine.key_lane('') == 'mcp-k-key'
    assert engine._key_of['her-k-aaaaaaaa1111'] == A


def test_the_lane_a_call_works_in_follows_who_started_it(keys):
    tools = _tools()
    lane = lambda: tools._own_lane(engine)
    assert _as(None, lane) == 'sapphire', "her own turn, the person's"
    assert _as(None, lane, client='client') == 'mcp-client', "the person's own browser at the MCP door"
    assert _as(A, lane, client='claude') == 'mcp-k-aaaaaaaa1111', "a persona key at the door: its own, not its persona's"
    assert _as(B, lane, client='claude') == 'mcp-k-bbbbbbbb1111', "a second key of the same persona: another browser"
    assert _as(A, lane, client='client') == 'mcp-k-aaaaaaaa1111', "a plain key at the door: its own, not every plain key's"
    assert _as(A, lane) == 'her-k-aaaaaaaa1111', "a turn of hers that key started: never her own browser"


def test_she_is_railed_in_a_keys_turn_as_in_her_own_and_a_keys_own_browser_is_not(monkeypatch):
    monkeypatch.setattr(engine, 'settings', {'guard_rails': True})
    assert engine.guarded('sapphire') and engine.guarded(engine.key_lane(A, hers=True))
    assert not engine.guarded(engine.key_lane(A)) and not engine.guarded('mcp-client')
    assert engine.hers('her-k-x') and engine.hers('sapphire') and not engine.hers('mcp-k-x') and not engine.hers('ext-desk')
    monkeypatch.setattr(engine, 'settings', {'guard_rails': False})
    assert not engine.guarded(engine.key_lane(A, hers=True)), "the switch is hers: off for her own, off here"


def test_a_lane_is_signed_in_only_for_her_own_and_for_a_key_that_holds_the_browser_tick(keys, monkeypatch):
    """A browser with that session cookie is the person, on every route a key
    is refused. Every persona lane used to get one."""
    monkeypatch.setattr(engine, 'settings', {'self_login': True})
    keys[A] = {'id': A, 'persona': 'claude', 'permissions': ['talk', 'outside', 'machine'], 'door_ticks': True}
    keys[B] = {'id': B, 'persona': None, 'permissions': ['talk', 'browser']}
    assert engine.wants_login('sapphire') is True
    assert engine.wants_login(engine.key_lane(A)) is False and engine.wants_login(engine.key_lane(A, hers=True)) is False, \
        "every other tick, and still not the browser's"
    assert engine.wants_login(engine.key_lane(B)) is True and engine.wants_login(engine.key_lane(B, hers=True)) is True
    assert engine.wants_login('mcp-client') is False, "the person's own browser at the door has its own session already"
    assert engine.wants_login('mcp-claude') is False, "a lane named for a persona belongs to no key"
    keys[B]['permissions'] = ['talk']                       # unticked on the page: asked at every use
    assert engine.wants_login(engine.key_lane(B)) is False
    keys[B]['permissions'] = ['talk', 'browser']
    del keys[B]                                             # revoked
    assert engine.wants_login('mcp-k-bbbbbbbb1111') is False
    monkeypatch.setattr(engine, 'settings', {'self_login': False})
    keys[B] = {'id': B, 'persona': None, 'permissions': ['browser']}
    assert engine.wants_login('sapphire') is False and engine.wants_login(engine.key_lane(B)) is False, "the switch is off"


def test_a_persona_key_from_before_is_not_signed_in_by_the_first_ticks(keys, monkeypatch):
    """`talk` is what a persona key from before keeps. The browser's tick is never one of them."""
    monkeypatch.setattr(engine, 'settings', {'self_login': True})
    keys[A] = {'id': A, 'persona': 'claude', 'permissions': []}
    assert token_perms.held(keys[A]) == {'talk'} and engine.wants_login(engine.key_lane(A)) is False


def test_a_personas_old_profile_becomes_its_only_keys_own(keys, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, '_profiles', lambda: tmp_path)
    monkeypatch.setattr(engine, '_lanes', {})
    (tmp_path / 'mcp-claude').mkdir()
    (tmp_path / 'mcp-claude' / 'Cookies').write_text('saved logins')
    keys[A] = {'id': A, 'persona': 'claude', 'permissions': ['talk']}
    name = engine.key_lane(A)
    engine._adopt(name, tmp_path / name)
    assert (tmp_path / name / 'Cookies').read_text() == 'saved logins' and not (tmp_path / 'mcp-claude').exists()


def test_two_keys_of_one_persona_inherit_nothing_and_a_plain_key_adopts_nothing(keys, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, '_profiles', lambda: tmp_path)
    monkeypatch.setattr(engine, '_lanes', {})
    for old in ('mcp-claude', 'mcp-client'):
        (tmp_path / old).mkdir()
    keys[A] = {'id': A, 'persona': 'claude', 'permissions': ['talk']}
    keys[B] = {'id': B, 'persona': 'claude', 'permissions': ['talk']}
    engine._adopt(engine.key_lane(A), tmp_path / engine.key_lane(A))
    assert (tmp_path / 'mcp-claude').is_dir() and not (tmp_path / engine.key_lane(A)).exists(), "which of the two was it?"
    keys.clear()
    keys[A] = {'id': A, 'persona': None, 'permissions': ['talk']}
    engine._adopt(engine.key_lane(A), tmp_path / engine.key_lane(A))
    assert (tmp_path / 'mcp-client').is_dir() and not (tmp_path / engine.key_lane(A)).exists()


def test_a_profile_in_use_is_not_moved_from_under_its_browser(keys, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, '_profiles', lambda: tmp_path)
    monkeypatch.setattr(engine, '_lanes', {'mcp-claude': object()})
    (tmp_path / 'mcp-claude').mkdir()
    keys[A] = {'id': A, 'persona': 'claude', 'permissions': ['talk']}
    engine._adopt(engine.key_lane(A), tmp_path / engine.key_lane(A))
    assert (tmp_path / 'mcp-claude').is_dir()


def test_a_keys_turn_never_reaches_a_persons_own_browser_or_its_tabs(keys, monkeypatch):
    """A turn a plain key typed counted as "a person's turn": it got her own
    lane, or the paired browser that chat had switched to."""
    tools = _tools()
    seen = {}
    monkeypatch.setattr(engine, 'apply', lambda s: None)
    monkeypatch.setattr(engine, 'turn', lambda: ('desk', ''))                  # what a typed turn in a chat answers
    monkeypatch.setattr(engine, 'hand', lambda chat: 'ext-krems-brave')         # that chat switched to the person's browser
    monkeypatch.setattr(engine, 'may', lambda who, device: who is not None)     # as the real one: nobody's turn gets nothing
    monkeypatch.setattr(engine, 'run', lambda using, name, op, args: (seen.update(name=name, turn=tools._turn.get()), ('ok', True))[1])
    _as(None, lambda: tools.execute('browser_look', {}, None, {}))
    assert seen['name'] == 'ext-krems-brave' and seen['turn'] == ('desk', ''), "the person's own turn: as it always was"
    _as(A, lambda: tools.execute('browser_look', {}, None, {}))
    assert seen['name'] == 'her-k-aaaaaaaa1111' and seen['turn'] == (None, 'an API key')
    from plugins.browser import device_driver
    said = _as(A, lambda: device_driver.run({'id': 'krems-brave', 'label': "Krem's Brave"}, 'tabs', 'tabs', None, {}, {}, None))
    assert said[1] is False and 'This turn was started by an API key.' in said[0]


def test_a_persona_whose_name_makes_another_folders_name_adopts_nothing(keys, tmp_path, monkeypatch):
    """lane_name squashes a persona's name: "Client!" makes 'mcp-client', the
    folder of the person's own browser at the door; "K-aaaaaaaa1111" makes
    another key's own lane; "Claude" and "claude" make one folder."""
    monkeypatch.setattr(engine, '_profiles', lambda: tmp_path)
    monkeypatch.setattr(engine, '_lanes', {})
    for old in ('mcp-client', 'mcp-k-bbbbbbbb1111', 'mcp-claude'):
        (tmp_path / old).mkdir()
    for persona in ('Client!', 'k-bbbbbbbb1111'):
        keys.clear()
        keys[A] = {'id': A, 'persona': persona, 'permissions': ['talk']}
        engine._adopt(engine.key_lane(A), tmp_path / engine.key_lane(A))
        assert not (tmp_path / engine.key_lane(A)).exists(), persona
    keys.clear()
    keys[A] = {'id': A, 'persona': 'Claude', 'permissions': ['talk']}
    keys[B] = {'id': B, 'persona': 'claude', 'permissions': ['talk']}
    engine._adopt(engine.key_lane(A), tmp_path / engine.key_lane(A))
    assert (tmp_path / 'mcp-claude').is_dir() and not (tmp_path / engine.key_lane(A)).exists()
    assert sorted(p.name for p in tmp_path.iterdir()) == ['mcp-claude', 'mcp-client', 'mcp-k-bbbbbbbb1111']


def test_an_open_lane_follows_its_key_within_one_pass_of_the_reaper(keys, monkeypatch):
    """Unticked: the cookie goes now, not at the key's next call. Revoked: the
    key never calls again, so the lane is closed too."""
    import asyncio
    monkeypatch.setattr(engine, 'settings', {'self_login': True})
    synced, closed = [], []

    class Lane:
        def __init__(self, name, logged_in):
            self.name, self.logged_in = name, logged_in

    async def sync(lane):
        synced.append((lane.name, engine.wants_login(lane.name)))
        lane.logged_in = engine.wants_login(lane.name)

    async def close(name):
        closed.append(name)
        engine._lanes.pop(name, None)
    monkeypatch.setattr(engine, '_sync_login', sync)
    monkeypatch.setattr(engine, '_close', close)
    keys[A] = {'id': A, 'persona': None, 'permissions': ['talk', 'browser']}
    keys[B] = {'id': B, 'persona': None, 'permissions': ['talk', 'browser']}
    mine, hers_, theirs = engine.key_lane(A), engine.key_lane(A, hers=True), engine.key_lane(B)
    monkeypatch.setattr(engine, '_lanes', {mine: Lane(mine, True), hers_: Lane(hers_, True), theirs: Lane(theirs, True),
                                           'sapphire': Lane('sapphire', True), 'mcp-client': Lane('mcp-client', False)})
    monkeypatch.setattr(engine, '_busy', {n: 0 for n in engine._lanes})
    asyncio.run(engine._follow_keys())
    assert synced == [] and closed == [], "ticked and there: nothing to do"
    keys[A]['permissions'] = ['talk']                       # unticked
    asyncio.run(engine._follow_keys())
    assert synced == [(mine, False), (hers_, False)] and closed == [], "its two lanes lose the cookie; nobody else's is touched"
    del keys[B]                                             # revoked
    asyncio.run(engine._follow_keys())
    assert (theirs, False) in synced and closed == [theirs]
    assert 'sapphire' in engine._lanes and 'mcp-client' in engine._lanes
