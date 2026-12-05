"""The classic memory engine's side of tests/test_embed_kept_near.py: its
memory, knowledge and people rows saved in a private turn are stamped KEPT_NEAR,
and its backfills and the re-embed job leave them alone while the embedder is
far.

This file needs the classic plugin (plugins.memory) and leaves core with it
(v3 rung 3I-5). The rule, and core's own rows, stay in test_embed_kept_near.py.
"""
import pytest

import core.api_fastapi  # noqa: F401  (route modules trip circular imports alone)
import core.embeddings as emb
from plugins.memory.tools import knowledge_tools as kb
from plugins.memory.tools import memory_tools as mt
from test_embed_kept_near import Embedder, private_turn, PRIVATE, PUBLIC


# ── the classic memory store ──

@pytest.fixture
def memory(tmp_path, monkeypatch):
    e = Embedder(far=True)
    monkeypatch.setattr('core.plugin_loader.plugin_loader.classic_memory_on', lambda: True)   # its tables are walked only where classic is the engine
    monkeypatch.setattr(mt, '_db_path', tmp_path / 'memory.db')
    monkeypatch.setattr(mt, '_db_initialized', False)
    monkeypatch.setattr(mt, '_backfill_done', False)
    monkeypatch.setattr(mt, '_get_embedder', lambda: e)
    return e


def _mem(content):
    with mt._get_connection() as conn:
        return conn.execute('SELECT embedding, embedding_provider, embedding_dim FROM memories '
                            'WHERE content = ?', (content,)).fetchone()


def test_memory_saved_in_a_private_turn_is_stamped_kept_near(memory):
    with private_turn():
        msg, ok = mt._save_memory(PRIVATE)
    assert ok, msg
    assert tuple(_mem(PRIVATE)) == (None, emb.KEPT_NEAR, None)
    assert memory.sent == []


def test_the_memory_backfill_leaves_it_alone_and_embeds_its_neighbours(memory, monkeypatch):
    with private_turn():
        assert mt._save_memory(PRIVATE)[1]
    monkeypatch.setattr(memory, 'available', False)        # the embedder is down for this save
    assert mt._save_memory(PUBLIC)[1]
    monkeypatch.setattr(memory, 'available', True)
    assert tuple(_mem(PUBLIC)) == (None, None, None), "setup: a row that only lacks a vector"
    monkeypatch.setattr(mt, '_backfill_done', False)
    mt._backfill_embeddings()                               # no turn here: a search started it
    assert memory.sent == [PUBLIC], "the private row's text went to the far embedder"
    assert tuple(_mem(PRIVATE)) == (None, emb.KEPT_NEAR, None)
    assert _mem(PUBLIC)[1] == 'test:remote'


def test_a_near_embedder_embeds_the_kept_row_and_replaces_the_stamp(memory, monkeypatch):
    with private_turn():
        assert mt._save_memory(PRIVATE)[1]
    memory.is_far = False                                   # the person moved to a local embedder
    monkeypatch.setattr(mt, '_backfill_done', False)
    mt._backfill_embeddings()
    assert memory.sent == [PRIVATE]
    row = _mem(PRIVATE)
    assert row[0] is not None and row[1] == 'test:remote' and row[2] == 3


def test_an_ordinary_save_is_untouched(memory):
    assert mt._save_memory(PUBLIC)[1]
    assert memory.sent == [PUBLIC] and _mem(PUBLIC)[1] == 'test:remote'

# ── the knowledge store: entries and people ──

@pytest.fixture
def knowledge(tmp_path, monkeypatch):
    e = Embedder(far=True)
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / 'knowledge.db')
    monkeypatch.setattr(kb, '_db_initialized', False)
    monkeypatch.setattr(kb, '_backfill_done', False)
    monkeypatch.setattr(kb, '_get_embedder', lambda: e)
    monkeypatch.setattr('core.knowledge_db.embedder', lambda: e)
    return e


def _entry(content):
    with kb._get_connection() as conn:
        return conn.execute('SELECT embedding, embedding_provider, embedding_dim FROM knowledge_entries '
                            'WHERE content = ?', (content,)).fetchone()


def _person(name):
    with kb._get_connection() as conn:
        return conn.execute('SELECT embedding, embedding_provider FROM people WHERE name = ?', (name,)).fetchone()


