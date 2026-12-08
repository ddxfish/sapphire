"""
10-Persona Concurrent Scope Bleed Test — belt AND suspenders.

This is the "what if 10 personas fire at the exact same time?" test. It
proves that Sapphire's scope isolation holds under real concurrent load
across all three defense layers:

  LAYER 1 (belt):     ContextVar thread isolation — each thread gets its own scope values
  LAYER 2 (suspenders): Snapshot pattern — snapshot_all_scopes() captures a frozen dict
  LAYER 3 (db):       Actual tool execution — scope flows from ContextVar through
                       _get_current_scope() into the SQL WHERE clause (Mind Palace,
                       the memory engine in core)

The test creates 10 threads, each simulating a different persona with unique
scope values for ALL 11 scopes (memory, goal, knowledge, people, email,
bitcoin, gcal, telegram, discord, rag, private). A threading.Barrier forces
true concurrent interleaving — no thread proceeds until all 10 have set
their scopes. Then each thread reads back its values and asserts isolation.

The DB-level test goes further: it actually calls save_memory and verifies
the memory ended up in the right scope by querying the DB directly.

WHY THIS MATTERS: Krem's concern is the telegram daemon controlling house
tools. If scope_telegram leaked between a scheduled heartbeat and a user
chat, tool calls could target the wrong Telegram account. The ContextVar
mechanism makes this impossible — but "impossible" needs a test.

Run with: pytest tests/test_scope_bleed.py -v
"""
import sqlite3
import sys
import threading
import time
from pathlib import Path

import pytest

from core import acting          # a thread a test starts carries the test's person (acting.carry)

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))


# ─── LAYER 1: ContextVar isolation under 10-thread concurrency ──────────────

