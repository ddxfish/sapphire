"""Notification center engine (core/notify.py): rows, the ring, dedupe keys,
progress rows, read/dismiss/clear, the boot sweep and the routing of the old
bus events. Run with: pytest tests/test_notify.py -v"""
import json

import pytest


@pytest.fixture
def bus(monkeypatch):
    """A fresh singleton bus; notify's events are read back through a hook."""
    import core.event_bus as eb
    fresh = eb.EventBus()
    monkeypatch.setattr(eb, '_bus', fresh)
    return fresh


@pytest.fixture
def seen(bus):
    out = []
    bus.on(['notification', 'notification_progress', 'notification_flash', 'notification_read',
            'notifications_read', 'notification_gone', 'notifications_cleared'], out.append)
    return out


@pytest.fixture
def n(tmp_path, monkeypatch, bus):
    from core import notify
    monkeypatch.setattr(notify, 'STORE', tmp_path / 'notifications.json')
    monkeypatch.setattr(notify, '_rows', {})
    monkeypatch.setattr(notify, '_once', [])
    monkeypatch.setattr(notify, '_last_tick', {})
    monkeypatch.setattr(notify, '_moved', {})
    monkeypatch.setattr(notify, '_watch', {})
    monkeypatch.setattr(notify, '_dog', None)
    monkeypatch.setattr(notify, '_repairs', {})      # a test's repair must not replace the app's (the 'switch' retry)
    monkeypatch.setattr(notify, '_repairing', set())
    monkeypatch.setattr(notify, '_sweep_forever', lambda: None)   # tests call _sweep() themselves
    monkeypatch.setattr(notify, '_loaded', False)
    monkeypatch.setattr(notify, '_hooked', False)
    monkeypatch.setattr(notify, '_boot_results', lambda: None)   # the dev box has real result files
    # init() replays the plugin loader's load errors as rows. The loader is the
    # app's one object: an error another test FILE left on it became a row here,
    # whenever that file ran first in the same process (found by running the
    # suite in parallel, 2026-12-06).
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(plugin_loader, '_load_errors', [])
    return notify


def _saved(n):
    return json.loads(n.STORE.read_text(encoding='utf-8'))


class TestRows:
    def test_notify_writes_a_row_and_publishes_it(self, n, seen):
        rid = n.notify('Hello', 'warning', 'body', source='piper', go={'view': 'settings', 'tab': 'tts'})
        row = n.get(rid)
        assert row['level'] == 'warning' and row['title'] == 'Hello' and row['body'] == 'body'
        assert row['go'] == {'view': 'settings', 'tab': 'tts'} and row['read'] is False
        assert [r['id'] for r in _saved(n)] == [rid]
        assert seen[-1]['type'] == 'notification' and seen[-1]['data']['id'] == rid
        assert seen[-1]['data']['origin'] is None

    def test_bad_level_is_info_and_junk_go_is_none(self, n):
        rid = n.notify('x', 'loud', go={'view': 42})
        assert n.get(rid)['level'] == 'info' and n.get(rid)['go'] is None
        assert n.get(n.notify('x', go={'hash': '#store/plugins/x'}))['go'] == {'hash': '#store/plugins/x'}
        assert n.get(n.notify('x', go={'hash': 'store'}))['go'] is None

    def test_key_refires_one_row(self, n, seen):
        a = n.notify('first', 'error', key='plugin-load:x')
        n.mark_read(a)
        b = n.notify('second', 'error', key='plugin-load:x')
        assert a == b and len(n.rows()) == 1
        row = n.get(a)
        assert row['title'] == 'second' and row['read'] is False

    def test_once_means_once_ever(self, n):
        """A boot result (Restored from...) posts one time ever: Clear all, a dismiss or the
        ring taking its row never earns it a fresh row at the next boot (user report, 2026-11-02)."""
        rid = n.notify('Restored from remembrance:x', 'success', key='restore-result:1', once=True)
        n.mark_read(rid)
        assert n.notify('Restored from remembrance:x', 'success', key='restore-result:1', once=True) == rid
        assert n.get(rid)['read'] is True                   # not re-fired either
        n._once.clear()                                     # a ring from before the ledger: the row seeds it, no re-fire
        assert n.notify('Restored from remembrance:x', 'success', key='restore-result:1', once=True) == rid
        assert n.get(rid)['read'] is True and n._once == ['restore-result:1']
        n.clear()
        assert n.notify('Restored from remembrance:x', 'success', key='restore-result:1', once=True) is None
        n._loaded = False                                   # the next boot reads the ledger back
        n._rows.clear()
        n._once.clear()
        assert n.notify('Restored from remembrance:x', 'success', key='restore-result:1', once=True) is None
        assert n.rows() == []
        assert n.get(n.notify('Updated to v2', 'success', key='update-result:2', once=True))['title'] == 'Updated to v2'

    def test_private_is_a_flash_not_a_row(self, n, seen):
        assert n.notify('secret', 'error', 'words', private=True) is None
        assert n.rows() == []
        assert seen[-1]['type'] == 'notification_flash' and seen[-1]['data']['message'] == 'secret: words'

    def test_ring_prunes_oldest_but_never_active(self, n, monkeypatch):
        monkeypatch.setattr(n, 'RING', 4)
        active = n.begin('download')
        ids = [n.notify(f'n{i}') for i in range(6)]
        left = [r['id'] for r in n.rows()]
        assert active in left and len(left) == 4
        assert ids[-3:] == sorted(ids[-3:], key=lambda i: left.index(i), reverse=False) or set(ids[-3:]) <= set(left)

    def test_rows_active_first_then_newest(self, n):
        old = n.notify('old')
        act = n.begin('busy')
        new = n.notify('new')
        assert [r['id'] for r in n.rows()] == [act, new, old]

    def test_rows_filters(self, n):
        n.notify('a', 'error', source='x')
        n.notify('b', 'warning', source='y')
        n.notify('c', 'info', source='x')
        assert {r['title'] for r in n.rows(level='error,warning')} == {'a', 'b'}
        assert {r['title'] for r in n.rows(source='x')} == {'a', 'c'}
        n.mark_all_read()
        assert n.rows(unread=True) == []


