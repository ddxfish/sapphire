"""The numbers she is shown and types back.

A memory or a goal is shown as [N], a library document as [doc N], a ledger
row by its number. Every tool that takes one back parses it HERE: one reading
of what a model sends (12, "12", "[12]", "#12", 12.0, "doc 5"), one wording
when it cannot be read, and no tool left to raise on int("abc").

Where the numbers come FROM is tools/ids.py: one counter for the whole palace,
so a number names one thing (a document's and a memory's used to overlap).

Why one place (v3 rule 10): shared memory will live in its own file and number
its rows from FLOOR, in every table whose ids she sees, so that a shared row
and a personal row never share a number. Which file an id belongs to is then
decided from the number, by whoever opens the store. It has to be the same
number everywhere first.

The ids stay plain digits on purpose: the wake's dedup re-reads rendered
handles with `\\[(\\d+)\\]` (self_tools), and core/images.py reads `doc:N`.

Standard library only.
"""
import re

FLOOR = 1_000_000_000       # shared rows are numbered from here; a person's own never reach it

_WHAT = {
    # what -> (the parameter's usual name, how she is shown one)
    'memory': ('memory_id', '[N]'),
    'goal': ('goal_id', '[N]'),
    'document': ('document_id', '[doc N]'),
    'ledger': ('id', 'the number in the ledger'),
}
_DOC = re.compile(r'doc', re.IGNORECASE)
_NUMBER = re.compile(r'^\s*[\[(]?\s*#?\s*(\d+)(?:\.0+)?\s*[\])]?\s*$')
_DOC_NUMBER = re.compile(r'^\s*[\[(]?\s*(?:doc(?:ument)?\s*[:#]?\s*)?#?\s*(\d+)(?:\.0+)?\s*[\])]?\s*$', re.IGNORECASE)


def shared(n) -> bool:
    """Is this the number of a shared row (v3)? Nothing is numbered that high
    yet: such an id is simply not found."""
    return isinstance(n, int) and n >= FLOOR


def _number(raw, what):
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw > 0 else None
    if isinstance(raw, float):
        return int(raw) if raw > 0 and raw == int(raw) else None
    if isinstance(raw, str):
        m = (_DOC_NUMBER if what == 'document' else _NUMBER).match(raw)
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return None


def parse(raw, what='memory', param=None, required=True):
    """(id, error). One of them is None; both are when `raw` is missing and
    not required. No row is numbered 0, and a model fills an optional number
    it has no use for with 0: where the id is optional, 0 is "not given"."""
    name, shown = _WHAT[what]
    param = param or name
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return (None, f"Missing {param} parameter.") if required else (None, None)
    if not required and not isinstance(raw, bool) and (raw == 0 or (isinstance(raw, str) and raw.strip() == '0')):
        return None, None
    if what == 'memory' and isinstance(raw, str) and _DOC.search(raw):
        # She wrote the document form. Since 2026-12-06 a document's number is
        # no memory's (tools/ids.py), so the bare number is refused too, by
        # the verb itself; this catches the form before any lookup.
        return None, ("That's a library DOCUMENT id ([doc N]) — this tool "
                      "only edits memories shown as [N]. Documents aren't "
                      "editable here: read_document views them.")
    n = _number(raw, what)
    if n is None:
        if what == 'memory':
            return None, "Invalid memory ID. Use the number shown in brackets [N]."
        return None, f"Invalid {param}: {raw!r}. Use the number shown as {shown}."
    return n, None


def parse_many(raw, what='memory', param=None, limit=None, skip_bad=False):
    """(ids, error) for a parameter that takes several: a list, or one string
    with commas or spaces between ("12, 13"). Order kept, repeats dropped.
    skip_bad: an entry that cannot be read is left out instead of refusing
    the whole call (the ledger's old behaviour). None for nothing given."""
    name, _shown = _WHAT[what]
    param = param or (name + 's' if not name.endswith('s') and name != 'id' else name)
    if raw is None:
        return None, None
    if isinstance(raw, (list, tuple, set)):
        parts = list(raw)
    elif isinstance(raw, str):
        parts = [p for p in re.split(r'[,\s]+', raw.strip().strip('[]()')) if p]
    else:
        parts = [raw]
    ids = []
    for p in parts:
        n, err = parse(p, what, param=param)
        if err:
            if skip_bad:
                continue
            return None, err
        if n not in ids:
            ids.append(n)
    if limit:
        ids = ids[:limit]
    return (ids or None), None
