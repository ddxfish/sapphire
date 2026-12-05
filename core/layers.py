"""What ships, shown beneath a person's own.

Personas, toolsets and spice sets each keep a person's items in ONE file that
is the whole truth: the shipped ones are copied into it the first time, and
after that an item missing from the file is simply not there. That is why a
deleted shipped persona stays deleted. It is also why an item shipped in a
LATER release never reached anyone who already had a file (the agents plugin
carries its own copy of the `agent` persona for exactly that reason).

So what ships is now laid BENEATH the person's file when a manager loads:
  - a name the person's file has is theirs, as ever;
  - a name in core/pre_layer.json (everything that shipped before this
    existed) follows the file alone, as ever: missing means missing. Nobody
    can tell "deleted it" from "was never copied in", so nothing is guessed;
  - any OTHER shipped name, one that shipped later, shows by itself until
    the person deletes it. A delete is remembered in a file of its own
    (hidden_shipped.json): the managers' own files keep only their items, and
    an older version rewriting one of them would drop a list kept inside it.

Nothing is written at an upgrade, the person's file is never thinned, and the
day this shipped the list of later names was empty: no install saw a change.

It is also the shape the shared layer needs (v3 rule 2: a person's own, then
`global`, then what ships): one more thing laid beneath, in the same place.
"""
import copy
import json
import logging
import threading
from pathlib import Path

from core import paths
from core.fs_utils import replace_with_retry

logger = logging.getLogger(__name__)

FROZEN = Path(__file__).with_name('pre_layer.json')
_lock = threading.Lock()
_pre = None


def pre(kind) -> frozenset:
    """The names of this kind that shipped before the layer existed."""
    global _pre
    if _pre is None:
        try:
            _pre = {k: frozenset(v) for k, v in json.loads(FROZEN.read_text(encoding='utf-8')).items() if isinstance(v, list)}
        except Exception as e:
            # Cannot read the list = nothing may show by itself: every shipped
            # name is treated as an old one. Too little, never too much.
            logger.error(f"[LAYERS] {FROZEN.name} could not be read ({e}): no shipped item shows beneath a person's own")
            return None
    if kind not in _pre:
        # Fail closed, as above: "no list for this kind" read as "nothing
        # shipped before" would lay every shipped item the person ever deleted.
        logger.error(f"[LAYERS] {FROZEN.name} has no list for '{kind}': no shipped {kind} show beneath a person's own")
        return None
    return _pre[kind]


def _file() -> Path:
    return paths.user('settings', 'hidden_shipped.json')


def hidden(kind) -> set:
    """Later-shipped names of this kind the person deleted."""
    try:
        data = json.loads(_file().read_text(encoding='utf-8-sig'))
        return {n for n in data.get(kind, []) if isinstance(n, str)} if isinstance(data, dict) else set()
    except FileNotFoundError:
        return set()
    except Exception as e:
        logger.error(f"[LAYERS] {_file().name} could not be read ({e}): nothing shipped shows by itself until it can")
        return None


def hide(kind, names) -> bool:
    """Remember that the person deleted these later-shipped items."""
    names = [n for n in names if isinstance(n, str)]
    if not names:
        return True
    with _lock:
        path = _file()
        try:
            data = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
            if not isinstance(data, dict):
                raise ValueError("not a JSON object")
            data[kind] = sorted(set(data.get(kind, [])) | set(names))
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding='utf-8')
            replace_with_retry(tmp, path)
            return True
        except Exception as e:
            logger.error(f"[LAYERS] could not remember that {names} ({kind}) were deleted: {e}")
            return False


def beneath(kind, shipped: dict, own) -> dict:
    """The shipped items of this kind that show beneath `own`: copies."""
    old, gone = pre(kind), hidden(kind)
    if old is None or gone is None:
        return {}
    return {n: copy.deepcopy(v) for n, v in (shipped or {}).items()
            if not n.startswith('_') and n not in own and n not in old and n not in gone}


class Beneath:
    """One manager's layer. The manager keeps working on ONE table, as it
    always has:
      lay(own)     the table to hold, made from what it just read from the
                   person's file: their items with what ships laid beneath.
                   Whole before it is the table, so no reader ever meets one
                   without the laid items (a toolset that is not there for a
                   moment is a turn with no tools).
      own(table)   what to WRITE: the person's items alone. Changes nothing.
      saved(table) after the write landed: a laid item they changed is theirs
                   from now on, and a later-shipped name that is gone was
                   deleted (or renamed), and is remembered so it stays gone."""

    def __init__(self, kind, shipped_file):
        self.kind = kind
        self.shipped_file = Path(shipped_file)
        self.table = None           # the table this layer was laid into; any other table is all the person's own
        self.laid = {}              # name -> the item as it was laid: still equal = still not theirs
        self.later = frozenset()    # every shipped name that follows the layer (it shipped after the layer existed)
        self.seen = set()           # the later names in the table at the last load or save, laid OR theirs
        self.unhidden = set()       # deleted, and the hidden file could not be written yet

    def _shipped(self) -> dict:
        try:
            data = json.loads(self.shipped_file.read_text(encoding='utf-8-sig'))
            return {k: v for k, v in data.items() if not k.startswith('_')} if isinstance(data, dict) else {}
        except Exception as e:
            logger.error(f"[LAYERS] {self.shipped_file} could not be read ({e}): nothing laid beneath the {self.kind}")
            return {}

    def lay(self, own: dict) -> dict:
        """`own` with what ships laid beneath it, in place, and returned: the
        manager's new table."""
        shipped, old = self._shipped(), pre(self.kind)
        if self.unhidden and hide(self.kind, self.unhidden):
            self.unhidden = set()
        laid = {n: v for n, v in beneath(self.kind, shipped, own).items() if n not in self.unhidden}
        for name, item in laid.items():
            own[name] = copy.deepcopy(item)
        self.later = frozenset(n for n in shipped if n not in old) if old is not None else frozenset()
        self.table, self.laid = own, laid
        self.seen = {n for n in self.later if n in own}
        return own

    def is_laid(self, name, item) -> bool:
        """Is this item one that ships, still exactly as it was laid?"""
        return name in self.laid and item == self.laid[name]

    def own(self, table: dict) -> dict:
        if table is not self.table:
            return table
        return {name: item for name, item in table.items() if not self.is_laid(name, item)}

    def saved(self, table: dict):
        """The person's file now holds own(table). Only now is anything
        remembered: a write that failed has changed nothing on disk, and a
        hide made before it outlived the delete it belonged to.
        `seen` and not `laid` is what a delete is told from: an item they
        changed first is in their file and no longer laid, and without this
        its delete was forgotten and the shipped one came back."""
        if table is not self.table:
            return
        for name in [n for n in self.laid if n not in table or table[n] != self.laid[n]]:
            del self.laid[name]
        gone = self.seen - table.keys()
        if gone and not hide(self.kind, gone):
            self.unhidden |= gone       # kept out of this process's table, and tried again at the next load
        self.seen = {n for n in self.later if n in table}


class NoLayer:
    """For a manager object nobody constructed (a test builds one bare): its
    table is the person's own, all of it."""
    laid = {}

    def lay(self, own):
        return own

    def is_laid(self, name, item):
        return False

    def own(self, table):
        return table

    def saved(self, table):
        pass
