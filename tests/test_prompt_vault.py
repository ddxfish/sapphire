"""[REGRESSION_GUARD] Prompt vault core (build item 1, tmp/prompt-vault-plan.md):
bytes-level crypto, lifecycle (setup/unlock/lock), idle auto-lock timer,
item mutators, references index, migration guard. No UI, no merge — the
module proven in isolation before anything consumes it.
"""
import json
import time

import pytest

import core.prompt_vault as pv


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """Hermetic vault: paths into tmp, fast scrypt, prompt-system calls and
    event bus neutered (recorded), module state reset both sides."""
    monkeypatch.setattr(pv, 'VAULT_PATH', tmp_path / 'prompt_vault.enc')
    monkeypatch.setattr(pv, 'REFS_PATH', tmp_path / 'vault_refs.json')
    monkeypatch.setattr(pv, '_N', 2 ** 10)   # fast derive; params ride the header
    monkeypatch.setattr(pv, '_idle_seconds', lambda: 1800.0)
    events = []
    monkeypatch.setattr(pv, '_publish', lambda action: events.append(action))
    monkeypatch.setattr(pv, '_handoff_active', lambda gone: None)
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False
    pv.events = events
    yield pv
    pv.stop()
    pv._key = pv._salt = pv._data = None
    pv._refs, pv._refs_loaded = {}, False
    del pv.events


# ── crypto ──

class TestCrypto:
    def test_round_trip(self, vault):
        import os
        salt = os.urandom(16)
        key = pv._derive("hunter2", salt)
        blob = pv.encrypt_bytes(b'{"hello": "vault"}', key, salt)
        plaintext, key2, salt2 = pv.decrypt_bytes(blob, "hunter2")
        assert plaintext == b'{"hello": "vault"}'
        assert key2 == key and salt2 == salt

    def test_wrong_passphrase_raises(self, vault):
        import os
        salt = os.urandom(16)
        blob = pv.encrypt_bytes(b'secret', pv._derive("right", salt), salt)
        with pytest.raises(pv.VaultWrongKey):
            pv.decrypt_bytes(blob, "wrong")

    def test_bad_magic_raises_corrupt(self, vault):
        with pytest.raises(pv.VaultCorrupt):
            pv.decrypt_bytes(b'NOTAVAULT---' + b'x' * 64, "any")

    def test_truncated_raises_corrupt(self, vault):
        import os
        salt = os.urandom(16)
        blob = pv.encrypt_bytes(b'secret', pv._derive("k", salt), salt)
        with pytest.raises(pv.VaultCorrupt):
            pv.decrypt_bytes(blob[:20], "k")

    def test_tampered_ciphertext_fails_tag(self, vault):
        import os
        salt = os.urandom(16)
        blob = pv.encrypt_bytes(b'secret', pv._derive("k", salt), salt)
        bad = blob[:-1] + bytes([blob[-1] ^ 0xFF])
        with pytest.raises(pv.VaultWrongKey):
            pv.decrypt_bytes(bad, "k")

    def test_magic_is_not_backup_magic(self, vault, tmp_path):
        """A vault file must never be misidentified as an encrypted backup
        (decrypt tool / is_encrypted_backup would mangle it)."""
        from core.backup_crypto import is_encrypted_backup, MAGIC as BAK
        assert pv.MAGIC != BAK
        ok, _ = pv.setup("key")
        assert ok
        assert not is_encrypted_backup(pv.VAULT_PATH)


# ── lifecycle ──

class TestLifecycle:
    def test_setup_creates_and_unlocks(self, vault):
        ok, code = pv.setup("key")
        assert ok and code == ''
        assert pv.vault_exists() and pv.vault_unlocked()
        assert pv.vault_status() == {"exists": True, "unlocked": True}
        assert "vault_changed" in pv.events

    def test_setup_refuses_existing(self, vault):
        assert pv.setup("key")[0]
        ok, code = pv.setup("other")
        assert not ok and code == 'exists'

    def test_setup_refuses_empty_passphrase(self, vault):
        ok, code = pv.setup("")
        assert not ok and code == 'bad_passphrase'
        assert not pv.vault_exists()

    def test_unlock_no_vault(self, vault):
        ok, code = pv.unlock("key")
        assert not ok and code == 'no_vault'

    def test_lock_then_unlock_round_trip(self, vault):
        pv.setup("key")
        assert pv.set_monolith("moonlight", "secret text")[0]
        assert pv.lock()
        assert not pv.vault_unlocked()
        assert pv._key is None and pv._data is None
        ok, code = pv.unlock("key")
        assert ok and code == ''
        assert pv.overlay_monoliths()["moonlight"]["content"] == "secret text"

    def test_wrong_key_refused_file_intact(self, vault):
        pv.setup("right")
        pv.lock()
        ok, code = pv.unlock("wrong")
        assert not ok and code == 'wrong_key'
        assert pv.vault_exists() and not pv.vault_unlocked()
        ok, _ = pv.unlock("right")
        assert ok

    def test_unlock_idempotent_while_unlocked(self, vault):
        pv.setup("key")
        ok, code = pv.unlock("anything-even-wrong")
        assert ok and code == ''

    def test_lock_idempotent(self, vault):
        assert not pv.lock()
        pv.setup("key")
        assert pv.lock()
        assert not pv.lock()

    def test_corrupt_file_quarantined(self, vault, tmp_path):
        pv.VAULT_PATH.write_bytes(b'garbage that is not a vault at all')
        ok, code = pv.unlock("key")
        assert not ok and code == 'corrupt'
        assert not pv.VAULT_PATH.exists()
        bad = list(tmp_path.glob('prompt_vault.enc.bad-*'))
        assert len(bad) == 1
        assert bad[0].read_bytes() == b'garbage that is not a vault at all'


# ── rekey (v1.1 closing step: key change) ──

class TestRekey:
    def test_rekey_while_unlocked_stays_unlocked(self, vault):
        pv.setup("old-key")
        pv.set_monolith("moonlight", "secret text")
        ok, code = pv.rekey("old-key", "new-key")
        assert ok and code == ''
        assert pv.vault_unlocked()   # state preserved
        assert pv.overlay_monoliths()["moonlight"]["content"] == "secret text"
        pv.lock()
        assert pv.unlock("old-key") == (False, 'wrong_key')
        ok, _ = pv.unlock("new-key")
        assert ok
        assert pv.overlay_monoliths()["moonlight"]["content"] == "secret text"

    def test_rekey_while_locked_stays_locked(self, vault):
        pv.setup("old-key")
        pv.set_monolith("moonlight", "secret text")
        pv.lock()
        ok, code = pv.rekey("old-key", "new-key")
        assert ok and code == ''
        assert not pv.vault_unlocked()   # state preserved — no key cached
        assert pv._key is None and pv._data is None
        assert pv.unlock("old-key") == (False, 'wrong_key')
        ok, _ = pv.unlock("new-key")
        assert ok
        assert pv.overlay_monoliths()["moonlight"]["content"] == "secret text"

    def test_unlocked_session_is_not_proof(self, vault):
        """A walk-up at an open screen can't rotate the owner out — the
        CURRENT passphrase is required even while unlocked."""
        pv.setup("old-key")
        ok, code = pv.rekey("guess", "attacker-key")
        assert not ok and code == 'wrong_key'
        assert pv.vault_unlocked()   # untouched
        pv.lock()
        assert pv.unlock("old-key")[0]   # old key still works

    @staticmethod
    def _header_salt():
        import struct
        blob = pv.VAULT_PATH.read_bytes()
        hlen = struct.unpack(">I", blob[12:16])[0]
        return json.loads(blob[16:16 + hlen].decode("utf-8"))["salt"]

    def test_rekey_rotates_salt(self, vault):
        pv.setup("old-key")
        before = self._header_salt()
        assert pv.rekey("old-key", "old-key")[0]   # same passphrase, new salt
        assert self._header_salt() != before

    def test_rekey_input_validation(self, vault):
        pv.setup("old-key")
        assert pv.rekey("old-key", "") == (False, 'bad_passphrase')
        assert pv.rekey("", "new-key") == (False, 'wrong_key')
        assert pv.rekey(None, "new-key") == (False, 'wrong_key')

    def test_rekey_no_vault(self, vault):
        assert pv.rekey("a", "b") == (False, 'no_vault')

    def test_rekey_corrupt_file(self, vault):
        pv.VAULT_PATH.write_bytes(b'garbage that is not a vault at all')
        ok, code = pv.rekey("a", "b")
        assert not ok and code == 'corrupt'
        # No quarantine on the rekey path — unlock owns that flow
        assert pv.VAULT_PATH.exists()

    def test_rekey_save_failure_rolls_back(self, vault, monkeypatch):
        """Unlocked rekey whose disk write fails must keep the OLD key cached
        — disk still holds the old-key blob, so memory must match it."""
        pv.setup("old-key")
        pv.set_monolith("moonlight", "secret text")
        orig_save = pv._save_locked
        # NEVER monkeypatch.undo() here — it shares the vault fixture's
        # instance and would un-redirect VAULT_PATH to the real user file.
        monkeypatch.setattr(pv, '_save_locked', lambda: False)
        ok, code = pv.rekey("old-key", "new-key")
        assert not ok and code == 'save_failed'
        monkeypatch.setattr(pv, '_save_locked', orig_save)
        assert pv.vault_unlocked()
        assert pv.set_monolith("moonlight", "edited")[0]   # saves with OLD key
        pv.lock()
        assert pv.unlock("new-key") == (False, 'wrong_key')
        assert pv.unlock("old-key")[0]
        assert pv.overlay_monoliths()["moonlight"]["content"] == "edited"

    def test_rekey_audit_row_names_only(self, vault, monkeypatch):
        rows = []
        monkeypatch.setattr(pv, '_audit_row', lambda ev: rows.append(ev))
        pv.setup("old-key")
        pv.set_monolith("moonlight", "secret text")
        assert pv.rekey("old-key", "new-key")[0]
        assert {'item': 'vault', 'action': 'rekey'} in rows
        # Passphrases must never appear in any audit payload
        assert 'old-key' not in json.dumps(rows) and 'new-key' not in json.dumps(rows)


