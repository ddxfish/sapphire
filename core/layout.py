"""Which layout is this data folder in?

A later Sapphire moves `user/` into a per-person layout and says so in
`user/.layout.json` (`{"layout": 3, ...}`). This version only knows layout 2,
the one it has always used. Booting on a moved folder would look like an empty
install and scatter fresh old-layout files across it, so `main.py` and
`sapphire.py` ask here first and refuse.

This version writes that file only when it takes a moved folder back
(core/rollback.py: the layout number becomes 2 again), so the file being there
means a newer version was here. A marker that cannot be read as a layout
number is therefore refused too: the likeliest time to find one torn is half
way through a move, the worst time to boot the old layout on top of it.

Standard library only: it runs before anything else is imported. The file's
name and its `layout` number are frozen; nothing else about it is, yet.
"""
import json
import os
from pathlib import Path

KNOWN = 2
MARKER = '.layout.json'
MOVE_JOURNAL = '.move-journal.json'     # a newer Sapphire's, while it moves the folder (it turns the marker LAST)
UNREADABLE = -1
UNSEEN = -2
HALF = -3
why = ''        # the system's own words when the marker could not be looked for


def moved_to(user_dir) -> int:
    """The layout number a NEWER version left on this folder; 0 when there is
    no marker, or it names a layout this version knows; UNREADABLE when a
    marker is there and is not a whole layout number; UNSEEN when the folder
    could not be looked at (a mount that dropped, no permission): nothing says
    a newer version was here, and nothing says it was not. HALF when a newer
    version's move is under way or was cut short: its journal is there, and
    the marker still names this layout because the move turns it last.
    Anything but 0 = do not start; stop_code() says which of them is worth
    another try."""
    global why
    marker = Path(user_dir) / MARKER
    if os.path.lexists(str(Path(user_dir) / MOVE_JOURNAL)):
        return HALF
    try:
        raw = marker.read_text(encoding='utf-8-sig')
    except FileNotFoundError:
        return 0
    except ValueError:                  # there, and not text
        return UNREADABLE
    except OSError as e:
        try:
            if marker.is_dir():         # a folder by that name (Windows says PermissionError for it)
                return UNREADABLE
        except OSError:
            pass
        why = f"{type(e).__name__}: {e}"
        return UNSEEN
    return of_text(raw)


def of_text(raw) -> int:
    """What a layout marker's TEXT says, by the same rule: 0 = a layout this
    version knows; a higher layout's number; UNREADABLE. Also asked of the
    marker inside a backup archive, before it is restored (core/restore.py)."""
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError, TypeError):
        return UNREADABLE
    n = data.get('layout') if isinstance(data, dict) else None
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        return UNREADABLE
    return n if n > KNOWN else 0


def stop_code(n: int) -> int:
    """The exit code for a start that moved_to() stopped. 44 = a newer
    version's folder: never restarted. 1 = the folder could not be looked at:
    an ordinary failed start, tried again like any other (a mount that comes
    back heals itself; 44 here kept her down after it did)."""
    return 1 if n == UNSEEN else 44


def refusal(n: int) -> str:
    if n == UNSEEN:
        return (f"The data folder could not be read ({why or 'no reason given'}).\n"
                f"Not starting: without user/{MARKER} this version cannot tell whether a newer Sapphire "
                f"moved the folder.\nNothing was touched. Check that the folder is there and readable by "
                f"this user; the start is tried again.")
    if n == HALF:
        return (f"A newer Sapphire began moving this data folder to a newer layout and did not finish: its journal "
                f"(user/{MOVE_JOURNAL}) is still there.\nOpened now, the folder would be half in one layout and half "
                f"in the other, so this version is not starting and has not touched it.\n"
                f"Start the newer version again and let it finish the move or undo it.")
    if n == UNREADABLE:
        return (f"This data folder has a layout marker (user/{MARKER}) that this version cannot read.\n"
                f"Only a newer Sapphire writes that file, most likely while it was moving the folder.\n"
                f"This version has not touched the folder. Start the newer version again and let it finish.")
    return (f"This data folder was moved to a newer layout (layout {n}) by a newer Sapphire.\n"
            f"This version cannot open it, and it has not touched it.\n"
            f"Start the newer version again. Or, to come back to this version for good: stop Sapphire, run\n"
            f"    python tools/rollback.py\n"
            f"in Sapphire's folder (Windows: double-click tools\\rollback.bat; Docker: docker compose stop, then "
            f"docker compose run --rm sapphire python tools/rollback.py), and start "
            f"it again.\nThe tool checks the copy the newer version kept of the folder as it was, and says what "
            f"comes back and what does not, before anything is changed.")
