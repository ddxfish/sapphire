"""Two vaults in one process: each person will have their own.

The vault's key, its decrypted contents, its idle clock and its refs index
were the MODULE's. That is the same thing while there is one vault file. With
two, unlocking one opened "the vault" for both: the second file was read with
the first one's key and showed the first one's prompts.

Each test points the vault at file A, then at file B, the way two people's
vaults will sit side by side. Written before the state moved onto a Vault
object (v3 rung 3, step 3F) and seen to fail then.
"""
import pytest

from core import prompt_vault as pv


@pytest.fixture
def two(tmp_path, monkeypatch):
    monkeypatch.setattr(pv, '_N', 2 ** 10)                    # scrypt, light
    monkeypatch.setattr(pv, '_publish', lambda action: None)
    monkeypatch.setattr(pv, '_handoff_active', lambda gone: None)
    monkeypatch.setattr(pv, '_audit_row', lambda event: None)
    monkeypatch.setattr(pv, '_fire_plugin_hook', lambda name: None)
    monkeypatch.setattr(pv, '_idle_seconds', lambda: 3600.0)

    def use(name):
        folder = tmp_path / name
        folder.mkdir(exist_ok=True)
        monkeypatch.setattr(pv, 'VAULT_PATH', folder / 'prompt_vault.enc')
        monkeypatch.setattr(pv, 'REFS_PATH', folder / 'vault_refs.json')
    yield use
    for name in ('a', 'b'):
        if (tmp_path / name).exists():
            use(name)
            pv.stop()
            pv.lock(reason="test over")


def test_unlocking_one_vault_does_not_open_the_other(two):
    use = two
    use('a')
    assert pv.setup("alpha passphrase")[0] and pv.vault_unlocked()
    assert pv.set_monolith('a-secret', "Alice's private prompt")[0]
    use('b')
    assert not pv.vault_exists()
    assert not pv.vault_unlocked(), "B reads as open because A's key is in memory"
    assert pv.overlay_monoliths() == {}, "B shows A's prompts"
    assert pv.setup("bravo passphrase")[0]
    assert pv.set_monolith('b-secret', "Bob's private prompt")[0]
    assert set(pv.overlay_monoliths()) == {'b-secret'}
    use('a')
    assert pv.vault_unlocked() and set(pv.overlay_monoliths()) == {'a-secret'}


def test_locking_one_vault_leaves_the_other_open(two):
    use = two
    use('a')
    assert pv.setup("alpha passphrase")[0]
    use('b')
    assert pv.setup("bravo passphrase")[0]
    assert pv.lock(reason="bob walks away")
    assert not pv.vault_unlocked()
    use('a')
    assert pv.vault_unlocked(), "locking B dropped A's key"
    use('b')
    assert pv.unlock("alpha passphrase") == (False, 'wrong_key'), "B opened with A's passphrase"
    assert pv.unlock("bravo passphrase")[0]


def test_each_vault_has_its_own_chat_key_and_cannot_read_the_others_rows(two):
    use = two
    use('a')
    assert pv.setup("alpha passphrase")[0]
    sealed_by_a = pv.encrypt_chat_blob(b"alice's chat row")
    use('b')
    assert pv.setup("bravo passphrase")[0]
    assert pv.decrypt_chat_blob(pv.encrypt_chat_blob(b"bob's chat row")) == b"bob's chat row"
    assert pv.decrypt_chat_blob(sealed_by_a) is None       # B's key must not open A's row (a failed read answers None)
    use('a')
    assert pv.decrypt_chat_blob(sealed_by_a) == b"alice's chat row"


def test_each_vault_moves_its_own_epoch(two):
    use = two
    use('a')
    assert pv.setup("alpha passphrase")[0]
    a0 = pv.epoch()
    use('b')
    assert pv.setup("bravo passphrase")[0]
    pv.lock(reason="b")
    use('a')
    assert pv.epoch() == a0, "B's lock moved A's epoch: A's caches for this open stretch are thrown away for nothing"


def test_an_idle_clock_seals_the_vault_it_was_started_for(two, monkeypatch):
    """The idle timer runs on its own thread, long after whoever armed it has
    moved on. It has to seal ITS vault, not whichever one is current then."""
    use = two
    use('a')
    assert pv.setup("alpha passphrase")[0]
    use('b')
    assert pv.setup("bravo passphrase")[0]
    use('a')
    monkeypatch.setattr(pv, '_idle_seconds', lambda: 0.0)
    assert pv.rearm()                           # A's clock, armed again with the new setting: due at once
    use('b')                                    # ...and the process moves on to B
    import time
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        use('a')
        if not pv.vault_unlocked():
            break
        use('b')
        time.sleep(0.05)
    use('a')
    assert not pv.vault_unlocked(), "A's idle clock never sealed A"
    use('b')
    assert pv.vault_unlocked(), "A's idle clock sealed B"