# ── normalization at unlock ──

class TestNormalization:
    def _write_raw_vault(self, passphrase, raw):
        import os
        salt = os.urandom(16)
        key = pv._derive(passphrase, salt)
        blob = pv.encrypt_bytes(json.dumps(raw).encode(), key, salt)
        pv.VAULT_PATH.write_bytes(blob)

    def test_junk_dropped_good_kept_privacy_forced(self, vault):
        self._write_raw_vault("key", {
            "monoliths": {"good": {"content": "text", "privacy_required": False},
                          "bare": "plain string form",
                          "bad": {"content": 42}, "_hidden": "x"},
            "components": {"character": {"rose": "Rose.", "bad": 7},
                           "junktype": "not-a-dict"},
            "scenario_presets": {"night": {"character": "rose"},
                                 "bad": "nope"},
        })
        ok, _ = pv.unlock("key")
        assert ok
        monos = pv.overlay_monoliths()
        assert set(monos) == {"good", "bare"}
        # privacy_required forced True by construction — even if stored False
        assert all(m["privacy_required"] is True for m in monos.values())
        comps = pv.overlay_components()
        assert comps == {"character": {"rose": "Rose."}}
        presets = pv.overlay_presets()
        assert set(presets) == {"night"}
        assert presets["night"]["_privacy_required"] is True

    def test_non_dict_payload_starts_empty(self, vault):
        self._write_raw_vault("key", ["not", "a", "dict"])
        ok, _ = pv.unlock("key")
        assert ok
        assert pv.overlay_monoliths() == {}


# ── overlays ──

class TestOverlays:
    def test_locked_overlays_empty(self, vault):
        pv.setup("key")
        pv.set_monolith("moonlight", "text")
        pv.lock()
        assert pv.overlay_monoliths() == {}
        assert pv.overlay_components() == {}
        assert pv.overlay_presets() == {}

    def test_overlays_are_copies(self, vault):
        """Aliasing trap (recon E-N6): mutating a returned overlay must not
        touch vault state."""
        pv.setup("key")
        pv.set_piece("character", "rose", "Rose.")
        view = pv.overlay_components()
        view["character"]["rose"] = "MUTATED"
        assert pv.overlay_components()["character"]["rose"] == "Rose."


# ── mutators ──

class TestMutators:
    def test_locked_refused(self, vault):
        pv.setup("key")
        pv.lock()
        assert pv.set_monolith("m", "x") == (False, 'locked')
        assert pv.set_piece("t", "k", "v") == (False, 'locked')
        assert pv.set_preset("p", {}) == (False, 'locked')

    def test_reserved_names_refused(self, vault):
        pv.setup("key")
        assert pv.set_monolith("default", "x") == (False, 'bad_name')
        assert pv.set_preset("assembled", {}) == (False, 'bad_name')

    def test_bad_shapes_refused(self, vault):
        pv.setup("key")
        assert pv.set_monolith("m", 42) == (False, 'bad_value')
        assert pv.set_piece("t", "_k", "v") == (False, 'bad_name')
        assert pv.set_preset("p", {"x": 42}) == (False, 'bad_value')

    def test_delete_codes(self, vault):
        pv.setup("key")
        assert pv.delete_monolith("ghost") == (False, 'not_found')
        assert pv.delete_piece("t", "ghost") == (False, 'not_found')
        assert pv.delete_preset("ghost") == (False, 'not_found')
        pv.set_piece("character", "rose", "Rose.")
        assert pv.delete_piece("character", "rose") == (True, '')
        assert pv.overlay_components() == {}

    def test_mutations_persist_across_relock(self, vault):
        pv.setup("key")
        pv.set_monolith("moonlight", "v1")
        pv.set_monolith("moonlight", "v2")
        pv.set_preset("night", {"character": "rose"})
        pv.delete_monolith("moonlight")
        pv.lock()
        pv.unlock("key")
        assert pv.overlay_monoliths() == {}
        assert set(pv.overlay_presets()) == {"night"}

    def test_save_failure_surfaces(self, vault, monkeypatch):
        pv.setup("key")
        monkeypatch.setattr(pv, 'encrypt_bytes',
                            lambda *a: (_ for _ in ()).throw(OSError("disk")))
        assert pv.set_monolith("m", "x") == (False, 'save_failed')


# ── idle auto-lock ──

class TestIdleLock:
    def test_timer_is_daemon(self, vault):
        pv.setup("key")
        assert pv._timer is not None and pv._timer.daemon is True

    def test_idle_fires_lock(self, vault):
        """Deterministic: age the activity stamp, invoke the callback."""
        pv.setup("key")
        pv._last_activity = time.monotonic() - 3600
        pv._on_idle()
        assert not pv.vault_unlocked()

    def test_activity_rearms_instead_of_locking(self, vault):
        pv.setup("key")
        pv.touch()
        before = pv._timer
        pv._on_idle()
        assert pv.vault_unlocked()
        assert pv._timer is not None and pv._timer is not before

    def test_callback_noop_when_already_locked(self, vault):
        pv.setup("key")
        pv.lock()
        pv._on_idle()   # must not blow up or re-arm
        assert pv._timer is None

    def test_real_timer_fires(self, vault, monkeypatch):
        """One live-fire proof the Timer wiring works end to end."""
        monkeypatch.setattr(pv, '_idle_seconds', lambda: 0.2)
        pv.setup("key")
        deadline = time.monotonic() + 5
        while pv.vault_unlocked() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not pv.vault_unlocked()

    def test_stop_cancels_timer(self, vault):
        pv.setup("key")
        pv.stop()
        assert pv._timer is None
        assert pv.vault_unlocked()   # teardown cancels the timer, not the key

    def test_rearm_hot_applies_new_timeout(self, vault):
        """Privacy-tab hot-apply (step 8): rearm() re-reads the setting and
        replaces the armed timer. No-op while locked."""
        pv.setup("key")
        before = pv._timer
        assert pv.rearm() is True
        assert pv._timer is not None and pv._timer is not before
        pv.lock()
        assert pv.rearm() is False
        assert pv._timer is None


# ── references index ──