class TestCounts:
    def test_counts_and_read(self, n):
        e = n.notify('e', 'error')
        n.notify('c', 'critical')
        n.notify('w', 'warning')
        n.notify('s', 'success')
        n.notify('i', 'info')
        n.begin('dl')
        assert n.counts() == {'red': 2, 'yellow': 1, 'active': 1}
        n.mark_read(e)
        assert n.counts()['red'] == 1
        assert n.mark_all_read() >= 3
        assert n.counts() == {'red': 0, 'yellow': 0, 'active': 1}

    def test_dismiss_and_clear_respect_active(self, n, seen):
        act = n.begin('dl')
        rid = n.notify('x', 'error')
        with pytest.raises(ValueError):
            n.dismiss(act)
        assert n.dismiss(rid) is True and n.dismiss(rid) is False
        assert seen[-1]['type'] == 'notification_gone'
        n.notify('y')
        n.notify('z')
        assert n.clear() == 2
        assert [r['id'] for r in n.rows()] == [act]


class TestProgress:
    def test_context_manager_done(self, n, seen):
        with n.progress('Downloading', source='piper') as p:
            rid = p.id
            assert n.get(rid)['state'] == 'active' and n.get(rid)['progress']['indeterminate'] is True
            p.update(50, 200)
        row = n.get(rid)
        assert row['state'] == 'done' and row['level'] == 'success' and row['progress']['percent'] == 100
        ticks = [e for e in seen if e['type'] == 'notification_progress']
        assert ticks and ticks[0]['data']['progress']['percent'] == 25
        assert _saved(n)[0]['state'] == 'done'

    def test_context_manager_failed_reraises(self, n):
        with pytest.raises(RuntimeError):
            with n.progress('Downloading') as p:
                rid = p.id
                raise RuntimeError('no route to host')
        row = n.get(rid)
        assert row['state'] == 'failed' and row['level'] == 'error' and row['body'] == 'no route to host'
        assert n.counts()['red'] == 1

    def test_failed_words_come_from_the_producer_when_asked(self, n):
        with pytest.raises(RuntimeError):
            with n.progress('dl', words=lambda e: 'offline mode is on') as p:
                rid = p.id
                raise RuntimeError('check your Internet connection')
        assert n.get(rid)['body'] == 'offline mode is on'

    def test_tick_on_a_finished_row_is_ignored(self, n, seen):
        rid = n.begin('x')
        n.finish(rid)
        before = len(seen)
        n.tick(rid, percent=10)
        assert len(seen) == before

    def test_boot_sweep_marks_interrupted(self, n):
        rid = n.begin('x')
        n._loaded = False
        n._rows.clear()
        n._load()
        row = n.get(rid)
        assert row['state'] == 'failed' and row['body'] == 'Interrupted by a restart.'


