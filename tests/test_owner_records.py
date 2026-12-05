"""Records that will get an owner, in the shapes they have on disk TODAY.

A task, an API token and a device row written before rung 4 carry no owner.
The rule rung 4 builds on (tmp/v3/RUNG4-RECON.md, my call, Krem may veto):
nothing on disk is rewritten, and a record with no owner is this folder's
person's. So for every record of today, before and after each step:

  it loads; saved back untouched, the file is byte for byte what it was; and
  it acts as the one person, whoever pressed the button.

The byte check is the tripwire for two mistakes the recon names. A step that
adds a field to records nobody touched changes every install's files on the
first boot. And a step that puts something that cannot be saved into a record
(`task['owner'] = acting.person()` is the obvious line, and `acting.ONE`
refuses to be written on purpose) does not crash: `_save_tasks` logs the
failure and carries on, and every later change to any task is lost at the
next restart. tests/fixtures/v3r4/ holds the files; they were made by the
real `create_task` and the real token save on 2026-12-05, then given fixed
ids and times. No secret in them is real.
"""
import json
import shutil
import threading
from pathlib import Path

import pytest

import core.api_fastapi  # noqa: F401  (import order)
from core import acting

FIXTURES = Path(__file__).parent / 'fixtures' / 'v3r4'


# ── tasks ──

@pytest.fixture
def scheduler(tmp_path):
    """The scheduler's own load and save over a copy of the fixture, with no app behind it."""
    from core.continuity.scheduler import ContinuityScheduler
    s = ContinuityScheduler.__new__(ContinuityScheduler)
    s._tasks_path = tmp_path / 'tasks.json'
    shutil.copyfile(FIXTURES / 'tasks.json', s._tasks_path)
    s._tasks, s._lock = {}, threading.Lock()
    s._load_tasks()
    return s


def test_todays_tasks_load_and_save_back_byte_for_byte(scheduler):
    before = (FIXTURES / 'tasks.json').read_bytes()
    assert len(scheduler._tasks) == 6, "every kind is kept: scheduled, heartbeat, idle heartbeat, daemon, webhook, a clock alarm"
    assert scheduler._tasks_path.read_bytes() == before, "loading rewrote the file"
    scheduler._save_tasks()
    assert scheduler._tasks_path.read_bytes() == before


def test_a_task_that_cannot_be_saved_is_seen_here(scheduler):
    """Why the byte check matters: the one person cannot be written, and the
    save does not raise. The file simply stops following the tasks."""
    before = scheduler._tasks_path.read_bytes()
    first = next(iter(scheduler._tasks.values()))
    first['owner'] = acting.ONE
    first['name'] = 'renamed after the bad field went in'
    scheduler._save_tasks()                              # logs, does not raise
    assert scheduler._tasks_path.read_bytes() == before, "the rename is not on disk: lost at the next restart"
    assert not list(scheduler._tasks_path.parent.glob('*.tmp')), "and the half-written temp file is gone"


def test_every_task_of_today_runs_as_the_one_person_whoever_starts_it(scheduler, monkeypatch, two_people):
    from core.continuity.executor import ContinuityExecutor
    ran = []
    monkeypatch.setattr(ContinuityExecutor, '_run', lambda self, task, *a, **kw: ran.append((task['name'], acting.who())) or {})
    executor = ContinuityExecutor.__new__(ContinuityExecutor)
    for task in scheduler._tasks.values():
        executor.run(task)                               # the cron thread: nobody acting
        with two_people.bob('browser'):
            executor.run(task)                           # the Run button, pressed by someone else
    assert len(ran) == 12
    assert all(who == acting.Who(acting.ONE, 'task') for _, who in ran), ran


# ── API tokens ──

@pytest.fixture
def tokens(tmp_path, monkeypatch):
    import core.api_tokens as mod
    path = tmp_path / 'api_tokens.json'
    shutil.copyfile(FIXTURES / 'api_tokens.json', path)
    monkeypatch.setattr(mod, 'API_TOKENS_FILE', path)
    return mod.ApiTokensManager(), path


def test_todays_tokens_load_and_save_back_byte_for_byte(tokens):
    manager, path = tokens
    before = (FIXTURES / 'api_tokens.json').read_bytes()
    assert manager.count() == 3
    assert manager._save() is True
    assert path.read_bytes() == before


def test_a_field_inside_a_token_that_this_version_does_not_know_survives_a_use(tokens):
    """The scoped-token shape (rung 4) adds fields to a token record. An older
    install sharing the config folder must carry them through its own saves:
    it does, and this is what the fail-closed shape leans on."""
    manager, path = tokens
    assert manager.verify('sk-fixture-not-a-real-token-0001')['name'] == 'home-script'     # writes last_used_at
    saved = {t['name']: t for t in json.loads(path.read_text(encoding='utf-8'))['tokens']}
    assert saved['from-a-newer-install']['a_field_this_version_does_not_know'] == {'kept': True}
    assert saved['home-script']['last_used_at'] != '2026-12-04T21:14:09+00:00'


def test_a_top_level_key_this_version_does_not_know_is_dropped_by_the_next_save(tokens):
    """Known and pinned, not wanted: `_save` writes `version` and `tokens` and
    nothing else. Whatever rung 4 adds goes INSIDE a token, never beside the list."""
    manager, path = tokens
    data = json.loads(path.read_text(encoding='utf-8'))
    data['owners'] = {'someone': 'else'}
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')
    manager.verify('sk-fixture-not-a-real-token-0001')
    assert set(json.loads(path.read_text(encoding='utf-8'))) == {'version', 'tokens'}


def test_every_token_of_today_is_the_one_persons(tokens):
    manager, _ = tokens
    assert all(acting.token_owner(record) is acting.ONE for record in manager._tokens)
    assert acting.token_owner() is acting.ONE, "the plugin's own key has no record behind it"


# ── device rows ──

ROW = {"id": "kitchen-pocket", "label": "Kitchen Pocket", "location": "kitchen", "enabled": True,
       "created": "2026-11-12T18:03:44", "locked": ["camera"],
       "parts": [{"driver": "satellite", "plugin": "", "config": {"chat": "default", "wake": True}, "has": ["mic", "speaker"]}]}


def test_a_device_row_of_today_is_the_one_persons_and_the_helper_adds_nothing_to_it():
    row = json.loads(json.dumps(ROW))
    assert acting.device_owner(row) is acting.ONE
    assert acting.device_owner() is acting.ONE, "this computer's mic has no row"
    assert row == ROW, "asking whose it is must not write to the row"


# ── the owner helpers, all of them, as they stand ──

def test_every_owner_helper_answers_the_one_person_for_any_record_or_none():
    """The whole of 'who owns this' today. Rung 4 makes these read real owners
    one at a time; each that changes leaves this list in the same commit."""
    for helper in (acting.session_owner, acting.token_owner, acting.device_owner, acting.task_owner,
                   acting.room_owner, acting.chat_owner):
        assert helper() is acting.ONE, helper.__name__
        assert helper({'owner': 'bob'}) is acting.ONE, f"{helper.__name__} reads no owner field yet"
    assert acting.account_owner() is acting.ONE
    assert acting.account_owner('twilio-voice', 'default') is acting.ONE