class TestRefsIndex:
    def test_stamp_requires_unlocked_and_membership(self, vault):
        pv.setup("key")
        pv.set_monolith("moonlight", "text")
        assert pv.refs_stamp("moonlight") == (True, '')
        assert pv.refs_stamp("ghost") == (False, 'not_in_vault')
        pv.lock()
        assert pv.refs_stamp("moonlight") == (False, 'locked')

    def test_names_survive_lock_and_reload(self, vault):
        pv.setup("key")
        pv.set_preset("night", {"character": "rose"})
        pv.refs_stamp("night")
        pv.lock()
        assert pv.refs_names() == {"night": "preset"}
        # simulate process restart: force reload from disk
        pv._refs, pv._refs_loaded = {}, False
        assert pv.refs_names() == {"night": "preset"}

    def test_drop_works_while_locked(self, vault):
        pv.setup("key")
        pv.set_monolith("moonlight", "text")
        pv.refs_stamp("moonlight")
        pv.lock()
        assert pv.refs_drop("moonlight")
        assert pv.refs_names() == {}
        assert pv.refs_drop("moonlight")   # idempotent

    def test_index_holds_only_referenced_names(self, vault):
        """Ruling C amendment: the sidecar is never a full inventory."""
        pv.setup("key")
        pv.set_monolith("referenced", "a")
        pv.set_monolith("unreferenced", "b")
        pv.refs_stamp("referenced")
        assert set(pv.refs_names()) == {"referenced"}
        on_disk = json.loads(pv.REFS_PATH.read_text(encoding='utf-8'))
        assert set(on_disk["names"]) == {"referenced"}

    def test_delete_reconciles_index(self, vault):
        pv.setup("key")
        pv.set_monolith("moonlight", "text")
        pv.refs_stamp("moonlight")
        pv.delete_monolith("moonlight")
        assert pv.refs_names() == {}

    def test_reconcile_with_referrer_set(self, vault):
        pv.setup("key")
        pv.set_monolith("a", "x")
        pv.set_monolith("b", "y")
        pv.refs_stamp("a")
        pv.refs_stamp("b")
        assert pv.refs_reconcile(referenced={"a"})
        assert set(pv.refs_names()) == {"a"}

    def test_reconcile_refused_while_locked(self, vault):
        pv.setup("key")
        pv.lock()
        assert pv.refs_reconcile() is False

    def test_unreadable_refs_starts_empty(self, vault):
        pv.REFS_PATH.write_text("{not json", encoding='utf-8')
        assert pv.refs_names() == {}


# ── event hygiene ──

class TestEventHygiene:
    def test_publish_payload_is_name_free(self, monkeypatch):
        """SSE replays recent events to every new tab — vault names must
        never ride the bus (recon finding 13)."""
        import core.event_bus as eb
        seen = []
        monkeypatch.setattr(eb, 'publish', lambda ev, data: seen.append((ev, data)))
        pv._publish("vault_changed")
        assert len(seen) == 1
        assert seen[0][1] == {"name": "", "action": "vault_changed"}


# ── migration guard ──

class TestMigrationGuard:
    def _setup_dir(self, tmp_path, monkeypatch):
        from core import migration
        monkeypatch.setattr(migration, 'USER_PROMPTS_DIR', tmp_path)
        return migration

    def test_refs_index_not_eaten_by_loose_fold(self, tmp_path, monkeypatch):
        """Recon finding 10: the loose-file fold globs *.json — without the
        system_stems entry, vault_refs.json warns forever or gets folded."""
        migration = self._setup_dir(tmp_path, monkeypatch)
        (tmp_path / 'prompt_monoliths.json').write_text('{}', encoding='utf-8')
        refs = json.dumps({"version": 1, "names": {"moonlight": "monolith"}})
        (tmp_path / 'vault_refs.json').write_text(refs, encoding='utf-8')
        migration.migrate_loose_prompt_files()
        assert (tmp_path / 'vault_refs.json').read_text(encoding='utf-8') == refs
        assert not (tmp_path / 'vault_refs.json.imported').exists()
        assert not (tmp_path / 'vault_refs.json.duplicate').exists()

    def test_refs_index_skipped_by_user_prompt_migration(self, tmp_path, monkeypatch):
        migration = self._setup_dir(tmp_path, monkeypatch)
        refs = json.dumps({"version": 1, "names": {}})
        (tmp_path / 'vault_refs.json').write_text(refs, encoding='utf-8')
        migration._migrate_user_prompts()
        assert (tmp_path / 'vault_refs.json').read_text(encoding='utf-8') == refs

    def test_enc_file_invisible_to_migration(self, tmp_path, monkeypatch):
        migration = self._setup_dir(tmp_path, monkeypatch)
        (tmp_path / 'prompt_monoliths.json').write_text('{}', encoding='utf-8')
        (tmp_path / 'prompt_vault.enc').write_bytes(b'\x00binary')
        migration.migrate_loose_prompt_files()
        migration._migrate_user_prompts()
        assert (tmp_path / 'prompt_vault.enc').read_bytes() == b'\x00binary'


# ═══ STEP 2: merge into prompt_manager properties (packs < vault < user) ═══

class TestMergeIntoManager:
    """Vault overlay rides the read properties. Locked = names exist nowhere;
    unlocked = merged under user entries; precedence packs < vault < user."""

    PACK = "vault-test-pack"

    @pytest.fixture
    def merged(self, vault):
        from core import prompt_packs
        from core.prompt_manager import prompt_manager
        pv.setup("key")
        pv.set_monolith("vlt_mono", "Vault monolith text")
        pv.set_piece("emotions", "vlt_piece", "Vault piece text")
        pv.set_preset("vlt_preset", {"character": "vlt"})
        # An OPEN reader (a private turn, the editor): the views are closed
        # unless a lane opens them - the reader rule, 2026-11-26.
        with pv.reading(True):
            yield prompt_manager
        prompt_packs.unregister_plugin(self.PACK)
        prompt_manager._monoliths.pop("vlt_mono", None)
        prompt_manager._components.get("emotions", {}).pop("vlt_piece", None)

    def test_unlocked_names_visible(self, merged):
        assert merged.monoliths["vlt_mono"]["content"] == "Vault monolith text"
        assert merged.monoliths["vlt_mono"]["privacy_required"] is True
        assert merged.components["emotions"]["vlt_piece"] == "Vault piece text"
        assert merged.scenario_presets["vlt_preset"]["_privacy_required"] is True

    def test_closed_reader_sees_the_locked_world(self, merged):
        """The reader rule: unlocked is not enough. A closed reader (any turn
        in a public chat, any background thread) gets no vault name or text."""
        with pv.reading(False):
            assert pv.vault_unlocked()
            assert "vlt_mono" not in merged.monoliths
            assert "vlt_piece" not in merged.components.get("emotions", {})
            assert "vlt_preset" not in merged.scenario_presets
            # the full views are for bookkeeping: they do not depend on the reader
            assert "vlt_mono" in merged.full_monoliths()
            assert "vlt_piece" in merged.full_components()["emotions"]
            assert "vlt_preset" in merged.full_scenario_presets()

    def test_closed_reader_resolves_a_vault_prompt_withheld(self, merged):
        """Name, type and privacy answer honestly (every gate reads them off
        this result); the text and the piece list stay in the vault."""
        from core import prompt_crud
        with pv.reading(False):
            got = prompt_crud.get_prompt("vlt_mono")
            assert got["privacy_required"] is True and got["withheld"] is True
            assert got["type"] == "monolith" and got["content"] == ""
            preset = prompt_crud.get_prompt("vlt_preset")
            assert preset["privacy_required"] is True and preset["components"] == {}
        assert prompt_crud.get_prompt("vlt_mono")["vault"] is True

    def test_default_is_closed(self, vault):
        """No lane said anything: closed."""
        assert pv.reader_ok() is False

    def test_locked_names_absent(self, merged):
        pv.lock()
        assert "vlt_mono" not in merged.monoliths
        assert "vlt_piece" not in merged.components.get("emotions", {})
        assert "vlt_preset" not in merged.scenario_presets

    def test_resolver_sees_vault_only_while_unlocked(self, merged):
        from core import prompt_crud
        got = prompt_crud.get_prompt("vlt_mono")
        assert got["type"] == "monolith"
        assert got["content"] == "Vault monolith text"
        assert got["privacy_required"] is True
        pv.lock()
        assert prompt_crud.get_prompt("vlt_mono") is None

    def test_user_wins_over_vault(self, merged):
        merged._monoliths["vlt_mono"] = {"content": "User version",
                                         "privacy_required": False}
        try:
            assert merged.monoliths["vlt_mono"]["content"] == "User version"
            from core import prompt_crud
            assert prompt_crud.get_prompt("vlt_mono")["content"] == "User version"
        finally:
            del merged._monoliths["vlt_mono"]
        assert merged.monoliths["vlt_mono"]["content"] == "Vault monolith text"

    def test_vault_wins_over_pack(self, merged):
        from core import prompt_packs
        prompt_packs.register_pack(self.PACK,
                                   monoliths={"vlt_mono": "Pack version"})
        assert merged.monoliths["vlt_mono"]["content"] == "Vault monolith text"
        pv.lock()
        # Vault sealed — the pack layer shows through underneath
        assert merged.monoliths["vlt_mono"]["content"] == "Pack version"

    def test_shadow_warning_logged_at_unlock(self, merged, caplog):
        import logging
        pv.lock()
        merged._monoliths["vlt_mono"] = {"content": "User version",
                                         "privacy_required": False}
        try:
            with caplog.at_level(logging.WARNING, logger="core.prompt_vault"):
                pv.unlock("key")
            assert any("vlt_mono" in r.message and "shadowed" in r.message
                       for r in caplog.records)
        finally:
            del merged._monoliths["vlt_mono"]


