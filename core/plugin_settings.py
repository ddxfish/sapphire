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
# The manifest line is what lets core move one that is still in the state
# file, for every plugin it finds, switched on or not: move_state_plaintext().
#
# WHOSE. The credential store is one file for every Sapphire under the OS
# user; what lived in user/ was each install's own. So everything here is kept
# under the id of THE DATA FOLDER IT CAME OUT OF (core/person.py: the id that
# lives inside user/ and travels with it, through a backup, a restore, a
# moved install folder). Two installs never read, write over or remove each
# other's, exactly as before the secrets left user/. A data folder with no id
# keeps nothing in the store: its secrets stay where they are, and say so.
#
# RUNG 5 MUST KEEP home() ANSWERING THE SAME ID after the folder move, or
# every secret kept here is cut off from its plugin.
import json
import logging
import os
import secrets as _random
import threading

from core.fs_utils import replace_with_retry, flush_to_disk, sync_dir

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


class Unreadable(Exception):
    """A plugin's settings file is there and cannot be read. Its words are for the person."""


def read_for_write(path, plugin: str = '') -> dict:
    """What a plugin's settings file holds, for a read-change-write: {} when
    there is no file. A file that IS there and cannot be read (a typo from a
    hand edit, a write cut short) raises Unreadable, with a copy put beside it
    (<name>.json.corrupt). Every writer took such a file for empty and wrote
    back only what it was changing: every other key in it was gone (an MCP
    client's servers, a plain key not yet moved; hunt, v3 rung 4 pass 3).
    Call it holding lock(plugin)."""
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError("it does not hold a settings object")
        return data
    except Exception as e:
        try:
            aside = path.with_suffix('.json.corrupt')
            if not aside.exists():
                aside.write_bytes(path.read_bytes())
        except Exception as ce:
            logger.debug(f"[PLUGIN-SETTINGS] no copy of the unreadable file was kept: {ce}")
        logger.error(f"[PLUGIN-SETTINGS] {path.name} can't be read ({e}): nothing is written over it")
        raise Unreadable(
            f"The settings file of {plugin or path.stem} (user/webui/plugins/{path.name}) can't be read ({e}), so "
            f"nothing was saved over it. Fix the file, or reset the plugin's settings to start it afresh.") from e


class SecretNotStored(Exception):
    """A secret setting could not be put in the credential store. The words
    are for the person; nothing was written anywhere."""


def _store():
    import core.credentials_manager as cm
    return cm.credentials


_no_home_at = 0.0               # when the id was last found unreadable: not asked again for a moment


def home():
    """The key of what this data folder keeps in the store: made by the store
    from the folder's id (core/person.py) and where the folder is, so a copy
    of the folder has its own (credentials_manager.kept_home). None when the
    folder has no id that can be read, or the store cannot say. No id is ever
    minted here. An unreadable id file is logged by core/person.py at every
    ask, and a plugin's settings are read on every call it makes: after a
    miss it is asked again a few seconds later."""
    global _no_home_at
    import time
    if _no_home_at and time.monotonic() - _no_home_at < 5.0:
        return None
    try:
        from core import person, paths
        here = person.person_id()
        if here:
            here = _store().kept_home(here, paths.user())
    except Exception as e:
        logger.error(f"[PLUGINS] this data folder's id could not be read: {e}")
        here = None
    _no_home_at = 0.0 if here else time.monotonic()
    return here


def _settings_at(name, key=None):
    """The store's path of a plugin's secret settings (or of one), or None
    with no data folder id."""
    here = home()
    if not here:
        return None
    return (here, 'settings', name) + ((key,) if key is not None else ())


def _account_at(name, account=None, field=None):
    here = home()
    if not here:
        return None
    return (here, 'accounts', name) + tuple(x for x in (account, field) if x is not None)


NO_HOME = ("this data folder has no id file that can be read (person-id.json), "
           "or the encrypted store could not be read or written")


