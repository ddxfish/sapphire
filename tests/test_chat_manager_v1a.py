"""Chat Manager v1a — by-name storage operations (tmp/chat-manager.md).

clear_chat / export_chat / rename_chat / list_chat_files(stats=True) on the
SessionManager, plus knowledge rename_scope. Route layer is a thin loop over
these; live-call and agent guards are exercised by the live system.
"""
import json
import sqlite3
from pathlib import Path

import pytest
from unittest.mock import patch

TEST_DEFAULTS = {"prompt": "default"}


@pytest.fixture
def chat_env(tmp_path, monkeypatch):
    with patch("core.chat.history.get_system_defaults",
               side_effect=lambda: dict(TEST_DEFAULTS)), \
         patch("core.chat.history.get_user_defaults",
               side_effect=lambda: dict(TEST_DEFAULTS)):
        from core.chat.history import ChatSessionManager

        def make():
            return ChatSessionManager(history_dir=str(tmp_path))

        yield make


def raw(tmp_path, sql, params=()):
    conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


class TestClearChatByName:
    def test_clears_non_active_rows_chat(self, chat_env, tmp_path):
        mgr = chat_env()
        mgr.create_chat("bulk_target")
        mgr.append_messages_to_chat("bulk_target", [
            {"role": "user", "content": "wipe me"}])
        mgr.save_tool_image("bt_img", b"X", "image/png", chat_name="bulk_target")

        assert mgr.clear_chat("bulk_target")
        assert mgr.active_chat_name == "default"  # never switched
        assert raw(tmp_path, "SELECT * FROM chat_messages WHERE chat_name='bulk_target'") == []
        assert raw(tmp_path, "SELECT * FROM tool_images WHERE chat_name='bulk_target'") == []
        assert mgr.export_chat("bulk_target")["messages"] == []

    def test_clears_active_chat_including_memory(self, chat_env):
        mgr = chat_env()
        mgr.add_user_message("in memory too")
        assert mgr.clear_chat("default")
        assert mgr.get_messages() == []  # in-memory reset via clear()

    def test_missing_chat_returns_false(self, chat_env):
        assert not chat_env().clear_chat("ghost")


class TestExportChat:
    def test_export_is_raw_and_untrimmed(self, chat_env):
        mgr = chat_env()
        mgr.add_user_message("q")
        mgr.add_assistant_with_tool_calls(
            "", [{"id": "ce", "type": "function",
                  "function": {"name": "t", "arguments": "{}"}}])
        mgr.add_tool_result("ce", "t", "res", inputs={"a": 1})
        mgr.add_assistant_final("done", thinking="thought")

        out = mgr.export_chat("default")
        assert out["messages"] == mgr.get_messages()  # timestamps, thinking, tool_inputs intact
        assert out["settings"]["prompt"] == "default"
        assert mgr.export_chat("ghost") is None

    def test_export_blob_chat(self, chat_env, tmp_path):
        mgr = chat_env()
        conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
        msgs = [{"role": "user", "content": "old blob", "timestamp": "t"}]
        conn.execute(
            "INSERT INTO chats (name, settings, messages, updated_at, storage_format) "
            "VALUES ('legacy', '{}', ?, 't', 'blob')", (json.dumps(msgs),))
        conn.commit(); conn.close()
        assert mgr.export_chat("legacy")["messages"] == msgs