class TestFastPathKilled:
    """Recon finding 2 + aliasing trap E-N6: with NO overlays at all, the old
    properties returned the LIVE private dicts — a mutation through the view
    silently persisted, and a vault unlock would never merge. Views must be
    fresh copies in every overlay state."""

    def test_properties_never_return_live_dicts(self, vault):
        from core.prompt_manager import prompt_manager
        assert not pv.vault_unlocked()   # vault locked, packs whatever's loaded
        view = prompt_manager.components
        assert view is not prompt_manager._components
        view.setdefault("zz_vault_test_type", {})["zz"] = "mutation"
        assert "zz_vault_test_type" not in prompt_manager._components
        mono_view = prompt_manager.monoliths
        assert mono_view is not prompt_manager._monoliths
        mono_view["zz_vault_test"] = {"content": "x"}
        assert "zz_vault_test" not in prompt_manager._monoliths
        preset_view = prompt_manager.scenario_presets
        assert preset_view is not prompt_manager._scenario_presets

    def test_no_packs_no_vault_still_merges_user(self, vault):
        """The kill must not LOSE user entries in the both-empty case."""
        from core.prompt_manager import prompt_manager
        prompt_manager._monoliths["zz_vault_user_mono"] = {
            "content": "User text", "privacy_required": False}
        try:
            assert prompt_manager.monoliths["zz_vault_user_mono"]["content"] == "User text"
        finally:
            del prompt_manager._monoliths["zz_vault_user_mono"]


class TestDegradedTurn:
    """Locked vault + active preset pinned to a vault name → loud fallback to
    assembled default (the standing H3 machinery, now covering the vault)."""

    def test_get_current_prompt_falls_back_loudly(self, vault, caplog):
        import logging
        from core import prompt_state
        pv.setup("key")
        pv.set_monolith("vlt_active", "Vault text")
        pv.lock()
        old = prompt_state._assembled_state.get("active_preset", "default")
        prompt_state._assembled_state["active_preset"] = "vlt_active"
        try:
            with caplog.at_level(logging.WARNING, logger="core.prompt_state"):
                msg = prompt_state.get_current_prompt()
            assert msg["role"] == "system"
            assert "Vault text" not in msg["content"]
            assert any("vlt_active" in r.message for r in caplog.records)
        finally:
            prompt_state._assembled_state["active_preset"] = old

    def test_heals_on_unlock(self, vault):
        from core import prompt_state
        pv.setup("key")
        pv.set_monolith("vlt_active", "Vault text")
        pv.lock()
        pv.unlock("key")
        old = prompt_state._assembled_state.get("active_preset", "default")
        prompt_state._assembled_state["active_preset"] = "vlt_active"
        try:
            with pv.reading(True):      # the private chat that wears it
                msg = prompt_state.get_current_prompt()
            assert msg["content"] == "Vault text"
            # any other reader: the assembled state, quietly (not a missing name)
            assert "Vault text" not in prompt_state.get_current_prompt()["content"]
        finally:
            prompt_state._assembled_state["active_preset"] = old


class TestVaultWarmth:
    """Turn-time touch wiring: a turn wearing a vault prompt keeps the vault
    warm; a public turn does not (idle-lock is for walking away)."""

    def _run_turn(self, chat_prompt_name):
        from unittest.mock import MagicMock, patch
        import config
        from core.chat.chat import LLMChat
        from core.chat import stream_brain
        obj = LLMChat.__new__(LLMChat)
        obj.session_manager = MagicMock()
        obj.session_manager.get_chat_settings.return_value = {
            'prompt': chat_prompt_name, 'spice_enabled': False}
        token = stream_brain.set_own({'system_prompt': 'Base.', 'tools': None})     # the prompt the turn built
        try:
            with patch.object(config, 'DEFAULT_USERNAME', 'T', create=True), \
                 patch('core.chat.chat.hook_runner') as mock_hooks, \
                 patch('core.chat.stream_brain.get_override', return_value=None):
                mock_hooks.has_handlers.return_value = False
                obj._get_system_prompt()
        finally:
            stream_brain.reset_own(token)

    def test_building_the_system_prompt_never_feeds_the_idle_clock(self, vault):
        """It did, for a chat wearing a vault prompt: but this build runs for
        every turn on every lane, so a heartbeat kept the vault open for good
        (bug hunt 2026-11-26). The clock is fed where a PERSON's turn starts
        (chat_streaming), whatever prompt the chat wears."""
        pv.setup("key")
        pv.set_monolith("vlt_warm", "text")
        pv._last_activity = 0.0
        self._run_turn("vlt_warm")
        assert pv._last_activity == 0.0

    def test_public_turn_does_not_touch(self, vault):
        pv.setup("key")
        pv.set_monolith("vlt_warm", "text")
        pv._last_activity = 0.0
        self._run_turn("zz_not_a_vault_name")
        assert pv._last_activity == 0.0

    def test_locked_vault_turn_does_not_touch(self, vault):
        pv.setup("key")
        pv.set_monolith("vlt_warm", "text")
        pv.lock()
        pv._last_activity = 0.0
        self._run_turn("vlt_warm")
        assert pv._last_activity == 0.0


# ═══ STEP 3: write routing at the funnels ═══

