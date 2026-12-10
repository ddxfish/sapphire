"""Three bugs in what a save writes and what a filter finds (the 2.16.7 list,
fixed 2026-12). New saves and reads only: no stored row is rewritten.

  483  save_memory(entity=NAME) without layer=entities tied the memory to
       nobody, while its receipt and the ledger said "entity: NAME".
  416  a memory saved while the embedder was DOWN had no vector until a
       restart: only a FAILED embed reopened the sweep's latch.
  489  a label saved as "work, urgent" is ONE stored label, and a filter
       splits on commas: the memory was found by neither word.

Package-path imports on purpose (never re-import a plugin module in a test).
"""
import numpy as np
import pytest

import core.chat.function_manager as fm
import core.embeddings as emb
from core.chat.function_manager import scope_private
from core.chat.llm_providers import resolve
from plugins.mindpalace.tools import palace_tools as pt

LOCAL = 'qwen-box'


class Embedder:
    provider_id = 'test:remote'
    dimension = 3

    def __init__(self, far=False):
        self.is_far, self.available, self.sent = far, True, []

    def embed(self, texts, prefix='search_document'):
        if emb.kept_near(self):
            return None
        self.sent += list(texts)
        return np.ones((len(texts), 3), dtype=np.float32)


@pytest.fixture(autouse=True)
def _clean_turn():
    fm.tool_context.set(None)
    yield
    fm.tool_context.set(None)


@pytest.fixture
def palace(tmp_path, monkeypatch):
    e = Embedder()
    monkeypatch.setattr(pt, "_db_path", tmp_path / "mind.db", raising=False)
    monkeypatch.setattr(pt, "_db_initialized", False, raising=False)
    monkeypatch.setattr(pt, "_backfill_done", False, raising=False)
    monkeypatch.setattr(pt, "_name_seen", None, raising=False)
    monkeypatch.setattr(pt, "_get_embedder", lambda: e, raising=False)
    monkeypatch.setattr(pt, "_instance_name", lambda: 'Sapphire-Purple')
    monkeypatch.setattr(pt, "_private_filter_on", lambda: True)
    monkeypatch.setattr(resolve, "is_local", lambda key, conf=None: key == LOCAL)
    return e


def _save(text, **kw):
    msg, ok = pt._save_memory(text, 's', **kw)
    assert ok, msg
    return int(msg.split('ID: ')[1].split(',')[0]), msg


def _links(cid):
    """The names of the cards this memory is tied to by a mention."""
    with pt._get_connection() as conn:
        return sorted(r[0] for r in conn.execute(
            "SELECT e.name FROM edges d JOIN entities e ON e.id = d.dst_id "
            "WHERE d.src_type = 'chunk' AND d.src_id = ? AND d.dst_type = 'entity' AND d.kind = 'mentions'", (cid,)))


def _row(cid, cols):
    with pt._get_connection() as conn:
        return tuple(conn.execute(f'SELECT {cols} FROM chunks WHERE id = ?', (cid,)).fetchone())


def _last_ledger():
    with pt._get_connection() as conn:
        return conn.execute("SELECT summary FROM ledger ORDER BY id DESC LIMIT 1").fetchone()[0]


# ── 483: who a memory is about ───────────────────────────────────────────────

def test_a_memory_about_a_known_person_is_linked_to_their_card(palace):
    _save("Ada keeps bees on the roof.", layer='entities', entity='Ada')            # her card
    cid, receipt = _save("We walked the long way home and talked about the hives.", entity='Ada')
    assert _links(cid) == ['Ada']                                # tied to her though the text never names her
    assert 'linked: Ada' in receipt and 'entity:' not in receipt and 'not linked' not in receipt
    assert _row(cid, 'layer, entity_id') == ('events', None)     # a memory, not a fact row of the card
    assert '(Ada)' in _last_ledger()