class TestRouting:
    def test_init_hooks_the_old_events(self, n, bus, seen):
        n.init()
        bus.publish('plugin_load_error', {'plugin': 'piper', 'error': 'no onnx', 'missing_deps': ['onnx'], 'hint': 'pip it'})
        rows = n.rows()
        assert rows[0]['level'] == 'warning' and rows[0]['key'] == 'plugin-load:piper'
        assert 'pip it' in rows[0]['body'] and rows[0]['go'] == {'view': 'settings', 'tab': 'plugins'}
        bus.publish('plugin_notice', {'plugin': 'piper', 'message': 'Voice ready', 'severity': 'success'})
        assert len(n.rows()) == 1 and seen[-1]['type'] == 'notification_flash'
        bus.publish('plugin_notice', {'plugin': 'piper', 'message': 'Voice download failed', 'severity': 'error'})
        assert n.rows()[0]['title'] == 'Voice download failed' and n.rows()[0]['source'] == 'piper'
        bus.publish('sapphire_health_alert', {'type': 'db_integrity', 'dbs': ['memory.db']})
        assert n.rows()[0]['level'] == 'critical' and 'memory.db' in n.rows()[0]['title']
        bus.publish('continuity_task_error', {'task': 'morning', 'error': 'boom'})
        assert n.rows()[0]['go'] == {'view': 'scheduled'} and n.rows()[0]['key'] == 'task:morning'

    def test_init_is_idempotent(self, n, bus):
        n.init()
        n.init()
        bus.publish('plugin_reloaded', {'plugin': 'clock'})
        assert len(n.rows()) == 1 and n.rows()[0]['level'] == 'success'

    def test_a_silent_task_run_makes_no_row(self, n, bus):
        """A plugin handler that returned nothing ticked, it did not act."""
        n.init()
        bus.publish('continuity_task_complete', {'task_name': 'nightly', 'status': 'complete', 'details': {'responses': 0}})
        assert n.rows() == []
        bus.publish('continuity_task_complete', {'task_name': 'nightly', 'status': 'complete', 'details': {'responses': 1}})
        assert n.rows()[0]['title'] == 'Task "nightly" complete'
        bus.publish('continuity_task_skipped', {'task_name': 'nightly', 'status': 'skipped', 'details': {}})
        assert n.rows()[0]['title'] == 'Task "nightly" skipped'


class TestProgressMore:
    def test_lazy_row_only_on_first_tick(self, n):
        with n.progress('x', lazy=True) as p:
            assert p.id is None and n.rows() == []
        assert n.rows() == []                      # never ticked: no row at all
        with n.progress('y', lazy=True, done_title='Y ready') as p:
            p.update(1, 2)
            rid = p.id
        assert n.get(rid)['title'] == 'Y ready' and n.get(rid)['state'] == 'done'

    def test_failed_title(self, n):
        with pytest.raises(ValueError):
            with n.progress('dl', failed_title='dl failed') as p:
                rid = p.id
                raise ValueError('nope')
        assert n.get(rid)['title'] == 'dl failed' and n.get(rid)['body'] == 'nope'

    def test_tqdm_reporter_counts_bytes(self, n, seen, monkeypatch):
        monkeypatch.setattr(n, 'TICK_S', 0)
        with n.progress('hf') as p:
            T = n.tqdm_for(p)
            assert T is not None
            # the hub's byte bar, with the kwargs it really passes
            with T(unit='B', unit_scale=True, total=1000, initial=0, desc='f', disable=None,
                   name='huggingface_hub.http_get') as bar:
                bar.update(250)
                bar.update(250.0)
            # snapshot_download's file-count bar: no unit, just an iterable
            assert list(T(iter([1, 2]), total=2, desc='files')) == [1, 2]
            rid = p.id
        ticks = [e for e in seen if e['type'] == 'notification_progress']
        assert [t['data']['progress']['percent'] for t in ticks] == [25, 50]
        assert n.get(rid)['state'] == 'done' and n.get(rid)['progress']['percent'] == 100

    def test_reembed_hook_makes_one_row(self, n, monkeypatch):
        import core.embeddings.reembed as re_
        monkeypatch.setattr(re_, '_nid', None)
        base = {'total': 0, 'done': 0, 'current_table': None, 'errors': 0, 'last_error': None}
        re_._tell(dict(base, running=True))
        assert n.rows()[0]['state'] == 'active' and n.counts()['active'] == 1
        re_._tell(dict(base, running=True, total=10, done=5, current_table='memories'))
        re_._tell(dict(base, running=False, total=10, done=10, current_table='done', errors=1))
        row = n.rows()[0]
        assert len(n.rows()) == 1 and row['state'] == 'done'
        assert row['title'] == 'Re-embedded 10 entries, 1 errors' and re_._nid is None