class TestPromptWriteRouting:
    """The one behavioral rule: exists-in-user → regular; exists-in-vault →
    vault; pack-shadow edit → regular; NEW: unlocked → vault, locked →
    regular. origin='vault' refused while locked (stale-editor guard);
    origin='regular' pins the user store (import lanes)."""

    PACK = "vault-routing-test-pack"

    @pytest.fixture
    def routed(self, vault, tmp_path, monkeypatch):
        """Unlocked vault + real singleton with stores redirected to tmp."""
        from core import prompt_packs
        from core.prompt_manager import prompt_manager
        store_dir = tmp_path / "user_prompts"
        store_dir.mkdir()
        monkeypatch.setattr(prompt_manager, "USER_DIR", store_dir)
        pv.setup("key")
        with pv.reading(True):      # the editor / a private turn (the reader rule)
            yield prompt_manager
        prompt_packs.unregister_plugin(self.PACK)
        for n in list(prompt_manager._monoliths):
            if n.startswith("vlt_"):
                del prompt_manager._monoliths[n]
        for n in list(prompt_manager._scenario_presets):
            if n.startswith("vlt_"):
                del prompt_manager._scenario_presets[n]
        for ctype in list(prompt_manager._components):
            for k in list(prompt_manager._components[ctype]):
                if k.startswith("vlt_"):
                    del prompt_manager._components[ctype][k]

    def test_new_monolith_while_unlocked_routes_to_vault(self, routed):
        from core import prompt_crud
        ok, msg = prompt_crud.save_prompt(
            "vlt_new", {"type": "monolith", "content": "secret"})
        assert ok and msg.endswith("(vault)")
        assert pv.vault_has_prompt("vlt_new")
        assert "vlt_new" not in routed._monoliths

    def test_new_monolith_while_locked_routes_regular(self, routed):
        from core import prompt_crud
        pv.lock()
        ok, msg = prompt_crud.save_prompt(
            "vlt_plain", {"type": "monolith", "content": "public"})
        assert ok and "(vault)" not in msg
        assert "vlt_plain" in routed._monoliths
        pv.unlock("key")
        assert not pv.vault_has_prompt("vlt_plain")

    def test_existing_user_prompt_stays_regular_while_unlocked(self, routed):
        from core import prompt_crud
        routed._monoliths["vlt_mine"] = {"content": "v1", "privacy_required": False}
        ok, msg = prompt_crud.save_prompt(
            "vlt_mine", {"type": "monolith", "content": "v2"})
        assert ok and "(vault)" not in msg
        assert routed._monoliths["vlt_mine"]["content"] == "v2"
        assert not pv.vault_has_prompt("vlt_mine")

    def test_existing_vault_prompt_stays_vault(self, routed):
        from core import prompt_crud
        prompt_crud.save_prompt("vlt_v", {"type": "monolith", "content": "v1"})
        ok, msg = prompt_crud.save_prompt(
            "vlt_v", {"type": "monolith", "content": "v2"})
        assert ok and msg.endswith("(vault)")
        assert pv.overlay_monoliths()["vlt_v"]["content"] == "v2"
        assert "vlt_v" not in routed._monoliths

    def test_pack_shadow_edit_stays_regular(self, routed):
        from core import prompt_crud, prompt_packs
        prompt_packs.register_pack(self.PACK, monoliths={"vlt_shipped": "Pack text"})
        ok, msg = prompt_crud.save_prompt(
            "vlt_shipped", {"type": "monolith", "content": "My custom edit"})
        assert ok and "(vault)" not in msg
        assert routed._monoliths["vlt_shipped"]["content"] == "My custom edit"
        assert not pv.vault_has_prompt("vlt_shipped")

    def test_origin_vault_while_locked_refused(self, routed):
        from core import prompt_crud
        pv.lock()
        ok, msg = prompt_crud.save_prompt(
            "vlt_stale", {"type": "monolith", "content": "decrypted text"},
            origin="vault")
        assert not ok and msg == prompt_crud.VAULT_LOCKED_MSG
        assert "vlt_stale" not in routed._monoliths   # nothing splashed to disk

    def test_origin_regular_forces_user_store(self, routed):
        from core import prompt_crud
        ok, msg = prompt_crud.save_prompt(
            "vlt_import", {"type": "monolith", "content": "card content"},
            origin="regular")
        assert ok and "(vault)" not in msg
        assert "vlt_import" in routed._monoliths
        assert not pv.vault_has_prompt("vlt_import")

    def test_reserved_names_blocked_before_routing(self, routed):
        from core import prompt_crud
        ok, msg = prompt_crud.save_prompt(
            "default", {"type": "monolith", "content": "x"})
        assert not ok and "reserved" in msg
        assert not pv.vault_has_prompt("default")

    def test_allow_overwrite_false_counts_vault_entries(self, routed):
        from core import prompt_crud
        prompt_crud.save_prompt("vlt_dup", {"type": "monolith", "content": "a"})
        ok, msg = prompt_crud.save_prompt(
            "vlt_dup", {"type": "monolith", "content": "b"}, allow_overwrite=False)
        assert not ok and "already exists" in msg

    def test_vault_cross_type_refused(self, routed):
        from core import prompt_crud
        prompt_crud.save_prompt("vlt_x", {"type": "assembled",
                                          "components": {"character": "a"}})
        ok, msg = prompt_crud.save_prompt(
            "vlt_x", {"type": "monolith", "content": "b"})
        assert not ok and "other prompt type" in msg

    def test_assembled_routes_to_vault_privacy_forced(self, routed):
        from core import prompt_crud
        ok, msg = prompt_crud.save_prompt(
            "vlt_scene", {"type": "assembled",
                          "components": {"character": "rose"},
                          "privacy_required": False})
        assert ok and msg.endswith("(vault)")
        assert pv.overlay_presets()["vlt_scene"]["_privacy_required"] is True

    def test_delete_vault_prompt(self, routed):
        from core import prompt_crud
        prompt_crud.save_prompt("vlt_gone", {"type": "monolith", "content": "x"})
        assert prompt_crud.delete_prompt("vlt_gone") is True
        assert not pv.vault_has_prompt("vlt_gone")

    def test_delete_user_shadow_reveals_vault(self, routed):
        from core import prompt_crud
        prompt_crud.save_prompt("vlt_pair", {"type": "monolith", "content": "vault v"})
        routed._monoliths["vlt_pair"] = {"content": "user v", "privacy_required": False}
        assert prompt_crud.delete_prompt("vlt_pair") is True
        assert "vlt_pair" not in routed._monoliths
        assert pv.overlay_monoliths()["vlt_pair"]["content"] == "vault v"

    def test_delete_sealed_name_not_found(self, routed):
        from core import prompt_crud
        prompt_crud.save_prompt("vlt_sealed", {"type": "monolith", "content": "x"})
        pv.lock()
        assert prompt_crud.delete_prompt("vlt_sealed") is False
        pv.unlock("key")
        assert pv.vault_has_prompt("vlt_sealed")   # untouched behind the seal


class TestPieceWriteRouting:
    """Same routing rule at piece granularity, through save_component /
    delete_component."""

    @pytest.fixture
    def routed(self, vault, tmp_path, monkeypatch):
        from core.prompt_manager import prompt_manager
        store_dir = tmp_path / "user_prompts"
        store_dir.mkdir()
        monkeypatch.setattr(prompt_manager, "USER_DIR", store_dir)
        pv.setup("key")
        with pv.reading(True):      # the editor / a private turn (the reader rule)
            yield prompt_manager
        for ctype in list(prompt_manager._components):
            for k in list(prompt_manager._components[ctype]):
                if k.startswith("vlt_"):
                    del prompt_manager._components[ctype][k]

    def test_a_closed_writer_writes_as_if_locked(self, routed):
        """The reader rule on the write side: a public turn's new piece goes
        to the plaintext store (it used to go INTO the vault, where that chat
        could never see it again), and it cannot touch what the vault holds."""
        from core import prompt_crud
        assert prompt_crud.save_component("character", "vlt_kept", "Vault text.")[1].endswith("(vault)")
        with pv.reading(False):
            ok, msg = prompt_crud.save_component("character", "vlt_new", "Plain.")
            assert ok and not msg.endswith("(vault)")
            assert "vlt_new" in routed._components["character"]
            assert not pv.vault_has_piece("character", "vlt_new")
            # over a vault key: refused, and no plaintext shadow is left
            ok, msg = prompt_crud.save_component("character", "vlt_kept", "Overwrite.")
            assert not ok and msg == prompt_crud.VAULT_TAKEN_MSG
            assert "vlt_kept" not in routed._components["character"]
            assert prompt_crud.save_component("character", "vlt_x", "v", origin="vault") \
                == (False, prompt_crud.VAULT_LOCKED_MSG)
            assert prompt_crud.delete_component("character", "vlt_kept") == (False, 'not_found')
            # prompts, the same
            assert prompt_crud.save_prompt("vlt_mono_kept", {"type": "monolith", "content": "x"})[0] is True
        assert pv.overlay_components()["character"]["vlt_kept"] == "Vault text."
        assert "vlt_mono_kept" in routed._monoliths, "a closed writer's new prompt is plaintext"
        ok, _ = prompt_crud.save_prompt("vlt_vmono", {"type": "monolith", "content": "secret"})
        assert ok and pv.vault_has_prompt("vlt_vmono")
        with pv.reading(False):
            ok, msg = prompt_crud.save_prompt("vlt_vmono", {"type": "monolith", "content": "over"})
            assert not ok and msg == prompt_crud.VAULT_TAKEN_MSG
            assert prompt_crud.delete_prompt("vlt_vmono") is False
        assert pv.overlay_monoliths()["vlt_vmono"]["content"] == "secret"

    def test_new_piece_routes_to_vault(self, routed):
        from core import prompt_crud
        ok, msg = prompt_crud.save_component("character", "vlt_rose", "Rose.")
        assert ok and msg.endswith("(vault)")
        assert pv.vault_has_piece("character", "vlt_rose")
        assert "vlt_rose" not in routed._components.get("character", {})

    def test_existing_user_piece_stays_regular(self, routed):
        from core import prompt_crud
        routed._components.setdefault("character", {})["vlt_old"] = "v1"
        ok, msg = prompt_crud.save_component("character", "vlt_old", "v2")
        assert ok and "(vault)" not in msg
        assert routed._components["character"]["vlt_old"] == "v2"
        assert not pv.vault_has_piece("character", "vlt_old")

    def test_pack_shadow_piece_stays_regular(self, routed, monkeypatch):
        from core import prompt_crud, prompt_packs
        monkeypatch.setattr(prompt_packs, "piece_source",
                            lambda t, k: "some-plugin" if k == "vlt_shipped" else None)
        ok, msg = prompt_crud.save_component("character", "vlt_shipped", "edit")
        assert ok and "(vault)" not in msg
        assert routed._components["character"]["vlt_shipped"] == "edit"

    def test_origin_vault_while_locked_refused(self, routed):
        from core import prompt_crud
        pv.lock()
        ok, msg = prompt_crud.save_component("character", "vlt_leak",
                                             "decrypted", origin="vault")
        assert not ok and msg == prompt_crud.VAULT_LOCKED_MSG
        assert "vlt_leak" not in routed._components.get("character", {})

    def test_vault_piece_event_is_name_free(self, routed, monkeypatch):
        import core.event_bus as eb
        seen = []
        monkeypatch.setattr(eb, "publish", lambda ev, data: seen.append(data))
        from core import prompt_crud
        prompt_crud.save_component("character", "vlt_quiet", "text")
        assert seen and all("vlt_quiet" not in str(d) for d in seen)

    def test_delete_routes_to_vault(self, routed):
        from core import prompt_crud
        prompt_crud.save_component("character", "vlt_del", "x")
        ok, code = prompt_crud.delete_component("character", "vlt_del")
        assert ok and code == ''
        assert not pv.vault_has_piece("character", "vlt_del")

    def test_delete_sealed_piece_not_found(self, routed):
        from core import prompt_crud
        prompt_crud.save_component("character", "vlt_hidden", "x")
        pv.lock()
        ok, code = prompt_crud.delete_component("character", "vlt_hidden")
        assert not ok and code == 'not_found'

    def test_origin_regular_pins_user_store(self, routed):
        """Client import lane: origin='regular' must beat new-while-unlocked
        routing (same rule as the prompt funnel)."""
        from core import prompt_crud
        ok, msg = prompt_crud.save_component("character", "vlt_imported",
                                             "card text", origin="regular")
        assert ok and "(vault)" not in msg
        assert routed._components["character"]["vlt_imported"] == "card text"
        assert not pv.vault_has_piece("character", "vlt_imported")

    def test_batch_import_never_routes_to_vault(self, routed):
        from core import prompt_crud
        ok, _ = prompt_crud.save_components_batch(
            {"character": {"vlt_card": "imported text"}})
        assert ok
        assert routed._components["character"]["vlt_card"] == "imported text"
        assert not pv.vault_has_piece("character", "vlt_card")


