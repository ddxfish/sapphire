"""spoken_key.py: keys said aloud that are different every time (2026-12-17).

The module is core-bound: it imports nothing from the plugin and holds no
state. These tests move with it.
"""
import base64
import importlib.util
from datetime import datetime
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "spoken_key.py"
_spec = importlib.util.spec_from_file_location("twilio_spoken_key_undertest", _PATH)
sk = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sk)

# 40 words, numbered as their owner counts them: pebble is 16, meadow 13, nectar 14, xylem 24, eagle 31.
PHRASE = ("amber brook cedar delta ember fable grove harbor island jungle kettle lantern meadow nectar orchard "
          "pebble quartz ripple saddle timber umbrella velvet walnut xylem yonder zephyr anchor basket candle "
          "dagger eagle falcon garnet hammer indigo jasper kernel ladder magnet needle")
AT = datetime(2026, 12, 16, 13, 30)                  # the 16th, 13:30
HOUR = "2026-12-16 13"


def test_the_module_stands_alone():
    """Core-bound: nothing of the plugin's, and nothing of Sapphire's at import."""
    src = _PATH.read_text(encoding="utf-8")
    assert "from core" not in src and "import core" not in src and "from ." not in src and "plugins." not in src


# ── how a phrase is counted ──

def test_every_word_counts_and_punctuation_does_not():
    assert sk.words("It was the best of times, it was the worst -- of times.") == \
        ["it", "was", "the", "best", "of", "times", "it", "was", "the", "worst", "of", "times"]
    assert sk.words("well-known, don't; O'Brien—said") == ["wellknown", "dont", "obrien", "said"]
    assert sk.words("") == [] and sk.words(None) == []


def test_the_report_numbers_every_word_and_says_which_are_weak():
    rep = sk.phrase_report(PHRASE.replace("cedar", "a").replace("delta", "two"), AT)
    assert rep["ok"] is True and rep["count"] == 40 and rep["error"] == ""
    assert rep["words"][0] == {"n": 1, "word": "amber", "weak": ""}
    assert rep["words"][2] == {"n": 3, "word": "a", "weak": "short"}
    assert rep["words"][3]["weak"] == "sounds like a number"
    assert (rep["day"], rep["hour"]) == (16, 13)


def test_a_phrase_shorter_than_a_month_is_refused_in_words():
    rep = sk.phrase_report("only five words in this")
    assert rep["ok"] is False and "31 words" in rep["error"] and "This has 5" in rep["error"]
    assert sk.mental_slot("only five 1", "only five words in this", AT, {}) is None


@pytest.mark.parametrize("when,n,expect", [
    (datetime(2026, 12, 16, 13, 0), 1, (16, 13)),
    (datetime(2026, 12, 16, 13, 0), 2, (16, 14)),       # the second key of the hour: the next word
    (datetime(2026, 12, 1, 1, 0), 1, (1, 1)),
    (datetime(2026, 12, 31, 0, 5), 1, (31, 24)),        # midnight is word 24
    (datetime(2026, 12, 31, 23, 59), 1, (31, 23)),
    (datetime(2026, 12, 31, 0, 5), 20, (31, 3)),        # past the end of 40 words: round to the start
])
def test_the_two_places_asked_for(when, n, expect):
    assert sk.positions(when, n, 40) == expect


# ── the mental key ──

def test_the_day_word_the_hour_word_and_the_count():
    assert sk.mental_slot("pebble meadow 1", PHRASE, AT, {}) == HOUR
    assert sk.mental_slot("Pebble, Meadow one.", PHRASE, AT, {}) == HOUR
    assert sk.mental_slot("the key is pebble meadow 1", PHRASE, AT, {}) == HOUR


@pytest.mark.parametrize("spoken", [
    "pebble meadow",            # no count
    "pebble meadow 2",          # the wrong count
    "meadow pebble 1",          # the wrong order
    "pebble nectar 1",          # the next hour's word
    "quartz meadow 1",          # tomorrow's word
    "pebble amber meadow 1",    # the two words must END what is said: no spraying
    "amber brook cedar delta ember fable grove harbor island pebble jungle meadow 1",
    "1", "", "meadow 1",
])
def test_what_is_not_the_key(spoken):
    assert sk.mental_slot(spoken, PHRASE, AT, {}) is None


def test_a_second_key_in_the_hour_moves_the_hour_word():
    """A count that was only SAID is no key: whoever heard "... 1" says "... 2"."""
    used = {HOUR: 1}
    assert sk.mental_slot("pebble meadow 1", PHRASE, AT, used) is None, "the key just heard, played back"
    assert sk.mental_slot("pebble meadow 2", PHRASE, AT, used) is None, "the key just heard, plus one"
    assert sk.mental_slot("pebble nectar 2", PHRASE, AT, used) == HOUR
    assert sk.mental_slot("pebble orchard 3", PHRASE, AT, {HOUR: 2}) == HOUR


