"""A chat's documents are knowledge tabs in scope '__rag__:<chat>'. The
per-chat document routes check the chat; the general knowledge routes took any
scope, tab id or entry id. With the vault locked they listed, returned,
changed and deleted a sealed private chat's document text by name (bug hunt
2026-11-26, blind route scout). One gate was put in front of all of them.

Those general routes were the classic memory engine's and left core with it
(v3 rung 3I-5), gate and all. What is guarded now: nothing but the per-chat
routes reaches a chat's documents, and those answer 404 unless that chat can
be read right now.
"""
import types

import pytest

import core.api_fastapi  # noqa: F401
from core.api_fastapi import app, get_system
import _old_rows as old

SECRET = "PRIVATE-WORDS from a document attached to a private chat"


@pytest.fixture
def world(client, tmp_path, monkeypatch):
    """A sealed chat 'secret' and an ordinary chat 'desk', each with one
    document chunk."""
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / 'knowledge.db')
    monkeypatch.setattr('core.knowledge_db.embedder', lambda: types.SimpleNamespace(available=False))
    readable = {'desk': {'private_chat': False}}
    sm = types.SimpleNamespace(read_chat_settings=lambda name: readable.get(name))
    system = types.SimpleNamespace(llm_chat=types.SimpleNamespace(session_manager=sm))
    app.dependency_overrides[get_system] = lambda: system
    ids = {}
    for scope, text in (('__rag__:secret', SECRET), ('__rag__:desk', 'an ordinary document')):
        tab = old.tab('doc.txt', scope=scope, description='{}')
        ids[scope] = (tab, old.entry(tab, text))
    c, csrf = client
    yield types.SimpleNamespace(c=c, h={'X-CSRF-Token': csrf}, ids=ids, readable=readable)
    app.dependency_overrides.pop(get_system, None)


def test_the_route_file_holds_the_embedding_and_per_chat_routes_and_no_other():
    """A route added here that takes a scope, a tab id or an entry id is a new
    door to every chat's documents: it needs the chat checked first."""
    from core.routes.knowledge import router
    assert {r.path for r in router.routes} == {
        '/api/embedding/test', '/api/embedding/integrity', '/api/embedding/reembed',
        '/api/embedding/reembed/status', '/api/embedding/reembed/cancel',
        '/api/chats/{chat_name}/documents', '/api/chats/{chat_name}/documents/{filename:path}',
        '/api/chats/{chat_name}/images-in-view', '/api/chats/{chat_name}/images-in-view/{image_id}/hide'}


def test_no_general_route_reaches_a_chats_documents(world):
    """The classic engine's routes, by the addresses that leaked: gone for a
    sealed chat and for an ordinary one alike."""
    c, h = world.c, world.h
    for scope in ('__rag__:secret', '__rag__:desk'):
        tab, entry = world.ids[scope]
        calls = [(c.get, f'/api/knowledge/tabs?scope={scope}', {}),
                 (c.get, f'/api/knowledge/tabs/{tab}?scope={scope}', {}),
                 (c.get, f'/api/knowledge/tabs/{tab}', {}),
                 (c.get, f'/api/knowledge/tabs/{tab}/export?scope={scope}', {}),
                 (c.get, f'/api/knowledge/dedup?scope={scope}', {}),
                 (c.get, f'/api/knowledge/entries/{entry}', {}),
                 (c.put, f'/api/knowledge/entries/{entry}', {'json': {'content': 'overwritten'}, 'headers': h}),
                 (c.delete, f'/api/knowledge/entries/{entry}', {'headers': h}),
                 (c.delete, f'/api/knowledge/tabs/{tab}', {'headers': h}),
                 (c.post, '/api/knowledge/tabs', {'json': {'name': 'planted', 'scope': scope}, 'headers': h}),
                 (c.post, f'/api/knowledge/tabs/{tab}/entries', {'json': {'content': 'planted'}, 'headers': h})]
        for call, url, kw in calls:
            r = call(url, **kw)
            # 404 exactly. A 405 would mean ANOTHER method is registered on that
            # path: a new ungated reader beside a PUT probe would pass as "refused".
            assert r.status_code == 404, (url, r.status_code, r.text[:200])
            assert SECRET not in r.text and 'an ordinary document' not in r.text
    assert old.texts('__rag__:secret') == [SECRET], "nothing of it was touched"
    assert old.texts('__rag__:desk') == ['an ordinary document']


def test_the_per_chat_routes_answer_for_a_chat_that_can_be_read_and_404_for_a_sealed_one(world):
    c, h = world.c, world.h
    r = c.get('/api/chats/desk/documents')
    assert r.status_code == 200 and 'doc.txt' in r.text
    assert c.get('/api/chats/secret/documents').status_code == 404
    assert c.delete('/api/chats/secret/documents/doc.txt', headers=h).status_code == 404
    assert old.texts('__rag__:secret') == [SECRET], "nothing of it was touched"
    world.readable['secret'] = {'private_chat': True}              # the vault is open
    r = c.get('/api/chats/secret/documents')
    assert r.status_code == 200 and 'doc.txt' in r.text


def test_a_file_sent_to_a_sealed_chat_is_refused_before_it_is_read(world, monkeypatch):
    """Without the check at the door, documents.add still refuses at the end:
    after the file was read, cut up and run through the embedder, and with a
    400 that says the chat is there."""
    import core.documents as documents
    touched = []
    monkeypatch.setattr(documents, 'add', lambda *a, **k: touched.append(a) or {'filename': 'x.txt'})
    r = world.c.post('/api/chats/secret/documents', files={'file': ('x.txt', b'planted')}, headers=world.h)
    assert r.status_code == 404 and touched == []
    assert old.texts('__rag__:secret') == [SECRET]
    r = world.c.post('/api/chats/desk/documents', files={'file': ('x.txt', b'hello')}, headers=world.h)
    assert r.status_code == 200 and len(touched) == 1 and touched[0][0] == 'desk'


def test_a_picture_in_a_sealed_chat_cannot_be_hidden_from_outside(world, monkeypatch):
    hidden = []
    sm = get_system_for(world)
    sm.hide_image_from_view = lambda chat, image: hidden.append((chat, image)) or True
    assert world.c.post('/api/chats/secret/images-in-view/abc/hide', headers=world.h).status_code == 404
    assert hidden == []
    assert world.c.post('/api/chats/desk/images-in-view/abc/hide', headers=world.h).status_code == 200
    assert hidden == [('desk', 'abc')]


def get_system_for(world):
    """The session manager the world fixture put behind the routes."""
    return app.dependency_overrides[get_system]().llm_chat.session_manager


def test_a_change_to_a_chats_documents_is_not_announced_while_it_is_sealed():
    """The bus drops an event naming a sealed chat; `mind_changed` names the
    chat inside its document scope."""
    from core import event_bus
    seen = []
    old = list(event_bus._hidden_chat_probes)
    event_bus.set_hidden_chat_probe(lambda name: seen.append(name) or name == 'secret')
    try:
        assert event_bus._names_hidden_chat({'scope': '__rag__:secret'}) is True
        assert event_bus._names_hidden_chat({'scope': '__rag__:desk'}) is False
        assert event_bus._names_hidden_chat({'scope': 'default'}) is False
        assert 'default' not in seen, "an ordinary scope is not a chat name"
    finally:
        event_bus._hidden_chat_probes[:] = old