# ═══ STEP 4: vault lifecycle routes ═══

class _Req:
    headers = {}

    def __init__(self, payload):
        self._payload = payload

    async def json(self):
        return self._payload


class TestVaultRoutes:
    """POST setup/unlock/lock. Wrong key MUST be 403 — fetch.js redirects
    any 401 to /login, so a typo would log the user out (finding 5)."""

    @pytest.fixture
    def routes(self, vault, monkeypatch):
        import core.api_fastapi  # noqa: F401  (route modules trip circular imports alone)
        from core.routes import vault as vault_routes
        slept = []

        async def _fake_sleep(s):
            slept.append(s)

        class _VaultRoutesAsyncio:
            """asyncio as the vault routes see it: everything real but sleep.
            This fixture used to replace asyncio.sleep ITSELF. anyio's asyncio
            backend does `from asyncio import sleep` when it is first imported:
            in a process where that first import fell inside one of these
            tests, the backend kept this fake for good, `sleep_forever()`
            returned at once, and every websocket test after it found its
            streams closed (a whole file, in one parallel run in ten). It also
            let every other sleeper in the process write into `slept`."""
            sleep = staticmethod(_fake_sleep)

            def __getattr__(self, name):
                import asyncio
                return getattr(asyncio, name)
        monkeypatch.setattr(vault_routes, "asyncio", _VaultRoutesAsyncio())
        vault_routes.slept = slept
        yield vault_routes
        del vault_routes.slept

    def _run(self, coro):
        import asyncio
        return asyncio.run(coro)

    def test_setup_then_duplicate_409(self, routes):
        from fastapi import HTTPException
        result = self._run(routes.vault_setup(_Req({"key": "hunter2"}), None))
        assert result["vault"] == {"exists": True, "unlocked": True}
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_setup(_Req({"key": "other"}), None))
        assert ei.value.status_code == 409

    def test_setup_empty_key_400(self, routes):
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_setup(_Req({"key": ""}), None))
        assert ei.value.status_code == 400

    def test_wrong_key_is_403_not_401_with_delay(self, routes):
        from fastapi import HTTPException
        self._run(routes.vault_setup(_Req({"key": "right"}), None))
        self._run(routes.vault_lock(None))
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_unlock(_Req({"key": "wrong"}), None))
        assert ei.value.status_code == 403          # NEVER 401
        assert routes.slept == [routes._FAIL_DELAY_S]

    def test_unlock_no_vault_404(self, routes):
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_unlock(_Req({"key": "x"}), None))
        assert ei.value.status_code == 404

    def test_unlock_corrupt_500(self, routes):
        from fastapi import HTTPException
        pv.VAULT_PATH.write_bytes(b"not a vault")
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_unlock(_Req({"key": "x"}), None))
        assert ei.value.status_code == 500

    def test_lock_unlock_round_trip_and_idempotent(self, routes):
        self._run(routes.vault_setup(_Req({"key": "k"}), None))
        r1 = self._run(routes.vault_lock(None))
        assert r1["vault"]["unlocked"] is False
        r2 = self._run(routes.vault_lock(None))       # idempotent
        assert r2["vault"]["unlocked"] is False
        r3 = self._run(routes.vault_unlock(_Req({"key": "k"}), None))
        assert r3["vault"]["unlocked"] is True
        r4 = self._run(routes.vault_unlock(_Req({"key": "anything"}), None))
        assert r4["vault"]["unlocked"] is True        # idempotent while open
        assert routes.slept == []                     # no failures, no delays

    def test_rekey_route_round_trip(self, routes):
        self._run(routes.vault_setup(_Req({"key": "old"}), None))
        r = self._run(routes.vault_rekey(
            _Req({"current": "old", "new": "fresh"}), None))
        assert r["vault"] == {"exists": True, "unlocked": True}   # state preserved
        self._run(routes.vault_lock(None))
        r2 = self._run(routes.vault_rekey(
            _Req({"current": "fresh", "new": "final"}), None))
        assert r2["vault"] == {"exists": True, "unlocked": False}  # still locked
        r3 = self._run(routes.vault_unlock(_Req({"key": "final"}), None))
        assert r3["vault"]["unlocked"] is True
        assert routes.slept == []

    def test_rekey_wrong_current_403_with_delay(self, routes):
        from fastapi import HTTPException
        self._run(routes.vault_setup(_Req({"key": "old"}), None))
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_rekey(
                _Req({"current": "wrong", "new": "fresh"}), None))
        assert ei.value.status_code == 403          # NEVER 401
        assert routes.slept == [routes._FAIL_DELAY_S]

    def test_rekey_no_vault_404_empty_new_400(self, routes):
        from fastapi import HTTPException
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_rekey(_Req({"current": "a", "new": "b"}), None))
        assert ei.value.status_code == 404
        self._run(routes.vault_setup(_Req({"key": "old"}), None))
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_rekey(_Req({"current": "old", "new": ""}), None))
        assert ei.value.status_code == 400

    def test_rekey_managed_mode_403(self, routes, monkeypatch):
        from fastapi import HTTPException
        from core.settings_manager import settings as sm_settings
        self._run(routes.vault_setup(_Req({"key": "k"}), None))
        monkeypatch.setattr(sm_settings, "is_managed", lambda: True)
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_rekey(_Req({"current": "k", "new": "n"}), None))
        assert ei.value.status_code == 403

    def test_managed_mode_gates_setup_and_unlock_not_lock(self, routes, monkeypatch):
        from fastapi import HTTPException
        from core.settings_manager import settings as sm_settings
        self._run(routes.vault_setup(_Req({"key": "k"}), None))
        monkeypatch.setattr(sm_settings, "is_managed", lambda: True)
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_setup(_Req({"key": "k"}), None))
        assert ei.value.status_code == 403
        with pytest.raises(HTTPException) as ei:
            self._run(routes.vault_unlock(_Req({"key": "k"}), None))
        assert ei.value.status_code == 403
        r = self._run(routes.vault_lock(None))        # locking always allowed
        assert r["vault"]["unlocked"] is False


# ═══ STEP 7: leak gates ═══

