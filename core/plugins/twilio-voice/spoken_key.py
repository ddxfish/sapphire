# spoken_key.py - a key said aloud on a line that somebody else can hear.
"""Checking a spoken key that is different every time it is used.

A phone line is heard by the carrier, by anything on the wire, by the model
that answers and by the chat's own history. A fixed passphrase said once
belongs to all of them. The two kinds of key here change with every use:

  authenticator   the six digits an authenticator app shows (RFC 6238, the
                  defaults every app reads from a QR code). A code is taken
                  once.

  mental key      a phrase of 31 or more words the person knows by heart.
                  They say three things: the word of the day (on the 16th,
                  word 16), the word of the hour (13:00 = word 13, midnight
                  = word 24) and the count (1 for the first key of that
                  hour, 2 for the second).
                  THE COUNT ALSO MOVES THE HOUR WORD: the second key of an
                  hour uses the word after the hour's, the third the one
                  after that. A count that was only said would be no key at
                  all: whoever heard "... 1" says "... 2".

What a mental key does NOT do. Every call gives two of its words away with
their places, and the same day and hour ask for the same words next month.
Someone who hears every call has the phrase in about a month; a phrase from
a well-known text is found from two words. It stops a recording from being
played back and it stops strangers. The authenticator is the one that holds
against a listener who keeps listening.

CORE-BOUND. Nothing here is about Twilio: it imports nothing from the plugin
and keeps no state (the caller holds what was used, and passes it in). It
lives in the plugin while core is locked for 2.18 and moves to core as it
is, with tests/test_spoken_key.py.
"""
import base64
import difflib
import hashlib
import hmac
import io
import re
import secrets
import struct
from datetime import timedelta
from urllib.parse import quote

MIN_WORDS = 31                      # one word for every day of the longest month
STEP = 30                           # seconds an authenticator code lasts
GRACE = timedelta(minutes=2)        # this far into an hour, the hour before still counts
MAX_FAILS = 6                       # wrong keys on one rule ...
FAIL_WINDOW = 3600.0                # ... within this many seconds close it to every caller

