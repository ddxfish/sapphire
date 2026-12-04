"""post_stt hook — every line spoken on a phone call says where it came from.

A call can run in a saved chat she also has typed and desk-mic turns in. With
nothing on the line itself she could not tell the phone from her own chat, in
the moment or reading the history later. So each caller utterance is saved
with one line above it, the way a device's voice is
(core/devices/voice.origin_line):

    [Phone call from +15551234567 (number matches contact Fishy, not verified)]
    what they said

It states ambient facts only (the number, a People match from the call chat's
own scope, whether a passphrase was accepted) and never reads the caller's
words. What the stamp MEANS, and the conduct rails, ride the ghost
(hooks/phone_context.py), per turn and unsaved.

Gated twice: the chat must be hosting a live call (system._twilio_active_calls)
and the words must come from a bound session (`lane` = call: one per chat, so
it is that call's). A desk mic or a device heard in the same chat mid-call is
not stamped.
"""


def _clean(text):
    return " ".join(str(text or "").replace("[", "(").replace("]", ")").split())


def line(call):
    """The stamp for one call record (daemon _on_call)."""
    who = _clean(call.get("caller")) or "an unknown number"
    name = _clean(call.get("caller_name"))
    if call.get("direction") == "outbound":
        return f"[Phone call you placed to {name + ', ' if name else ''}{who}]"
    if call.get("verified"):
        tag = f"{name}, verified by passphrase" if name else "verified by passphrase"
    else:
        tag = f"number matches contact {name}" if name else "no matching contact"
        tag += ", not verified" if call.get("public", True) else ", trusted line"
    return f"[Phone call from {who} ({tag})]"


def post_stt(event):
    meta = event.metadata or {}
    system = meta.get("system")
    chat = getattr(event, "chat_name", None)
    if not system or not chat or meta.get("lane") != "call":
        return
    calls = getattr(system, "_twilio_active_calls", None)
    call = calls.get(chat) if calls else None
    if not call:
        return
    text = (event.input or "").strip()
    if text:
        event.input = f"{line(call)}\n{text}"
