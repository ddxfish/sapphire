# core/plugin_settings.py - A plugin's secrets are not kept in user/ (v3 rung 4-9f).
#
# A plugin's settings live in one JSON file per plugin under user/, and so does
# its state. user/ is what every backup carries. An API key typed into a
# plugin's settings page, a bot's token in its state, sat there in plain text,
# in every archive ever made.
#
# SETTINGS. A setting the plugin's manifest marks as a secret (type
# `password`, widget `password`, or `secret: true`) is kept in the credential
# store, scrambled, outside user/ and outside backups. Nothing changes for the
# plugin: plugin_loader.get_plugin_settings() still answers the key, and the
# page still shows "Set". A plugin never asks for it any other way.
#
#   read   with_secrets(): the file's values, plus the stored secrets
#   save   take_secrets(): a secret in a save goes to the store, never the file
#   boot   move_plaintext(): a secret still in the file is moved, once
#
# STATE. A plugin that keeps accounts in its state ({account: {...}}) names the
# secret fields in its manifest:
#
#     "capabilities": {"state_secrets": [{"table": "accounts", "field": "bot_token"}]}
#
# and keeps them with keep_account_secret() / reads them with account_secret().
# They live in the store's `plugin_accounts[plugin][account].secrets`. The
# manifest line is what lets core move one that is still in the state file,
# for every plugin it finds, switched on or not: move_state_plaintext().
#
# Whose: a plugin's settings and state are the house's until accounts get
# owners (rung 6), so its secrets are in the first person's credentials file
# (`credentials`), which is the house's too.
import json
import logging
import os
import secrets as _random
import threading

from core.fs_utils import replace_with_retry

logger = logging.getLogger(__name__)

_locks = {}                     # plugin name -> the lock of its settings file's read-change-write
_locks_guard = threading.Lock()


def lock(name: str) -> threading.Lock:
    """The lock every read-change-write of one plugin's settings file holds."""
    with _locks_guard:
        held = _locks.get(name)
        if held is None:
            held = _locks[name] = threading.Lock()
        return held


class SecretNotStored(Exception):
    """A secret setting could not be put in the credential store. The words
    are for the person; nothing was written anywhere."""


def _store():
    import core.credentials_manager as cm
    return cm.credentials


def secret_keys(schema) -> list:
    """The keys of a manifest's `capabilities.settings` that are secrets: the
    same fields the settings page draws as a password box."""
    return [f['key'] for f in (schema or [])
            if isinstance(f, dict) and isinstance(f.get('key'), str)
            and (f.get('type') == 'password' or f.get('widget') == 'password' or f.get('secret') is True)]