class TestRenameChat:
    def test_rename_moves_every_tentacle(self, chat_env, tmp_path):
        mgr = chat_env()
        mgr.create_chat("old_name")
        mgr.append_messages_to_chat("old_name", [{"role": "user", "content": "hi"}])
        mgr.save_tool_image("rn_img", b"X", "image/png", chat_name="old_name")

        ok, result = mgr.rename_chat("old_name", "New Name")
        assert ok
        assert result == "new_name"  # sanitized like create_chat
        assert raw(tmp_path, "SELECT 1 FROM chats WHERE name='old_name'") == []
        assert len(raw(tmp_path, "SELECT 1 FROM chat_messages WHERE chat_name='new_name'")) == 1
        assert len(raw(tmp_path, "SELECT 1 FROM tool_images WHERE chat_name='new_name'")) == 1
        # Content survives the move intact.
        assert mgr.export_chat("new_name")["messages"][0]["content"] == "hi"

    def test_rename_active_chat_updates_pointer(self, chat_env, tmp_path):
        mgr = chat_env()
        mgr.create_chat("workbench")
        mgr.set_active_chat("workbench")
        mgr.add_user_message("keep me")

        ok, result = mgr.rename_chat("workbench", "garage")
        assert ok
        assert mgr.active_chat_name == "garage"
        assert (tmp_path / ".active_chat").read_text().strip() == "garage"
        # Saves keep flowing to the new name (watermark state moved too).
        mgr.add_user_message("after rename")
        assert len(raw(tmp_path, "SELECT 1 FROM chat_messages WHERE chat_name='garage'")) == 2
        # Fresh instance restores the renamed chat as active.
        assert chat_env().active_chat_name == "garage"

    def test_rename_refusals(self, chat_env):
        mgr = chat_env()
        mgr.create_chat("a_chat")
        mgr.create_chat("b_chat")
        assert mgr.rename_chat("default", "anything")[0] is False   # default blocked
        assert mgr.rename_chat("a_chat", "b_chat")[0] is False      # collision
        assert mgr.rename_chat("ghost", "whatever")[0] is False     # missing
        assert mgr.rename_chat("a_chat", "!!!")[0] is False         # sanitizes to empty
        assert mgr.rename_chat("a_chat", "a_chat")[0] is False      # unchanged


class TestStats:
    def test_stats_adds_size_bytes(self, chat_env):
        mgr = chat_env()
        mgr.add_user_message("some content for sizing")
        mgr.save_tool_image("sz_img", b"0123456789", "image/png")

        plain = {c["name"]: c for c in mgr.list_chat_files()}
        assert "size_bytes" not in plain["default"]

        stat = {c["name"]: c for c in mgr.list_chat_files(stats=True)}
        assert stat["default"]["size_bytes"] > 10  # rows bytes + 10 image bytes
        assert "created" in stat["default"]


@pytest.fixture
def kt_tmp(tmp_path, monkeypatch):
    """core.knowledge_db pointed at a THROWAWAY db (`_db_path`): patch THAT,
    not an invented constant. A raising=False patch of a wrong name silently
    runs the test against another knowledge.db (burned 2026-07-10)."""
    from core import knowledge_db as kdb
    monkeypatch.setattr('core.knowledge_db._db_path', tmp_path / "knowledge.db")
    # Sanity tripwire: the connection must resolve inside tmp_path.
    assert str(tmp_path) in str(kdb.path())
    return kdb


def _scope_names(kdb):
    with kdb.connection() as conn:
        return [r[0] for r in conn.execute('SELECT name FROM knowledge_scopes')]


class TestKnowledgeRenameScope:
    """A chat rename carries its documents: scope `__rag__:<chat>` in core's
    knowledge file."""

    def test_rename_scope_moves_tabs(self, kt_tmp):
        kdb = kt_tmp
        kdb.create_scope("old_chat")
        with kdb.connection() as conn:
            conn.execute("INSERT INTO knowledge_tabs (name, scope) VALUES ('doc.txt', 'old_chat')")
            conn.commit()
        assert kdb.rename_scope("old_chat", "new_chat")
        names = _scope_names(kdb)
        assert "new_chat" in names
        assert "old_chat" not in names
        with kdb.connection() as conn:
            assert [r[0] for r in conn.execute("SELECT scope FROM knowledge_tabs WHERE name = 'doc.txt'")] == ['new_chat']

    def test_rename_missing_scope_is_noop_true(self, kt_tmp):
        kdb = kt_tmp
        assert kdb.rename_scope("__rag__:never_existed", "__rag__:x") is True
        assert kdb.rename_scope("default", "nope") is False


