"""[REGRESSION_GUARD] Vaulted chats — 2026-08-15 bug-hunt fix wave.

Five-scout campaign (tmp/vault-bug-hunt-plan.md, results in
tmp/vault-bug-hunt-results.md). Pins the Tier-1 fixes:

  G1  search survives a vaulted chat's '@enc1:' rows (sealed AND unlocked)
  G2  clear_chat refuses a hidden chat (stale-name bulk-clear)
  G3  chat-key mint guard: never mint over existing sealed rows;
      malformed chat_key refuses the unlock (VaultCorrupt)
  G4  a MISSING vault file hides vaulted rows (no name leak via the stub)
  G5  vault_pending_private survives a mixed row (seed-defect family)
  G6  the unlock sweep heals vaulted=1 + private_chat=False stranding
  R2  end_streaming's 1→0 transition retries a refused eviction
  R4  flip-to-private is refused while the vault is sealed (both chokepoints)
  R5  update_chat_settings(expected_active=...) refuses a retargeted write
"""
import json
import sqlite3
from unittest.mock import patch

import pytest

TEST_DEFAULTS = {"prompt": "default"}
_KEY = bytes(range(32))


@pytest.fixture
def sm(tmp_path, monkeypatch):
    """Hermetic ChatSessionManager: 'pub' (public, 2 msgs) + 'other' (public)."""
    with patch("core.chat.history.get_system_defaults",
               side_effect=lambda: dict(TEST_DEFAULTS)), \
         patch("core.chat.history.get_user_defaults",
               side_effect=lambda: dict(TEST_DEFAULTS)):
        from core.chat.history import ChatSessionManager
        m = ChatSessionManager(history_dir=str(tmp_path))
        m.create_chat("pub")
        m.append_messages_to_chat("pub", [
            {"role": "user", "content": "the chutney secret"},
            {"role": "assistant", "content": "simmer quietly"},
        ])
        m.create_chat("other")
        m.append_messages_to_chat("other", [
            {"role": "user", "content": "public chutney talk"},
        ])
        yield m
    # The fixture registered the sealed-rows probe against this temp store —
    # drop it so later tests (and other files) don't probe a dead DB.
    from core import prompt_vault as pv
    pv.set_sealed_rows_probe(None)


def _key_on(monkeypatch):
    from core import prompt_vault as pv
    monkeypatch.setattr(pv, "chat_data_key", lambda: _KEY)


def _key_off(monkeypatch):
    from core import prompt_vault as pv
    monkeypatch.setattr(pv, "chat_data_key", lambda: None)


def _seal(monkeypatch, sealed=True):
    import core.chat.history as hist
    monkeypatch.setattr(hist, "_vault_sealed", lambda: sealed)


def raw(tmp_path, sql, params=()):
    conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


class TestG1SearchSurvivesVaultedRows:
    def test_sealed_search_still_finds_public_content(self, sm, monkeypatch):
        # One vaulted chat used to abort BOTH SQL passes → {} for everything.
        _key_on(monkeypatch)
        ok, err = sm.vault_chat("pub")
        assert ok, err
        _key_off(monkeypatch)
        _seal(monkeypatch, True)
        hits = sm.search_chat_content("chutney")
        assert hits.get("other") == 1          # public content findable
        assert "pub" not in hits               # sealed content stays shut

    def test_unlocked_search_finds_both_sides(self, sm, monkeypatch):
        # Unlocked used to INVERT: only vaulted hits, no public rows hits.
        _key_on(monkeypatch)
        ok, err = sm.vault_chat("pub")
        assert ok, err
        _seal(monkeypatch, False)
        hits = sm.search_chat_content("chutney")
        assert hits.get("other") == 1          # public rows scan alive
        assert hits.get("pub") == 1            # decrypt-scan covers vaulted


