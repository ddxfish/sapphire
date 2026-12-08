"""House work that reaches a person's state, with rule 1's refusal ON.

Pass 3 of the v3 rung 4 hunt (a Fable scout, 2026-12-08) walked every thread
that runs with nobody acting and found seven that would fail QUIETLY the day
the refusal is switched on: each reached a person's store, was refused, and
an `except` near it turned the refusal into "nothing happened". The suite runs
with the refusal on; these start with nobody acting, as those threads do.
(The per-plugin ones are beside their plugins: the prompt ledger's exit
flush, Discord's voice session, the phone's shared document.)
"""
import threading
from types import SimpleNamespace

import pytest

from core import acting

pytestmark = pytest.mark.nobody_acting


class _Refuses:
    """A chat front whose `session_manager` is the ACTING person's: asked by nobody, refused."""
    def __init__(self, store):
        self._store, self.closing = store, False

    @property
    def session_manager(self):
        acting.expect("the chat store (a test's stand-in)")
        return self._store

    def manager_for(self, person):
        return self._store

    def any_streaming(self):
        return True

    def cancel_streams(self, everyone=False):
        return 1


def test_the_refusal_is_on_here_and_nobody_is_acting():
    assert acting.refusing() and acting.person() is None
    with pytest.raises(acting.NobodyActing):
        _Refuses(object()).session_manager


def test_shutdown_still_waits_for_a_live_turns_writes():
    """`getattr(llm, 'session_manager', None)` swallows only AttributeError:
    the refusal escaped, the wait was skipped, a row could be left dangling."""
    from sapphire import VoiceChatSystem
    waited = []
    ev = SimpleNamespace(wait=lambda timeout: waited.append(timeout) or True)
    s = VoiceChatSystem.__new__(VoiceChatSystem)
    s.llm_chat = _Refuses(SimpleNamespace(_no_streams_event=ev))
    s._drain_live_turns(timeout=2.0)
    assert s.llm_chat.closing is True and len(waited) == 1 and 0 < waited[0] <= 2.0


def test_what_storage_changed_under_is_put_on_again_for_each_person(monkeypatch):
    """The prompt file watcher's thread: a disk edit re-dresses every person's
    worn outfit, each as them (it was asked once, as nobody, and refused)."""
    from core import prompt_crud
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    seen = []
    monkeypatch.setattr(prompt_crud, 'revalidate_mine', lambda system=None, reason='': seen.append((acting.person(), reason)) or True)
    assert prompt_crud.revalidate_active(reason='a file changed') is True
    assert seen == [('alice', 'a file changed'), ('bob', 'a file changed')]
    del seen[:]
    with acting.as_('bob', 'browser'):
        prompt_crud.revalidate_active(reason='his own edit')
    assert seen == [('bob', 'his own edit')]


def test_an_idle_heartbeats_quiet_is_read_as_the_tasks_owner():
    """The scheduler's own thread read the person's idle clock as nobody: the
    beat never fired, and the exception ended that look for every task after it."""
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core/continuity/scheduler.py').read_text(encoding='utf-8')
    assert src.count("with acting.unless_someone(acting.task_owner(task), 'task'):\n"
                     "                    due, stretch, fires, quiet = idle_state(task)") == 2
    assert src.count('due, stretch, fires, quiet = idle_state(task)') == 2, "no bare read is left"


def test_a_line_that_changes_at_shutdown_asks_its_own_persons_store():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core/chat/inbox.py').read_text(encoding='utf-8')
    assert 'system.llm_chat.manager_for(c.person).is_chat_hidden(c.name)' in src
    assert 'system.llm_chat.session_manager.is_chat_hidden(c.name)' not in src


def test_a_pack_that_leaves_hands_each_person_back_to_default(monkeypatch):
    from core import prompt_packs, prompt_state
    monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
    worn = {'alice': 'costume', 'bob': 'default'}
    monkeypatch.setattr(prompt_state, 'get_active_preset_name', lambda: worn[acting.person()])
    monkeypatch.setattr(prompt_state, 'set_worn_name', lambda name: worn.__setitem__(acting.person(), name))
    monkeypatch.setattr(prompt_packs, '_packs', {'game': {'monoliths': {'costume': {}}, 'scenario_presets': {}}})
    monkeypatch.setattr(prompt_packs, '_publish_changed', lambda: None)
    prompt_packs.unregister_plugin('game')
    assert worn == {'alice': 'default', 'bob': 'default'}