class TestPersonaPngGates:
    """PNG card export must never carry vault content — neither the prompt
    (privacy_required by construction) nor harvested PIECES (finding 8)."""

    def _export(self, monkeypatch, persona_prompt):
        import asyncio
        import core.api_fastapi  # noqa: F401
        import core.routes.content as content_mod
        from core.personas import persona_manager as pm_obj
        monkeypatch.setattr(pm_obj, "get", lambda n: {
            "name": n, "tagline": "", "settings": {"prompt": persona_prompt}})
        return asyncio.run(content_mod.export_persona_card("tester", None, None))

    def test_vault_prompt_refused(self, vault, monkeypatch):
        from fastapi import HTTPException
        pv.setup("key")
        pv.set_monolith("vlt_card_mono", "secret persona text")
        with pytest.raises(HTTPException) as ei:
            self._export(monkeypatch, "vlt_card_mono")
        assert ei.value.status_code == 403

    def test_vault_piece_in_public_preset_refused(self, vault, monkeypatch):
        """A PUBLIC user preset borrowing a VAULT piece — the prompt-level
        gate passes, the piece harvest must refuse."""
        from fastapi import HTTPException
        from core.prompt_manager import prompt_manager
        pv.setup("key")
        pv.set_piece("character", "vlt_card_piece", "secret piece text")
        prompt_manager._scenario_presets["vlt_pub_preset"] = {
            "character": "vlt_card_piece", "_privacy_required": False}
        try:
            with pytest.raises(HTTPException) as ei:
                self._export(monkeypatch, "vlt_pub_preset")
            assert ei.value.status_code == 403
            assert "vlt_card_piece" in ei.value.detail
        finally:
            del prompt_manager._scenario_presets["vlt_pub_preset"]


class TestVaultAuditRows:
    """Finding 9: vault mutations get names-only ledger rows — content NEVER
    reaches mind.db (it's plaintext)."""

    @pytest.fixture
    def rows(self, vault, monkeypatch):
        import core.audit as audit_mod
        captured = []
        monkeypatch.setattr(audit_mod, "emit", lambda e: captured.append(e))
        return captured

    def test_mutations_emit_names_only(self, vault, rows):
        import json as _json
        pv.setup("key")
        pv.set_monolith("vlt_aud", "TOP SECRET CONTENT ALPHA")
        pv.set_piece("character", "vlt_aud_p", "TOP SECRET CONTENT BRAVO")
        pv.set_preset("vlt_aud_s", {"character": "vlt_aud_p"})
        pv.delete_piece("character", "vlt_aud_p")
        pv.delete_preset("vlt_aud_s")
        pv.delete_monolith("vlt_aud")
        vault_rows = [r for r in rows if r.get("kind") == "vault"]
        assert len(vault_rows) == 6
        assert {(r.get("action"), r.get("item")) for r in vault_rows} == {
            ("saved", "monolith"), ("saved", "piece"), ("saved", "preset"),
            ("deleted", "piece"), ("deleted", "preset"), ("deleted", "monolith")}
        blob = _json.dumps(rows)
        assert "TOP SECRET" not in blob   # names only, never text

    def test_no_content_rows_from_any_kind(self, vault, rows):
        """The diff machinery must stay blind to the vault: no row of ANY
        kind may carry vault text."""
        pv.setup("key")
        pv.set_monolith("vlt_aud2", "CLASSIFIED ZULU")
        import json as _json
        assert "CLASSIFIED ZULU" not in _json.dumps(rows)


# ═══ V1.1: store toggle (move items between vault and regular store) ═══

class TestStoreToggle:
    """Both directions fail-DUPLICATED, never fail-lost: destination is
    written before the source is deleted. OUT clears privacy_required
    (Krem's ruling: vault membership IS the privacy bit)."""

    @pytest.fixture
    def stores(self, vault, tmp_path, monkeypatch):
        from core.prompt_manager import prompt_manager
        store_dir = tmp_path / "user_prompts"
        store_dir.mkdir()
        monkeypatch.setattr(prompt_manager, "USER_DIR", store_dir)
        pv.setup("key")
        yield prompt_manager
        for n in list(prompt_manager._monoliths):
            if n.startswith("vlt_"):
                del prompt_manager._monoliths[n]
        for n in list(prompt_manager._scenario_presets):
            if n.startswith("vlt_"):
                del prompt_manager._scenario_presets[n]
        for ctype in list(prompt_manager._components):
            for k in list(prompt_manager._components[ctype]):
                if k.startswith("vlt_"):
                    del prompt_manager._components[ctype][k]

    def test_prompt_move_in(self, stores, monkeypatch):
        from core import prompt_crud
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced", lambda n: False)
        stores._monoliths["vlt_mv"] = {"content": "move me", "privacy_required": False}
        ok, msg = prompt_crud.move_prompt_to_vault("vlt_mv")
        assert ok and "vault" in msg
        assert "vlt_mv" not in stores._monoliths
        assert pv.overlay_monoliths()["vlt_mv"]["content"] == "move me"
        assert pv.overlay_monoliths()["vlt_mv"]["privacy_required"] is True

    def test_prompt_move_in_stamps_refs_when_referenced(self, stores, monkeypatch):
        from core import prompt_crud
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced", lambda n: True)
        stores._monoliths["vlt_mvref"] = {"content": "x", "privacy_required": False}
        prompt_crud.move_prompt_to_vault("vlt_mvref")
        assert "vlt_mvref" in pv.refs_names()

    def test_prompt_move_out_clears_privacy_and_refs(self, stores):
        from core import prompt_crud
        pv.set_preset("vlt_out", {"character": "rose"})
        pv.refs_stamp("vlt_out")
        ok, msg = prompt_crud.move_prompt_from_vault("vlt_out")
        assert ok
        assert stores._scenario_presets["vlt_out"]["_privacy_required"] is False
        assert not pv.vault_has_prompt("vlt_out")
        assert "vlt_out" not in pv.refs_names()   # delete reconciled the index

    def test_move_out_refused_when_user_copy_exists(self, stores):
        from core import prompt_crud
        pv.set_monolith("vlt_dup", "vault v")
        stores._monoliths["vlt_dup"] = {"content": "user v", "privacy_required": False}
        ok, msg = prompt_crud.move_prompt_from_vault("vlt_dup")
        assert not ok and "shadows" in msg

    def test_moves_refused_while_locked(self, stores):
        from core import prompt_crud
        pv.lock()
        assert prompt_crud.move_prompt_to_vault("x")[1] == prompt_crud.VAULT_LOCKED_MSG
        assert prompt_crud.move_prompt_from_vault("x")[1] == prompt_crud.VAULT_LOCKED_MSG
        assert prompt_crud.move_piece_to_vault("t", "k")[1] == prompt_crud.VAULT_LOCKED_MSG
        assert prompt_crud.move_piece_from_vault("t", "k")[1] == prompt_crud.VAULT_LOCKED_MSG

    def test_piece_round_trip(self, stores):
        from core import prompt_crud
        stores._components.setdefault("character", {})["vlt_pc"] = "piece text"
        ok, _ = prompt_crud.move_piece_to_vault("character", "vlt_pc")
        assert ok
        assert "vlt_pc" not in stores._components.get("character", {})
        assert pv.vault_has_piece("character", "vlt_pc")
        ok, msg = prompt_crud.move_piece_from_vault("character", "vlt_pc")
        assert ok and "plaintext" in msg
        assert stores._components["character"]["vlt_pc"] == "piece text"
        assert not pv.vault_has_piece("character", "vlt_pc")

    def test_move_ledger_is_names_only(self, stores, monkeypatch):
        """The move itself never puts content in the audit ledger — the
        plaintext-side save runs audit=False, the vault side is names-only."""
        import json as _json
        import core.audit as audit_mod
        rows = []
        monkeypatch.setattr(audit_mod, "emit", lambda e: rows.append(e))
        stores._monoliths["vlt_quiet"] = {"content": "SECRET MOVE PAYLOAD",
                                          "privacy_required": False}
        from core import prompt_crud
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced", lambda n: False)
        prompt_crud.move_prompt_to_vault("vlt_quiet")
        prompt_crud.move_prompt_from_vault("vlt_quiet")
        assert "SECRET MOVE PAYLOAD" not in _json.dumps(rows)

    def test_route_mapping(self, stores):
        import asyncio
        from fastapi import HTTPException
        import core.api_fastapi  # noqa: F401
        from core.routes import vault as vault_routes

        class _Req:
            headers = {}
            def __init__(self, p): self._p = p
            async def json(self): return self._p

        stores._monoliths["vlt_rt"] = {"content": "x", "privacy_required": False}
        res = asyncio.run(vault_routes.vault_move(
            _Req({"kind": "prompt", "name": "vlt_rt", "direction": "in"}), None))
        assert res["status"] == "success"
        with pytest.raises(HTTPException) as ei:
            asyncio.run(vault_routes.vault_move(
                _Req({"kind": "prompt", "name": "ghost", "direction": "out"}), None))
        assert ei.value.status_code == 400
        pv.lock()
        with pytest.raises(HTTPException) as ei:
            asyncio.run(vault_routes.vault_move(
                _Req({"kind": "prompt", "name": "vlt_rt", "direction": "out"}), None))
        assert ei.value.status_code == 409