class TestG2ClearChatGate:
    def test_clear_refuses_hidden_chat(self, sm, tmp_path, monkeypatch):
        _key_on(monkeypatch)
        sm.set_named_chat_settings("pub", {"private_chat": True})
        _key_off(monkeypatch)
        _seal(monkeypatch, True)
        assert sm.clear_chat("pub") is False
        n = raw(tmp_path, "SELECT COUNT(*) AS n FROM chat_messages "
                          "WHERE chat_name = 'pub'")[0]["n"]
        assert n == 2                          # history untouched

    def test_clear_still_works_public(self, sm, tmp_path, monkeypatch):
        _seal(monkeypatch, True)
        assert sm.clear_chat("other") is True
        n = raw(tmp_path, "SELECT COUNT(*) AS n FROM chat_messages "
                          "WHERE chat_name = 'other'")[0]["n"]
        assert n == 0


class TestG3MintGuard:
    def test_no_mint_over_sealed_rows(self, monkeypatch):
        from core import prompt_vault as pv
        monkeypatch.setattr(pv, "_key", b"k" * 32)
        monkeypatch.setattr(pv, "_data", {})           # unlocked, no chat_key
        monkeypatch.setattr(pv, "_save_locked", lambda: True)
        monkeypatch.setattr(pv, "_sealed_rows_probe", lambda: True)
        assert pv.chat_data_key() is None              # refused, no mint

    def test_probe_error_refuses(self, monkeypatch):
        from core import prompt_vault as pv
        monkeypatch.setattr(pv, "_key", b"k" * 32)
        monkeypatch.setattr(pv, "_data", {})
        monkeypatch.setattr(pv, "_save_locked", lambda: True)
        def boom():
            raise RuntimeError("db gone")
        monkeypatch.setattr(pv, "_sealed_rows_probe", boom)
        assert pv.chat_data_key() is None

    def test_mint_ok_when_no_sealed_rows(self, monkeypatch):
        from core import prompt_vault as pv
        monkeypatch.setattr(pv, "_key", b"k" * 32)
        monkeypatch.setattr(pv, "_data", {})
        monkeypatch.setattr(pv, "_save_locked", lambda: True)
        monkeypatch.setattr(pv, "_sealed_rows_probe", lambda: False)
        assert isinstance(pv.chat_data_key(), bytes)

    def test_normalize_refuses_malformed_chat_key(self):
        from core import prompt_vault as pv
        with pytest.raises(pv.VaultCorrupt):
            pv._normalize({"chat_key": "zz-not-hex"})
        good = "ab" * 32
        assert pv._normalize({"chat_key": good})["chat_key"] == good
        assert "chat_key" not in pv._normalize({})     # absent stays absent


class TestG4MissingVaultFile:
    def test_vaulted_row_hidden_when_vault_absent(self, sm, monkeypatch):
        _key_on(monkeypatch)
        ok, err = sm.vault_chat("pub")
        assert ok, err
        # Vault file gone: not sealed (no vault) but keyless — G4 hides the
        # vaulted row anyway; the legacy/public chats stay visible.
        _key_off(monkeypatch)
        names = [c["name"] for c in sm.list_chat_files()]
        assert "pub" not in names              # no name leak via the {} stub
        assert "other" in names
        assert sm._vault_hidden("pub") is True
        assert sm._vault_hidden("other") is False