class TestReapSweepsRows:
    def test_reap_deletes_message_rows_and_watermark(self, chat_env, tmp_path):
        """[REGRESSION_GUARD] Ephemeral chats are born rows — the reaper must
        sweep chat_messages + _rows_state like delete_chat does, or the
        'deleted' conversation resurrects when the same caller's chat name is
        recreated (bug hunt 2026-07-15 #1)."""
        mgr = chat_env()
        mgr.create_chat("eph_call")
        mgr.append_messages_to_chat("eph_call", [
            {"role": "user", "content": "old call"}])
        mgr.set_named_chat_settings("eph_call", {
            "ephemeral_source": "twilio",
            "ephemeral_last_call": 1000.0,
            "ephemeral_ttl_min": 10})
        mgr._rows_state["eph_call"] = {"offset": 0, "count": 1}

        reaped = mgr.reap_ephemeral_chats(now_epoch=1000.0 + 601)
        assert "eph_call" in reaped
        assert raw(tmp_path, "SELECT * FROM chats WHERE name='eph_call'") == []
        assert raw(tmp_path, "SELECT * FROM chat_messages WHERE chat_name='eph_call'") == []
        assert "eph_call" not in mgr._rows_state


class TestClearNamedChatMessages:
    def test_clears_rows_chat(self, chat_env, tmp_path):
        """[REGRESSION_GUARD] clear_named_chat_messages was blob-only — on a
        rows chat it no-oped and a caller phoning back got the previous call's
        entire history (bug hunt 2026-07-15 #2)."""
        mgr = chat_env()
        mgr.create_chat("callback")
        mgr.append_messages_to_chat("callback", [
            {"role": "user", "content": "last call"},
            {"role": "assistant", "content": "bye"}])
        mgr._rows_state["callback"] = {"offset": 0, "count": 2}

        assert mgr.clear_named_chat_messages("callback")
        assert raw(tmp_path, "SELECT * FROM chat_messages WHERE chat_name='callback'") == []
        assert len(raw(tmp_path, "SELECT * FROM chats WHERE name='callback'")) == 1  # chat survives
        assert mgr.export_chat("callback")["messages"] == []
        assert "callback" not in mgr._rows_state

    def test_clears_active_chat_memory_and_next_save_is_clean(self, chat_env):
        mgr = chat_env()
        mgr.add_user_message("wipe me")
        assert mgr.clear_named_chat_messages("default")
        assert mgr.get_messages() == []
        mgr.add_user_message("fresh start")  # post-clear save must not resurrect
        assert [m["content"] for m in mgr.export_chat("default")["messages"]] == ["fresh start"]

    def test_missing_chat_returns_false(self, chat_env):
        assert not chat_env().clear_named_chat_messages("ghost")


class TestArchiveTimestamp:
    def test_metadata_patch_preserves_updated_at(self, chat_env, tmp_path):
        """[REGRESSION_GUARD] Archiving bumped updated_at — an idle chat
        jumped to the top of 'Last active' and dodged the 'Older than N days'
        bulk selector for another N days (bug hunt 2026-07-15 F2#4)."""
        mgr = chat_env()
        mgr.create_chat("dusty")
        before = raw(tmp_path, "SELECT updated_at FROM chats WHERE name='dusty'")[0]["updated_at"]

        assert mgr.set_named_chat_settings("dusty", {"archived": True}, touch_updated=False)
        after = raw(tmp_path, "SELECT updated_at FROM chats WHERE name='dusty'")[0]["updated_at"]
        assert after == before                                    # shade toggle: no bump
        assert mgr.get_settings_for("dusty")["archived"] is True  # flag still landed

        assert mgr.set_named_chat_settings("dusty", {"prompt": "p2"})
        bumped = raw(tmp_path, "SELECT updated_at FROM chats WHERE name='dusty'")[0]["updated_at"]
        assert bumped >= after                                    # default still bumps