def test_knowledge_and_people_saved_in_a_private_turn_are_stamped_and_swept_around(knowledge, monkeypatch):
    tab = kb.create_tab('notes')
    tab_id = tab if isinstance(tab, int) else tab[0] if isinstance(tab, tuple) else tab['id']
    with private_turn():
        kb.add_entry(tab_id, PRIVATE)
        msg, ok = kb._save_person('Private Person', notes=PRIVATE)
        assert ok, msg
    assert tuple(_entry(PRIVATE)) == (None, emb.KEPT_NEAR, None)
    assert tuple(_person('Private Person')) == (None, emb.KEPT_NEAR)
    monkeypatch.setattr(knowledge, 'available', False)
    kb.add_entry(tab_id, PUBLIC)
    assert kb._save_person('Public Person', notes=PUBLIC)[1]
    monkeypatch.setattr(knowledge, 'available', True)
    monkeypatch.setattr(kb, '_backfill_done', False)
    kb._backfill_knowledge_embeddings()
    assert not any('PRIVATE' in t or 'Private Person' in t for t in knowledge.sent), knowledge.sent
    assert any(PUBLIC in t for t in knowledge.sent)
    assert tuple(_entry(PRIVATE)) == (None, emb.KEPT_NEAR, None)
    assert _entry(PUBLIC)[1] == 'test:remote' and _person('Public Person')[1] == 'test:remote'


def test_an_edit_in_a_private_turn_is_stamped_too(knowledge):
    tab = kb.create_tab('notes')
    tab_id = tab if isinstance(tab, int) else tab[0] if isinstance(tab, tuple) else tab['id']
    kb.add_entry(tab_id, PUBLIC)
    with kb._get_connection() as conn:
        eid = conn.execute('SELECT id FROM knowledge_entries WHERE content = ?', (PUBLIC,)).fetchone()[0]
    with private_turn():
        kb.update_entry(eid, PRIVATE)
    assert tuple(_entry(PRIVATE)) == (None, emb.KEPT_NEAR, None)
    assert PRIVATE not in knowledge.sent


# ── the re-embed job after an embedder swap ──

def test_the_reembed_job_and_its_count_leave_kept_rows_alone(memory, knowledge, monkeypatch):
    from core.embeddings import reembed
    tab = kb.create_tab('notes')
    tab_id = tab if isinstance(tab, int) else tab[0] if isinstance(tab, tuple) else tab['id']
    with private_turn():
        assert mt._save_memory(PRIVATE)[1]
        kb.add_entry(tab_id, PRIVATE)
        assert kb._save_person('Private Person', notes=PRIVATE)[1]
    assert mt._save_memory(PUBLIC)[1]
    kb.add_entry(tab_id, PUBLIC)
    new = Embedder(far=True)                                # the person swapped to another far embedder
    new.provider_id = 'test:other'
    counts = reembed._count_pending(new)
    assert counts == {'memories': 1, 'knowledge_entries': 1, 'people': 0}, counts
    monkeypatch.setattr(reembed, '_cancel_check', lambda: False)
    monkeypatch.setattr(reembed, '_bump_done', lambda *a, **k: None)
    monkeypatch.setattr(reembed, '_bump_error', lambda *a, **k: None)
    reembed._process_memories(new)
    reembed._process_knowledge_entries(new)
    reembed._process_people(new)
    assert sorted(new.sent) == [PUBLIC, PUBLIC], new.sent
    assert tuple(_mem(PRIVATE)) == (None, emb.KEPT_NEAR, None)
    near = Embedder(far=False)                              # ...and then to a local one
    near.provider_id = 'test:local'
    assert reembed._count_pending(near)['memories'] == 2
    reembed._process_memories(near)
    assert PRIVATE in near.sent and _mem(PRIVATE)[1] == 'test:local'


# ── its sweep is a second door onto a private chat's documents ──

def test_the_classic_sweep_leaves_a_private_chats_documents_alone(knowledge, monkeypatch, tmp_path):
    """Uploaded under a local embedder (a real vector, an ordinary stamp), then
    the person picks a far one: the sweep runs outside any turn."""
    import types
    import core.documents as d
    import core.api_fastapi as af
    chats = {'secret': {'private_chat': True}, 'desk': {'private_chat': False}}
    sm = types.SimpleNamespace(
        get_settings_for=lambda name: chats.get(name), chat_exists=lambda n: n in chats,
        list_chat_files=lambda include_hidden=False: [{'name': n, **s} for n, s in chats.items()])
    monkeypatch.setattr(af, 'get_system', lambda: types.SimpleNamespace(
        llm_chat=types.SimpleNamespace(session_manager=sm)))
    monkeypatch.setattr(d, '_dir', lambda: tmp_path / 'documents')
    monkeypatch.setattr(d, '_changed', lambda chat: None)
    monkeypatch.setattr(d, '_heal_later', lambda chat: None)
    monkeypatch.setattr(d, '_kept_near', {})
    knowledge.is_far = False
    d.add('secret', 'diary.txt', (PRIVATE + ' in a document. ').encode() * 5)
    d.add('desk', 'memo.txt', (PUBLIC + ' in a document. ').encode() * 5)
    knowledge.sent.clear()
    knowledge.is_far = True
    monkeypatch.setattr(type(knowledge), 'provider_id', 'test:far', raising=False)
    monkeypatch.setattr(kb, '_backfill_done', False)
    kb._backfill_knowledge_embeddings()
    assert not any('PRIVATE' in t for t in knowledge.sent), knowledge.sent
