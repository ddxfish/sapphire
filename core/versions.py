"""One version parser for the whole app.

Grew out of three rival parsers with three failure semantics (core/updater.py,
core/routes/plugins.py, core/routes/store.py — 2026-08-06 updater hunt, M1).
Semantics here: lenient parse, conservative compare — a version we can't read
never advertises an update; callers surface the parse failure instead.
"""


def parse_version(v):
    """'v1.2.3-rc1' → (1, 2, 3). Returns None when nothing numeric parses.

    A leading 'v'/'V' before a digit is stripped; each dotted part contributes
    its leading digits ('3-rc1' → 3); a part with no leading digit reads as 0.
    """
    s = str(v or '').strip()
    if s[:1] in ('v', 'V') and len(s) > 1 and s[1].isdigit():
        s = s[1:]
    if not s:
        return None
    parts = []
    any_digits = False
    for chunk in s.split('.'):
        num = ''
        for ch in chunk:
            if ch in '0123456789':          # ASCII only: '²'.isdigit() is True and int('²') raises
                num += ch
            else:
                break
        if len(num) > 9:                    # no version has a number that long, and int() refuses very long ones
            return None
        parts.append(int(num) if num else 0)
        if num:
            any_digits = True
    return tuple(parts) if any_digits else None


def is_clean(v) -> bool:
    """A version and nothing else: up to six numbers with dots between, an
    optional leading v. What a GATE may be built on. The lenient parser
    above reads '>=3.0.0' as 0.0.0, so a minimum written that way let
    everything through."""
    if not isinstance(v, str):
        return False
    s = v.strip()
    if s[:1] in ('v', 'V'):
        s = s[1:]
    parts = s.split('.')
    return 1 <= len(parts) <= 6 and all(1 <= len(p) <= 9 and all(ch in '0123456789' for ch in p) for p in parts)


def minimum(v) -> str:
    """The version inside a MINIMUM as people write one ('>=3.0.0', '^3.0',
    '3.x' are all "3 or later"), or '' when there is no version in it."""
    if not isinstance(v, str):
        return ''
    s = v.strip().lstrip('>=^~ ').strip()
    for tail in ('.x', '.X', '.*', '+'):
        if s.endswith(tail):
            s = s[:-len(tail)]
    return s if is_clean(s) else ''


def is_newer(remote, local):
    """True only when BOTH versions parse and remote > local.

    Unparseable input never advertises an update. Compared zero-padded, so
    '1.2' == '1.2.0'.
    """
    r, loc = parse_version(remote), parse_version(local)
    if r is None or loc is None:
        return False
    width = max(len(r), len(loc))
    return r + (0,) * (width - len(r)) > loc + (0,) * (width - len(loc))