class TestForeignAppendHeal:
    def test_incremental_save_absorbs_background_append(self, chat_env, tmp_path):
        """[REGRESSION_GUARD] A background append (cron/agent) to a chat with a
        live rows watermark lands at MAX(seq)+1 without bumping the watermark.
        The next incremental save must absorb those rows ahead of its unsaved
        tail — the old code PK-collided at their seqs and, since the in-memory
        list never shrinks, every later save failed identically: the rest of a
        live call was lost (bug hunt 2026-07-15 #3)."""
        mgr = chat_env()
        mgr.create_chat("callchat")
        assert mgr.set_active_chat("callchat")
        mgr.add_user_message("turn one")  # establishes the rows watermark

        # Simulate the override-lane append: rows written behind the watermark
        # with NO in-memory/watermark sync (direct SQL, like another writer).
        state = dict(mgr._rows_state["callchat"])
        conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
        conn.execute(
            "INSERT INTO chat_messages (chat_name, seq, role, message_json) VALUES (?, ?, ?, ?)",
            ("callchat", state["offset"] + state["count"], "user",
             json.dumps({"role": "user", "content": "foreign append"})))
        conn.commit()
        conn.close()

        mgr.add_user_message("turn two")  # must heal, not collide

        stored = [m["content"] for m in mgr.export_chat("callchat")["messages"]]
        assert stored == ["turn one", "foreign append", "turn two"]  # both writers survive, in order
        assert "foreign append" in [m.get("content") for m in mgr.get_messages()]  # absorbed into memory


class TestReplaceMessagesDigest:
    def test_equal_count_mutation_aborts(self, chat_env, tmp_path):
        """[REGRESSION_GUARD] expected_count alone is blind to equal-count
        mutations — an in-place edit during a minutes-long compress was
        silently reverted by the stale tail (bug hunt 2026-07-15 #10)."""
        mgr = chat_env()
        mgr.create_chat("comp")
        mgr.append_messages_to_chat("comp", [{"role": "user", "content": "original"}])
        stale_digest = mgr.messages_digest(mgr.export_chat("comp")["messages"])

        # Equal-count content mutation lands mid-job (edit-in-place class)
        conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
        conn.execute(
            "UPDATE chat_messages SET message_json = ? WHERE chat_name = 'comp'",
            (json.dumps({"role": "user", "content": "edited meanwhile"}),))
        conn.commit()
        conn.close()

        ok, err = mgr.replace_messages(
            "comp", [{"role": "user", "content": "summary"}],
            expected_count=1, expected_digest=stale_digest)
        assert not ok and "changed" in err.lower()
        assert mgr.export_chat("comp")["messages"][0]["content"] == "edited meanwhile"  # nothing written

        # Fresh digest passes and the write lands
        fresh = mgr.messages_digest(mgr.export_chat("comp")["messages"])
        ok, err = mgr.replace_messages(
            "comp", [{"role": "user", "content": "summary"}],
            expected_count=1, expected_digest=fresh)
        assert ok, err
        assert mgr.export_chat("comp")["messages"][0]["content"] == "summary"