class TestG5G6PendingSweep:
    def test_sweep_survives_mixed_row(self, sm, tmp_path, monkeypatch):
        # vaulted=0 with '@enc1:' settings (the mixed state) used to kill
        # the whole sweep via SQL json_extract.
        conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
        conn.execute("UPDATE chats SET settings = '@enc1:garbage', vaulted = 0 "
                     "WHERE name = 'other'")
        conn.execute("""UPDATE chats SET settings = ? WHERE name = 'pub'""",
                     (json.dumps({"prompt": "default", "private_chat": True}),))
        conn.commit()
        conn.close()
        _key_on(monkeypatch)
        assert sm.vault_pending_private() == 1     # 'pub' sealed, no blowup

    def test_the_sweep_never_decrypts(self, sm, tmp_path, monkeypatch):
        """vaulted=1 whose settings do not say private. This used to be
        "healed" by decrypting the chat back to public ("the flag is truth"),
        and "do not say private" meant ABSENT as well as False: a private
        chat whose settings had been rewritten without the key became a
        plaintext, listed, cloud-eligible chat at the next unlock, silently
        and for good (Blue hunt, 2026-12-08). A vaulted chat IS private."""
        _key_on(monkeypatch)
        ok, err = sm.vault_chat("pub")             # encrypted rows; its settings never had the key
        assert ok, err
        vaulted = lambda: raw(tmp_path, "SELECT vaulted FROM chats WHERE name='pub'")[0]["vaulted"]
        rows = lambda: [r["message_json"] for r in raw(tmp_path, "SELECT message_json FROM chat_messages WHERE chat_name='pub'")]
        assert vaulted() == 1 and all(v.startswith('@enc1:') for v in rows())
        assert sm.vault_pending_private() == 0
        assert vaulted() == 1 and all(v.startswith('@enc1:') for v in rows()), "absent flag: kept encrypted"
        # an explicit False beside encrypted rows is kept too: a release is the person's click, nothing else
        sm._dec_value, real = (lambda v, *a, **k: json.dumps({"prompt": "default", "private_chat": False})
                               if a and a[0] == "settings" else real(v, *a, **k)), sm._dec_value
        assert sm.vault_pending_private() == 0
        sm._dec_value = real
        assert vaulted() == 1 and all(v.startswith('@enc1:') for v in rows())
        assert sm.read_chat_settings("pub").get("private_chat") is True, "and it reads as private to every gate"
        stored = raw(tmp_path, "SELECT settings FROM chats WHERE name='pub'")[0]["settings"]
        assert stored.startswith('@enc1:') and sm._settings_dict(stored, "pub").get("private_chat") is True, \
            "the flag is written back, encrypted: seal and flag agree again"

    def test_the_key_icon_releases_a_chat_whose_settings_lacked_the_flag(self, sm, tmp_path, monkeypatch):
        """Chat Manager releases BY NAME. That writer read the settings raw, so
        for an encrypted chat without the flag it saw "not private": nothing
        was decrypted, False was written, 200 answered. With the sweep no
        longer decrypting, that would have been a chat nobody could release."""
        _key_on(monkeypatch)
        ok, err = sm.vault_chat("pub")             # encrypted; its settings never had the key
        assert ok, err
        assert sm.set_named_chat_settings("pub", {"private_chat": False}) is True
        assert raw(tmp_path, "SELECT vaulted FROM chats WHERE name='pub'")[0]["vaulted"] == 0
        assert not any(r["message_json"].startswith('@enc1:')
                       for r in raw(tmp_path, "SELECT message_json FROM chat_messages WHERE chat_name='pub'"))
        assert sm.read_chat_settings("pub").get("private_chat") is False

    def test_any_other_write_by_name_puts_the_flag_back(self, sm, tmp_path, monkeypatch):
        _key_on(monkeypatch)
        assert sm.vault_chat("pub")[0]
        assert sm.set_named_chat_settings("pub", {"voice": "amy"}) is True
        stored = raw(tmp_path, "SELECT settings, vaulted FROM chats WHERE name='pub'")[0]
        assert stored["vaulted"] == 1 and stored["settings"].startswith('@enc1:')
        assert sm._settings_dict(stored["settings"], "pub") == {**sm._settings_dict(stored["settings"], "pub"),
                                                               "private_chat": True, "voice": "amy"}


