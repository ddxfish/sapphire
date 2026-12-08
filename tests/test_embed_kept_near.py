"""Isolation hunt E1 and the second half of E2 (2026-11-26, Krem's go).

A memory, a knowledge entry or a private chat's document saved in a PRIVATE
turn is held back from an embedder that is off this machine and its network.
It was then stored with no vector and looked exactly like a row saved while
the embedder was down, and every deferred job (the backfills, the re-embed
after a swap) sent such rows to whatever embedder was active, outside any
turn.

The fix: the row remembers. Its existing `embedding_provider` column is
stamped KEPT_NEAR, and every job leaves those rows alone while the embedder
is far. A local or LAN embedder embeds them and the stamp is replaced.

Temporary databases only. Here: the rule itself and core's own rows, the
chunks of each chat's attached documents (core/knowledge_db.py). The Mind
Palace's rows: core/plugins/mindpalace/tests/test_kept_near.py. The classic
engine's rows and its sweeps: tests/test_classic_kept_near.py, which leaves
core with that engine (v3 rung 3I).
"""
import types

import numpy as np
import pytest

from core import acting

import core.api_fastapi  # noqa: F401  (route modules trip circular imports alone)
import core.embeddings as emb
from core.chat.function_manager import scope_private
from core import knowledge_db as kdb

PRIVATE = "PRIVATE-WORDS said in a private chat"
PUBLIC = "ordinary words from an ordinary chat"


class Embedder:
    """A remote embedder as the real ones behave: it refuses a private turn's
    text when it is far, and keeps a list of every text it was sent."""
    provider_id = 'test:remote'
    dimension = 3
    available = True

    def __init__(self, far=True):
        self.is_far = far
        self.sent = []

    def embed(self, texts, prefix='search_document'):
        if emb.kept_near(self):
            return None
        self.sent += list(texts)
        return np.ones((len(texts), 3), dtype=np.float32)


class private_turn:
    def __enter__(self):
        self.token = scope_private.set(True)

    def __exit__(self, *a):
        scope_private.reset(self.token)


# ── the rule itself ──

def test_far_and_near():
    assert emb.far(Embedder(far=True)) and not emb.far(Embedder(far=False))
    assert not emb.far(emb.LocalEmbedder()) and not emb.far(emb.NullEmbedder())
    assert not emb.far(None)


def test_the_real_remote_embedder_is_far_only_off_the_network(monkeypatch):
    r = emb.RemoteEmbedder()
    monkeypatch.setattr(emb.config, 'EMBEDDING_API_URL', 'https://embed.example.com', raising=False)
    assert emb.far(r)
    for near in ('http://192.168.1.20:8080', 'http://localhost:8080', 'http://nas:8080'):
        monkeypatch.setattr(emb.config, 'EMBEDDING_API_URL', near, raising=False)
        assert not emb.far(r), near


def test_an_embedder_that_does_not_say_counts_as_far():
    """A plugin's embedder with nothing known about it: fail closed."""
    class Unknown:
        provider_id, available = 'x', True
    assert emb.far(Unknown())


def test_kept_near_is_a_private_turn_meeting_a_far_embedder():
    far, near = Embedder(True), Embedder(False)
    assert not emb.kept_near(far), "an ordinary turn is not held back"
    with private_turn():
        assert emb.kept_near(far) and not emb.kept_near(near)
        assert emb.kept_stamp(far) == emb.KEPT_NEAR and emb.kept_stamp(near) is None
    assert emb.kept_stamp(far) is None


def test_a_plugins_cloud_embedder_is_gated_like_the_built_in_ones():
    """Only the two built-in remote classes checked the private turn
    themselves; a plugin's cloud embedder was handed the text."""
    class PluginCloud:
        PROVIDER_ID = 'plug:cloud'
        provider_id = 'plug:cloud'
        dimension = 3
        available = True
        sent = []

        def embed(self, texts, prefix='search_document'):
            type(self).sent += list(texts)
            return np.full((len(texts), 3), 3 ** -0.5, dtype=np.float32)    # unit length: the canary checks

    reg = emb.embedding_registry
    reg.register_plugin('test_plug_cloud', PluginCloud, 'Plug cloud', 'test-plugin', is_local=False)
    try:
        inst = reg.create('test_plug_cloud')
        assert emb.far(inst)
        PluginCloud.sent.clear()                 # the registry's own canary line
        with private_turn():
            assert inst.embed([PRIVATE]) is None
        assert PluginCloud.sent == []
        assert inst.embed([PUBLIC]) is not None and PluginCloud.sent == [PUBLIC]
        assert inst.provider_id == 'plug:cloud' and inst.available
    finally:
        reg.unregister_plugin('test-plugin')


# ── core's knowledge file: the chunks of each chat's documents ──

@pytest.fixture
def knowledge(tmp_path, monkeypatch):
    e = Embedder(far=True)
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / 'knowledge.db')
    monkeypatch.setattr('core.knowledge_db.embedder', lambda: e)
    return e


