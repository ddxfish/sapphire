"""Two history managers in one process (one per person, later), and the one
door everything reaches a manager through. v3 rung 3, step 3F (history)."""
import gc
import threading
import types
from pathlib import Path
from unittest.mock import patch

import pytest

import core.chat.history as hist
from core import event_bus

ROOT = Path(__file__).resolve().parent.parent


def _manager(folder):
    defaults = {"prompt": "default"}
    with patch("core.chat.history.get_system_defaults", side_effect=lambda: dict(defaults)), \
         patch("core.chat.history.get_user_defaults", side_effect=lambda: dict(defaults)):
        return hist.ChatSessionManager(history_dir=str(folder))


@pytest.fixture
def two(tmp_path, monkeypatch):
    """A has a private chat `secret`; B, built AFTER it, has only ordinary chats.
    No vault file: the flag alone, as before there was a vault."""
    monkeypatch.setattr(hist, '_vault_sealed', lambda: False)
    defaults = {"prompt": "default"}
    with patch("core.chat.history.get_system_defaults", side_effect=lambda: dict(defaults)), \
         patch("core.chat.history.get_user_defaults", side_effect=lambda: dict(defaults)):
        a = hist.ChatSessionManager(history_dir=str(tmp_path / 'a'))
        a.create_chat("secret")
        a.set_active_chat("secret")
        assert a.update_chat_settings({'private_chat': True}, expected_active="secret")
        a.create_chat("desk")
        assert a.set_active_chat("desk")
        b = hist.ChatSessionManager(history_dir=str(tmp_path / 'b'))
        b.create_chat("desk")
        b.create_chat("garden")
        assert b.set_active_chat("desk")
        monkeypatch.setattr(hist, '_vault_sealed', lambda: True)       # the vault locks
        yield a, b


def test_a_second_manager_does_not_take_the_first_ones_hidden_chats_off_the_bus(two):
    """The bus asks 'is this chat hidden' before any event leaves. It used to
    ask only the manager built LAST: with a second one, an event naming the
    first one's sealed chat went out to every tab."""
    a, b = two
    assert a.names_sealed_chat('secret') and not b.names_sealed_chat('secret')
    assert event_bus._names_hidden_chat({'chat': 'secret'}) is True
    assert event_bus._names_hidden_chat({'scope': '__rag__:secret'}) is True
    assert event_bus._names_hidden_chat({'chat': 'desk'}) is False
    assert event_bus._names_hidden_chat({'chat': 'garden'}) is False


def test_a_manager_that_is_gone_is_not_asked_any_more(tmp_path, monkeypatch):
    monkeypatch.setattr(hist, '_vault_sealed', lambda: False)
    asked = []
    monkeypatch.setattr(hist.ChatSessionManager, 'names_sealed_chat', lambda self, name: asked.append(name) or False)
    m = _manager(tmp_path / 'gone')         # it registers its own answer as it is built
    event_bus._names_hidden_chat({'chat': 'x'})
    assert asked == ['x']
    from core import prompt_vault
    prompt_vault.set_sealed_rows_probe(None)        # the vault holds the store too (its own slot, until the vault is an object)
    del m
    gc.collect()
    event_bus._names_hidden_chat({'chat': 'y'})
    assert asked == ['x'], "the bus kept a dead chat store alive, or kept asking it"


def test_one_probe_set_by_hand_still_replaces_the_rest(two):
    """What a test (or a tool with no chat store) does: one answer, on purpose."""
    event_bus.set_hidden_chat_probe(lambda name: name == 'only-this')
    assert event_bus._names_hidden_chat({'chat': 'only-this'}) and not event_bus._names_hidden_chat({'chat': 'secret'})
    event_bus.set_hidden_chat_probe(None)
    assert not event_bus._names_hidden_chat({'chat': 'only-this'})


def test_a_probe_that_fails_does_not_stop_the_bus_or_hide_the_others_answer(two):
    def broken(name):
        raise RuntimeError("the store would not open")
    event_bus.add_hidden_chat_probe(broken)
    assert event_bus._names_hidden_chat({'chat': 'secret'}) is True
    assert event_bus._names_hidden_chat({'chat': 'desk'}) is False


