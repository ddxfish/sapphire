# daemon.py - on load, pick the running jobs back up (a plugin reload leaves them running; a Sapphire restart under
# systemd stops them and they report `interrupted`) and keep publishing their progress to the page.
import logging
import sys
import threading
import time
from pathlib import Path
from core import acting

PLUGIN_DIR = Path(__file__).absolute().parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.append(str(PLUGIN_DIR))

from wakeword_maker import jobs, paths, sampler_client   # noqa: E402

logger = logging.getLogger(__name__)


def _publish(event, data):
    try:
        from core.event_bus import publish
        publish(event, data, ephemeral=True)
    except Exception as e:
        logger.debug(f"[WWM] publish: {e}")


def start(plugin_loader, settings):
    root = paths.data_root(settings)
    if root and root.is_dir():
        try:
            jobs.attach_all(root, _publish)
            jobs.promote(root, _publish)
            live = jobs.running(root)
            if live:
                logger.info(f"[WWM] following {len(live)} running job(s): {', '.join(j['id'] for j in live)}")
        except Exception as e:
            logger.warning(f"[WWM] could not re-attach jobs: {e}")
        acting.house(target=_resume_watches, args=(plugin_loader, settings), name='wwm-watch-resume', daemon=True).start()
    try:
        from core.devices import voice
        from wakeword_maker import watch
        voice.room_sink = watch.sink          # a board pushing its room (capture.c) lands in the watch on that device
    except Exception as e:
        logger.debug(f"[WWM] room sink: {e}")


def _resume_door(plugin_loader):
    """`watch_resume` out of the routes namespace. A route row is a tuple whose shape is the loader's (it grew an
    options dict at the end on 2026-10-14, and the resume silently never ran): the handler is the callable in it."""
    for row in (getattr(plugin_loader, '_routes', {}) or {}).get(PLUGIN_DIR.name) or []:
        for x in (row if isinstance(row, (tuple, list)) else [row]):
            fn = getattr(x, '__globals__', {}).get('watch_resume') if callable(x) else None
            if fn:
                return fn
    return None


def _resume_watches(plugin_loader, settings):
    """The route handlers are exec'd into one namespace by the plugin loader; `watch_resume` lives there. Find it
    through any registered handler and let it rebuild a satellite watch a reload or restart interrupted (a watch is
    a thread, jobs are processes)."""
    for _ in range(60):                                  # up to ten minutes: a paused loop may be mid-chunk (300 s on a Pi)
        resume = _resume_door(plugin_loader)
        if resume is not None:
            try:
                got, busy = resume(settings)
                if got:
                    logger.info(f"[WWM] resumed room watch: {', '.join(got)}")
                if not busy:
                    return
            except Exception as e:
                logger.warning(f"[WWM] watch resume: {e}")
                return
        time.sleep(10)


def stop():
    from wakeword_maker import watch
    jobs.detach_all()       # this module's tails stop following and promoting; the next load attaches its own
    watch.pause_all()       # a room watch is a thread: it pauses here and resumes on the next load
    try:
        from core.devices import voice
        if getattr(voice, 'room_sink', None) is watch.sink:
            voice.room_sink = None          # with no plugin loaded, a pushing board is told to stop
    except Exception:
        pass
    sampler_client.stop()   # the jobs keep running on purpose; the sampler is a helper and goes with the plugin