class TestLogRows:
    def test_webhook_and_task_done_are_log_rows(self, n, bus):
        n.init()
        bus.publish('webhook_fired', {'path': 'ping', 'method': 'POST', 'task_id': 't1'})
        bus.publish('continuity_task_complete', {'task_id': 't2', 'task_name': 'morning', 'status': 'complete',
                                                 'details': {'responses': 1, 'response': 'private words'}})
        rows = n.rows()
        assert [r['level'] for r in rows] == ['info', 'info']
        assert rows[0]['title'] == 'Task "morning" complete' and 'private words' not in rows[0]['body']
        assert rows[1]['title'] == 'Webhook fired: /ping'
        assert n.counts() == {'red': 0, 'yellow': 0, 'active': 0}

    def test_prune_drops_the_log_first(self, n, monkeypatch):
        monkeypatch.setattr(n, 'RING', 4)
        e1 = n.notify('e1', 'error')
        n.notify('i1', 'info')
        n.notify('s1', 'success')
        w1 = n.notify('w1', 'warning')
        e2 = n.notify('e2', 'error')          # five rows: the oldest log rows go, errors stay
        n.notify('i2', 'info')
        left = {r['id'] for r in n.rows()}
        assert {e1, w1, e2} <= left and len(left) == 4


class TestWave5:
    def test_once_posts_one_row_ever(self, n):
        a = n.notify('Updated to v2', 'success', key='update-result:1', once=True)
        n.mark_read(a)
        assert n.notify('Updated to v2', 'success', key='update-result:1', once=True) == a
        assert n.get(a)['read'] is True and len(n.rows()) == 1

    def test_finish_carries_the_origin(self, n, seen):
        rid = n.begin('install')
        n.finish(rid, title='installed', origin='tab-1')
        assert seen[-1]['data']['origin'] == 'tab-1' and seen[-1]['data']['title'] == 'installed'

    def test_restart_row_becomes_restarted_at_boot(self, n):
        n.restarting('applying the update')
        dl = n.begin('a download')
        n._loaded = False
        n._rows.clear()
        n._load()
        rows = {r['key']: r for r in n.rows()}
        assert rows['restart']['state'] == 'done' and rows['restart']['title'] == 'Restarted'
        assert rows['restart']['body'] == 'Restarting: applying the update'
        assert n.get(dl)['state'] == 'failed' and n.get(dl)['body'] == 'Interrupted by a restart.'

    def test_boot_results_pass_errors_through_once(self, n, monkeypatch):
        import core.updater as up, core.gpu_install as gi, core.restore as rs
        monkeypatch.setattr(up, 'read_last_update_result', lambda clear=False: {'success': False, 'message': 'git fetch timed out', 'timestamp': 1700000000})
        monkeypatch.setattr(gi, 'last_result', lambda: {'ok': True, 'index': 'cu124', 'message': 'installed', 'at': '2026-10-20 10:00:00'})
        monkeypatch.setattr(rs, 'read_restore_result', lambda clear=False: {'ok': True, 'source': 'backup:sapphire_x.tar.gz', 'ts': '2026-10-20_100000'})
        live = getattr(n, '_boot_results_live', n._boot_results)
        live()
        live()                                              # a second boot with the same files: nothing new
        rows = sorted(n.rows(), key=lambda r: r['title'])
        assert [r['title'] for r in rows] == ['GPU torch installed (cu124)', 'Restored from backup:sapphire_x.tar.gz', 'Update failed']
        assert {r['level'] for r in rows} == {'success', 'error'}
        assert n.get(rows[2]['id'])['body'] == 'git fetch timed out' and n.counts()['red'] == 1

    def test_ship_failed_alert_is_not_a_second_row(self, n, bus):
        n.init()
        bus.publish('sapphire_health_alert', {'type': 'backup_ship_failed', 'target': 'pi', 'reason': 'no card'})
        assert n.rows() == []
        bus.publish('sapphire_health_alert', {'type': 'backup_ship_refused', 'reason': 'no targets'})
        assert n.rows()[0]['level'] == 'error'