def test_a_phone_line_garbles_and_the_key_still_fits():
    assert sk.mental_slot("peble medow 1", PHRASE, AT, {}) == HOUR, "a letter lost in each word"
    assert sk.mental_slot("pedal shadow 1", PHRASE, AT, {}) is None, "and not just any word that sounds near"
    assert sk.mental_slot("peb ble mea dow 1", PHRASE, AT, {}) == HOUR, "a word heard as two"
    assert sk.mental_slot("pebble meadow1", PHRASE, AT, {}) == HOUR, "the count glued to the word"
    assert sk.mental_slot("pebble meadow won", PHRASE, AT, {}) == HOUR


@pytest.mark.parametrize("said", ["a", "eh", "hey", "eight", "8"])
def test_a_tiny_word_is_matched_by_what_it_is_heard_as(said):
    phrase = PHRASE.replace("pebble", "a")
    assert sk.mental_slot(f"{said} meadow 1", phrase, AT, {}) == HOUR
    assert sk.mental_slot("the meadow 1", phrase, AT, {}) is None


def test_a_number_word_in_the_phrase_is_any_way_that_number_is_written():
    phrase = PHRASE.replace("meadow", "for")
    for said in ("for", "four", "4"):
        assert sk.mental_slot(f"pebble {said} 1", phrase, AT, {}) == HOUR


def test_the_hour_just_ended_still_counts_for_two_minutes():
    assert sk.mental_slot("pebble meadow 1", PHRASE, datetime(2026, 12, 16, 14, 1), {}) == HOUR
    assert sk.mental_slot("pebble nectar 1", PHRASE, datetime(2026, 12, 16, 14, 1), {}) == "2026-12-16 14"
    assert sk.mental_slot("pebble meadow 1", PHRASE, datetime(2026, 12, 16, 14, 3), {}) is None
    # ... and over midnight, the day before
    assert sk.mental_slot("pebble walnut 1", PHRASE, datetime(2026, 12, 17, 0, 1), {}) == "2026-12-16 23"


def test_a_count_that_cannot_be_read_takes_no_key():
    assert sk.mental_slot("pebble meadow 1", PHRASE, AT, {HOUR: "many"}) is None


# ── the authenticator (RFC 6238, appendix B, SHA-1) ──

SEED = base64.b32encode(b"12345678901234567890").decode()


@pytest.mark.parametrize("ts,code", [(59, "287082"), (1111111109, "081804"), (1111111111, "050471"),
                                     (1234567890, "005924"), (2000000000, "279037")])
def test_the_codes_are_the_standards(ts, code):
    assert sk.code_at(SEED, ts // 30) == code


def test_a_code_is_read_aloud_in_many_ways():
    for spoken in ("287082", "287 082", "two eight seven zero eight two", "the code is 2 8 7 oh 8 2",
                   "Two, eight, seven. Zero eight two."):
        assert sk.code_step(spoken, SEED, 59) == 1, spoken
    assert sk.said_digits("for the code 287082") == "287082"


def test_a_code_opens_for_its_step_and_the_ones_beside_it_and_once():
    assert sk.code_step("287082", SEED, 59 + 30) == 1, "read off the screen a moment ago"
    assert sk.code_step("287082", SEED, 59 - 30) == 1, "the phone's clock runs a little ahead"
    assert sk.code_step("287082", SEED, 59 + 60) is None
    assert sk.code_step("287082", SEED, 59, last_step=1) is None, "taken once: the same code again opens nothing"
    assert sk.code_step("287082", SEED, 59, last_step=5) is None, "nor a code from before the last one taken"


@pytest.mark.parametrize("spoken", ["287083", "28708", "", "pebble meadow 1", "alligator three"])
def test_what_is_not_a_code(spoken):
    assert sk.code_step(spoken, SEED, 59) is None


def test_a_secret_that_cannot_be_read_opens_nothing():
    for seed in ("", None, "locked-set-a-new-one-AbC123", "not base32 !!"):
        assert sk.code_step("287082", seed, 59) is None
        assert sk.seed_ok(seed) is False


def test_a_new_secret_is_one_an_app_takes():
    a, b = sk.new_seed(), sk.new_seed()
    assert a != b and len(a) == 32 and sk.seed_ok(a)
    uri = sk.otpauth_uri(a, "+1 555 123 4567")
    assert uri.startswith("otpauth://totp/Sapphire:%2B1%20555%20123%204567?secret=" + a) and uri.endswith("&issuer=Sapphire")
    assert sk.code_step(sk.code_at(a, 100), a, 100 * 30) == 100


def test_the_qr_code_is_a_png_or_says_what_is_missing():
    try:
        picture = sk.png("otpauth://totp/Sapphire:test?secret=" + SEED)
    except sk.QRUnavailable as e:
        assert "segno" in str(e)
    else:
        assert picture[:8] == b"\x89PNG\r\n\x1a\n"


# ── wrong keys, across calls ──

def test_six_wrong_keys_in_an_hour_close_a_rule_and_they_age_out():
    now = 10_000.0
    fails = [now - 60 * i for i in range(5)]
    assert sk.closed(fails, now) is False
    assert sk.closed(fails + [now], now) is True
    assert sk.closed(fails + [now], now + 3600) is False, "an hour later"
    assert sk.recent_fails([now - 4000, now - 10, "x", None, True, now + 500], now) == [now - 10]
