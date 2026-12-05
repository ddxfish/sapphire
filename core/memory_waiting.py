"""Her memories wait for an import, and the one click that brings them in.

Classic memory left core (v3 rung 3I). An install whose engine was classic
boots with NO engine (core/plugin_loader.py, engine_state() ==
'classic-waiting'): its rows are on disk, untouched, and nothing is changed
until the person asks. An empty Mind Palace switched on by itself would be
her waking up with no memories and nobody told.

This module is the asking:
  offer()          the row in the notification center, with ONE button; taken
                   away when nothing waits any more
  bring_across()   the click, from that button or the Mind page: Mind Palace
                   on, then its import started (the import opens the old
                   databases read-only and is safe to run again)
  line_for_her()   what SHE is told each turn meanwhile. Without it she would
                   simply not remember, and not know why.
"""
import logging

logger = logging.getLogger(__name__)

KEY = 'memory-waiting'
REPAIR = 'memory-import'
TITLE = "Her memories are waiting to be imported"
LABEL = "Import into Mind Palace"


def waiting():
    """{'rows': n or None} while classic memory waits, else None."""
    try:
        from core.plugin_loader import plugin_loader
        return plugin_loader.classic_waiting()
    except Exception as e:
        logger.debug(f"[MEMORY] waiting state not read: {e}")
        return None


def words(rows) -> str:
    """rows None = one of the old databases did not open when it was counted:
    then nothing is said about what it holds."""
    kept = (f"The {rows} memories, people and goals it kept are on disk, and nothing has been changed." if rows
            else "One of its databases could not be read just now, so what it kept was not counted. "
                 "Nothing has been changed.")
    return (f"Memory (legacy) is no longer part of Sapphire, so she is running without a memory right now. "
            f"{kept} Import brings them into Mind Palace and turns it on; the old files stay exactly as "
            f"they are. Until then she cannot save or recall memories and cannot look up people for email or calls.")


def offer():
    """Post the row while classic memory waits; take it away when it does not.
    Called at every boot, after the plugins loaded."""
    from core import notify
    notify.register_repair(REPAIR, bring_across)
    w = waiting()
    if not w:
        notify.forget(KEY)
        return None
    return notify.notify(TITLE, 'critical', words(w.get('rows')), source='memory', key=KEY,
                         action={'repair': REPAIR, 'label': LABEL}, go={'view': 'memories'})


def bring_across() -> str:
    """The click. Words for the row; raises with the reason when it cannot.
    Safe to click again: a palace that is already on is left on, and the
    import copies only what is not there yet."""
    from core.plugin_loader import plugin_loader
    state = plugin_loader.engine_state()
    if state == 'classic-waiting':
        from fastapi import HTTPException
        from core.routes.plugins import toggle_plugin
        try:
            out = toggle_plugin('mindpalace', None)      # the same door as Settings > Plugins: lists, live load, the verdict
        except HTTPException as e:
            raise RuntimeError(f"Mind Palace could not be turned on: {e.detail}")
        if not out.get('enabled'):
            raise RuntimeError("Mind Palace is being switched right now; try again in a moment.")
    elif state != 'mindpalace':
        raise RuntimeError("Nothing is waiting for an import here." if state == 'none'
                           else f"This install's memory engine is '{state}'; switch to Mind Palace in Settings › Plugins first.")
    import config
    from plugins.mindpalace.tools import import_tools
    msg, ok = import_tools.start(config)
    if not ok and 'already running' not in msg:
        raise RuntimeError(f"Mind Palace is on, but the import did not start: {msg}")
    return ("Mind Palace is on and her memories are coming across. Notifications shows how far; "
            "Mind › Import shows what came in. The old files are not changed.")


def line_for_her():
    """One line per turn while she has no memory, or None."""
    w = waiting()
    if not w:
        return None
    return ("Your long-term memory is not connected right now. Sapphire was updated, and your memories are "
            "waiting to be imported into Mind Palace: "
            + ("they are on disk and nothing was changed. " if w.get('rows') else "nothing was changed. ")
            + "Until that is done "
            "you cannot save or recall memories, and you cannot look up people for email or calls. If it "
            "comes up, say so plainly; the import is one button, on the Mind page or in Notifications.")