class TestPhases:
    """Waiting (in line) and stalled (not moving): what an active row says
    besides 'in progress' (the 19-minute silent Whisper download, 2026-11-24)."""

    def test_a_row_can_be_born_waiting_and_a_tick_starts_it(self, n, seen):
        rid = n.begin("Switching voice to piper", phase='waiting', body="waiting for speech-to-text")
        assert n.get(rid)['phase'] == 'waiting'
        n.tick(rid, phase=None, text='')
        assert n.get(rid)['phase'] is None
        assert seen[-1]['data']['phase'] is None and seen[-1]['data']['body'] == ''

    def test_only_an_active_row_has_a_phase(self, n):
        assert n.get(n.notify("done thing", phase='waiting'))['phase'] is None
        rid = n.begin("x", phase='nonsense')
        assert n.get(rid)['phase'] is None

    def test_a_quiet_watched_row_turns_stalled_and_says_how_long(self, n, seen, monkeypatch):
        monkeypatch.setattr(n.time, 'time', lambda: 1000.0)
        rid = n.begin("Downloading the model")
        n.watch(rid, after=30)
        assert n._sweep(now=1029.0) == [] and n.get(rid)['phase'] is None
        assert n._sweep(now=1045.0) == [rid]
        row = n.get(rid)
        assert row['phase'] == 'stalled' and row['body'] == "No movement for 45 s."
        assert seen[-1]['type'] == 'notification_progress' and seen[-1]['data']['phase'] == 'stalled'
        assert n._sweep(now=1200.0) == []                       # still stalled: not fresh again
        assert n.get(rid)['body'] == "No movement for 3 min."

    def test_an_unwatched_row_never_stalls(self, n):
        rid = n.begin("Switching speech-to-text")
        assert n._sweep(now=n.time.time() + 9999) == [] and n.get(rid)['phase'] is None

    def test_movement_ends_the_stall_and_clears_the_watch_words(self, n, monkeypatch):
        monkeypatch.setattr(n.time, 'time', lambda: 1000.0)
        rid = n.begin("Downloading the model")
        n.watch(rid, after=30)
        n._sweep(now=1040.0)
        n.tick(rid, done=5, total=10)
        row = n.get(rid)
        assert row['phase'] is None and row['body'] == '' and row['progress']['percent'] == 50

    def test_a_producer_can_hold_the_stall_while_it_talks(self, n):
        rid = n.begin("Downloading the model")
        n.tick(rid, phase='stalled', text="Trying the other path.")
        n.tick(rid, phase='stalled', text="Still trying.")
        assert n.get(rid)['phase'] == 'stalled'

    def test_the_stalled_row_says_why_once_the_check_answers(self, n, monkeypatch):
        import sys, types
        fake = types.SimpleNamespace(why=lambda hosts: f"{hosts[0]} does not answer.")
        monkeypatch.setitem(sys.modules, 'core.net_check', fake)
        import core
        monkeypatch.setattr(core, 'net_check', fake, raising=False)
        monkeypatch.setattr(n.time, 'time', lambda: 1000.0)
        rid = n.begin("Downloading the model")
        n.watch(rid, after=30, hosts=('example.invalid',))
        n._sweep(now=1040.0)
        assert "Checking the connection." in n.get(rid)['body']
        n._say_why(rid, ('example.invalid',))                   # what the thread does
        n._sweep(now=1042.0)
        assert n.get(rid)['body'] == "No movement for 42 s. example.invalid does not answer."

    def test_finish_ends_the_watch(self, n):
        rid = n.begin("Downloading the model")
        n.watch(rid, after=30)
        n.finish(rid)
        assert rid not in n._watch and rid not in n._moved and n.get(rid)['phase'] is None

    def test_progress_takes_a_stall_and_watches_its_row(self, n):
        with n.progress("Downloading", stall=20, hosts=('a.example',)) as p:
            assert n._watch[p.id] == {'after': 20.0, 'hosts': ('a.example',), 'why': ''}

    def test_byte_words(self, n):
        assert n.bytes_words(44_000_000, 141_000_000, 6_000_000) == "44 MB of 141 MB, 6.0 MB/s, about 16 s left"
        assert n.bytes_words(2_500_000) == "2.5 MB so far"
        assert n.bytes_words(1_200_000_000, 3_100_000_000) == "1.2 GB of 3.1 GB"
        assert n.bytes_words(0, 500_000) == "0 KB of 500 KB"

    def test_a_handle_says_bytes_with_the_file_name_in_front(self, n):
        with n.progress("Downloading the Kokoro voice model") as p:
            p.name("kokoro-v1_0.pth")
            p.bytes(1_000_000, 4_000_000)
            assert n.get(p.id)['body'] == "kokoro-v1_0.pth: 1.0 MB of 4.0 MB"