class TestPrivateMeansEncrypted:
    """Blue hunt, 2026-12-08: making a chat private sets the flag, then
    encrypts. When the encryption failed the flag stayed and every writer
    chose its form from `vaulted`: a chat shown as private stored each new
    message in plain text."""

    @pytest.fixture
    def open_vault(self, monkeypatch):
        from core import prompt_vault as pv
        _key_on(monkeypatch)
        monkeypatch.setattr(pv, "vault_status", lambda: {"exists": True, "unlocked": True})

    def _flag_without_seal(self, tmp_path, name="pub"):
        conn = sqlite3.connect(str(tmp_path / "sapphire_history.db"))
        conn.execute("UPDATE chats SET settings = ?, vaulted = 0 WHERE name = ?",
                     (json.dumps({"prompt": "default", "private_chat": True}), name))
        conn.commit()
        conn.close()

    def test_it_is_encrypted_before_its_turn_writes(self, sm, tmp_path, open_vault):
        self._flag_without_seal(tmp_path)
        assert sm.private_unsealed("pub") is None
        assert raw(tmp_path, "SELECT vaulted FROM chats WHERE name='pub'")[0]["vaulted"] == 1
        assert all(r["message_json"].startswith('@enc1:')
                   for r in raw(tmp_path, "SELECT message_json FROM chat_messages WHERE chat_name='pub'"))

    def test_when_it_cannot_be_encrypted_the_turn_is_refused_in_words_that_name_no_chat(self, sm, tmp_path, open_vault):
        self._flag_without_seal(tmp_path)
        sm._rows_degraded["pub"] = True                     # unreadable rows: vault_chat refuses to seal garbage
        words = sm.private_unsealed("pub")
        assert words and "could not be encrypted" in words and "/repair" in words
        assert "pub" not in words.replace("private", "").replace("repair", "")
        assert raw(tmp_path, "SELECT vaulted FROM chats WHERE name='pub'")[0]["vaulted"] == 0

    def test_the_question_does_not_arise(self, sm, tmp_path, open_vault, monkeypatch):
        from core import prompt_vault as pv
        assert sm.private_unsealed("other") is None                 # an ordinary chat
        assert sm.private_unsealed("no-such-chat") is None
        assert sm.private_unsealed("") is None
        self._flag_without_seal(tmp_path)
        monkeypatch.setattr(pv, "vault_status", lambda: {"exists": False, "unlocked": False})
        assert sm.private_unsealed("pub") is None, "no vault: a private chat is not encrypted, by the contract's own limits"
        assert raw(tmp_path, "SELECT vaulted FROM chats WHERE name='pub'")[0]["vaulted"] == 0

    def test_a_check_that_fails_refuses(self, sm, open_vault, monkeypatch):
        monkeypatch.setattr(sm, "_get_connection", lambda: (_ for _ in ()).throw(sqlite3.OperationalError("locked")))
        assert "Couldn't check" in sm.private_unsealed("pub")

    def test_what_reaches_a_chat_without_a_turn_asks_at_its_own_writer(self, sm, tmp_path, open_vault):
        """A task's transcript, a room's lines, a tool image and a plugin's chat
        data never pass through a turn's check, and each writer chose its
        form from `vaulted` alone (the re-check of wave P2)."""
        vaulted = lambda: raw(tmp_path, "SELECT vaulted FROM chats WHERE name='pub'")[0]["vaulted"]
        count = lambda: raw(tmp_path, "SELECT COUNT(*) AS n FROM chat_messages WHERE chat_name='pub'")[0]["n"]
        plain = lambda: [r["message_json"] for r in raw(tmp_path, "SELECT message_json FROM chat_messages WHERE chat_name='pub'")
                         if not r["message_json"].startswith('@enc1:')]
        # it can be encrypted: the append encrypts the chat first, then writes its rows encrypted
        self._flag_without_seal(tmp_path)
        before = count()
        assert sm.append_messages_to_chat("pub", [{"role": "assistant", "content": "a task's private reply"}]) is True
        assert vaulted() == 1 and count() == before + 1 and plain() == []
        # it cannot be encrypted: nothing is written in plain text by any of them
        self._flag_without_seal(tmp_path, "other")
        sm._rows_degraded["other"] = True
        n = raw(tmp_path, "SELECT COUNT(*) AS n FROM chat_messages WHERE chat_name='other'")[0]["n"]
        assert sm.append_messages_to_chat("other", [{"role": "assistant", "content": "x"}]) is False
        ok, why = sm.replace_messages("other", [{"role": "user", "content": "x"}])
        assert ok is False and "could not be encrypted" in why
        assert sm.save_tool_image("img1", b"\xff\xd8pixels", chat_name="other") is False
        with pytest.raises(RuntimeError, match="not encrypted yet"):
            sm.plugin_data_put("game", "other", "save", {"turn": 3})
        assert raw(tmp_path, "SELECT COUNT(*) AS n FROM chat_messages WHERE chat_name='other'")[0]["n"] == n
        assert raw(tmp_path, "SELECT COUNT(*) AS n FROM tool_images")[0]["n"] == 0
        assert raw(tmp_path, "SELECT COUNT(*) AS n FROM plugin_chat_data")[0]["n"] == 0

    def test_an_ordinary_chats_writers_are_untouched(self, sm, tmp_path, open_vault):
        assert sm.append_messages_to_chat("other", [{"role": "assistant", "content": "public words"}]) is True
        sm.plugin_data_put("game", "other", "save", {"turn": 1})
        assert sm.plugin_data_get("game", "other", "save") == {"turn": 1}
        assert raw(tmp_path, "SELECT vaulted FROM chats WHERE name='other'")[0]["vaulted"] == 0

    def test_every_lane_of_a_turn_asks_before_it_writes(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "core/chat/chat_streaming.py").read_text(encoding="utf-8")
        ask = src.index('_unsealed = self.main_chat.session_manager.private_unsealed(')
        assert 'getattr(self, "target_chat", None) or self.active_chat_name)' in src[ask:ask + 200]
        assert ask < src.index("# A1: if this stream has an EXPLICIT target chat"), "before the override, the rows and the model"