def test_a_name_with_no_card_is_not_claimed(palace):
    """The receipt and the ledger said "entity: Zed" for a memory tied to nobody."""
    cid, receipt = _save("Zed fixed the pump before lunch.", entity='Zed')
    assert _links(cid) == []
    assert "not linked to 'Zed': no card by that name" in receipt and 'entity: Zed' not in receipt
    assert '(Zed)' not in _last_ledger() and 'saved to events' in _last_ledger()
    with pt._get_connection() as conn:                           # and no card was made by the save
        assert conn.execute("SELECT COUNT(*) FROM entities WHERE name = 'Zed'").fetchone()[0] == 0


def test_the_named_person_is_linked_once_when_the_text_names_them_too(palace):
    _save("Ada keeps bees.", layer='entities', entity='Ada')
    _save("Bo builds boats.", layer='entities', entity='Bo')
    cid, receipt = _save("Ada and Bo argued about varnish.", entity='ada')         # any case
    assert _links(cid) == ['Ada', 'Bo']
    assert receipt.count('Ada') == 1 and 'linked: Ada, Bo' in receipt


def test_a_nickname_is_written_as_the_cards_own_name(palace):
    _save("Samantha keeps the keys.", layer='entities', entity='Samantha')
    with pt._get_connection() as conn:
        eid = conn.execute("SELECT id FROM entities WHERE name = 'Samantha'").fetchone()[0]
        before = conn.execute("SELECT mentions FROM entities WHERE id = ?", (eid,)).fetchone()[0]
    cid, receipt = _save("Samantha locked up early.", entity='samantha')
    assert 'linked: Samantha' in receipt and '(Samantha)' in _last_ledger()
    with pt._get_connection() as conn:                           # named in `entity` AND in the text: counted once
        assert conn.execute("SELECT mentions FROM entities WHERE id = ?", (eid,)).fetchone()[0] == before + 1


def test_a_cloud_turn_cannot_link_to_a_card_it_may_not_see(palace):
    """A local model's private card is not a cloud turn's to find: naming it
    must not tie a memory to it, say it exists, or touch it."""
    fm.tool_context.set({'provider': LOCAL, 'model': 'm', 'chat': 'c'})
    _save("Mira is the name I keep to myself.", layer='entities', entity='Mira')
    with pt._get_connection() as conn:
        card = conn.execute("SELECT id, wr_private, mentions, updated FROM entities WHERE name = 'Mira'").fetchone()
    assert card[1] == 1                                          # the fixture's private filter is on: a private card
    fm.tool_context.set({'provider': 'claude', 'model': 'm', 'chat': 'c'})
    cid, receipt = _save("Walked the long way home with her.", entity='Mira')
    assert _links(cid) == []
    assert "not linked to 'Mira': no card by that name" in receipt and 'linked: Mira' not in receipt
    assert 'layer=entities' not in receipt                       # no advice that would file a fact under the hidden card
    assert 'Mira' not in _last_ledger()
    with pt._get_connection() as conn:
        assert tuple(conn.execute("SELECT id, wr_private, mentions, updated FROM entities WHERE name = 'Mira'").fetchone()) == tuple(card)


def test_cards_that_could_not_be_read_are_not_called_missing(palace, monkeypatch):
    from plugins.mindpalace.tools import metadata as md
    _save("Ada keeps bees.", layer='entities', entity='Ada')
    monkeypatch.setattr(md, 'entity_aliases', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('db busy')))
    cid, receipt = _save("We talked about the hives.", entity='Ada')
    assert "the cards could not be read just now" in receipt and 'no card by that name' not in receipt


def test_a_fact_row_of_a_card_is_as_before(palace):
    cid, receipt = _save("Ada keeps bees on the roof.", layer='entities', entity='Ada')
    assert 'entity: Ada' in receipt and 'linked' not in receipt
    assert _links(cid) == []                                     # no self-edge: the entity_id column says whose it is
    assert _row(cid, 'layer')[0] == 'entities' and _row(cid, 'entity_id')[0] is not None
    plain, receipt = _save("Nobody is named here.")
    assert _links(plain) == [] and 'entity' not in receipt and 'linked' not in receipt