class TestRetry:
    """A failed download's row offers Try again: a repair named with its argument."""

    def test_a_failed_progress_row_wears_its_retry_and_a_good_one_wears_nothing(self, n):
        with pytest.raises(RuntimeError):
            with n.progress("Downloading", key='dl', retry='switch:STT_PROVIDER=faster_whisper'):
                raise RuntimeError("dead DNS")
        row = n.rows()[0]
        assert row['action'] == {'repair': 'switch:STT_PROVIDER=faster_whisper', 'label': 'Try again'}
        with n.progress("Downloading", key='dl', retry='switch:STT_PROVIDER=faster_whisper'):
            pass                                            # the same row, re-fired, ends well
        assert n.rows()[0]['id'] == row['id'] and n.rows()[0]['action'] is None

    def test_a_repair_name_can_carry_its_argument(self, n):
        got = []
        n.register_repair('switch', lambda arg: got.append(arg) or "Trying again.")
        rid = n.notify("Download failed", 'error', action='switch:TTS_PROVIDER=kokoro')
        assert n.repair(rid) == (True, "Trying again.") and got == ['TTS_PROVIDER=kokoro']
        assert n.get(rid)['title'] == 'Repaired'

    def test_a_fix_that_only_began_is_not_called_repaired(self, n):
        """2.16.7 list 410: Try again on a failed download starts the switch,
        whose row is another row. The clicked row turned green 'Repaired'
        before anything had run."""
        n.register_repair('switch', lambda arg: n.Began("Trying again."))
        rid = n.notify("Download failed", 'error', action='switch:TTS_PROVIDER=kokoro')
        assert n.repair(rid) == (True, "Trying again.")
        row = n.get(rid)
        assert (row['title'], row['level'], row['state'], row['action']) == ('Trying again', 'info', 'done', None)
        assert row['body'] == "Trying again."

    def test_retire_takes_the_button_off_older_picks_only(self, n, seen):
        old = n.notify("Whisper failed", 'error', action='switch:STT_PROVIDER=faster_whisper')
        same = n.notify("Sherpa failed", 'error', action='switch:STT_PROVIDER=sherpa')
        voice = n.notify("Kokoro failed", 'error', action='switch:TTS_PROVIDER=kokoro')
        plain = n.notify("Something else", 'error')
        del seen[:]
        assert n.retire('switch:STT_PROVIDER=', keep='switch:STT_PROVIDER=sherpa') == 1
        assert n.get(old)['action'] is None and n.get(old)['title'] == "Whisper failed"      # the record stays
        assert n.get(same)['action']['repair'] == 'switch:STT_PROVIDER=sherpa'
        assert n.get(voice)['action']['repair'] == 'switch:TTS_PROVIDER=kokoro' and n.get(plain)['action'] is None
        assert [e.get('data', e).get('id') for e in seen] == [old]                           # the page is told, once
        with pytest.raises(LookupError):
            n.repair(old)                                                                     # nothing left to click
        assert n.retire('switch:STT_PROVIDER=', keep='switch:STT_PROVIDER=sherpa') == 0

    def test_a_fix_that_put_the_row_back_to_work_keeps_the_row_working(self, n):
        """Try again re-fires the row as an active download before it returns:
        the repair must not stamp 'Repaired, done' over work in flight."""
        def retry(arg):
            n.begin("Downloading", key='dl')                # what the retried download does
            return "Trying again."
        n.register_repair('switch', retry)
        with pytest.raises(RuntimeError):
            with n.progress("Downloading", key='dl', retry='switch:X=y'):
                raise RuntimeError("dead DNS")
        rid = n.rows()[0]['id']
        assert n.repair(rid) == (True, "Trying again.")
        row = n.get(rid)
        assert row['state'] == 'active' and row['title'] == "Downloading"


# ── whose a row is (v3 rung 4-10b) ──

