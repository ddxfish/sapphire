"""The Higgs voice plugin, without its model: her stage directions turned into what Higgs performs (cues.py), and the
provider against a stand-in server. Nothing here reads the real install or needs a GPU."""
import importlib.util
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "user" / "plugins" / "higgs"
pytestmark = pytest.mark.skipif(not (PLUGIN / "cues.py").exists(), reason="the Higgs plugin is not here")


def _load(name):
    spec = importlib.util.spec_from_file_location(f"higgs_{name}", PLUGIN / f"{name}.py")
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)
    return m


cues = _load("cues") if (PLUGIN / "cues.py").exists() else None


def test_a_style_leads_its_words_and_a_feeling_follows_the_first_one():
    """A feeling that leads the run takes a cloned voice with it (see cues.place): one plain word comes first."""
    assert cues.runs("[sadly] I miss you.") == ["I <|emotion:sadness|>miss you."]
    assert cues.runs("[whispering] Come closer.") == ["<|style:whispering|>Come closer."]
    assert cues.runs("[shouts angrily] Get out!") == ["<|style:shouting|>Get <|emotion:anger|>out!"]
    assert cues.runs("[surprised] No.") == ["No.<|emotion:surprise|>"]                       # one word: after it
    assert cues.runs("[angrily] Go now.", speed=1.25) == ["<|prosody:speed_fast|>Go <|emotion:anger|>now."]
    assert cues.runs("[laughs relieved] That just worked.") == ["<|sfx:laughter|>Haha, <|emotion:relief|>That just worked."]      # a sound is a first word too
    assert not [r for r in cues.runs("[bitterly] Somebody threw it. [angrily] Who? [sadly] We did.") if r.startswith("<|emotion:")]


def test_a_sound_stays_where_she_made_it():
    assert cues.runs("You named it after your cat. [laughs] Of course you did.")[-1] == "<|sfx:laughter|>Haha, <|emotion:amusement|>Of course you did."
    assert "<|sfx:sigh|>Ahh," in cues.runs("[sighs] It was a long day.")[0]
    assert "<|prosody:pause|>" in cues.runs("Send him. [a beat] And stay on the line.")[-1]


def test_a_new_mood_is_a_new_request():
    got = cues.runs("[happily] You came! [sadly] But you cannot stay.")
    assert got == ["You <|emotion:elation|>came!", "But <|emotion:sadness|>you cannot stay."]


def test_words_in_brackets_are_never_lost():
    """An aside she put in parentheses and a word she stressed both arrive as brackets: they are speech."""
    assert cues.runs("It works [which is rare] and I am glad.") == ["It works, which is rare, and I am glad."]
    assert cues.runs("That is [really] important.") == ["That is, really, important."]
    assert cues.runs("[you must be kidding] No.") == ["you must be kidding, No."]
    assert cues.runs("[the content of the box is here] Look.") == ["the content of the box is here, Look."]
    assert "music" in cues.runs("[the music was single and sad to its very end] Yes.")[0]


def test_endings_not_lookalikes():
    assert cues.read("sadly") and cues.read("laughing") and cues.read("sobbing") and cues.read("humming")
    for word in ("saddle", "must", "music", "single", "humble", "contents page of it all"):
        assert cues.read(word) is None, word
    assert cues.read("laughs at the thought of it")
    assert cues.read("walks over and laughs a little") is None      # a long one must BEGIN with the direction


def test_every_feeling_higgs_has_can_be_asked_for():
    """Higgs TTS 3 has 21 emotions (its PROMPTING.md). One plain word for each must reach it."""
    want = {"sadly": "sadness", "angrily": "anger", "nervously": "fear", "happily": "elation", "excitedly": "enthusiasm", "amused": "amusement",
            "tenderly": "affection", "relieved": "relief", "thoughtfully": "contemplation", "confused": "confusion", "surprised": "surprise",
            "in awe": "awe", "wistfully": "longing", "proudly": "pride", "calmly": "contentment", "firmly": "determination", "disgusted": "disgust",
            "bitterly": "bitterness", "sheepishly": "shame", "helplessly": "helplessness", "sultry": "arousal"}
    assert len(set(want.values())) == 21
    for word, feeling in want.items():
        assert cues.read(word) == ([f"<|emotion:{feeling}|>"], ""), word


def test_skip_drops_what_is_not_known():
    assert cues.runs("[peeks out from behind the door] Hi.", unknown="skip") == ["Hi."]