# Number words, and what a speech engine writes for them.
_NUMBERS = {"zero": 0, "oh": 0, "one": 1, "won": 1, "two": 2, "to": 2, "too": 2, "three": 3,
            "four": 4, "for": 4, "fore": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "ate": 8,
            "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}

# What a very short word is heard as on a phone line. A word of three letters
# or fewer is matched by these and by nothing looser: it is a weak place in a
# phrase either way, and the phrase's own page says so.
_SOUNDS = [{"a", "eh", "ay", "hey", "uh", "ah", "eight"}, {"i", "eye", "aye", "hi"},
           {"the", "thee", "da", "duh"}, {"of", "off", "uh"}, {"in", "inn", "an", "and", "on"},
           {"it", "at", "eat"}, {"is", "his", "as", "its"}, {"be", "bee"}, {"we", "wee"},
           {"or", "oar", "are", "our", "hour"}, {"no", "know", "now"}, {"by", "bye", "buy"},
           {"you", "u", "yew"}, {"he", "hey"}, {"so", "sew"}, {"see", "sea"}, {"oh", "owe", "o"},
           {"not", "knot"}, {"but", "butt"}, {"if", "of"}, {"was", "wuz", "what"}, {"had", "head", "add"},
           {"him", "hymn"}, {"her", "hear", "here"}, {"all", "awl", "owl"}, {"one", "won"}]


class QRUnavailable(Exception):
    """segno is not installed. The message is fit to show."""


# ── words ──

def _plain(text) -> str:
    text = str(text or "").lower().replace("'", "").replace("\u2019", "")
    return re.sub(r"[\u2012-\u2015]|--+", " ", text)       # a dash between two words is a space


def words(phrase) -> list:
    """The phrase as its owner counts it: one word for each run of letters
    between spaces ("well-known" is one, "don't" is one)."""
    out = []
    for word in _plain(phrase).split():
        word = re.sub(r"[\W_]+", "", word)
        if word:
            out.append(word)
    return out


def heard(text) -> list:
    """What was said, as tokens: words, and numbers apart from any letters a
    speech engine glued them to ("gone1" is "gone", "1")."""
    return re.findall(r"[^\W\d_]+|\d+", _plain(text))


def _number(token):
    if token.isdigit():
        return int(token)
    return _NUMBERS.get(token)


def _forms(token) -> set:
    """A token and, for a number, every way it is written (8, eight, ate)."""
    n = _number(token)
    if n is None:
        return {token}
    return {token, str(n)} | {w for w, v in _NUMBERS.items() if v == n}


def _same(said, word) -> bool:
    """Is this the word, as a phone line carries it?"""
    for form in _forms(said):
        if form == word:
            return True
        if len(word) <= 3:
            if any(form in group and word in group for group in _SOUNDS):
                return True
        elif difflib.SequenceMatcher(None, form, word).ratio() >= 0.8:
            return True
    return False


def weak(word) -> str:
    """Why a word is a weak place in a phrase, or ''."""
    if any(c.isdigit() for c in word):
        return "has a number in it"
    if word in _NUMBERS:
        return "sounds like a number"
    if len(word) <= 3:
        return "short"
    return ""


def positions(now, n: int, count: int) -> tuple:
    """(day word, hour word) of the n-th key of this hour, counted from 1, in
    a phrase of `count` words."""
    day = (now.day - 1) % count + 1
    hour = ((now.hour or 24) - 1 + (n - 1)) % count + 1
    return day, hour


def phrase_report(phrase, now=None) -> dict:
    """How a phrase is counted, for the page it is typed on: every word with
    its number and why it is weak, and (with `now`) which two are asked for
    at this moment."""
    listed = words(phrase)
    out = {"ok": len(listed) >= MIN_WORDS, "count": len(listed), "error": "",
           "words": [{"n": i, "word": w, "weak": weak(w)} for i, w in enumerate(listed, 1)]}
    if not out["ok"]:
        out["error"] = (f"A mental key needs {MIN_WORDS} words or more, one for every day of the month. "
                        f"This has {len(listed)}.")
    elif now is not None:
        out["day"], out["hour"] = positions(now, 1, len(listed))
    return out


# ── the mental key ──

def _two_words(rest, day_word, hour_word) -> bool:
    """Do the tokens END with the day word and then the hour word? Each may
    have been heard as two ("moon light"). Anything before them is the
    caller's lead-in and is not looked at: a caller cannot say many words
    and hope two of them fit."""
    for h in (1, 2):
        for d in (1, 2):
            if len(rest) < h + d:
                continue
            cut = len(rest) - h
            if _same("".join(rest[cut:]), hour_word) and _same("".join(rest[cut - d:cut]), day_word):
                return True
    return False


def slot_of(moment) -> str:
    """The name of an hour, as the count of its used keys is kept."""
    return moment.strftime("%Y-%m-%d %H")


def mental_slot(spoken, phrase, now, used: dict):
    """The hour a spoken mental key is good for (its slot_of name), or None.
    `used`: {hour name: how many keys were taken in it}. The caller of this
    adds one to that hour before it lets anyone in."""
    listed = words(phrase)
    tokens = heard(spoken)
    if len(listed) < MIN_WORDS or len(tokens) < 3:
        return None
    said = _number(tokens[-1])
    if said is None:
        return None
    moments = [now]
    if (now - GRACE).hour != now.hour:
        moments.append(now - GRACE)
    for moment in moments:
        slot = slot_of(moment)
        try:
            n = int((used or {}).get(slot, 0)) + 1
        except (TypeError, ValueError):
            return None                 # a count that cannot be read: no key is taken on a guess
        if said != n:
            continue
        day, hour = positions(moment, n, len(listed))
        if _two_words(tokens[:-1], listed[day - 1], listed[hour - 1]):
            return slot
    return None


# ── the authenticator ──

def new_seed() -> str:
    """A new secret for an authenticator app, as the app writes it (base32)."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii")


def _seed_bytes(seed) -> bytes:
    text = re.sub(r"[\s-]", "", str(seed or "")).upper()
    if len(text) < 16:
        raise ValueError("not an authenticator secret")
    return base64.b32decode(text + "=" * (-len(text) % 8))


def seed_ok(seed) -> bool:
    try:
        return bool(_seed_bytes(seed))
    except Exception:
        return False


def code_at(seed, step: int) -> str:
    """The six digits of one 30-second step."""
    mac = hmac.new(_seed_bytes(seed), struct.pack(">Q", step), hashlib.sha1).digest()
    at = mac[-1] & 0x0F
    return "%06d" % ((struct.unpack(">I", mac[at:at + 4])[0] & 0x7FFFFFFF) % 1000000)


def said_digits(spoken) -> str:
    """The digits at the end of what was said: "the code is four eight one,
    903" is "481903"."""
    out = []
    for token in reversed(heard(spoken)):
        if token.isdigit():
            out.append(token)
        elif _NUMBERS.get(token, 10) < 10:
            out.append(str(_NUMBERS[token]))
        else:
            break
    return "".join(reversed(out))


def code_step(spoken, seed, now_ts: float, last_step=0):
    """The step a spoken code belongs to, or None. This step, the one before
    and the one after are tried (a code is read off a screen and said aloud),
    and never a step at or before `last_step`, the last one taken: a code
    opens once."""
    digits = said_digits(spoken)
    if len(digits) < 6:
        return None
    digits = digits[-6:]
    try:
        last = int(last_step or 0)
        current = int(now_ts // STEP)
        for step in (current, current - 1, current + 1):
            if step > last and hmac.compare_digest(code_at(seed, step), digits):
                return step
    except Exception:
        return None                     # a secret that cannot be read opens nothing
    return None


def otpauth_uri(seed, account: str, issuer: str = "Sapphire") -> str:
    """The text inside the QR code an authenticator app scans."""
    return (f"otpauth://totp/{quote(issuer)}:{quote(account or 'phone')}"
            f"?secret={quote(str(seed))}&issuer={quote(issuer)}")


def png(text, scale: int = 6) -> bytes:
    """A QR code of `text` as PNG bytes: black on white with the quiet border
    a scanner needs, so it reads on a dark theme too."""
    try:
        import segno
    except ImportError:
        raise QRUnavailable("The QR code maker (the 'segno' package) is not installed.")
    out = io.BytesIO()
    segno.make(text, error="m", micro=False).save(
        out, kind="png", scale=scale, border=4, dark="#000", light="#fff")
    return out.getvalue()


# ── wrong keys, across calls ──

def recent_fails(fails, now_ts: float) -> list:
    """The wrong keys that still count: those of the last FAIL_WINDOW."""
    return [t for t in (fails or [])
            if isinstance(t, (int, float)) and not isinstance(t, bool) and now_ts - FAIL_WINDOW < t <= now_ts]


def closed(fails, now_ts: float) -> bool:
    """Too many wrong keys lately: nobody is let in until they age out. Three
    tries a call was the only limit, and a new call had three more."""
    return len(recent_fails(fails, now_ts)) >= MAX_FAILS