# ── a private chat's documents: the second door of E2 ──

def test_a_private_chats_document_stays_off_a_far_embedder_through_every_job(knowledge, monkeypatch, tmp_path):
    import core.documents as d
    import core.api_fastapi as af
    chats = {'secret': {'private_chat': True}, 'desk': {'private_chat': False}}
    sm = types.SimpleNamespace(get_settings_for=lambda name: chats.get(name), chat_exists=lambda n: n in chats)
    monkeypatch.setattr(af, 'get_system', lambda: types.SimpleNamespace(
        llm_chat=types.SimpleNamespace(session_manager=sm)))
    monkeypatch.setattr(d, '_dir', lambda: tmp_path / 'documents')
    monkeypatch.setattr(d, '_changed', lambda chat: None)
    monkeypatch.setattr(d, '_heal_later', lambda chat: None)
    monkeypatch.setattr(d, '_kept_near', {})
    d.add('secret', 'diary.txt', (PRIVATE + ' in a document. ').encode() * 5)
    d.add('desk', 'memo.txt', (PUBLIC + ' in a document. ').encode() * 5)
    assert knowledge.sent and not any('PRIVATE' in t for t in knowledge.sent), "upload"
    with kdb.connection() as conn:
        stamps = {r[0] for r in conn.execute(
            "SELECT embedding_provider FROM knowledge_entries WHERE content LIKE '%PRIVATE%'")}
    assert stamps == {emb.KEPT_NEAR}
    knowledge.sent.clear()
    d._heal('secret')                                       # the documents' own repair thread
    assert not any('PRIVATE' in t for t in knowledge.sent), knowledge.sent

# ── the swap from a local embedder to a far one (bug hunt 2026-11-26) ──
# A private chat's document saved while the embedder was LOCAL has a real
# vector and an ordinary stamp. The stamp cannot say "private", so the walks
# that run outside any turn ask which chats are private.

@pytest.fixture
def two_chats(knowledge, monkeypatch, tmp_path):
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
    knowledge.is_far = False                                 # uploads happen under a local embedder
    d.add('secret', 'diary.txt', (PRIVATE + ' in a document. ').encode() * 5)
    d.add('desk', 'memo.txt', (PUBLIC + ' in a document. ').encode() * 5)
    with kdb.connection() as conn:
        assert {r[0] for r in conn.execute('SELECT embedding_provider FROM knowledge_entries')} == {'test:remote'}
    knowledge.sent.clear()
    knowledge.is_far = True                                  # the person picks a far embedder
    monkeypatch.setattr(type(knowledge), 'provider_id', 'test:far', raising=False)
    return types.SimpleNamespace(d=d, chats=chats, embedder=knowledge)


def test_the_reembed_job_does_not_send_a_private_chats_documents_after_a_swap(two_chats):
    from core.embeddings import reembed
    e = two_chats.embedder
    assert reembed._count_pending(e)['knowledge_entries'] > 0
    reembed._process_knowledge_entries(e)
    assert e.sent and not any('PRIVATE' in t for t in e.sent), "a private chat's document went to the far embedder"
    assert reembed._count_pending(e)['knowledge_entries'] == 0, "what the walk leaves out is not reported as pending"


def test_nor_does_the_documents_own_heal(two_chats):
    e = two_chats.embedder
    two_chats.d._heal('secret')
    assert not any('PRIVATE' in t for t in e.sent)
    two_chats.d._heal('desk')
    assert any('ordinary' in t for t in e.sent), "an ordinary chat's document heals as ever"
    assert two_chats.d._kept_near.get((acting.ONE, 'secret')) == 'test:far', "and the private one is not retried every turn"


def test_a_chat_that_is_ordinary_now_gets_its_kept_chunks_embedded(two_chats):
    """Stamped at an upload when the chat was private (or could not be read).
    It is ordinary now, so the heal embeds them: the stamp was permanent."""
    with kdb.connection() as conn:
        conn.execute("UPDATE knowledge_entries SET embedding = NULL, embedding_dim = NULL, "
                     "embedding_provider = ? WHERE content LIKE '%PRIVATE%'", (emb.KEPT_NEAR,))
        conn.commit()
    two_chats.chats['secret']['private_chat'] = False
    two_chats.d._heal('secret')
    assert any('PRIVATE' in t for t in two_chats.embedder.sent)
    with kdb.connection() as conn:
        assert {r[0] for r in conn.execute(
            "SELECT embedding_provider FROM knowledge_entries WHERE content LIKE '%PRIVATE%'")} == {'test:far'}


def test_cannot_list_the_chats_leaves_every_chats_documents_out(two_chats, monkeypatch):
    import core.api_fastapi as af
    from core.embeddings import reembed

    def gone():
        raise RuntimeError("not up")
    monkeypatch.setattr(af, 'get_system', gone)
    reembed._process_knowledge_entries(two_chats.embedder)
    assert two_chats.embedder.sent == []