class TestLockedMeansLocked:
    """Blue hunt, 2026-12-08: a private reply that will not stop (a slow local
    model) keeps the pointer after the lock; the key is gone, and the chat's
    settings, its raw history and the reply so far were still served."""

    def test_the_four_readers_ask_pointer_sealed(self):
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "core/routes/chat.py").read_text(encoding="utf-8")
        one = lambda deco: src.split(deco, 1)[1].split("\n@router.", 1)[0]
        assert "pointer_sealed()" in one('@router.get("/api/chats/{chat_name}/settings")')
        assert "if sm.pointer_sealed() is True:\n        return []" in one('@router.get("/api/history/raw")')
        attach = one('@router.post("/api/chat/attach")')
        assert attach.count("_stuck_sealed(_sm,") == 2, "by ticket and by name, and only for THAT chat"
        assert "pointer_sealed()" not in attach.split("try:", 1)[0], "never before it is known which chat is asked for"
        assert "pointer_sealed()" in one('@router.get("/api/chats/{chat_name}/prompt-preview")')

    def test_only_the_open_chats_own_turn_is_kept_from_a_tab(self, sm, monkeypatch):
        import core.api_fastapi  # noqa: F401
        from core.routes import chat as routes
        assert sm.set_active_chat("pub")
        sm.current_settings["private_chat"] = True
        _seal(monkeypatch, True)
        assert routes._stuck_sealed(sm, "pub") is True
        assert routes._stuck_sealed(sm, "other") is False, "a live turn on an ordinary chat is followed as ever"
        _seal(monkeypatch, False)
        assert routes._stuck_sealed(sm, "pub") is False

    def test_pointer_sealed_is_a_private_open_chat_in_a_sealed_world(self, sm, monkeypatch):
        assert sm.set_active_chat("pub")
        assert sm.pointer_sealed() is False
        sm.current_settings["private_chat"] = True
        _seal(monkeypatch, True)
        assert sm.pointer_sealed() is True
        assert sm.get_messages_for_display() == []