def _filled(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def with_secrets(name: str, schema, values: dict, stored: dict) -> dict:
    """`values` (what the plugin is about to be answered: the file over the
    manifest's defaults) with the plugin's stored secrets filled in.

    Whatever the store holds for the plugin is answered, whether or not
    today's manifest still marks that key a secret: an update or a revert
    that changes a field's type must not leave the plugin without its key.

    A secret still in the FILE (`stored`: the file's own values, no defaults)
    wins: it is what the install was using, and it stays the answer until the
    move has taken it or a save replaces it. A manifest DEFAULT never wins
    over a stored secret."""
    try:
        held = _store().get_plugin_secrets(name)
    except Exception as e:
        logger.error(f"[PLUGINS] the stored secrets of '{name}' could not be read: {e}")
        return values
    for key, value in held.items():
        if not _filled((stored or {}).get(key)):
            values[key] = value
    return values


def _secret_keys_of(name: str, schema) -> list:
    """The manifest's secret settings, and any key the store already holds
    for the plugin (it was a secret when it was stored)."""
    keys = secret_keys(schema)
    try:
        keys += [k for k in _store().get_plugin_secrets(name) if k not in keys]
    except Exception:
        pass
    return keys


def take_secrets(name: str, schema, patch: dict) -> list:
    """A save: every secret setting in `patch` goes to the credential store
    ('' removes it there), all of them in one write of the store or none.
    The keys taken, for the caller to keep out of the file. Raises
    SecretNotStored with nothing changed: when the store refuses, and when a
    secret's value is not text (stored as it came, it would sit in the file,
    and the stored secret would be handed back in its place)."""
    if not isinstance(patch, dict):
        return []
    mine = {k: patch[k] for k in _secret_keys_of(name, schema) if k in patch}
    if not mine:
        return []
    for key, value in mine.items():
        if not isinstance(value, str):
            raise SecretNotStored(f"The {key} of {name} has to be text. Nothing was changed.")
    store = _store()
    if not store.set_plugin_secrets(name, {k: (v if v.strip() else '') for k, v in mine.items()}):
        raise SecretNotStored(store.corrupt_error
                              or f"The {', '.join(sorted(mine))} of {name} could not be saved to the encrypted store. "
                                 "Nothing was changed.")
    return list(mine)


def forget(name: str) -> bool:
    """The plugin's settings were reset, or it was uninstalled: its stored
    secrets go with them."""
    try:
        return _store().forget_plugin_secrets(name)
    except Exception as e:
        logger.error(f"[PLUGINS] the stored secrets of '{name}' could not be removed: {e}")
        return False


def move_plaintext(name: str, schema, path) -> dict:
    """A secret setting that still sits in the plugin's settings file is put
    in the credential store and taken out of the file. Run at every boot and
    every load of the plugin; with nothing to move it reads one file.

    For each one: store it, READ IT BACK FROM THE STORE'S FILE and compare for
    equality, and only then is it taken out of the settings file. (Equality,
    not "something came back": a value that will not unscramble reads as
    nothing, and the plain copy is the only other one.) Stopped between the
    two steps, both copies exist and the next run finds the store holding an
    equal value: it finishes. A store that already holds a DIFFERENT value
    (another Sapphire under this OS user saved its own) is not written over
    and the plain copy is not removed: this install goes on using its own.

    Returns {'moved': [keys], 'kept': {key: why}}."""
    report = {'moved': [], 'kept': {}}
    keys = secret_keys(schema)
    if not keys:
        return report
    with lock(name):
        try:
            existing = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return report
        except Exception:
            return report                       # an unreadable settings file is said elsewhere and left alone
        if not isinstance(existing, dict):
            return report
        found = {k: existing[k] for k in keys if _filled(existing.get(k))}
        if not found:
            return report
        store = _store()
        for key, value in found.items():
            try:
                held = store.get_plugin_secret(name, key)
            except Exception:
                report['kept'][key] = 'the store holds one it cannot read'
                continue
            if held is None:
                if not store.set_plugin_secret(name, key, value):
                    report['kept'][key] = 'the store could not be written'
                    continue
            elif held != value:
                report['kept'][key] = 'the store holds a different one'
                continue
            try:
                on_disk = store.plugin_secret_on_disk(name, key)
            except Exception as e:
                on_disk = None
                logger.error(f"[PLUGINS] {name}.{key}: the store could not be read back ({type(e).__name__})")
            if on_disk != value:
                report['kept'][key] = 'it did not read back from the store'
                continue
            report['moved'].append(key)
        if report['moved']:
            left = {k: v for k, v in existing.items() if k not in report['moved']}
            try:
                _write(path, left)
            except Exception as e:
                logger.error(f"[PLUGINS] the settings file of '{name}' could not be rewritten ({e}): "
                             f"its secrets are in the store AND still in the file; the next start finishes it")
                for key in report['moved']:
                    report['kept'][key] = 'the settings file could not be rewritten'
                report['moved'] = []
    for key in report['moved']:
        logger.info(f"[PLUGINS] {name}.{key} moved from the settings file to the encrypted store")
    for key, why in report['kept'].items():
        logger.warning(f"[PLUGINS] {name}.{key} stays in the settings file in plain text: {why}")
    return report


def _write(path, data: dict):
    """The settings file, whole, through a temp name of this write's own."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.tmp.{os.getpid()}.{_random.token_hex(3)}')
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
        replace_with_retry(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass


# ── the secret fields of a plugin's state ──

def state_secrets(spec) -> list:
    """[(table, field)] from a manifest's `capabilities.state_secrets`."""
    return [(i['table'], i['field']) for i in (spec or [])
            if isinstance(i, dict) and _filled(i.get('table')) and _filled(i.get('field'))]


def account_secret(plugin: str, account: str, field: str, row: dict = None) -> str:
    """One account's secret, for the plugin's own code. `row`: the account as
    the plugin's state holds it; a filled value still there wins (it has not
    been moved yet, or could not be). '' when there is none, or when the
    stored one cannot be read on this machine (said by the store)."""
    if isinstance(row, dict) and _filled(row.get(field)):
        return row[field]
    try:
        return (_store().get_plugin_account(plugin, account).get('secrets') or {}).get(field, '') or ''
    except Exception as e:
        logger.error(f"[PLUGINS] the {field} of {plugin}/{account} could not be read: {type(e).__name__}")
        return ''


def keep_account_secret(plugin: str, account: str, field: str, value: str) -> bool:
    """Store one account's secret ('' removes it). True when it is on disk:
    on False the plugin must not fall back to its state file."""
    if not isinstance(value, str):
        return False
    store = _store()
    if not store.set_plugin_account(plugin, account, secrets={field: value}):
        return False
    try:
        return store.plugin_account_secret_on_disk(plugin, account, field) == (value or None)
    except Exception:
        return False


def drop_account(plugin: str, account: str) -> bool:
    """The account was removed: its stored secrets go with it. True when
    none is left."""
    try:
        store = _store()
        if not store.get_plugin_account(plugin, account):
            return True
        return bool(store.delete_plugin_account(plugin, account))
    except Exception as e:
        logger.error(f"[PLUGINS] the stored secrets of {plugin}/{account} could not be removed: {e}")
        return False


def forget_accounts(name: str) -> bool:
    """The plugin's data was purged (or it was uninstalled): the secrets of
    every account it had go too. True when none is left."""
    try:
        return _store().forget_plugin_accounts(name)
    except Exception as e:
        logger.error(f"[PLUGINS] the stored account secrets of '{name}' could not be removed: {e}")
        return False


def move_state_plaintext(name: str, spec, state) -> dict:
    """A secret field that still sits in the plugin's state file is put in the
    credential store and taken out of the state. `state`: the plugin's own
    PluginState (the loader's cached one: a rewrite behind its back would be
    written over by its next save). The rule is move_plaintext()'s: store,
    read back from the store's file, compare for equality, and only then is
    the field removed; a store that holds a different value, or one it cannot
    read, or that refuses the account's name, is left alone and the plain
    copy stays.

    Returns {'moved': ['account.field'], 'kept': {'account.field': why}}."""
    report = {'moved': [], 'kept': {}}
    store = _store()
    for table_key, field in state_secrets(spec):
        table = state.get(table_key)
        if not isinstance(table, dict):
            continue
        done = {}                                   # account -> the value that is now in the store
        for account, row in table.items():
            if not isinstance(row, dict) or not _filled(row.get(field)):
                continue
            value, label = row[field], f"{account}.{field}"
            if not store.plugin_account_name_ok(name, account):
                # for good, until the account is added again under a plain name
                report['kept'][label] = "the account's name is not one the encrypted store takes"
                continue
            try:
                held = store.get_plugin_account_secret(name, account, field)
            except Exception:
                report['kept'][label] = 'the store holds one it cannot read'
                continue
            if held is None:
                if not store.set_plugin_account(name, account, secrets={field: value}):
                    report['kept'][label] = 'the store could not be written'
                    continue
            elif held != value:
                report['kept'][label] = 'the store holds a different one'
                continue
            try:
                on_disk = store.plugin_account_secret_on_disk(name, account, field)
            except Exception as e:
                on_disk = None
                logger.error(f"[PLUGINS] {name}/{label}: the store could not be read back ({type(e).__name__})")
            if on_disk != value:
                report['kept'][label] = 'it did not read back from the store'
                continue
            done[account] = value
        if not done:
            continue

        def without(accounts, done=done, field=field):
            accounts = dict(accounts or {})
            for account, value in done.items():
                row = accounts.get(account)
                if isinstance(row, dict) and row.get(field) == value:       # unchanged since it was read
                    accounts[account] = {k: v for k, v in row.items() if k != field}
            return accounts
        try:
            state.update_with_lock(table_key, without, default={})
            report['moved'] += [f"{account}.{field}" for account in done]
        except Exception as e:
            logger.error(f"[PLUGINS] the state of '{name}' could not be rewritten ({e}): its secrets are in "
                         f"the store AND still in the state; the next start finishes it")
            for account in done:
                report['kept'][f"{account}.{field}"] = 'the state file could not be rewritten'
    for label in report['moved']:
        logger.info(f"[PLUGINS] {name}/{label} moved from the plugin's state to the encrypted store")
    for label, why in report['kept'].items():
        logger.warning(f"[PLUGINS] {name}/{label} stays in the plugin's state in plain text: {why}")
    return report