class TestLockedListHint:
    """Her prompt_pieces list says WHY pieces are missing while the vault
    sleeps (AIX: no token-burning hunts for hidden pieces)."""

    def test_hint_appears_only_while_locked(self, vault, monkeypatch):
        from functions import meta
        pv.setup("key")
        # Unlocked: no hint
        out, ok = meta._prompt_pieces({"action": "list"})
        assert ok and "LOCKED" not in out
        pv.lock()
        out, ok = meta._prompt_pieces({"action": "list"})
        assert ok and "LOCKED" in out


# ═══ STEP 6: references-index wiring (ruling C amendment) ═══

class TestVaultRefSync:
    """vault_ref_sync: stamp at reference time (unlocked-only by construction),
    release only when the ground-truth scan says no referrer remains."""

    def test_stamp_on_new_reference(self, vault):
        from core import prompt_crud
        pv.setup("key")
        pv.set_monolith("vlt_ref", "text")
        prompt_crud.vault_ref_sync("vlt_ref", None)
        assert "vlt_ref" in pv.refs_names()

    def test_stamp_noop_for_non_vault_name(self, vault):
        from core import prompt_crud
        pv.setup("key")
        prompt_crud.vault_ref_sync("plain-user-prompt", None)
        assert pv.refs_names() == {}

    def test_release_when_last_referrer_gone(self, vault, monkeypatch):
        from core import prompt_crud
        pv.setup("key")
        pv.set_monolith("vlt_ref", "text")
        prompt_crud.vault_ref_sync("vlt_ref", None)
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced",
                            lambda n: False)
        prompt_crud.vault_ref_sync(None, "vlt_ref")
        assert pv.refs_names() == {}

    def test_release_skipped_while_still_referenced(self, vault, monkeypatch):
        from core import prompt_crud
        pv.setup("key")
        pv.set_monolith("vlt_ref", "text")
        prompt_crud.vault_ref_sync("vlt_ref", None)
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced",
                            lambda n: True)
        prompt_crud.vault_ref_sync(None, "vlt_ref")
        assert "vlt_ref" in pv.refs_names()

    def test_release_works_while_locked(self, vault, monkeypatch):
        """Drop-only while sealed — the one locked-state mutation allowed."""
        from core import prompt_crud
        pv.setup("key")
        pv.set_monolith("vlt_ref", "text")
        prompt_crud.vault_ref_sync("vlt_ref", None)
        pv.lock()
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced",
                            lambda n: False)
        prompt_crud.vault_ref_sync(None, "vlt_ref")
        assert pv.refs_names() == {}

    def test_swap_stamps_new_releases_old(self, vault, monkeypatch):
        from core import prompt_crud
        pv.setup("key")
        pv.set_monolith("vlt_a", "a")
        pv.set_monolith("vlt_b", "b")
        prompt_crud.vault_ref_sync("vlt_a", None)
        monkeypatch.setattr(prompt_crud, "_vault_name_still_referenced",
                            lambda n: False)
        prompt_crud.vault_ref_sync("vlt_b", "vlt_a")
        assert set(pv.refs_names()) == {"vlt_b"}

    def test_scan_fail_safe_without_system(self, vault, monkeypatch):
        """Unreadable referrer source → treated as still-referenced (a stale
        index name is a smaller sin than dropping a live reference)."""
        from core import prompt_crud
        import core.api_fastapi as af
        monkeypatch.setattr(af, "get_system",
                            lambda: (_ for _ in ()).throw(RuntimeError("no system")))
        assert prompt_crud._vault_name_still_referenced("anything") is True


class TestReferrerHooks:
    """The three referrer classes call vault_ref_sync on their write paths."""

    def test_scheduler_task_lifecycle_syncs(self, vault, monkeypatch):
        import threading
        from core import prompt_crud
        from core.continuity.scheduler import ContinuityScheduler
        calls = []
        monkeypatch.setattr(prompt_crud, "vault_ref_sync",
                            lambda n, o: calls.append((n, o)))
        s = ContinuityScheduler.__new__(ContinuityScheduler)
        s._lock = threading.RLock()
        s._tasks = {}
        s._task_pending = {}
        s._task_running = {}
        s._task_last_matched = {}
        s._task_progress = {}
        s._save_tasks = lambda: None
        t = s.create_task({"prompt": "vlt_task"})
        assert ("vlt_task", None) in calls
        s.update_task(t["id"], {"prompt": "vlt_other"})
        assert ("vlt_other", "vlt_task") in calls
        s.delete_task(t["id"])
        assert (None, "vlt_other") in calls

    def test_persona_lifecycle_syncs(self, vault, monkeypatch):
        import threading
        from core import prompt_crud
        from core.personas.persona_manager import PersonaManager
        calls = []
        monkeypatch.setattr(prompt_crud, "vault_ref_sync",
                            lambda n, o: calls.append((n, o)))
        pm = PersonaManager.__new__(PersonaManager)
        pm._lock = threading.Lock()
        pm._personas = {}
        pm._save_to_user = lambda: True
        assert pm.create("vlt-tester", {"settings": {"prompt": "vlt_p"}})
        assert ("vlt_p", None) in calls
        assert pm.update("vlt-tester", {"settings": {"prompt": "vlt_other"}})
        assert ("vlt_other", "vlt_p") in calls
        assert pm.delete("vlt-tester")
        assert (None, "vlt_other") in calls


class TestRouteStatusMapping:
    """The web route maps VAULT_LOCKED_MSG → 409 (not the generic 500/400)."""

    def test_component_put_locked_vault_is_409(self, vault, monkeypatch):
        import asyncio
        from fastapi import HTTPException
        import core.api_fastapi  # noqa: F401  (route modules trip circular imports alone)
        from core.routes.content import save_prompt_component

        class _Req:
            headers = {}
            async def json(self):
                return {"value": "decrypted text", "origin": "vault"}

        pv.setup("key")
        pv.lock()
        with pytest.raises(HTTPException) as ei:
            asyncio.run(save_prompt_component("character", "vlt_stale", _Req(), None))
        assert ei.value.status_code == 409


class TestChatDataKey:
    """Phase 2 (vaulted chats): the chat DATA key lives INSIDE the vault
    frame — created once, survives rekey (the frame re-wrap carries it),
    dies at lock, returns at unlock. Rows encrypted under it never
    re-encrypt on a passphrase change."""

    def _quiet(self, vault, monkeypatch):
        monkeypatch.setattr(vault, '_handoff_active_chat', lambda: None)
        monkeypatch.setattr(vault, '_migrate_unvaulted_private_chats', lambda: None)

    def test_created_once_persists_and_dies_at_lock(self, vault, monkeypatch):
        self._quiet(vault, monkeypatch)
        assert vault.chat_data_key() is None          # no vault yet
        vault.setup('pw')
        k1 = vault.chat_data_key()
        assert isinstance(k1, bytes) and len(k1) == 32
        assert vault.chat_data_key() == k1            # stable, never re-rolled
        vault.lock()
        assert vault.chat_data_key() is None
        vault.unlock('pw')
        assert vault.chat_data_key() == k1            # persisted in the frame

    def test_rekey_keeps_dek_and_old_ciphertexts(self, vault, monkeypatch):
        self._quiet(vault, monkeypatch)
        vault.setup('old-pw')
        blob = vault.encrypt_chat_blob(b'row bytes')
        ok, code = vault.rekey('old-pw', 'new-pw')
        assert ok, code
        assert vault.decrypt_chat_blob(blob) == b'row bytes'
        vault.lock()
        ok, code = vault.unlock('new-pw')
        assert ok, code
        assert vault.decrypt_chat_blob(blob) == b'row bytes'
