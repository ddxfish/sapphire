"""Which layout is this data folder in?

A later Sapphire moves `user/` into a per-person layout and says so in
`user/.layout.json` (`{"layout": 3, ...}`). This version only knows layout 2,
the one it has always used. Booting on a moved folder would look like an empty
install and scatter fresh old-layout files across it, so `main.py` and
`sapphire.py` ask here first and refuse.

This version never writes that file, so the file being there at all means a
newer version was here. A marker that cannot be read as a layout number is
therefore refused too: the likeliest time to find one torn is half way through
a move, the worst time to boot the old layout on top of it.

Standard library only: it runs before anything else is imported. The file's
name and its `layout` number are frozen; nothing else about it is, yet.
"""
import json
from pathlib import Path

KNOWN = 2
MARKER = '.layout.json'
UNREADABLE = -1


def moved_to(user_dir) -> int:
    """The layout number a NEWER version left on this folder; 0 when there is
    no marker, or it names a layout this version knows; UNREADABLE when a
    marker is there and is not a whole layout number. Anything but 0 = refuse."""
    try:
        raw = (Path(user_dir) / MARKER).read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return 0
    except (OSError, ValueError):       # a folder by that name, no permission, not text
        return UNREADABLE
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        return UNREADABLE
    n = data.get('layout') if isinstance(data, dict) else None
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        return UNREADABLE
    return n if n > KNOWN else 0


def refusal(n: int) -> str:
    if n == UNREADABLE:
        return (f"This data folder has a layout marker (user/{MARKER}) that this version cannot read.\n"
                f"Only a newer Sapphire writes that file, most likely while it was moving the folder.\n"
                f"This version has not touched the folder. Start the newer version again and let it finish.")
    return (f"This data folder was moved to a newer layout (layout {n}) by a newer Sapphire.\n"
            f"This version cannot open it, and it has not touched it.\n"
            f"Start the newer version again. To come back to this one for good, use its "
            f"\"Go back\" in Settings > Backup.")
