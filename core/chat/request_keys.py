# core/chat/request_keys.py - chat settings only code writes.
#
# A chat's settings are one dict, and most of it is the person's to set from
# the sidebar. A few keys are bookkeeping that code keeps for itself:
#
#   twilio_hold   what a phone call put aside, replayed into `toolset` and
#                 `extra_tools` when the call ends or the plugin next starts
#   extra_tools   single tools put on for a while, hidden ones included (the
#                 phone's passphrase tool)
#   room, seat, room_guest, room_sync, surface
#                 a chat room's seats and the chats behind them (core/rooms.py)
#   mode          'room', 'seat' and 'librarian' are tags code sets ('game' is
#                 the game room's own birth tag, sent by its page)
#
# The doors a REQUEST comes through took any key, so each of these could be
# forged: a `twilio_hold` sent in became, at the next plugin start, a toolset
# and hidden tools on that chat (v3 rung 4 hunt, 2026-12-05). The three store
# functions that write settings cannot refuse them, because the phone plugin
# and the rooms write through the same functions. So each request door passes
# what it was sent through from_a_request(), and new-chat defaults do too.
# The keys are DROPPED, not refused: a page that sends a chat's whole settings
# back (as read) keeps working, and the stored values stay as code left them.

CODE_ONLY = frozenset({'twilio_hold', 'extra_tools', 'room', 'seat', 'room_guest', 'room_sync', 'surface'})
CODE_ONLY_MODES = frozenset({'room', 'seat', 'librarian'})


def from_a_request(settings):
    """Chat settings as a request may set them: a copy without the keys only
    code writes. Anything that is not a dict comes back as it is."""
    if not isinstance(settings, dict):
        return settings
    return {k: v for k, v in settings.items()
            if k not in CODE_ONLY and not (k == 'mode' and v in CODE_ONLY_MODES)}
