# core/decisions/guard.py - the cost caps and the decision log.
#
# Caps (Krem, 2026-12-19): cloud deciders only (a local one costs nothing but
# heat). Past DECISION_SOFT_CAP calls in a minute, a warning row in the
# notification center (at most one per ten minutes); at DECISION_HARD_CAP the
# door refuses until the minute's window drains. 0 turns a cap off.
#
# Log (Krem, 2026-12-19): recorded, OFF by default (DECISION_LOG). One JSON
# line per decision under user/decisions/YYYY-MM.jsonl, for training a decision
# model on our own picks later. A private turn is never written. A month's file
# stops at LOG_MAX_MB with one notification row: a plugin that loops, or a
# year of a busy one, must not fill the disk (the files are in every backup
# too; `decisions` in Settings > Backup's exclusions leaves them out).
import json
import logging
import threading
import time
from collections import deque

import config
from core.decisions.base import DecisionError

logger = logging.getLogger(__name__)

WINDOW_S = 60.0
SOFT_EVERY_S = 600.0
LOG_MAX_MB = 100

_lock = threading.Lock()
_calls = deque()                 # monotonic times of the far calls in the last minute
_soft_said = 0.0                 # when the soft warning last went out
_hard_said = 0.0
_full_said = ''                  # the month file whose "log is full" row went out (once: every later call would raise it again)


def _cap(name, default):
    try:
        return max(0, int(getattr(config, name, default) or 0))
    except (TypeError, ValueError):
        return default


def _say(title, body, level, key):
    try:
        from core.notify import notify
        notify(title, level=level, body=body, source='decisions', key=key,
               go={'view': 'settings', 'tab': 'decision'})
    except Exception as e:
        logger.warning(f"[DECISIONS] {title}: {body} (notify failed: {e})")


def admit(far: bool):
    """Count one call; refuse it at the hard cap. Local calls pass uncounted."""
    global _soft_said, _hard_said
    if not far:
        return
    soft, hard = _cap('DECISION_SOFT_CAP', 120), _cap('DECISION_HARD_CAP', 600)
    now = time.monotonic()
    with _lock:
        while _calls and now - _calls[0] > WINDOW_S:
            _calls.popleft()
        n = len(_calls)
        if hard and n >= hard:
            refuse = now - _hard_said > WINDOW_S
            if refuse:
                _hard_said = now
        else:
            refuse = None
            _calls.append(now)
            n += 1
            warn = soft and n >= soft and now - _soft_said > SOFT_EVERY_S
            if warn:
                _soft_said = now
    if refuse is not None:
        if refuse:
            logger.warning(f"[DECISIONS] hard cap: {hard} cloud decisions in a minute, refusing")
            _say('Decisions: hard cap reached', f"{hard} cloud decisions in the last minute. Calls are refused "
                 "until the minute passes. Something may be looping; raise DECISION_HARD_CAP if it is meant.",
                 'error', 'decision-hard-cap')
        raise DecisionError(f"the hard cap of {hard} cloud decisions a minute is reached")
    if warn:
        logger.warning(f"[DECISIONS] soft cap: {n} cloud decisions in a minute")
        _say('Decisions: busy on a cloud provider', f"{n} cloud decisions in the last minute (warning at {soft}, "
             f"refused at {hard or 'no cap'}). Each one is billed.", 'warning', 'decision-soft-cap')


def rate() -> int:
    """Cloud calls in the last minute."""
    now = time.monotonic()
    with _lock:
        return sum(1 for t in _calls if now - t <= WINDOW_S)


def log(caller, provider, state, questions, answers, images=0):
    """One line in the decision log, when DECISION_LOG is on. Never raises."""
    if not getattr(config, 'DECISION_LOG', False):
        return
    try:
        from core import paths
        d = paths.user('decisions')
        d.mkdir(parents=True, exist_ok=True)
        row = {'ts': time.time(), 'caller': caller or '', 'provider': provider, 'state': state,
               'questions': questions, 'answers': answers, 'images': images}
        path = d / time.strftime('%Y-%m.jsonl')
        if path.exists() and path.stat().st_size >= LOG_MAX_MB * 1024 * 1024:
            global _full_said
            if _full_said == path.name:
                return
            _full_said = path.name
            _say('Decisions: this month\'s log is full',
                 f"{path.name} reached {LOG_MAX_MB} MB, so decisions are not being recorded until next month. "
                 "Move the file away to go on, or turn the log off (Settings > Decisions > Advanced).",
                 'warning', 'decision-log-full')
            return
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(row, ensure_ascii=False, default=str) + '\n')
    except Exception as e:
        logger.debug(f"[DECISIONS] log skipped: {e}")


def _reset_for_tests():
    global _soft_said, _hard_said, _full_said
    with _lock:
        _calls.clear()
        _soft_said = _hard_said = 0.0
        _full_said = ''