class TestOwners:
    """A row was nobody's: every person saw every row, one key was one row for
    everyone, and Clear all emptied everyone's list. A row is the house's
    unless its caller says whose it is."""

    @pytest.fixture
    def people(self, monkeypatch):
        from core import acting
        monkeypatch.setattr(acting, '_people', {'a' * 32: 'alice', 'b' * 32: 'bob'})
        monkeypatch.setattr(acting, '_strangers', set())
        return acting

    @staticmethod
    def house(fn):
        """fn as the house's own code runs it: with nobody acting (a test acts as the one person otherwise)."""
        from core import acting
        return acting.nobody(fn)()

    def test_nothing_is_written_for_a_house_row_or_on_a_one_person_install(self, n):
        from core import acting
        n.notify('Backup made', 'success')
        with acting.as_(acting.ONE, 'browser'):
            n.notify('A toast of my own', 'info', owner=acting.person())
        assert all('person' not in row for row in _saved(n)), "the file is what it always was"

    def test_a_persons_row_is_theirs_and_the_houses_is_everyones(self, n, people, two_people):
        mine = n.notify('Your task "Morning" failed', 'error', key='task:Morning', owner='alice')
        house = n.notify('Backup made', 'success', key='backup')
        assert _saved(n)[0]['person'] == 'a' * 32 and 'person' not in _saved(n)[1]
        with two_people.alice():
            assert {r['id'] for r in n.rows()} == {mine, house} and n.counts()['red'] == 1
            assert 'person' not in n.get(mine), "the owner's id never leaves"
        with two_people.bob():
            assert [r['id'] for r in n.rows()] == [house] and n.counts()['red'] == 0
            assert n.get(mine) is None and n.mark_read(mine) is False and n.dismiss(mine) is False
            with pytest.raises(LookupError):
                n.repair(mine)
        assert self.house(lambda: {r['id'] for r in n.rows()}) == {mine, house}, "the house's own code (nobody acting) sees them all"

    def test_one_key_is_one_row_for_each_owner(self, n, people, two_people):
        """Bob's "Morning" failure wrote over Alice's row of the same name."""
        a = n.notify('failed', 'error', 'hers', key='task:Morning', owner='alice')
        b = n.notify('failed', 'error', 'his', key='task:Morning', owner='bob')
        h = n.notify('failed', 'error', "the house's", key='task:Morning')
        assert len({a, b, h}) == 3
        assert n.notify('failed again', 'error', 'hers, again', key='task:Morning', owner='alice') == a
        with two_people.alice():
            assert {r['body'] for r in n.rows()} == {'hers, again', "the house's"}

    def test_once_is_once_for_each_owner(self, n, people):
        assert n.notify('Welcome', 'info', key='welcome', once=True, owner='alice')
        assert n.notify('Welcome', 'info', key='welcome', once=True, owner='bob'), "said to Alice is not said to Bob"
        self.house(n.clear)
        assert n.notify('Welcome', 'info', key='welcome', once=True, owner='alice') is None
        assert n.notify('Boot result', 'info', key='boot', once=True) and n.notify('Boot result', 'info', key='boot', once=True)

    def test_clear_and_read_all_are_yours_and_the_houses_never_another_persons(self, n, people, two_people, seen):
        hers = n.notify('hers', 'error', owner='alice')
        his = n.notify('his', 'error', owner='bob')
        house = n.notify("the house's", 'warning')
        del seen[:]
        with two_people.bob():
            assert n.mark_all_read() == 2
        assert [(e['type'], e.owner, e['data'].get('id')) for e in seen] == [
            ('notification_read', people.EVERYONE, house),         # on other people's screens too: said by itself
            ('notifications_read', 'bob', None)]                   # "all of it", to his own tabs only
        with two_people.alice():
            assert n.counts()['red'] == 1, "hers is still unread"
        del seen[:]
        with two_people.bob():
            assert n.clear() == 2
        assert [(e['type'], e.owner, e['data'].get('id')) for e in seen] == [
            ('notification_gone', people.EVERYONE, house), ('notifications_cleared', 'bob', None)]
        assert self.house(lambda: [r['id'] for r in n.rows()]) == [hers]

    def test_with_one_person_all_of_it_is_one_event_to_everyone_as_before(self, n, seen):
        from core import acting
        n.notify('one', 'error')
        n.notify('two', 'warning')
        del seen[:]
        with acting.as_(acting.ONE, 'browser'):
            assert n.mark_all_read() == 2 and n.clear() == 2
        assert [(e['type'], e.owner) for e in seen] == [('notifications_read', acting.EVERYONE),
                                                        ('notifications_cleared', acting.EVERYONE)]

    def test_a_row_made_from_an_event_is_the_events_persons(self, n, people, two_people, bus):
        """A voice session's own error and a plugin's warning about one
        person's thing arrive on the bus with their owner (v3 rung 4 tail,
        T-d): the row is theirs. An event that is the house's makes a house row."""
        from core.event_bus import Events
        n.init()
        bus.publish(Events.STT_ERROR, {'message': 'The chat you were talking in is closed'}, owner='alice')
        bus.publish(Events.PLUGIN_NOTICE, {'plugin': 'game', 'severity': 'warning', 'message': 'Your save is full'},
                    owner='alice')
        bus.publish(Events.STT_ERROR, {'message': 'Wakeword heard, but the mic is busy'})
        with two_people.bob():
            assert [r['title'] for r in n.rows()] == ['Wakeword heard, but the mic is busy']
        with two_people.alice():
            assert sorted(r['title'] for r in n.rows()) == [
                'The chat you were talking in is closed', 'Wakeword heard, but the mic is busy', 'Your save is full']

    def test_a_call_that_does_nothing_now_says_so_once_and_names_the_plugin(self, n):
        """set_voice, update_enabled_functions and set_system_prompt are kept
        so old plugins load, and do nothing. Only the log said so (pass 3)."""
        from core.chat.function_manager import FunctionManager
        fm = FunctionManager.__new__(FunctionManager)
        ns = {'fm': fm}
        exec(compile("def tick():\n    fm.update_enabled_functions(['a'])\n", '/x/user/plugins/oldie/daemon.py', 'exec'), ns)
        ns['tick'](); ns['tick']()
        rows = [r for r in n.rows() if (r.get('key') or '').startswith('retired-call:')]
        assert [(r['key'], r['level'], r['source']) for r in rows] == [
            ('retired-call:update_enabled_functions:oldie', 'warning', 'oldie')]
        assert rows[0]['title'] == "The plugin 'oldie' uses update_enabled_functions(), which does nothing now"
        assert 'toolset' in rows[0]['body']

    def test_a_progress_row_can_be_a_persons(self, n, people, two_people):
        with n.progress('Importing her memories', owner='alice'):
            with two_people.bob():
                assert n.rows() == []
        with two_people.alice():
            assert [(r['title'], r['state']) for r in n.rows()] == [('Importing her memories', 'done')]

    def test_a_rows_events_go_to_its_owners_tabs(self, n, people, two_people, seen):
        rid = n.begin('Her download', owner='alice')
        n.tick(rid, done=1, total=2)
        n.finish(rid)
        with two_people.alice():
            n.mark_read(rid)
            n.dismiss(rid)
        assert {e.owner for e in seen} == {'alice'} and len(seen) == 5
        assert all('person' not in e['data'] for e in seen)

    def test_a_flash_is_the_actors_and_a_private_rows_words_never_reach_another_person(self, n, people, two_people, seen):
        """notify(private=True) turns the row into a flash: title and body on a
        toast. It went to every tab."""
        with two_people.alice():
            assert n.notify('Saved in the private chat', 'success', 'what she wrote', private=True) is None
        self.house(lambda: n.flash('the house says so'))
        assert [(e['type'], e.owner) for e in seen] == [('notification_flash', 'alice'), ('notification_flash', people.EVERYONE)]

    def test_a_persons_task_ending_is_their_row(self, n, people, two_people, bus):
        """The old task events become rows here: the event's owner is the task's."""
        n.init()
        bus.publish('continuity_task_error', {'task': 'Morning', 'error': 'no model'}, owner='alice')
        bus.publish('continuity_task_error', {'task': 'Morning', 'error': 'no voice'}, owner='bob')
        bus.publish('continuity_task_error', {'task': 'Nightly', 'error': 'disk'}, owner=people.EVERYONE)
        with two_people.alice():
            assert sorted(r['body'] for r in n.rows(level='error')) == ['disk', 'no model']
        with two_people.bob():
            assert sorted(r['body'] for r in n.rows(level='error')) == ['disk', 'no voice']


