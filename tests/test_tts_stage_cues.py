"""A voice that acts (provider.stage_cues) gets her stage directions as bracket cues; every other voice
keeps what it had: the direction turned into a pause and read aloud."""
from core.tts.providers.base import BaseTTSProvider
from core.tts.streaming import SpeechChunker, _cues
from core.tts.tts_client import TTSClient


def spoken(text, style, step=5):
    c = SpeechChunker(min_chars=1, split_mode='paragraph', stage_pause_style=style)
    out = []
    for i in range(0, len(text), step):
        out += c.push(text[i:i + step])
    return ' '.join(x['text'] for x in out + c.flush())


def test_a_direction_becomes_a_cue_where_she_wrote_it():
    assert _cues("*laughs softly* I told you so.") == "[laughs softly] I told you so."
    assert _cues("Fine. (whispering) Come closer.") == "Fine. [whispering] Come closer."


def test_bold_is_emphasis_and_stays_words():
    assert _cues("That is **really** important.") == "That is really important."


def test_token_by_token_it_is_the_same():
    """A live reply arrives a few characters at a time: the cue must not depend on where the tokens break."""
    text = "Okay. *sighs* It was a long day. (whispers) But **you** are here. *laughs* Hi."
    for step in (1, 2, 3, 4, 7, 50):
        assert spoken(text, "cue", step) == "Okay. [sighs] It was a long day. [whispers] But you are here. [laughs] Hi.", step


def test_a_lone_star_is_not_a_direction():
    for step in (1, 4, 50):
        assert spoken("Two * three is six, okay.", "cue", step) == "Two three is six, okay."


def test_other_voices_are_untouched():
    assert spoken("*laughs softly* I told you so.", "comma") == spoken("*laughs softly* I told you so.", "comma")
    assert "[" not in spoken("*laughs softly* I told you so.", "comma")
    assert "laughs softly" in spoken("*laughs softly* I told you so.", "comma")
    assert BaseTTSProvider.stage_cues is False
    assert SpeechChunker(stage_pause_style="nonsense").stage_pause_style == "comma"


class _Plain(BaseTTSProvider):
    def generate(self, text, voice, speed, **kw): return b""
    def is_available(self): return True


class _Acts(_Plain):
    stage_cues = True


def _whole(provider, text):
    c = TTSClient.__new__(TTSClient); c._provider = provider
    return c._process_text_for_tts(text)


def test_the_whole_reply_cleaner_agrees():
    assert _whole(_Acts(), "*laughs softly* I told you so. (whispering) Come closer.") == "[laughs softly] I told you so. [whispering] Come closer."
    plain = _whole(_Plain(), "*laughs softly* I told you so.")
    assert "[" not in plain and "laughs softly" in plain
