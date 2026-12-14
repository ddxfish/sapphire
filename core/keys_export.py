# core/keys_export.py - The person's own copy of their keys and passwords (v3 rung 4-9i).
#
# No backup holds the credential store, and a raw copy of it would open
# nowhere else: its values are scrambled with a key made from this machine's
# name and OS user. So a computer that dies takes every key with it, a
# bitcoin wallet's included. This is the way out: ONE file, made by hand
# from the Backups page, with every value in the clear, to keep offline and
# type back in on a new install. (There is no upload: nothing reads this
# file back in.)
#
#   build()    the document: every section of the credentials file, what this
#              data folder's plugins and tasks keep in it, every device's
#              secrets. A value that will not unscramble on this machine is
#              NAMED at the top and marked where it sits, never left empty.
#   as_file()  its bytes: plain JSON, or sealed with a passphrase the person
#              types (the backup format, so tools/decrypt_backup.py opens it
#              with no Sapphire running).
#
# Nothing here writes to disk, and nothing here logs a value or an account's
# name: counts only.
import json
import logging
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

FORMAT = 'sapphire-keys/1'
ABOUT = ("Sapphire keys and passwords, readable. Whoever holds this file holds every account in it. "
         "Keep it somewhere offline, and delete copies you no longer need. Nothing reads it back in: "
         "on a new install you type these in again. A value with several lines (a pasted private key) is "
         "written on one line, with a backslash and the letter n where each new line starts.")
MIN_PASSPHRASE = 10         # characters: a short one on a file like this is a lock anyone can pick offline

NOT_IN_THIS_FILE = (
    "Your login password (only its hash is kept): a new install asks for a new one",
    "API tokens (Settings > System > API Keys): make new ones on a new install",
    "Telegram sign-in sessions, phone-pairing and TLS keys, worker door keys and the plugin signing key: "
    "those are inside every backup",
    "A secret written into an ordinary setting (an LLM provider's extra headers, a password inside a server "
    "address, a remote speech server's pairing string): inside every backup, in settings.json",
    "An SSH server's private key FILE (only its path is here), and keys given through environment variables "
    "(ANTHROPIC_API_KEY and the like)",
)
_EMPTY = ('', None, {}, [])


def _filled(node):
    """`node` without its empty parts: a person reads this file, and a
    section per provider that was never set up is noise."""
    if isinstance(node, dict):
        return {k: f for k, v in node.items() if (f := _filled(v)) not in _EMPTY}
    if isinstance(node, list):
        return [f for v in node if (f := _filled(v)) not in _EMPTY]
    return node


def _leaves(node) -> int:
    if isinstance(node, dict):
        return sum(_leaves(v) for v in node.values())
    if isinstance(node, list):
        return sum(_leaves(v) for v in node)
    return 1


def build(task_names=None) -> tuple:
    """(document, summary). `task_names`: {task id: name}, so a webhook's
    secret is listed beside the task it opens (the store knows the id only).
    summary = {'values', 'unreadable', 'problems'}: counts, for the log and
    the page."""
    import core.credentials_manager as cm
    from core import plugin_settings

    store = cm.of()
    house = store is cm.credentials     # the data folder's and the devices' secrets are the house's (rung 6 decides who else)
    table, lost = store.readable()
    problems = [store.corrupt_error] if store.corrupt_error else []
    not_readable = []
    left_out = list(NOT_IN_THIS_FILE)

    # What the data folders keep is in a file of its own (credentials_manager._KeptFile).
    # `data_folders` is where a build before 2026-12-13 kept it: this folder's
    # own was taken out of it at start, and what is left is another install's.
    stale = table.pop('data_folders', None)
    here = plugin_settings.home() if house else None
    folders, lost_kept = store.kept_readable() if house else ({}, [])
    if house and store.kept_error:
        problems.append(store.kept_error)
    mine = folders.get(here) if here else None
    others = len({k for k in folders if k != here} | set(stale if isinstance(stale, dict) else ())) if house else 0
    not_readable += [' > '.join(('credentials',) + path) for path in lost if path[0] != 'data_folders']
    not_readable += [' > '.join(('this_data_folder',) + path[1:]) for path in lost_kept if here and path[0] == here]

    doc = {'about': ABOUT, 'format': FORMAT,
           'made': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')}
    doc['credentials'] = _filled(table)

    if house:
        if isinstance(mine, dict):
            mine = _filled(mine)
            tasks = mine.get('tasks')
            for task_id, row in (tasks.items() if isinstance(tasks, dict) else ()):
                name = (task_names or {}).get(task_id)
                if name and isinstance(row, dict):
                    tasks[task_id] = {'task': str(name), **row}
            doc['this_data_folder'] = {'id': here, **mine}
        elif here and here in folders:
            problems.append("What this data folder's plugins and tasks keep in the store has a shape Sapphire "
                            "does not know, and is NOT in this file.")
        elif not here and folders:
            problems.append("This data folder has no id that can be read (user/person-id.json), so what its "
                            "plugins and tasks keep in the store could not be looked up and is NOT in this file.")
        if others:
            left_out.append(f"What {others} other Sapphire data folder(s) under this OS user keep in the store: "
                            "download from each of them")
        try:
            from core.devices import secret_store
            devices, lost_devices, why = secret_store.readable()
        except Exception as e:
            devices, lost_devices, why = {}, [], f"The stored secrets of your devices could not be read ({type(e).__name__})."
        if why:
            problems.append(why)
        not_readable += [f"device_secrets > {d} > {f}" for d, f in lost_devices]
        doc['device_secrets'] = _filled(devices)
    else:
        left_out.append("What the house keeps: plugin keys, webhook secrets and device passwords")

    body = {k: doc[k] for k in ('credentials', 'this_data_folder', 'device_secrets') if k in doc}
    doc = {**{k: doc[k] for k in ('about', 'format', 'made')},
           'problems': problems, 'not_readable': not_readable, 'not_in_this_file': left_out, **body}
    summary = {'values': _leaves(body) - len(not_readable), 'unreadable': len(not_readable), 'problems': len(problems)}
    return doc, summary


def as_file(doc: dict, passphrase: str = '') -> tuple:
    """(bytes, file name). No passphrase: JSON a person can read. With one:
    the same JSON sealed (core.backup_crypto.seal_bytes, which opens it again
    before handing it back)."""
    # backslashreplace: half a character pair in a hand-edited file (a lone
    # surrogate) must not cost the person the whole download; it is written
    # as the JSON escape it came from, and reads back the same.
    text = json.dumps(doc, indent=2, ensure_ascii=False).encode('utf-8', errors='backslashreplace')
    day = datetime.now().strftime('%Y-%m-%d')
    if not passphrase:
        return text, f"sapphire-keys-{day}.json"
    from core import backup_crypto
    return backup_crypto.seal_bytes(text, passphrase), f"sapphire-keys-{day}.sapphirekeys"