class TestVaultPieceKeysLeaveAfterTheOutfitIsOn:
    def test_the_drop_runs_after_the_preset_is_put_on_and_at_the_end_of_a_lock(self):
        """Putting a preset on wears every key it lists (the full view), which
        undid the drop that ran before it; and at a lock with an ordinary chat
        open nothing dropped them at all (the re-check of wave P2)."""
        from pathlib import Path
        root = Path(__file__).resolve().parent.parent
        api = (root / "core/api_fastapi.py").read_text(encoding="utf-8")
        fn = api.split("def _apply_chat_settings(")[1].split("\ndef ", 1)[0] if "def _apply_chat_settings(" in api else api
        body = api[api.index("if prompts.apply_scenario(prompt_name):"):]
        assert body.index("prompt_state.drop_vault_pieces()") < body.index("publish(Events.PROMPT_CHANGED")
        pv = (root / "core/prompt_vault.py").read_text(encoding="utf-8")
        lock = pv[pv.index('revalidate_active(reason="vault locked")'):]
        assert lock.index("prompt_state.drop_vault_pieces()") < lock.index('_fire_plugin_hook("vault_locked")')


class TestVaultPieceKeysLeaveAtALock:
    def test_the_drop_asks_the_vault_in_either_lock_state(self, monkeypatch):
        """At a lock the key is dropped before the eviction; `vault_has_piece`
        is False once locked, so the vault's piece KEYS stayed worn and rode
        `default` to the pages and to an ordinary turn's prompt tools."""
        from core import prompt_state, prompt_vault as pv
        monkeypatch.setattr(pv, "vault_has_piece", lambda ctype, key: False)                    # locked
        monkeypatch.setattr(pv, "sealed_piece", lambda ctype, key: key == "midnight-mood")      # the sealed sidecar knows
        comp = next(c for c, d in prompt_state._STATE_DEFAULTS.items() if isinstance(d, list))
        with prompt_state._state_lock:
            before = prompt_state._assembled_state.get(comp)
            prompt_state._assembled_state[comp] = ["cheerful", "midnight-mood"]
        try:
            assert prompt_state.drop_vault_pieces() is True
            assert prompt_state._assembled_state[comp] == ["cheerful"]
        finally:
            with prompt_state._state_lock:
                prompt_state._assembled_state[comp] = before


class TestR2StreamEndReEvict:
    def test_end_streaming_retries_eviction(self, sm, monkeypatch):
        assert sm.set_active_chat("pub")
        assert sm.update_chat_settings({"private_chat": True})
        _seal(monkeypatch, True)
        # Mid-stream: eviction refused ("staying"), private chat stays active.
        sm.begin_streaming()
        assert sm.evict_private_active() is None
        assert sm.get_active_chat_name() == "pub"
        # 1→0 boundary: the retry point.
        sm.end_streaming()
        assert sm.get_active_chat_name() != "pub"


class TestR4SealedFlipRefused:
    def test_active_chokepoint_refuses(self, sm, monkeypatch):
        assert sm.set_active_chat("pub")
        _seal(monkeypatch, True)
        assert sm.update_chat_settings({"private_chat": True}) is False
        assert not sm.get_chat_settings().get("private_chat")

    def test_named_chokepoint_refuses(self, sm, monkeypatch):
        _seal(monkeypatch, True)
        assert sm.set_named_chat_settings("other", {"private_chat": True}) is False

    def test_unsealed_flip_still_works(self, sm, monkeypatch):
        _seal(monkeypatch, False)
        _key_on(monkeypatch)
        assert sm.set_active_chat("pub")
        assert sm.update_chat_settings({"private_chat": True}) is True
        assert sm.get_chat_settings().get("private_chat") is True


class TestR5ExpectedActive:
    def test_retargeted_write_refused(self, sm):
        assert sm.set_active_chat("pub")
        assert sm.update_chat_settings({"voice": "x"},
                                       expected_active="other") is False
        assert sm.get_chat_settings().get("voice") != "x"

    def test_matching_active_writes(self, sm):
        assert sm.set_active_chat("pub")
        assert sm.update_chat_settings({"voice": "x"},
                                       expected_active="pub") is True
        assert sm.get_chat_settings().get("voice") == "x"