# ── 416: a save while the embedder is down ───────────────────────────────────

def test_a_memory_saved_while_the_embedder_is_down_gets_its_vector_when_it_returns(palace):
    pt._backfill_embeddings()                                    # an empty palace: the sweep closes its latch
    assert pt._store().backfill_done
    palace.available = False
    cid, _ = _save("saved while the embedder was still loading")
    assert _row(cid, 'embedding, embedding_provider') == (None, None)
    assert pt._store().backfill_done is False                    # the save reopened the latch (it used to stay shut)
    palace.available = True
    pt._backfill_embeddings()                                    # what the next search starts
    assert _row(cid, 'embedding')[0] is not None and _row(cid, 'embedding_provider')[0] == 'test:remote'


def test_a_normal_save_leaves_the_latch_alone(palace):
    pt._backfill_embeddings()
    done = pt._store().backfill_done
    resets = pt._store().latch_resets
    cid, _ = _save("saved with the embedder up")
    assert _row(cid, 'embedding')[0] is not None
    assert pt._store().backfill_done == done and pt._store().latch_resets == resets


def test_a_private_chats_memory_saved_while_it_was_down_still_stays_near(palace):
    """Reopening the latch must not hand a private chat's words to an embedder
    off this machine: the row's own mark holds it back in the sweep."""
    palace.is_far = True
    pt._backfill_embeddings()                                    # the latch is shut, as on a running install
    assert pt._store().backfill_done
    palace.available = False
    fm.tool_context.set({'provider': LOCAL, 'model': 'm', 'chat': 'c'})
    token = scope_private.set(True)
    try:
        cid, _ = _save("PRIVATE-WORDS said in a private chat")
    finally:
        scope_private.reset(token)
        fm.tool_context.set(None)
    assert pt._store().backfill_done is False                    # the save reopened it...
    palace.available = True
    pt._backfill_embeddings()
    assert palace.sent == [] and _row(cid, 'embedding')[0] is None   # ...and the sweep it let in sent nothing out


# ── 489: a label filter and a label of two parts ─────────────────────────────

def _recent(label):
    text, ok = pt._get_recent_memories('s', 20, label=label)
    assert ok, text
    return text


def test_a_filter_finds_a_memory_by_one_part_of_its_label(palace):
    _save("the roof leak estimate", label='work, urgent')
    _save("a quiet note", label='home')
    _save("spelling practice", label='homework')
    assert 'roof leak' in _recent('work') and 'roof leak' in _recent('urgent')
    assert 'roof leak' in _recent('urgent, work') and 'roof leak' in _recent('WORK')
    assert 'spelling' not in _recent('work')                     # a part, never a piece of a word
    assert 'roof leak' not in _recent('home') and 'quiet note' in _recent('home')
    assert 'roof leak' in _recent('home, urgent') and 'quiet note' in _recent('home, urgent')
    with pt._get_connection() as conn:                           # the stored label is exactly what was saved
        assert conn.execute("SELECT label FROM chunks WHERE content LIKE 'the roof%'").fetchone()[0] == 'work, urgent'


def test_a_label_with_like_wildcards_is_matched_as_written(palace):
    _save("day one", label='session:2026_01')
    _save("day two", label='session:2026x01')
    _save("half", label='50%')
    assert 'day one' in _recent('session:2026_01') and 'day two' not in _recent('session:2026_01')
    assert 'half' in _recent('50%') and 'day one' not in _recent('50%')
    sql, params = pt._label_clause(['a_b', 'c'])
    assert sql.count('LIKE ?') == 2 and params == ['%,a\\_b,%', '%,c,%']


def test_search_uses_the_same_rule(palace):
    _save("the roof leak estimate from the builder", label='work, urgent')
    text, ok = pt._search_memory('roof leak', 's', label='urgent')
    assert ok and 'estimate from the builder' in text            # the memory's own words (a miss echoes the query)
    text, ok = pt._search_memory('roof leak', 's', label='home')
    assert ok and 'estimate from the builder' not in text and 'No memories found' in text