class TestLayer1ContextVarIsolation:
    """10 threads, each sets ALL scopes to unique values. Barrier sync forces
    true interleaving. After the barrier, each thread reads back its values
    and stores them. The main thread asserts every thread got its own values.

    This is the fundamental guarantee. If Python's ContextVar is broken,
    everything else is moot. (It isn't, but we prove it.)
    """

    def test_10_threads_all_scopes_isolated(self):
        from core.chat.function_manager import (
            SCOPE_REGISTRY, reset_scopes, scope_setting_keys
        )

        N = 10
        barrier = threading.Barrier(N)
        results = {}  # thread_id -> {scope_key: value_read_back}
        errors = []

        # Build unique scope values for each thread
        # Thread 0 gets memory_scope='persona_0', thread 1 gets 'persona_1', etc.
        def persona_thread(thread_id):
            try:
                # Set every scope to a thread-unique value
                for key, reg in list(SCOPE_REGISTRY.items()):
                    if isinstance(reg['default'], bool):
                        # private is a bool — alternate True/False by thread
                        reg['var'].set(thread_id % 2 == 0)
                    elif reg['default'] is None:
                        # rag default is None — use a string
                        reg['var'].set(f'rag_{thread_id}')
                    else:
                        reg['var'].set(f'persona_{thread_id}')

                # All threads wait here — forces maximum interleaving
                barrier.wait(timeout=5)

                # Small sleep to let other threads run (exaggerates any bleed)
                time.sleep(0.02)

                # Read back all scope values
                thread_results = {}
                for key, reg in list(SCOPE_REGISTRY.items()):
                    thread_results[key] = reg['var'].get()

                results[thread_id] = thread_results

            except Exception as e:
                errors.append(f"Thread {thread_id}: {e}")

        threads = [threading.Thread(target=acting.carry(persona_thread), args=(i,)) for i in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert not errors, f"Thread errors: {errors}"
        assert len(results) == N, f"Only {len(results)}/{N} threads completed"

        # Assert isolation: each thread should have read back its OWN values
        for thread_id in range(N):
            r = results[thread_id]
            for key, reg in list(SCOPE_REGISTRY.items()):
                if isinstance(reg['default'], bool):
                    expected = thread_id % 2 == 0
                elif reg['default'] is None:
                    expected = f'rag_{thread_id}'
                else:
                    expected = f'persona_{thread_id}'

                assert r[key] == expected, \
                    f"SCOPE BLEED! Thread {thread_id} scope '{key}': " \
                    f"expected {expected!r}, got {r[key]!r}"


# ─── LAYER 2: Snapshot pattern isolation ────────────────────────────────────

class TestLayer2SnapshotIsolation:
    """Tests the snapshot pattern used by chat_streaming.py and executor.py.

    The real code does:
        reset_scopes() → apply_scopes(settings) → snapshot = snapshot_all_scopes()
    then passes `snapshot` as a plain dict to tool execution. This means even
    if the ContextVar gets reset (which it does in Starlette SSE generators),
    the snapshot holds the correct values.

    This test verifies:
      1. Snapshots taken in different threads capture different values
      2. Resetting scopes AFTER snapshot doesn't affect the snapshot
      3. Snapshots from different threads never cross-contaminate
    """

    def test_10_thread_snapshot_isolation(self):
        from core.chat.function_manager import (
            SCOPE_REGISTRY, reset_scopes, apply_scopes_from_settings,
            snapshot_all_scopes, restore_scopes, scope_setting_keys
        )

        N = 10
        barrier = threading.Barrier(N)
        snapshots = {}  # thread_id -> snapshot dict
        errors = []

        def snapshot_thread(thread_id):
            try:
                # Simulate what chat_streaming.py does at line 149-162:
                # 1. Reset scopes to defaults
                reset_scopes()

                # 2. Build fake persona settings with unique scope values
                settings = {}
                for key in scope_setting_keys():
                    settings[key] = f'snap_{thread_id}'
                settings['private_chat'] = thread_id % 2 == 0

                # 3. Apply scopes from the fake persona
                apply_scopes_from_settings(None, settings)

                # 4. Take the snapshot (this is what gets passed to tool execution)
                snap = snapshot_all_scopes()

                # All threads wait here — forces interleaving AFTER snapshot
                barrier.wait(timeout=5)
                time.sleep(0.02)

                # 5. Reset scopes (simulating SSE generator context loss)
                reset_scopes()

                # The snapshot should STILL have the persona values, not defaults
                snapshots[thread_id] = snap

            except Exception as e:
                errors.append(f"Thread {thread_id}: {e}")

        threads = [threading.Thread(target=acting.carry(snapshot_thread), args=(i,)) for i in range(N)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)

        assert not errors, f"Thread errors: {errors}"
        assert len(snapshots) == N

        for thread_id in range(N):
            snap = snapshots[thread_id]
            for key, reg in list(SCOPE_REGISTRY.items()):
                setting = reg.get('setting')
                if not setting or setting == 'private_chat':
                    continue
                if reg['default'] is None:
                    continue  # rag has no setting key

                expected = f'snap_{thread_id}'
                assert snap[key] == expected, \
                    f"SNAPSHOT BLEED! Thread {thread_id} snapshot['{key}']: " \
                    f"expected {expected!r}, got {snap[key]!r}"

    def test_snapshot_survives_reset(self):
        """A single-thread proof: snapshot is a frozen dict, not a live view."""
        from core.chat.function_manager import (
            reset_scopes, apply_scopes_from_settings,
            snapshot_all_scopes, scope_setting_keys
        )

        reset_scopes()
        settings = {k: 'captured' for k in scope_setting_keys()}
        apply_scopes_from_settings(None, settings)
        snap = snapshot_all_scopes()

        # Nuke the ContextVars
        reset_scopes()

        # Snapshot should still say 'captured'
        for key in scope_setting_keys():
            scope_key = key.replace('_scope', '')
            assert snap.get(scope_key) == 'captured', \
                f"Snapshot['{scope_key}'] was mutated by reset_scopes()"


# ─── LAYER 3: Actual DB scope isolation ─────────────────────────────────────
# The memory engine in core is Mind Palace (the classic engine left core in v3
# rung 3I). Every call below goes through its tool entry point with NO scope
# argument: the scope is whatever this thread's ContextVar says, which is the
# path a real tool call takes.

def _run(threads):
    """daemon + join(timeout): a SQLite deadlock fails the test, it never hangs
    pytest (the root of months of stuck-shell reports)."""
    for t in threads:
        t.daemon = True
        t.start()
    for t in threads:
        t.join(timeout=20)
    assert all(not t.is_alive() for t in threads), "scope-bleed threads still alive after 20 s"


class TestLayer3DatabaseScopeIsolation:
    """The deepest layer: do memories actually end up in the right scope?

    10 threads each:
      1. Set memory_scope to a unique value via ContextVar
      2. Call the save_memory tool with a canary string
      3. After all threads complete, query the DB directly
      4. Assert each canary is ONLY in its expected scope

    This tests the full path: ContextVar → _get_current_scope() → SQL INSERT.
    If anything in that chain leaks, a canary appears in the wrong scope.
    """

    def test_10_threads_memories_land_in_correct_scope(self, palace_store):
        from core.chat.function_manager import scope_memory

        pt, _goals, db_path = palace_store
        N = 10
        barrier = threading.Barrier(N)
        errors = []

        def save_thread(thread_id):
            try:
                scope_name = f'bleed_test_{thread_id}'
                pt.create_scope(scope_name)
                scope_memory.set(scope_name)          # this thread's own context
                barrier.wait(timeout=5)
                result, success = pt.execute('save_memory', {'content': f'canary_{thread_id}_secret_data'}, None)
                if not success:
                    errors.append(f"Thread {thread_id} save failed: {result}")
            except Exception as e:
                errors.append(f"Thread {thread_id}: {e!r}")

        _run([threading.Thread(target=acting.carry(save_thread), args=(i,)) for i in range(N)])
        assert not errors, f"Save errors: {errors}"

        # Each canary must be in its scope and ONLY its scope
        conn = sqlite3.connect(db_path)
        for thread_id in range(N):
            scope_name = f'bleed_test_{thread_id}'
            canary = f'canary_{thread_id}_secret_data'
            where = [r[0] for r in conn.execute("SELECT scope FROM chunks WHERE content LIKE ?", (f'%{canary}%',))]
            assert where == [scope_name], f"SCOPE BLEED! Thread {thread_id} canary is in {where}"
        conn.close()

    def test_concurrent_different_scope_reads_isolated(self, palace_store):
        """Two threads read memories from different scopes. Thread A must never
        see Thread B's data, even under concurrent load."""
        from core.chat.function_manager import scope_memory

        pt, _goals, _db = palace_store
        for scope, text in (('alice_scope', 'alice_secret'), ('bob_scope', 'bob_secret')):
            pt.create_scope(scope)
            out, ok = pt._save_memory(text, scope)
            assert ok, out

        results = {}
        barrier = threading.Barrier(2)

        def read_thread(name, scope):
            scope_memory.set(scope)
            barrier.wait(timeout=5)
            time.sleep(0.01)  # force interleaving
            results[name] = (pt.execute('search_memory', {'query': 'secret'}, None)[0]
                             + pt.execute('get_recent_memories', {}, None)[0])

        _run([threading.Thread(target=acting.carry(read_thread), args=('alice', 'alice_scope')),
              threading.Thread(target=acting.carry(read_thread), args=('bob', 'bob_scope'))])

        assert 'alice_secret' in results['alice']
        assert 'bob_secret' not in results['alice'], "BLEED: Alice saw Bob's memory"
        assert 'bob_secret' in results['bob']
        assert 'alice_secret' not in results['bob'], "BLEED: Bob saw Alice's memory"

    def test_one_scope_cannot_delete_or_change_anothers_memory(self, palace_store):
        """An id is not a pass: a memory is reached only from its own scope."""
        from core.chat.function_manager import scope_memory

        pt, _goals, db_path = palace_store
        for scope in ('alice_scope', 'bob_scope'):
            pt.create_scope(scope)
        out, ok = pt._save_memory('alice_secret', 'alice_scope')
        assert ok, out
        conn = sqlite3.connect(db_path)
        alice_id = conn.execute("SELECT id FROM chunks WHERE content = 'alice_secret'").fetchone()[0]
        conn.close()
        got = {}

        def bob():
            scope_memory.set('bob_scope')
            got['delete'] = pt.execute('delete_memory', {'memory_id': alice_id}, None)
            got['update'] = pt.execute('update_memory', {'memory_id': alice_id, 'content': 'bob was here'}, None)

        _run([threading.Thread(target=acting.carry(bob))])
        assert got['delete'][1] is False and got['update'][1] is False, got
        assert 'alice_secret' not in got['delete'][0] + got['update'][0], "the refusal quoted the other scope's memory"
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT content, scope FROM chunks WHERE id = ?", (alice_id,)).fetchall() == [('alice_secret', 'alice_scope')]
        conn.close()

    def test_a_thread_with_no_scope_writes_nowhere(self, palace_store):
        """A scope the resolver cannot give is 'memory is off for this chat',
        never a real scope's name."""
        from core.chat.function_manager import scope_memory

        pt, _goals, db_path = palace_store
        out = {}

        def thread():
            scope_memory.set(None)
            out['save'] = pt.execute('save_memory', {'content': 'canary_nowhere'}, None)

        _run([threading.Thread(target=acting.carry(thread))])
        assert out['save'][1] is False
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT COUNT(*) FROM chunks WHERE content LIKE '%canary_nowhere%'").fetchone()[0] == 0
        conn.close()


# ─── LAYER 4: Full CRUD gauntlet ────────────────────────────────────────────

class TestLayer4FullCRUDGauntlet:
    """The stress test. Each thread runs the full tool sequence in its own
    scope, all at once:

      Memory: save → search → verify found → delete → verify gone
      Goals:  create → list → verify found   (goals live in the palace's one
              memory scope: a second tool module reading the same ContextVar)

    Then a cross-scope audit: every row a thread made is in its scope only.

    This is the "10 heartbeats fire at 9am" scenario. Different scopes,
    different data, all hitting the same DB through the same code paths.

    3 threads, not 10: months of stuck-pytest reports traced to SQLite's
    WAL-checkpoint-on-close livelock under pathological concurrent write load
    (CPython #124510, Django #29280). The audit is the valuable part and works
    as well at 3.
    """

    def test_full_crud_no_bleed(self, palace_store):
        from core.chat.function_manager import scope_memory

        pt, goals, db_path = palace_store
        N = 3
        barrier = threading.Barrier(N)
        errors = []
        crud_results = {}

        def crud_thread(tid):
            try:
                scope = f'bleed_mem_{tid}'
                pt.create_scope(scope)
                scope_memory.set(scope)
                barrier.wait(timeout=10)
                r = {}

                canary = f'canary_mem_{tid}_secret'
                res, r['mem_save'] = pt.execute('save_memory', {'content': canary}, None)
                if not r['mem_save']:
                    errors.append(f"T{tid} mem save: {res}")
                    return
                r['mem_search_found'] = canary in pt.execute('search_memory', {'query': f'canary_mem_{tid}'}, None)[0]

                goal = f'canary_goal_{tid}_plan'
                res, r['goal_save'] = goals.execute('create_goal', {'title': goal}, None)
                r['goal_found'] = goal in goals.execute('list_goals', {}, None)[0]
                r['others_goals'] = [o for o in range(N) if o != tid
                                     and f'canary_goal_{o}_plan' in goals.execute('list_goals', {}, None)[0]]

                conn = sqlite3.connect(db_path)
                row = conn.execute("SELECT id FROM chunks WHERE scope = ? AND content LIKE ?",
                                   (scope, f'%{canary}%')).fetchone()
                conn.close()
                res, r['mem_deleted'] = pt.execute('delete_memory', {'memory_id': row[0]}, None)
                r['mem_gone'] = canary not in pt.execute('search_memory', {'query': f'canary_mem_{tid}'}, None)[0]
                crud_results[tid] = r
            except Exception as e:
                errors.append(f"T{tid}: {e!r}")

        _run([threading.Thread(target=acting.carry(crud_thread), args=(i,)) for i in range(N)])
        assert not errors, f"Thread errors: {errors}"
        assert len(crud_results) == N, f"Only {len(crud_results)}/{N} threads completed"

        for tid in range(N):
            r = crud_results[tid]
            assert r['mem_search_found'], f"T{tid}: memory search didn't find canary"
            assert r['goal_save'] and r['goal_found'], f"T{tid}: goal not saved or not listed"
            assert r['others_goals'] == [], f"GOAL BLEED! T{tid} listed the goals of threads {r['others_goals']}"
            assert r['mem_deleted'] and r['mem_gone'], f"T{tid}: memory not deleted"

        # Cross-scope audit: nothing a thread wrote is in another scope
        conn = sqlite3.connect(db_path)
        for tid in range(N):
            for canary in (f'canary_mem_{tid}_secret', f'canary_goal_{tid}_plan'):
                bleed = conn.execute("SELECT scope FROM chunks WHERE content LIKE ? AND scope != ?",
                                     (f'%{canary}%', f'bleed_mem_{tid}')).fetchone()
                assert bleed is None, f"BLEED! T{tid} {canary} leaked to scope '{bleed[0]}'"
        conn.close()