def test_an_answer_that_cannot_be_held_weakly_is_still_asked():
    """A C-level bound method has __self__ and no weak reference: it was
    refused, the store logged a warning, and its sealed chats went out."""
    sealed = {'secret'}
    event_bus.add_hidden_chat_probe(sealed.__contains__)
    assert event_bus._names_hidden_chat({'chat': 'secret'}) is True
    assert event_bus._names_hidden_chat({'chat': 'desk'}) is False


def test_stores_added_at_the_same_moment_are_all_on_the_list():
    """Read, filter, write back: without a lock one of two writers was lost,
    and that store's sealed chats were announced."""
    class Store:
        def __init__(self, name):
            self.name = name

        def hides(self, name):
            return name == self.name

    stores = [Store(f's{i}') for i in range(40)]
    go = threading.Barrier(len(stores))

    def add(s):
        go.wait()
        event_bus.add_hidden_chat_probe(s.hides)
    threads = [threading.Thread(target=add, args=(s,)) for s in stores]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(event_bus._hidden_chat_probes) == len(stores)
    assert all(event_bus._names_hidden_chat({'chat': s.name}) for s in stores)


# ── the door: llm_chat.session_manager ──

def _llm(sm):
    from core.chat.chat import LLMChat
    llm = object.__new__(LLMChat)
    llm.session_manager = sm
    llm._streams_lock = threading.Lock()
    llm._streams_by_id, llm._streams_by_chat = {}, {}
    return llm


def test_the_manager_is_reached_through_one_door_that_can_be_pointed_elsewhere():
    """373 places say `llm_chat.session_manager`. It is a property now, so the
    day there is a manager per person none of them changes. It can be set (a
    test, the boot), and `history`, its old second name, cannot drift from it."""
    from core.chat.chat import LLMChat
    assert isinstance(LLMChat.__dict__['session_manager'], property)
    assert isinstance(LLMChat.__dict__['history'], property)
    one, other = types.SimpleNamespace(name='one'), types.SimpleNamespace(name='other')
    llm = _llm(one)
    assert llm.session_manager is one and llm.history is one
    llm.session_manager = other
    assert llm.session_manager is other and llm.history is other
    llm.history = one
    assert llm.session_manager is one


def test_nothing_at_boot_keeps_its_own_copy_of_the_manager():
    """The hook privacy resolver took the manager once, in a closure: the one
    place a property could not reach."""
    src = (ROOT / 'sapphire.py').read_text(encoding='utf-8')
    assert '_sm = self.llm_chat.session_manager' not in src
    assert 'def _resolve_privacy' in src


# ── v3 rung 4 (R4-2): the door asks whose ──

def test_the_door_asks_for_the_manager_of_whoever_is_acting(monkeypatch):
    """`manager_for(person)` is where a person's own chat store will be found.
    Today it answers the one manager for anyone, and for nobody. The property
    everything already goes through asks it with whoever is acting, so the day
    there are two stores no caller changes."""
    from core import acting
    from core.chat.chat import LLMChat
    one = types.SimpleNamespace(name='one')
    llm = _llm(one)
    assert llm.manager_for(acting.ONE) is one and llm.manager_for('alice') is one and llm.manager_for(None) is one
    asked = []
    monkeypatch.setattr(LLMChat, 'manager_for', lambda self, person: asked.append(person) or one)
    with acting.as_('alice', 'test'):
        assert llm.session_manager is one and llm.history is one
    assert asked == ['alice', 'alice']


@pytest.mark.nobody_acting
@pytest.mark.noting_only
def test_reaching_the_chat_store_with_nobody_acting_is_noted_and_still_answered(monkeypatch):
    """The work list for rung 4: every house loop that reads a chat store names
    its person first. Nothing is refused yet; the place is written down once."""
    from core import acting
    monkeypatch.setattr(acting, '_missing', {})
    monkeypatch.setattr(acting, '_CHECKING', True)
    one = types.SimpleNamespace(name='one')
    llm = _llm(one)
    monkeypatch.setattr(acting, '_missing', {})          # building it above set the store, which asks nobody
    assert llm.session_manager is one
    assert [k.split(' <- ')[0] for k in acting.missing()] == ['the chat store (llm_chat.session_manager)']
    with acting.as_(acting.ONE, 'task'):
        assert llm.session_manager is one
    assert sum(acting.missing().values()) == 1
    llm.session_manager = types.SimpleNamespace(name='other')
    assert sum(acting.missing().values()) == 1, "setting the store (the boot, a test) is not a read"