def _filled(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _kept(path) -> dict:
    """{name: value} directly under a store path; {} with no path, or when
    the store cannot be read (said)."""
    if path is None:
        return {}
    try:
        return _store().list_kept(path)
    except Exception as e:
        logger.error(f"[PLUGINS] the stored secrets under {'.'.join(path[1:])} could not be read: {e}")
        return {}


def _move_one(path, value) -> str:
    """Put one plain value in the store at `path` and prove it is there:
    '' when it now reads back EQUAL from the store's file (it was stored, or
    an equal one already was), else the reason it must stay where it is.
    Never writes over a different value, or one it cannot read."""
    if path is None:
        return NO_HOME
    store = _store()
    try:
        held = store.get_kept(path)
    except Exception:
        return 'the store holds one it cannot read'
    if held is None:
        if not store.keep({path: value}):
            return 'the store could not be written'
    elif held != value:
        return 'the store holds a different one'
    try:
        on_disk = store.kept_on_disk(path)
    except Exception as e:
        on_disk = None
        logger.error(f"[PLUGINS] {'.'.join(path[1:])}: the store could not be read back ({type(e).__name__})")
    return '' if on_disk == value else 'it did not read back from the store'


def _adopt(candidates: dict):
    """What the dev branch kept for a few commits under a bare plugin (and
    account) name, before the data folder's id was the key. `candidates`:
    {the path it belongs at: (the legacy value, how to remove the legacy
    copy)}. A value this folder has nowhere else is taken under its id,
    read back from the store's file, and only then is the old copy removed:
    whichever install under this OS user starts first takes it, and it is
    nobody else's afterwards."""
    store = _store()
    for path, (value, drop) in candidates.items():
        if not value or path is None:
            continue
        try:
            held = store.get_kept(path)
            if held is None:
                if not (store.keep({path: value}) and store.kept_on_disk(path) == value):
                    continue
                logger.info(f"[PLUGINS] {'.'.join(path[1:])}: now kept under this data folder's id")
            elif held != value:
                continue                # this folder has its own: the old copy is not its
            drop()                      # taken (now, or at a start that could not finish this)
        except Exception:
            pass


# ── settings ──

def secret_keys(schema) -> list:
    """The keys of a manifest's `capabilities.settings` that are secrets: the
    same fields the settings page draws as a password box."""
    return [f['key'] for f in (schema or [])
            if isinstance(f, dict) and isinstance(f.get('key'), str)
            and (f.get('type') == 'password' or f.get('widget') == 'password' or f.get('secret') is True)]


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
    for key, value in _kept(_settings_at(name)).items():
        if not _filled((stored or {}).get(key)):
            values[key] = value
    return values


def take_secrets(name: str, schema, patch: dict) -> list:
    """A save: every secret setting in `patch` goes to the credential store
    ('' removes it there), all of them in one write of the store or none.
    The keys taken, for the caller to keep out of the file. Raises
    SecretNotStored with nothing changed: when the store refuses, and when a
    secret's value is not text (stored as it came, it would sit in the file,
    and the stored secret would be handed back in its place)."""
    if not isinstance(patch, dict):
        return []
    keys = secret_keys(schema)
    keys += [k for k in _kept(_settings_at(name)) if k not in keys]     # it was a secret when it was stored
    mine = {k: patch[k] for k in keys if k in patch}
    if not mine:
        return []
    for key, value in mine.items():
        if not isinstance(value, str):
            raise SecretNotStored(f"The {key} of {name} has to be text. Nothing was changed.")
    at = _settings_at(name)
    if at is None:
        raise SecretNotStored(f"The {', '.join(sorted(mine))} of {name} could not be saved: {NO_HOME}. Nothing was changed.")
    store = _store()
    if not store.keep({at + (k,): (v if v.strip() else '') for k, v in mine.items()}):
        raise SecretNotStored(store.kept_error
                              or f"The {', '.join(sorted(mine))} of {name} could not be saved to the encrypted store. "
                                 "Nothing was changed.")
    return list(mine)


def forget(name: str, schema=None) -> bool:
    """The plugin's settings were reset, or it was uninstalled: its stored
    secret settings go with them. True when none is left. `schema`: its
    manifest's settings. With no data folder id the store cannot be looked
    at: a plugin that HAS secret settings is then not "forgotten" (the reset
    would come undone when the id reads again); one with none has nothing
    there."""
    try:
        at = _settings_at(name)
        if at is None:
            return not secret_keys(schema)
        return bool(_store().forget_kept(at))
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
    under this data folder's id (a copy of this folder saved its own) is not
    written over and the plain copy is not removed.

    Returns {'moved': [keys], 'kept': {key: why}}."""
    report = {'moved': [], 'kept': {}}
    keys = secret_keys(schema)
    if not keys:
        return report
    with lock(name):
        try:
            existing = json.loads(path.read_text(encoding='utf-8-sig'))
        except FileNotFoundError:
            existing = {}
        except Exception:
            return report                       # an unreadable settings file is said elsewhere and left alone
        if not isinstance(existing, dict):
            return report
        at = _settings_at(name)
        if at is not None:
            store = _store()
            _adopt({at + (k,): (store.legacy_plugin_secret(name, k), lambda k=k: store.drop_legacy(name, key=k))
                    for k in keys if not _filled(existing.get(k))})
        found = {k: existing[k] for k in keys if _filled(existing.get(k))}
        if not found:
            return report
        for key, value in found.items():
            why = _move_one(at + (key,) if at is not None else None, value)
            if why:
                report['kept'][key] = why
            else:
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


def drop_from_file(name: str, keys, path=None) -> list:
    """Take keys out of a plugin's settings file: a secret an older version
    of the plugin left there after it had moved the value somewhere safe
    (the file is in user/, so in every backup). The keys removed. The
    CALLER has made sure the value is safe elsewhere, or is dead."""
    if path is None:
        from core import paths
        from core.paths import PROJECT_ROOT
        path = paths.user("webui", "plugins", f"{name}.json", base=PROJECT_ROOT)
    with lock(name):
        try:
            existing = json.loads(path.read_text(encoding='utf-8-sig'))
        except Exception:
            return []
        if not isinstance(existing, dict):
            return []
        gone = [k for k in keys if k in existing]
        if gone:
            _write(path, {k: v for k, v in existing.items() if k not in gone})
    for key in gone:
        logger.info(f"[PLUGINS] {name}.{key}: an old copy was taken out of the settings file")
    return gone


def write(path, data: dict):
    """The settings file, whole, through a temp name of this write's own. THE
    writer: the save route, the move of a secret to the store, a key taken out."""
    _write(path, data)


def _write(path, data: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f'.tmp.{os.getpid()}.{_random.token_hex(3)}')
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=2)
            flush_to_disk(f)
        replace_with_retry(tmp, path)
        sync_dir(path.parent)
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
    return _kept(_account_at(plugin, account)).get(field, '')


def keep_account_secret(plugin: str, account: str, field: str, value: str) -> bool:
    """Store one account's secret ('' removes it). True when it is on disk:
    on False the plugin must not fall back to its state file."""
    at = _account_at(plugin, account, field)
    if at is None or not isinstance(value, str) or not isinstance(account, str) or not account:
        return False
    store = _store()
    if not store.keep({at: value}):
        return False
    try:
        return store.kept_on_disk(at) == (value or None)
    except Exception:
        return False


def drop_account(plugin: str, account: str) -> bool:
    """The account was removed: its stored secrets go with it. True when
    none is left."""
    if not isinstance(account, str) or not account:
        return False                    # never the whole plugin by accident
    try:
        at = _account_at(plugin, account)
        return bool(_store().forget_kept(at)) if at is not None else False
    except Exception as e:
        logger.error(f"[PLUGINS] the stored secrets of {plugin}/{account} could not be removed: {e}")
        return False


def forget_accounts(name: str) -> bool:
    """The plugin's data was purged (or it was uninstalled): the secrets of
    every account it had go too. True when none is left."""
    try:
        at = _account_at(name)
        return bool(_store().forget_kept(at)) if at is not None else False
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
    read, is left alone and the plain copy stays.

    Returns {'moved': ['account.field'], 'kept': {'account.field': why}}."""
    report = {'moved': [], 'kept': {}}
    store = _store()
    for table_key, field in state_secrets(spec):
        table = state.get(table_key)
        if not isinstance(table, dict):
            continue
        _adopt({_account_at(name, account, field): (store.legacy_account_secret(name, account, field),
                                                    lambda a=account, f=field: store.drop_legacy(name, account=a, field=f))
                for account, row in table.items()
                if isinstance(account, str) and account and isinstance(row, dict) and not _filled(row.get(field))})
        done = {}                                   # account -> the value that is now in the store
        for account, row in table.items():
            if not isinstance(row, dict) or not _filled(row.get(field)):
                continue
            value, label = row[field], f"{account}.{field}"
            why = _move_one(_account_at(name, account, field) if isinstance(account, str) and account else None, value)
            if why:
                report['kept'][label] = why
            else:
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


def say_moved(count: int, what: str = "plugin", names=()):
    """Said ONCE per install, the first time saved keys leave their files for
    the credential store: what that means for going back to an older version
    and for backups. The move itself is safe; what nobody was told is that an
    older Sapphire looks for these keys where they no longer are, and that
    the nightly archive stopped carrying them (hunt, v3 rung 4)."""
    try:
        from core import notify
        # A WARNING: an info row neither toasts nor counts, and this is the only
        # place that says backups stopped carrying these (hunt, pass 3). It
        # names the plugins: one that reads its OWN settings file for a key
        # (not through get_plugin_settings) finds it empty from now on.
        named = ', '.join(sorted(str(n) for n in names)[:12])
        notify.notify("Your backups no longer include saved keys", level='warning', source='core',
                      key='saved-keys-moved', once=True,
                      body=("Plugin keys, account tokens and webhook secrets that were kept in settings files now "
                            "live in this computer's encrypted store. Backups no longer carry them, and a Sapphire "
                            "older than this one will not find them. Before moving computers or going back a "
                            "version: Settings > Backups > Download my keys."
                            + (f" Moved for: {named}. If one of these stops working, it reads its own settings "
                               f"file for the key: tell its author." if named else "")),
                      go={'view': 'settings', 'tab': 'backup'})
    except Exception as e:
        logger.debug(f"[PLUGIN-SETTINGS] the moved-keys notice was not posted: {e}")
