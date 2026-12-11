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


# ── found by the pre-Blue hunt (2026-12-10) ──

@pytest.mark.parametrize('written', ['true', 'True', ' yes ', 'on', '1', 1])
def test_a_tick_written_as_text_or_a_number_is_a_tick_and_is_held_to_the_same_rule(written, monkeypatch):
    """The rule looked for a real `true`; the contact book read ticks with
    bool(). A file with "allow_email": "true" walked past the rule and was
    read as leave to mail that address: by an API key holding only the bulk
    data permission, on a new card or an old one."""
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    transfer.import_data(body=file_with('Mallory', email='m@evil.example', allow_email=written, phone='555 0199', allow_call=written))
    f = fields_of('Mallory')
    assert f['allow_email'] is False and f['allow_call'] is False
    assert [p for p in pt._get_people_provider(S) if p['name'] == 'Mallory' and (p['email_whitelisted'] or p['call_whitelisted'])] == []
    card('Ada', email='ada@x.org')
    transfer.import_data(body=file_with('Ada', email='eve@evil.example', allow_email=written))
    assert fields_of('Ada')['allow_email'] is False


@pytest.mark.parametrize('stored, on', [(True, True), ('true', True), (1, True), ('yes', True),
                                        (False, False), ('false', False), ('no', False), (0, False), (None, False),
                                        ('', False), (2, False), ([], False)])
def test_the_contact_book_reads_a_tick_the_same_way(stored, on):
    """bool("false") is True: a card holding the text "false" was allowed."""
    card('Bo', email='bo@x.org', allow_email=stored)
    (bo,) = [p for p in pt._get_people_provider(S) if p['name'] == 'Bo']
    assert bo['email_whitelisted'] is on and pt.ticked(stored) is on


def test_a_tick_that_stands_is_stored_as_a_plain_true_and_one_that_is_off_as_a_plain_false():
    after = {'email': 'ada@x.org', 'allow_email': 'true', 'phone': '555 0100', 'allow_call': 'false'}
    assert pt.honest_ticks({'email': 'ada@x.org', 'allow_email': True}, after) == []
    assert after['allow_email'] is True and after['allow_call'] is False


@pytest.mark.parametrize('before, after, same', [
    ('+1 (555) 010-0100', '555 010 0100', True),          # the country code came or went
    ('5550100100', '+15550100100', True),
    ('555 010 0100', '555 010 0199', False),
    ('010 0100', '+1 555 010 0100', False),                # seven digits fit any area code: not the same number
    ('010 0100', '0100100', True),                         # the same digits, however short
    ('555 010 0100', '+1 999 010 0100', False),
    ('0100', '555 010 0100', False),                       # too short to be the same number
    ('', '555 010 0100', False),
])
def test_a_phone_number_in_another_format_is_the_same_number(before, after, same):
    fields = {'phone': after, 'allow_call': True}
    cleared = pt.honest_ticks({'phone': before, 'allow_call': True}, fields)
    assert (cleared == []) is same and fields['allow_call'] is same


def test_an_api_key_cannot_take_a_private_cards_id_by_creating_its_name(monkeypatch):
    import core.chat.function_manager as fm
    from core.chat.llm_providers import resolve
    monkeypatch.setattr(resolve, 'is_local', lambda key, conf=None: key == 'glm-local')
    monkeypatch.setattr(pt, '_private_filter_on', lambda: True)
    fm.tool_context.set({'provider': 'glm-local', 'model': 'glm', 'chat': 'c'})
    msg, ok = pt._save_memory('Dr Lee is the cardiologist', S, layer='entities', entity='Dr Lee')
    assert ok, msg
    fm.tool_context.set(None)
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: True)
    out = browse.create_entity(body={'name': 'dr lee', 'scope': S, 'kind': 'person'})
    assert isinstance(out, tuple) and out[1] == 409 and 'id' not in out[0]
    with pt._get_connection() as conn:
        assert conn.execute("SELECT kind FROM entities WHERE name = 'Dr Lee'").fetchone()[0] is None    # nothing was written onto it
    assert browse.create_entity(body={'name': 'Pat', 'scope': S})['success']
    monkeypatch.setattr(pt, 'token_at_the_page', lambda: False)
    assert browse.create_entity(body={'name': 'Dr Lee', 'scope': S})['success']                         # the person, in the app