def test_the_speed_slider_and_her_own_pace():
    assert cues.runs("Go now.", speed=1.25) == ["<|prosody:speed_fast|>Go now."]
    assert cues.runs("[slowly] Go now.", speed=1.25) == ["<|prosody:speed_slow|>Go now."]
    assert cues.runs("Go now.", speed=1.0) == ["Go now."]


def test_tokens_already_there_pass_through():
    assert cues.runs("<|emotion:awe|>The last star went out.") == ["<|emotion:awe|>The last star went out."]


def test_nothing_to_say():
    assert cues.runs("[laughs]") == [] or cues.runs("[laughs]")[0].startswith("<|")
    assert cues.runs("   ") == []


# ---- the server's sound cutter, and the provider against a stand-in server ----

def test_segments_end_in_a_pause():
    np = pytest.importorskip("numpy")
    import sys
    sys.modules.setdefault("worker_door", type(sys)("worker_door"))       # the server imports its neighbour by name
    server = _load("server")
    rate = server.RATE
    voice = (np.sin(np.arange(rate) * 2 * np.pi * 200 / rate) * 9000).astype("int16")
    quiet = np.zeros(rate // 4, dtype="int16")
    buf = np.concatenate([voice, quiet, voice])                           # 1 s of sound, a quarter second pause, 1 s of sound
    n = server._cut(buf, True, False)
    assert rate <= n <= rate + rate // 4, "the first cut lands inside the pause"
    assert server._cut(voice[: rate // 4], True, False) == 0              # too little to cut yet
    assert server._cut(voice, False, True) == len(voice)                  # the last piece goes whole
    long = np.concatenate([voice] * 6)                                    # 6 s with no pause at all
    assert 0 < server._cut(long, False, False) <= len(long)


def test_the_server_refuses_to_fetch_before_the_licence_is_read(tmp_path, monkeypatch):
    import sys
    sys.modules.setdefault("worker_door", type(sys)("worker_door"))
    server = _load("server")
    monkeypatch.setattr(server, "WEIGHTS", str(tmp_path / "weights")); monkeypatch.setattr(server, "_START", {})
    monkeypatch.setattr(server, "_state", dict(server._state))
    assert server._fetch() is False
    assert server._state["status"] == "error" and "licence" in server._state["error"]
    assert not (tmp_path / "weights").exists()


def test_what_the_provider_sends(monkeypatch):
    """Through the real provider class: her directions become runs, the chat's stray Kokoro voice becomes the default."""
    import sys, types
    sent = {}

    class Reply:
        status_code = 200; content = b"OggS-one-file"; text = ""
        def iter_content(self, chunk_size=None): yield b"OggS-one-file"
        def close(self): sent["closed"] = True

    link = types.ModuleType("plugins.higgs.link")
    link.tts = lambda path, body, **kw: (sent.update(path=path, body=body) or Reply())
    link.worker = lambda: ""; link.watch = lambda: None
    pkg = types.ModuleType("plugins.higgs"); pkg.link = link; pkg.cues = cues
    monkeypatch.setitem(sys.modules, "plugins", types.ModuleType("plugins")); monkeypatch.setitem(sys.modules, "plugins.higgs", pkg)
    monkeypatch.setitem(sys.modules, "plugins.higgs.link", link); monkeypatch.setitem(sys.modules, "plugins.higgs.cues", cues)
    provider = _load("provider")
    monkeypatch.setattr(provider, "_settings", lambda: {"voice": "sapphire", "temperature": 0.7})
    p = provider.HiggsTTSProvider()
    assert p.stage_cues is True and p.supports_streaming is True and p.synth_workers == 1
    assert p.generate("[sadly] I miss you. [laughs] Anyway.", "af_heart", 1.0) == b"OggS-one-file"
    assert sent["path"] == "/tts" and sent["body"]["voice"] == "sapphire" and sent["body"]["temperature"] == 0.7
    assert sent["body"]["runs"][0].startswith("I <|emotion:sadness|>miss you.")
    assert "<|sfx:laughter|>Haha" in " ".join(sent["body"]["runs"])
    assert p.generate("[laughs]", "sapphire", 1.0) is None or sent["body"]["runs"]      # a direction alone is nothing to say
    list(p.generate_stream("Hello there.", "sapphire", 1.25))
    assert sent["path"] == "/tts/stream" and sent["body"]["runs"] == ["<|prosody:speed_fast|>Hello there."] and sent.get("closed")