def test_work_that_ended_well_may_end_as_an_info_or_a_warning(n, seen):
    """A backup that was made and is very large is not a failure and not a plain success."""
    rid = n.begin('Making a daily backup', key='backup:daily')
    n.finish(rid, title='Backup created, and it is large: x (3400 MB)', body='Largest in it: musicvideo 3.1 GB.', level='warning')
    row = n.get(rid)
    assert row['state'] == 'done' and row['level'] == 'warning' and row['read'] is False
    assert n.counts()['yellow'] == 1 and n.counts()['red'] == 0
    rid2 = n.begin('Making a manual backup', key='backup:manual')
    n.finish(rid2, title='Backup created', level='info')
    assert n.get(rid2)['level'] == 'info'
    rid3 = n.begin('x', key='k3')
    n.finish(rid3, failed=True, level='info')
    assert n.get(rid3)['level'] == 'error', "a failure is an error whatever else is said"
    rid4 = n.begin('y', key='k4')
    n.finish(rid4, level='critical')
    assert n.get(rid4)['level'] == 'success', "only info and warning may stand in for success"


def test_a_write_that_died_leaves_no_copy_of_the_rows_behind(n, tmp_path, monkeypatch):
    """Hunt 6, the kill-during-use sweep: the plug pulled between the temp
    file and the swap left `.notifications-xxxx.json` in user/ for good (it
    rode in every backup); a swap that gave up left one at every failed save."""
    import os
    import time
    n.notify('one', 'info', 'a row')
    old = tmp_path / '.notifications-dead1234.json'           # a kill, long ago
    old.write_text('[{"id": "x", "title": "private words"}]', encoding='utf-8')
    os.utime(old, (time.time() - 3600, time.time() - 3600))
    fresh = tmp_path / '.notifications-busy5678.json'         # another process, saving right now
    fresh.write_text('[]', encoding='utf-8')
    other = tmp_path / 'notifications.json.bak'               # not ours to judge
    other.write_text('[]', encoding='utf-8')
    monkeypatch.setattr(n, '_loaded', False)
    n._load()
    assert not old.exists() and fresh.exists() and other.exists()
    assert [r['title'] for r in n.rows()] == ['one'], "the store itself is as it was"
    # a swap that gives up takes its temp file with it
    fresh.unlink()
    import core.fs_utils as fs

    def gives_up(src, dst, *a, **k):
        raise PermissionError(13, 'being used by another process')
    monkeypatch.setattr(fs, 'replace_with_retry', gives_up)
    n.notify('two', 'info', 'another row')
    assert not list(tmp_path.glob('.notifications-*.json')), "a failed save left a copy of the rows"

