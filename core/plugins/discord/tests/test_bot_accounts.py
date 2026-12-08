"""Bot accounts over core's credentials manager, and the one-time import from an old SQLite file."""
import pytest

from plugins.discord.accounts import DiscordAccounts

from plugins.discord.tests._fakes import FakeCreds, old_account_db


def _accounts(tmp_path, creds=None):
    return DiscordAccounts(store=creds or FakeCreds(), legacy_dir=tmp_path)


def test_round_trip_and_identity_note(tmp_path):
    accounts = _accounts(tmp_path)
    assert accounts.list_accounts() == [] and accounts.get_account('sapphire') is None
    accounts.upsert_account('sapphire', token='tok-1')
    assert accounts.get_token('sapphire') == 'tok-1'
    assert 'token' not in accounts.get_account('sapphire')
    accounts.update_connection_state('sapphire', 'connected', bot_name='Sapph', bot_id='42')
    accounts.update_connection_state('sapphire', 'error', last_error='boom')     # live state is memory-only
    row = accounts.list_accounts()[0]
    assert row['bot_name'] == 'Sapph' and row['bot_id'] == '42' and 'last_error' not in row
    assert accounts.delete_account('sapphire') is True and accounts.delete_account('sapphire') is False


def test_import_moves_the_accounts_out_of_the_old_file_and_renames_it(tmp_path):
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3')
    old_account_db(tmp_path / 'discord_cognitive' / 'discord.sqlite3', rows=(('leona', 'tok-2', '', '', 3.0),))
    accounts = _accounts(tmp_path)
    summary = accounts.import_legacy()
    assert sorted(summary.values()) == [1, 1]
    assert accounts.get_token('sapphire') == 'tok-1' and accounts.get_token('leona') == 'tok-2'
    assert accounts.get_account('sapphire')['bot_name'] == 'Sapph'
    assert accounts.get_account('sapphire')['created_at'] == 5.0                   # creation time carried over
    assert not (tmp_path / 'discord' / 'discord.sqlite3').exists()
    assert (tmp_path / 'discord' / 'discord.sqlite3.imported').exists()
    assert (tmp_path / 'discord_cognitive' / 'discord.sqlite3.imported').exists()
    assert accounts.import_legacy() == {}                                          # second boot: nothing to do


def test_import_never_overwrites_an_account_already_in_the_manager(tmp_path):
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3', rows=(('sapphire', 'old-token', '', '', 1.0),))
    accounts = _accounts(tmp_path)
    accounts.upsert_account('sapphire', token='new-token')
    assert accounts.import_legacy() == {str(tmp_path / 'discord' / 'discord.sqlite3'): 0}
    assert accounts.get_token('sapphire') == 'new-token'


def test_an_unreadable_old_file_refuses_the_boot(tmp_path):
    path = tmp_path / 'discord' / 'discord.sqlite3'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'this is not a database' * 100)
    with pytest.raises(RuntimeError, match='cannot be read'):
        _accounts(tmp_path).import_legacy()
    assert path.exists()                                                           # left in place for the operator


def test_a_file_without_an_accounts_table_is_just_moved_aside(tmp_path):
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3', with_accounts=False)
    accounts = _accounts(tmp_path)
    assert accounts.import_legacy() == {str(tmp_path / 'discord' / 'discord.sqlite3'): 0}
    assert (tmp_path / 'discord' / 'discord.sqlite3.imported').exists()


# ── the old file kept aside holds no token the credentials manager has (v3 rung 4-9g) ──

def _file_bytes(tmp_path):
    return b''.join(p.read_bytes() for p in sorted(tmp_path.rglob('discord.sqlite3*')))


def test_the_old_file_kept_aside_holds_no_token_after_the_import(tmp_path):
    """It is in user/, so in every backup, and it was kept with every bot's
    token in plain text. The file and the rest of what is in it stay."""
    import sqlite3
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3',
                   rows=(('sapphire', 'tok-one-not-real', 'Sapph', '42', 5.0), ('leona', 'tok-two-not-real', '', '', 3.0)))
    accounts = _accounts(tmp_path)
    accounts.import_legacy()
    aside = tmp_path / 'discord' / 'discord.sqlite3.imported'
    assert accounts.get_token('sapphire') == 'tok-one-not-real' and accounts.get_token('leona') == 'tok-two-not-real'
    assert b'not-real' not in _file_bytes(tmp_path), "a token is still in the old file's bytes (a free page counts)"
    conn = sqlite3.connect(aside)
    try:
        assert conn.execute('SELECT name, token, bot_name, bot_id, created_at FROM accounts ORDER BY name').fetchall() == \
            [('leona', '', '', '', 3.0), ('sapphire', '', 'Sapph', '42', 5.0)]
        assert conn.execute('SELECT COUNT(*) FROM schema_version').fetchone() == (0,)
    finally:
        conn.close()
    assert accounts.scrub_imported() == 0, "nothing left to blank"