class TestWatermarkBelongsToTheList:
    """Server Sapph 2026-10-08: three agents spawned in one turn → nine tool
    calls in history → provider 400 "each tool_use must have a single result".
    Every agent thread seeds a carrier (make_agent_override) from a fresh store
    read and used to write the chat's SHARED watermark with it; when that read
    straddled the parent's save of a tool result, the parent's next save found
    its own row past the (stale) watermark, absorbed it as foreign and inserted
    it again. The watermark now rides on the list that saves."""

    def _spawn_turn(self, mgr):
        mgr.create_chat("desk")
        assert mgr.set_active_chat("desk")
        mgr.add_user_message("spawn three agents")
        mgr.add_assistant_with_tool_calls("", [
            {"id": f"t{i}", "type": "function", "function": {"name": "agent_spawn", "arguments": "{}"}}
            for i in range(3)])

    def test_a_carrier_seeded_between_two_parent_saves_duplicates_nothing(self, chat_env):
        mgr = chat_env()
        self._spawn_turn(mgr)
        shared = mgr._rows_state["desk"]
        # the carrier reads the store, the parent saves, the carrier finishes seeding
        msgs, state, _ = mgr._read_store_messages("desk")
        mgr.add_tool_result("t0", "agent_spawn", "ok 0")
        with patch.object(mgr, "_read_store_messages", return_value=(msgs, state, None)):
            ov = mgr.make_agent_override("desk")
        assert mgr._rows_state["desk"] is shared, "a carrier never writes the active lane's watermark"
        assert ov["history"]._rows_state == state, "...it keeps its own"
        mgr.add_tool_result("t1", "agent_spawn", "ok 1")
        mgr.add_tool_result("t2", "agent_spawn", "ok 2")
        ids = [m.get("tool_call_id") for m in mgr.export_chat("desk")["messages"] if m.get("role") == "tool"]
        assert ids == ["t0", "t1", "t2"]

    def test_a_by_name_turn_and_the_active_lane_interleave_without_loss_or_doubles(self, chat_env):
        """The report turn that follows a spawn runs by name (cadence.run_turn →
        make_stream_session) on the ACTIVE chat: two lists, one store. Each keeps
        its own watermark; whoever saves second absorbs the other's rows."""
        from core.chat import stream_brain
        mgr = chat_env()
        self._spawn_turn(mgr)
        mgr.add_tool_result("t0", "agent_spawn", "ok 0")
        sess = mgr.make_stream_session("desk")
        assert "desk" in mgr._rows_state and sess["history"]._rows_state is not mgr._rows_state["desk"]
        tok = stream_brain.set_override(sess)
        try:
            mgr.add_user_message("[Blue (agent) — report; not typed by the user]\nall done")
            mgr.add_assistant_final("Thanks, Blue.")
        finally:
            stream_brain.reset_override(tok)
        mgr.add_tool_result("t1", "agent_spawn", "late result")      # the active lane saves after the override did
        stored = mgr.export_chat("desk")["messages"]
        roles = [m["role"] for m in stored]
        assert roles == ["user", "assistant", "tool", "user", "assistant", "tool"], roles
        assert [m.get("tool_call_id") for m in stored if m["role"] == "tool"] == ["t0", "t1"]
        assert len(mgr.get_messages()) == 6, "the active list absorbed the override's two rows"

    def test_the_llm_view_sends_each_tool_result_once_even_when_the_rows_carry_doubles(self):
        """The belt for a chat whose rows already hold the damage (server Sapph's):
        the provider sees each result once, orphan results never, and the
        stored rows are untouched."""
        from core.chat.history import ConversationHistory
        h = ConversationHistory(max_history=0)
        h.messages = [
            {"role": "user", "content": "spawn"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "a", "type": "function", "function": {"name": "agent_spawn", "arguments": "{}"}},
                {"id": "b", "type": "function", "function": {"name": "agent_spawn", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "a", "name": "agent_spawn", "content": "first a"},
            {"role": "tool", "tool_call_id": "a", "name": "agent_spawn", "content": "dup a"},
            {"role": "tool", "tool_call_id": "b", "name": "agent_spawn", "content": "b"},
            {"role": "tool", "tool_call_id": "zzz", "name": "agent_spawn", "content": "answers no call"},
            {"role": "assistant", "content": "both away"},
            {"role": "tool", "tool_call_id": "a", "name": "agent_spawn", "content": "stray after the cycle"},
            {"role": "user", "content": "ok"},
        ]
        view = h.get_messages_for_llm(reserved_tokens=0, provider="claude")
        tools = [(m["tool_call_id"], m["content"]) for m in view if m["role"] == "tool"]
        assert tools == [("a", "first a"), ("b", "b")]
        assert [m["role"] for m in view] == ["user", "assistant", "tool", "tool", "assistant", "user"]
        assert len(h.messages) == 9, "the belt edits the view, never the rows"
