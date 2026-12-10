# core/clock.py - the person's clock: ONE rule for "what time is it for them".
#
# USER_TIMEZONE ships as "UTC". That is the untouched default, not a choice:
# an install that never set a zone has a person who lives on this computer's
# clock. The daily compact and the calendar read "UTC" as "not set" and used
# the computer's clock; the scheduler, the time line she reads each turn, a
# task's "Current time" and her own schedule tool took it literally. So on a
# computer that is not on UTC and never chose a zone, a task set for 04:05
# fired at 04:05 UTC, her compact cut the day on local time, and she was told
# it was 09:30 while the wall said 04:30.
#
# Now every reader asks here. A zone the person chose is theirs. "UTC" (or
# nothing) is the computer's own clock. Someone who really wants UTC on a
# computer that is not on it picks "Etc/UTC".
from datetime import datetime
from typing import Optional


_unknown = set()        # zone names warned about


def zone_name() -> str:
    """The zone the person chose, or '' when none was ever chosen."""
    try:
        import config
        name = (getattr(config, 'USER_TIMEZONE', '') or '').strip()
    except Exception:
        return ''
    return '' if name.upper() == 'UTC' else name


def zone():
    """The chosen zone as a tzinfo, or None: this computer's own clock. Also
    None for a name the time zone database does not know (or no database)."""
    name = zone_name()
    if not name:
        return None
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        if name not in _unknown:            # said once: every reader falls to the computer's clock with no other sign
            _unknown.add(name)
            import logging
            logging.getLogger(__name__).warning(
                f"[CLOCK] The time zone setting '{name}' is not a zone this computer knows: "
                f"its own clock is used. Choose a zone in your profile.")
        return None


def unset() -> bool:
    """Is the person on this computer's clock because no zone was chosen?"""
    return zone() is None


def now() -> datetime:
    """Now on the person's clock, aware: in their zone, or with this
    computer's own offset when none was chosen."""
    z = zone()
    if z is not None:
        return datetime.now(z)
    return datetime.now().astimezone()


def label(moment: Optional[datetime] = None) -> str:
    """What to call the clock beside a time: the chosen zone's name, or this
    computer's own abbreviation (EST, CEST)."""
    name = zone_name() if zone() is not None else ''
    if name:
        return name
    try:
        return (moment or now()).strftime('%Z') or 'local time'
    except Exception:
        return 'local time'