def test_a_file_put_aside_by_an_older_version_is_cleaned_at_the_next_start(tmp_path):
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3.imported', rows=(('sapphire', 'tok-one-not-real', 'Sapph', '42', 5.0),))
    accounts = _accounts(tmp_path)
    accounts.upsert_account('sapphire', token='tok-one-not-real')        # imported back then
    assert b'tok-one-not-real' in _file_bytes(tmp_path)
    assert accounts.import_legacy() == {}                                 # nothing to import; the start still cleans
    assert b'not-real' not in _file_bytes(tmp_path)


def test_a_token_the_credentials_manager_does_not_hold_is_left_in_the_old_file(tmp_path):
    """Changed since, removed since, or never imported: that row is the only
    copy of it."""
    import sqlite3
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3.imported',
                   rows=(('changed', 'old-token-not-real', '', '', 1.0), ('gone', 'gone-token-not-real', '', '', 2.0),
                         ('same', 'same-token-not-real', '', '', 3.0)))
    accounts = _accounts(tmp_path)
    accounts.upsert_account('changed', token='new-token-not-real')
    accounts.upsert_account('same', token='same-token-not-real')
    assert accounts.scrub_imported() == 1
    conn = sqlite3.connect(tmp_path / 'discord' / 'discord.sqlite3.imported')
    try:
        assert dict(conn.execute('SELECT name, token FROM accounts').fetchall()) == \
            {'changed': 'old-token-not-real', 'gone': 'gone-token-not-real', 'same': ''}
    finally:
        conn.close()


def test_an_old_file_that_cannot_be_opened_is_left_alone(tmp_path):
    path = tmp_path / 'discord' / 'discord.sqlite3.imported'
    path.parent.mkdir(parents=True)
    path.write_bytes(b'this is not a database' * 100)
    before = path.read_bytes()
    assert _accounts(tmp_path).scrub_imported() == 0 and path.read_bytes() == before


def test_a_token_only_the_stores_memory_holds_is_never_blanked(tmp_path):
    """A save that failed leaves the token in the store's memory. Asked "do
    you hold it?", memory says yes; the old file's row is then the only copy
    on any disk (scout hunt 2026-12-08). The store's FILE is what is asked."""
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3.imported', rows=(('sapphire', 'tok-one-not-real', 'Sapph', '42', 5.0),))
    creds = FakeCreds()
    creds.only_in_memory = {'sapphire'}
    accounts = _accounts(tmp_path, creds)
    accounts.upsert_account('sapphire', token='tok-one-not-real')
    assert accounts.get_token('sapphire') == 'tok-one-not-real'
    for _ in range(2):
        assert accounts.import_legacy() == {} and accounts.scrub_imported() == 0
        assert b'tok-one-not-real' in _file_bytes(tmp_path)
    creds.only_in_memory = set()                                          # it reached the disk
    assert accounts.scrub_imported() == 1 and b'not-real' not in _file_bytes(tmp_path)


def test_a_store_that_cannot_say_what_is_on_disk_blanks_nothing(tmp_path):
    old_account_db(tmp_path / 'discord' / 'discord.sqlite3.imported', rows=(('sapphire', 'tok-one-not-real', '', '', 5.0),))

    class NoDiskDoor(FakeCreds):
        on_disk = None
    accounts = _accounts(tmp_path, NoDiskDoor())
    accounts.upsert_account('sapphire', token='tok-one-not-real')
    assert accounts.scrub_imported() == 0 and b'tok-one-not-real' in _file_bytes(tmp_path)

    class Raises(FakeCreds):
        def on_disk(self, *a):
            raise OSError('gone')
    accounts = _accounts(tmp_path, Raises())
    accounts.upsert_account('sapphire', token='tok-one-not-real')
    assert accounts.scrub_imported() == 0 and b'tok-one-not-real' in _file_bytes(tmp_path)
