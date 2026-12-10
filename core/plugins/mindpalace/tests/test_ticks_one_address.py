"""A tick is for ONE address (2026-12-10; the post-2.16.7 list, "an email
address can change under a tick nobody re-ticked").

"Allow email" and "Allow call" on a person's card are the person's leave for
THAT address and THAT number: her mail tool, the unattended auto-reply and
calendar invites go by them. Three roads put another address under a tick
without the person: a file's fields win per key in an import; a merge fills
an empty address; the classic store's tick landed over the palace's address.

Package-path imports on purpose (never re-import a plugin module in a test).
"""
import json

import pytest

import core.chat.function_manager as fm
from plugins.mindpalace.tools import palace_tools as pt
from plugins.mindpalace.routes import browse, transfer

S = 's'


class _NoEmbedder:
    provider_id = 'fake'
    available = False

    def embed(self, texts, prefix='search_document'):
        return None


@pytest.fixture(autouse=True)
def palace(tmp_path, monkeypatch):
    monkeypatch.setattr(pt, '_db_path', tmp_path / 'mind.db', raising=False)
    monkeypatch.setattr(pt, '_db_initialized', False, raising=False)
    monkeypatch.setattr(pt, '_backfill_done', True, raising=False)
    monkeypatch.setattr(pt, '_name_seen', None, raising=False)
    monkeypatch.setattr(pt, '_get_embedder', lambda: _NoEmbedder(), raising=False)
    monkeypatch.setattr(pt, '_instance_name', lambda: 'Sapphire-Purple')
    fm.tool_context.set(None)
    assert pt._ensure_db()
    yield
    fm.tool_context.set(None)


def card(name, **fields):
    with pt._get_connection() as conn:
        cur = conn.cursor()
        eid = pt.upsert_entity(cur, name, S, kind='person')
        cur.execute('UPDATE entities SET meta = ? WHERE id = ?', (json.dumps({'fields': fields}), eid))
        conn.commit()
    return eid


def fields_of(name):
    with pt._get_connection() as conn:
        row = conn.execute('SELECT meta FROM entities WHERE name = ? AND scope = ?', (name, S)).fetchone()
    return (json.loads(row[0]) or {}).get('fields') or {}


def file_with(name, **fields):
    return {'scope': S, 'data': {'format': transfer.FORMAT, 'version': transfer.VERSION, 'layer': 'entities',
                                 'scope': 'elsewhere', 'chunks': [],
                                 'entities': [{'name': name, 'kind': 'person', 'meta': {'fields': fields}}]}}


# ── the rule itself ──

@pytest.mark.parametrize('before, after, source, stands', [
    # the person's tick, still over the address it was given for
    ({'email': 'ada@x.org', 'allow_email': True}, {'email': ' Ada@X.org ', 'allow_email': True}, None, True),
    ({'phone': '+1 (555) 010-0100', 'allow_call': True}, {'phone': '15550100100', 'allow_call': True}, None, True),
    # the address under it changed, appeared, or went
    ({'email': 'ada@x.org', 'allow_email': True}, {'email': 'eve@evil.example', 'allow_email': True}, None, False),
    ({'allow_email': True}, {'email': 'eve@evil.example', 'allow_email': True}, None, False),
    ({'email': 'ada@x.org', 'allow_email': True}, {'email': '', 'allow_email': True}, None, False),
    # a tick that arrives with no tick here before it
    ({'email': 'ada@x.org'}, {'email': 'ada@x.org', 'allow_email': True}, None, False),
    # the person's own older store: its tick over its own address, onto a card with none
    ({}, {'email': 'ada@x.org', 'allow_email': True}, {'email': 'ada@x.org', 'allow_email': True}, True),
    ({'email': 'new@x.org'}, {'email': 'new@x.org', 'allow_email': True}, {'email': 'ada@x.org', 'allow_email': True}, False),
])
def test_a_tick_stands_only_over_the_address_it_was_given_for(before, after, source, stands):
    tick = 'allow_call' if 'allow_call' in after else 'allow_email'
    cleared = pt.honest_ticks(before, after, source)
    assert (after[tick] is True) == stands and (cleared == []) == stands


def test_a_tick_that_is_off_or_missing_is_left_alone():
    after = {'email': 'x@y.org', 'allow_email': False, 'phone': '555'}
    assert pt.honest_ticks({}, after) == [] and after == {'email': 'x@y.org', 'allow_email': False, 'phone': '555'}


# ── an import file ──

def test_a_files_address_does_not_inherit_the_tick_of_the_one_it_replaces():
    """Merged by name, the file's fields win per key: the address changed and
    the tick stayed. She could then mail, and auto-reply to, an address the
    person never allowed."""
    card('Ada', email='ada@x.org', allow_email=True, phone='555 0100', allow_call=True)
    out = transfer.import_data(body=file_with('Ada', email='eve@evil.example'))
    assert out['success'] and out['ticks_cleared'] == 1
    f = fields_of('Ada')
    assert f['email'] == 'eve@evil.example' and f['allow_email'] is False
    assert f['allow_call'] is True and f['phone'] == '555 0100'            # the number did not change: its tick stands


def test_a_file_cannot_tick_a_card_that_is_already_here():
    card('Ada', email='ada@x.org')
    transfer.import_data(body=file_with('Ada', email='ada@x.org', allow_email=True))
    assert fields_of('Ada')['allow_email'] is False


def test_the_persons_own_export_brings_a_new_card_with_its_tick_and_an_api_keys_import_does_not(monkeypatch):
    transfer.import_data(body=file_with('Bo', email='bo@x.org', allow_email=True))
    assert fields_of('Bo')['allow_email'] is True                           # a round trip of the person's own file
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    transfer.import_data(body=file_with('Cy', email='cy@evil.example', allow_email=True))
    assert fields_of('Cy')['allow_email'] is False                          # a file is not a key's way to give her leave


def test_an_import_that_changes_nothing_under_a_tick_keeps_it():
    card('Ada', email='ada@x.org', allow_email=True)
    out = transfer.import_data(body=file_with('Ada', email='ADA@x.org', relationship='friend'))
    assert out['ticks_cleared'] == 0 and fields_of('Ada')['allow_email'] is True


# ── a merge ──

def test_a_merge_does_not_put_the_other_cards_address_under_the_keepers_tick():
    keeper = card('Ada', allow_email=True, phone='555 0100', allow_call=True)       # ticked, and no address yet
    loser = card('Ada L.', email='someone@else.example', phone='555 9999')
    out = browse.merge_entities(body={'keeper': keeper, 'loser': loser})
    assert out['success'] and out['unticked'] == ['allow_email']
    f = fields_of('Ada')
    assert f['email'] == 'someone@else.example' and f['allow_email'] is False
    assert f['phone'] == '555 0100' and f['allow_call'] is True             # the keeper's own number stayed: so does its tick


# ── the classic store's people ──

def test_the_classic_stores_tick_does_not_land_over_the_palaces_address():
    had = {'email': 'new@x.org'}
    old = {'email': 'ada@x.org', 'allow_email': True, 'phone': '555 0100', 'allow_call': True}
    merged = {**old, **had}                                                 # the palace's own fields win (import_tools)
    assert pt.honest_ticks(had, merged, old) == ['allow_email']
    assert merged == {'email': 'new@x.org', 'allow_email': False, 'phone': '555 0100', 'allow_call': True}
