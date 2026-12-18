"""What the Realtime rule's page asks while a caller's keys are set up.

    POST /api/plugin/twilio-voice/elevate/phrase         how a mental key's phrase is counted
    POST /api/plugin/twilio-voice/elevate/authenticator  a secret for an authenticator app, its QR code, a check

Both are for a signed-in browser only (plugin.json `browser`): a phrase and
an authenticator secret pass through them. Nothing is kept here: the page
puts them in the rule and the rule's save keeps them (core/continuity/
task_secrets.py). The checking is spoken_key.py.
"""
import base64
import logging
import time

logger = logging.getLogger(__name__)


def _sk():
    import importlib
    return importlib.import_module("plugins.twilio-voice.spoken_key")


def phrase(body=None, **_):
    """{phrase} -> {ok, count, error, words: [{n, word, weak}], day, hour}:
    every word with its number, and the two asked for right now."""
    from core import clock
    return _sk().phrase_report((body or {}).get("phrase"), clock.now())


def authenticator(body=None, **_):
    """{seed?, label?, code?} -> {ok, seed, uri, png, missing, checked}.
    No seed = a new one is made. `png` is the QR code (base64) when the QR
    maker is installed; `missing` says it is not, and the page shows the
    setup key as text. With `code`, `checked` says whether those six digits
    are the app's right now: the scan worked."""
    body = body or {}
    sk = _sk()
    seed = (body.get("seed") or "").strip() or sk.new_seed()
    if not sk.seed_ok(seed):
        return {"ok": False, "error": "This authenticator setup could not be read back. Click New setup and "
                                      "scan the new code with your app."}
    uri = sk.otpauth_uri(seed, (body.get("label") or "").strip() or "phone")
    out = {"ok": True, "seed": seed, "uri": uri, "png": None, "missing": False}
    try:
        out["png"] = base64.b64encode(sk.png(uri)).decode("ascii")
    except sk.QRUnavailable as e:
        out["missing"], out["note"] = True, str(e)
    except Exception as e:
        logger.warning(f"[TWILIO] the authenticator QR code could not be drawn: {e}")
    code = (body.get("code") or "").strip()
    if code:
        out["checked"] = sk.code_step(code, seed, time.time()) is not None
    return out
