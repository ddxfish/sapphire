"""The music video plugin: a video's file and its two views, the plan, the jobs, the picks and notes, her tools, the
setup checklist and its downloads. ComfyUI, the song model, the speech recogniser and every model are stand-ins, and
everything is kept in a temp dir: the real install is never read or written. Only ffmpeg is real (skipped without it)."""
import io
import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

PLUGIN = Path(__file__).resolve().parent.parent / "user" / "plugins" / "videomaker"
pytestmark = [pytest.mark.skipif(not (PLUGIN / "jobs.py").exists(), reason="the music video plugin is not here"),
              pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is not installed")]

FILE = """title: Test Song
song:
  file: true
  lyrics: |
    [Intro]

    [Verse]
    One two three four five
    Six seven eight nine ten

    [Chorus]
    Red green blue and gold
    Stay with me tonight
film: Plain test look
cast:
  her:
    ref: her
    who: a grown woman
    look: a blue dress
places:
  room: a white room
shots:
  - name: open
    at: Intro
    frame: "A white room. No people."
    action: Nothing moves.
  - name: verse
    at: Verse
    shot: medium
    frame: "A medium shot: {her} in {room}."
    action: She sings.
  - name: cut
    at: Six seven
    cutaway: 2
    frame: "A close shot of a clock. No people."
    action: The clock ticks.
  - name: chorus
    at: Chorus
    shot: close
    frame: "A close-up of {her} in {room}."
    action: She sings, smiling.
"""
WORDS = [["One", 4.0, 4.3], ["two", 4.4, 4.7], ["three", 4.8, 5.1], ["four", 5.2, 5.5], ["five", 5.6, 5.9],
         ["Six", 7.0, 7.3], ["seven", 7.4, 7.7], ["eight", 7.8, 8.1], ["nine", 8.2, 8.5], ["ten", 8.6, 8.9],
         ["Red", 12.0, 12.3], ["green", 12.4, 12.7], ["blue", 12.8, 13.1], ["and", 13.2, 13.4], ["gold", 13.5, 13.9],
         ["Stay", 15.0, 15.3], ["with", 15.4, 15.6], ["me", 15.7, 15.9], ["tonight", 16.0, 16.6]]


def png(color=(40, 90, 200), size=(64, 36)):
    from PIL import Image
    b = io.BytesIO(); Image.new("RGB", size, color).save(b, "PNG"); return b.getvalue()


class Comfy:
    """ComfyUI's client as the plugin uses it. Every graph finishes at once: a still is a plain picture, a video is a
    test pattern as long as the graph asked for."""
    url, shown = "http://127.0.0.1:8188", "http://127.0.0.1:8188"

    def __init__(self, tmp):
        self.tmp, self.runs, self.uploads, self.files, self.gate, self.models, self.paths, self.sent = tmp, [], [], {}, None, {}, {}, {}
        self.cancelled = []

    def put(self, data, name, mime=""):
        self.uploads.append(name); self.sent[name] = data; return name

    def has(self, folder): return list(self.models.get(folder, []))
    def folders(self): return dict(self.paths)
    def free(self): return True
    def cancel(self, pid): self.cancelled.append(pid)
    def stats(self): return {"system": {"comfyui_version": "0.46.0"}, "devices": [{"vram_total": 32 * 2 ** 30}]}
    def info(self): return {n: {} for n in self.nodes}

    def run(self, graph, timeout, queued=None):
        if queued: queued(f"job{len(self.runs) + 1}")
        if self.gate: self.gate.wait(20)
        kinds = {n["class_type"] for n in graph.values()}; n = len(self.runs) + 1; self.runs.append(graph)
        if "SaveAudio" in kinds:                                          # a song take: a tone of 20 s
            name = f"song{n}.flac"; f = self.tmp / name
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=20", str(f)], check=True)
            self.files[name] = f.read_bytes()
            return {"1": {"audio": [{"filename": name, "subfolder": "videomaker", "type": "output"}]}}, []
        if "RelayVSRConditioning" in kinds:                              # the sharpener: every frame of the piece it was sent, at the size asked for
            src = self.tmp / "piece.mp4"; src.write_bytes(self.sent[graph["v"]["inputs"]["file"]]); name = f"sharp{n}.mp4"; f = self.tmp / name
            got = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0", "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(src)], capture_output=True, text=True)
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size={graph['fit']['inputs']['width']}x{graph['fit']['inputs']['height']}:rate=24", "-frames:v", got.stdout.strip().split(",")[0],
                            "-pix_fmt", "yuv420p", str(f)], check=True)
            self.files[name] = f.read_bytes()
            return {"1": {"images": [{"filename": name, "subfolder": "video", "type": "output"}], "animated": [True]}}, []
        if "SaveVideo" in kinds:
            frames = graph["empty"]["inputs"]["length"]; name = f"clip{n}.mp4"; f = self.tmp / name
            subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"testsrc=size=64x36:rate=24:duration={frames / 24:.4f}", "-pix_fmt", "yuv420p", str(f)], check=True)
            self.files[name] = f.read_bytes()
            tail = [{"filename": f"tail{n}_{i}.png", "subfolder": "mvm_tail", "type": "output"} for i in range(9)]
            for t in tail: self.files[t["filename"]] = png((n, 9, 9))
            return {"1": {"images": [{"filename": name, "subfolder": "video", "type": "output"}], "animated": [True]}, "2": {"images": tail}}, []
        name = f"still{n}.png"; self.files[name] = png(((n * 53) % 255, 80, 160))
        return {"1": {"images": [{"filename": name, "subfolder": "", "type": "output"}]}}, []

    def fetch(self, item, dest=None):
        data = self.files[item["filename"]]
        if dest: Path(dest).write_bytes(data); return dest
        return data


@pytest.fixture
def mv(monkeypatch, tmp_path):
    from plugins.videomaker import director, jobs, setup, takeover
    from plugins.videomaker.engine import comfy, lib, shoot, song, thumb
    monkeypatch.setattr(lib, "DATA", tmp_path / "data"); monkeypatch.setattr(lib, "MODELS", tmp_path / "models")
    monkeypatch.setattr(takeover, "old", lambda: tmp_path / "old"); monkeypatch.setattr(takeover, "old_models", lambda: tmp_path / "old_models")      # never the real install's old plugin
    monkeypatch.setattr(takeover, "_st", {"running": False, "text": "", "done": 0, "total": 0, "error": "", "result": "", "stop": False})
    thumb.face.cache_clear(); lacking = thumb.lacking                 # no lettering fetched by another test,
    monkeypatch.setattr(thumb, "lacking", lambda: [])                 # and none to fetch: no test goes out for fonts (the one about them puts this back)
    monkeypatch.setattr(lib, "env_python", lambda: None)
    conf = {}
    monkeypatch.setattr(lib, "settings", lambda: conf)
    c = Comfy(tmp_path); c.nodes = list(setup.NODES) + song.NODES
    c.models = {"diffusion_models": ["qwen_image_2.1_int8_convrot.safetensors", shoot.ROLES["unet"][1][0]], "text_encoders": ["qwen3vl_8b_int8_convrot.safetensors", shoot.ROLES["clip"][1][0]],
                "vae": ["qwen_image_2.1_vae_bf16.safetensors", shoot.ROLES["vvae"][1][0], shoot.ROLES["avae"][1][0]], "latent_upscale_models": [shoot.ROLES["up"][1][0]]}
    monkeypatch.setattr(comfy, "client", lambda: (c, {}))
    monkeypatch.setattr(shoot, "W", 64); monkeypatch.setattr(shoot, "H", 36); monkeypatch.setattr(shoot, "SMALL", (32, 18))

    def hear(files, langs=("en",)):
        for f in files: f.with_suffix(".words.json").write_text(json.dumps(WORDS))
    monkeypatch.setattr(song, "hear", hear)
    monkeypatch.setattr(song, "cached", lambda repo: None)
    told = []
    monkeypatch.setattr(jobs, "_tell", lambda job, name, text, images=(): told.append((job.get("chat"), text, len(images))) if job.get("chat") else None)
    for fn in ("_row", "_row_tick", "_row_end"): monkeypatch.setattr(jobs, fn, lambda *a, **k: None)
    monkeypatch.setattr(jobs, "_start", lambda: None)                 # no worker thread: a test runs the job itself
    monkeypatch.setattr(setup, "_env", lambda: "missing")
    desktop = setup.desktop; monkeypatch.setattr(setup, "desktop", lambda now=None: "")      # no test knocks on this computer's port 8000 (the one about it puts this back)
    setup._nodes[:] = [0.0, None]; setup._dl.update(running=False, error="", stop=False)
    comfy.go()
    ns = type("MV", (), {})(); ns.jobs, ns.lib, ns.setup, ns.director, ns.comfy, ns.c, ns.conf, ns.told, ns.tmp = jobs, lib, setup, director, comfy, c, conf, told, tmp_path
    ns.lacking, ns.desktop = lacking, desktop
    jobs.picture_put("her", png((200, 150, 120), (80, 160)))
    return ns


def new(mv, text=FILE, secs=20):
    name = mv.jobs.create("Test Song", text)
    f = mv.lib.video_dir(name) / "song.flac"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=330:duration={secs}", str(f)], check=True)
    return name


def agreeing(ask):
    """A test's stand-in judge whose second look at a flagged take (the same frames and words, asked at once) says
    what its first did: a flag stands only when two looks agree, and these tests are about what follows a flag."""
    last = [None, None]

    def both(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return ask(key, image, prompt, private, max_tokens)      # the stills: one look each
        if last[0] == prompt: got, last[0] = last[1], None; return got
        got = ask(key, image, prompt, private, max_tokens)
        last[:] = [prompt if '"ok": false' in got[0] and '"minor": true' not in got[0] else None, got]
        return got
    return both


def run(mv, name, upto="video", **kw):
    mv.jobs.queue(name, upto, **kw); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._now[0] = job
    try: mv.jobs._run(job)
    finally: mv.jobs._now[0] = None
    return mv.jobs.state(name)


# -- the file and its two views ----------------------------------------------------------------------------------

def test_the_form_writes_the_file_in_one_layout_and_reads_it_back_the_same(mv):
    from plugins.videomaker.engine import spec
    d = spec.raw(FILE); text = spec.dump(d)
    assert spec.dump(spec.raw(text)) == text and "lyrics: |" in text and text.index("title:") < text.index("song:") < text.index("cast:") < text.index("shots:")
    assert [s["name"] for s in spec.raw(text)["shots"]] == ["open", "verse", "cut", "chorus"]
    d["shots"][1].update(mute=False, refs=False, reverse=False, hold="", singer=None)
    again = spec.raw(spec.dump(d))["shots"][1]
    assert again["mute"] is False and again["refs"] is False and "reverse" not in again and "hold" not in again and "singer" not in again


def test_a_bare_on_is_read_as_at_and_what_is_wrong_is_said_by_shot(mv):
    from plugins.videomaker.engine import spec
    assert spec.raw("shots:\n  - on: Chorus\n    frame: x\n")["shots"][0]["at"] == "Chorus"
    with pytest.raises(mv.lib.Wrong) as e:
        spec.parse("title: T\nsong:\n  style: pop\n  lyrics: la\ncast:\n  a:\n    ref: nobody\nshots:\n  - name: one\n    frame: '{b} stands'\n    shot: huge\n    hold: 99\n", "t")
    words = str(e.value)
    for part in ("no picture named 'nobody'", "{b} is not in cast or places", "'huge' is not one of", "hold: 3 to 60"):      # a missing look or at: is filled in, not refused
        assert part in words
    with pytest.raises(mv.lib.Wrong, match="not valid YAML"): spec.raw("title: [unclosed")
    with pytest.raises(mv.lib.Wrong, match="no song has been brought"): spec.parse(FILE, "nothing_here")
    with pytest.raises(mv.lib.Wrong, match="fields of its own"): spec.raw("cast:\n  her: a tall woman\n")
    with pytest.raises(mv.lib.Wrong, match="should be a list"): spec.raw("shots: 5\n")
    with pytest.raises(mv.lib.Wrong) as e: spec.parse("title: T\nsong: {style: pop, lyrics: la}\ncast: {Mira: {look: x}, no: {look: y}}\nshots: [{at: 0, frame: x}]\n", "t")
    assert "the name 'Mira' will not do" in str(e.value) and "the name 'False' will not do" in str(e.value)
    assert spec.seconds(float("nan")) is None and spec.seconds("inf") is None and spec.seconds("1:06") == 66


LYRICS = FILE.split("lyrics: |\n")[1].split("film:")[0]


def test_a_file_of_only_words_still_makes_a_video_and_says_what_was_filled_in(mv):
    from plugins.videomaker.engine import plan, spec
    sp = spec.parse("song:\n  lyrics: |\n" + LYRICS, "bare")
    assert sp["title"] == "Bare" and sp["cast"]["singer"]["look"] == spec.LOOK and "female lead vocal" in sp["song"]["style"]
    assert [s["name"] for s in sp["shots"]] == ["part_1", "part_2", "part_3"] and all(s["frame"] for s in sp["shots"])
    assert any("song.style" in f for f in sp["filled"]) and any("shots: none written" in f for f in sp["filled"])
    p = plan.build(sp, WORDS, 20.0)
    assert [round(t["start"]) for t in p["takes"] if t["alt"] == 0] == [0, 4, 12] and not p["moved"]       # one shot for each section, in turn


def test_a_shot_with_no_room_or_no_place_is_moved_or_left_out_and_said(mv):
    from plugins.videomaker.engine import plan, spec
    shots = """shots:
  - name: roof_wide
    at: 0
    frame: "A roof. No people."
  - name: her_wide
    at: 0
    frame: "{her} on the roof."
  - name: typo
    at: Chrous
    frame: "{her} sings."
  - name: late
    at: 19.5
    frame: "{her} waves."
"""
    sp = spec.parse(FILE.split("shots:")[0].replace("  file: true\n", "  style: pop\n") + shots, "teri")
    p = plan.build(sp, WORDS, 20.0); by = {m["shot"]: m for m in p["moved"]}
    assert by["her_wide"]["at"] == 5.0 and by["typo"]["lost"] == "Chrous" and "dropped" in by["late"]
    starts = {t["shot"]: t["start"] for t in p["takes"] if t["alt"] == 0}
    assert starts["roof_wide"] == 0 and starts["her_wide"] == 5.0 and starts["typo"] >= 7 and "late" not in starts
    assert "MOVED" in plan.table(p) and "LEFT OUT" in plan.table(p)


def test_a_reprise_takes_its_picture_and_its_people_from_the_shot_it_names(mv):
    from plugins.videomaker.engine import spec
    name = new(mv, FILE + "  - name: again\n    at: Stay with me\n    still: chorus\n    action: She smiles.\n")
    sp = spec.load(name); again = sp["shots"][-1]
    assert again["still"] == "chorus" and again["who"] == ["her"] and "close-up" in again["frame"]
    assert again["kind"] == next(s for s in sp["shots"] if s["name"] == "chorus")["kind"] != "scene"     # framed as its picture is, not as a scene
    with pytest.raises(mv.lib.Wrong, match="not the name of another shot"): spec.parse(FILE + "  - name: z\n    at: 18\n    still: nope\n", name)


def test_a_save_from_a_page_that_is_behind_is_refused_and_a_half_written_file_is_kept(mv):
    name = new(mv); text, rev = mv.jobs.read(name)
    r = mv.jobs.save(name, text.replace("Test Song", "Other"), was=rev)
    assert r["rev"] != rev and r["error"] == ""
    with pytest.raises(mv.lib.Wrong, match="changed since you loaded it"): mv.jobs.save(name, text, was=rev)
    r = mv.jobs.save(name, "title: Half\nshots: []\n")                 # somebody is in the middle of writing it
    assert "needs fixing" in r["error"] and mv.jobs.read(name)[0].startswith("title: Half")
    with pytest.raises(mv.lib.Wrong, match="not valid YAML"): mv.jobs.save(name, "title: [")
    assert mv.jobs.read(name)[0].startswith("title: Half")
    r = mv.jobs.save(name, data={"title": "From the form", "song": {"style": "pop", "lyrics": "[Verse]\nla la"}, "shots": [{"at": "Verse", "frame": "A room."}]})
    assert r["error"] == "" and "title: From the form" in mv.jobs.read(name)[0]


def test_names_are_looked_up_never_joined_into_a_path(mv):
    name = new(mv)
    assert mv.jobs.must("../" + name) == name                          # a name is reduced to a-z, 0-9 and _ and then looked up: it can only ever be a video
    for bad in ("..", "_pictures", "", "nope"):
        with pytest.raises(mv.lib.Wrong): mv.jobs.must(bad)
        assert mv.jobs.file(bad, "video", "x.mp4") is None
    assert mv.jobs.file(name, "video", "../video.yaml") is None and mv.jobs.file(name, "nothing", "x") is None
    run(mv, name, "stills"); small = mv.jobs.file(name, "small", "verse-1.png")
    assert small.suffix == ".jpg" and small.parent.name == "small" and mv.jobs.file(name, "small", "../verse-1.png") is None and mv.jobs.view(name)["shots"]["verse"]["drafts"][0]["full"].count("/still/") == 1
    assert mv.lib.picture("../her") is None or mv.lib.picture("../her").parent == mv.lib.pictures()
    two = mv.jobs.create("Test Song")
    assert two == "test_song_2" and mv.jobs.read(two)[0].startswith("title: Test Song")


# -- the plan ----------------------------------------------------------------------------------------------------

def test_a_maker_that_cannot_carry_a_take_on_gets_short_takes_each_from_a_still(mv):
    from plugins.videomaker.engine import plan, spec
    sp = spec.load(new(mv))
    built = plan.build(sp, WORDS, 20.0)
    own = plan.build(sp, WORDS, 20.0, {"lips": False, "carry": False, "clip": 3.0})
    span = lambda t: sum(s["secs"] for s in t["stretches"])
    assert all(len(t["stretches"]) == 1 and span(t) <= 4.0 and t["lead"] == 0 for t in own["takes"]) and len(own["takes"]) > len(built["takes"])      # a cut may wait up to a second for a gap in the words
    assert abs(sum(span(t) for t in own["takes"]) - own["end"]) < 1e-4 and abs(sum(span(t) for t in built["takes"]) - built["end"]) < 1e-4
    assert [t["name"] for t in built["takes"] if t["shot"] == "chorus"] == ["chorus"]


def test_a_shot_is_one_take_whatever_its_kind_and_an_old_hold_still_cuts(mv):
    from plugins.videomaker.engine import plan, spec
    mv.conf["longest_take"] = 60                                                          # takes this long allowed: the 24 s default has its own test
    long_words = WORDS + [["la", 20.0 + i, 20.4 + i] for i in range(20)]
    text = FILE.replace("Stay with me tonight", "Stay with me tonight\n    " + " ".join(["la"] * 20))
    name = new(mv, text); sp = spec.load(name)
    one = [t for t in plan.build(sp, long_words, 44.0)["takes"] if t["shot"] == "chorus"]      # a close shot of ~24 s: no timer of its kind
    sp["shots"][-1]["hold"] = 9.0
    held = [t for t in plan.build(sp, long_words, 44.0)["takes"] if t["shot"] == "chorus"]
    assert len(one) == 1 and len(one[0]["stretches"]) > 1 and len(held) > 1
    assert len(plan.split(0, 3 * 130, 60.0, 0.0, [], False)) == 3                             # 60 s a take: 130 s is cut in three
    assert len(plan.split(0, 3 * 30, plan.LONGEST, 0.0, [], False, n=3)) == 3


# -- a job from start to end -------------------------------------------------------------------------------------

def test_a_video_is_made_and_a_second_run_makes_nothing_again(mv):
    name = new(mv); st = run(mv, name, "stills")
    assert st["status"] == "done" and not st.get("made")
    v = mv.jobs.view(name)
    assert [len(v["shots"][n]["drafts"]) for n in ("open", "verse", "cut", "chorus")] == [2, 2, 2, 2] and len(v["cards"]["her"]["fig"]["drafts"]) == 2 and v["video"] is None
    stills = len(mv.c.runs)
    st = run(mv, name)
    assert st["status"] == "done" and st["made"] and st["watched"] is False and st["rev"] == v["rev"], st.get("error")
    v = mv.jobs.view(name); final = mv.jobs.file(name, "video", f"{name}.mp4")
    assert final and abs(mv.lib.seconds(final) - v["video"]["secs"]) < 0.2 and v["thumb"] and (mv.lib.video_dir(name) / "report.md").exists()
    assert v["shots"]["verse"]["takes"][0]["start"] > 3 and v["shots"]["cut"]["takes"][0]["secs"] == 2.0
    assert len(mv.c.runs) > stills and any(n.endswith(".wav") for n in mv.c.uploads)
    made = len(mv.c.runs); run(mv, name)
    assert len(mv.c.runs) == made                                        # everything was there already
    assert not (mv.lib.video_dir(name) / "stills").exists() and (mv.lib.work_dir(name) / "stills").is_dir()   # the heavy things are where backups skip them


def test_only_the_shot_asked_for_is_filmed_again_and_a_pick_refilms_its_takes(mv):
    name = new(mv); run(mv, name); made = len(mv.c.runs)
    mv.jobs.verdict(name, "chorus", False, "her face changed"); mv.jobs.verdict(name, "verse", True); mv.jobs.watched(name, True)
    st = run(mv, name, shots_again=["chorus"])
    assert len(mv.c.runs) == made + 1 and "chorus" not in st["notes"] and st["notes"]["verse"]["person"]["ok"] is True and st["watched"] is False
    mv.jobs.pick(name, "verse", 2); made = len(mv.c.runs)
    run(mv, name)
    assert len(mv.c.runs) == made + 1 and mv.jobs.view(name)["shots"]["verse"]["picked"] == 2
    made = len(mv.c.runs); run(mv, name, stills_again=["open"])
    assert len(mv.c.runs) == made + 3                                    # two drafts drawn anew, one take filmed from the new picture
    with pytest.raises(mv.lib.Wrong, match="drafts 1 to 2"): mv.jobs.pick(name, "verse", 5)
    with pytest.raises(mv.lib.Wrong, match="not a shot of this video"): mv.jobs.queue(name, shots_again=["nope"])


def test_a_file_that_needs_fixing_is_refused_when_asked_and_an_anchor_found_nowhere_is_placed_and_said(mv):
    name = new(mv); mv.jobs.save(name, FILE.replace("at: Chorus", "at: Bridge"))
    st = run(mv, name)                                                  # the anchor is only known to be wrong once the song is heard: some video, never none
    assert st["status"] == "done" and "'Bridge' is no section" in (mv.lib.work_dir(name) / "plan.txt").read_text()
    mv.jobs.save(name, "title: T\nshots: []\n")
    with pytest.raises(mv.lib.Wrong, match="needs fixing"): mv.jobs.queue(name)
    assert mv.jobs._queue() == []


def test_stop_ends_the_job_and_shutdown_leaves_it_to_go_on_later(mv):
    name = new(mv); mv.c.gate = threading.Event()
    mv.jobs.queue(name); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._now[0] = job
    t = threading.Thread(target=mv.jobs._run, args=(job,)); t.start()
    for _ in range(200):
        if mv.c.runs or mv.comfy._pid[0]: break
        threading.Event().wait(0.05)
    with pytest.raises(mv.lib.Wrong, match="already being made"): mv.jobs.queue(name)
    mv.jobs.stop(name); mv.c.gate.set(); t.join(30); mv.jobs._now[0] = None
    assert mv.jobs.state(name)["status"] == "stopped" and mv.c.cancelled
    # Sapphire stopping is not a person's Stop: the state stays 'running' and resume() queues it again
    mv.c.gate = threading.Event(); mv.jobs.queue(name); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._now[0] = job
    t = threading.Thread(target=mv.jobs._run, args=(job,)); t.start()
    for _ in range(200):
        if mv.comfy._pid[0]: break
        threading.Event().wait(0.05)
    mv.jobs.shutdown(); mv.c.gate.set(); t.join(30); mv.jobs._now[0] = None
    assert mv.jobs.state(name)["status"] == "running"
    mv.jobs._alive[0] = True; mv.jobs.resume()
    assert [j["video"] for j in mv.jobs._queue()] == [name]


def _pause_mid(mv, target, job, monkeypatch):
    """Run a job on a thread, pause once ComfyUI is working on it, and return what pause() said."""
    monkeypatch.setattr(mv.jobs, "_start", lambda: None); mv.c.gate = threading.Event(); mv.jobs._now[0] = job
    def go():
        try: target(job)
        finally: mv.jobs._now[0] = None
    t = threading.Thread(target=go); t.start()
    for _ in range(200):
        if mv.comfy._pid[0]: break
        threading.Event().wait(0.05)
    threading.Timer(0.5, mv.c.gate.set).start(); r = mv.jobs.pause(); t.join(30)
    return r


def test_pause_puts_the_job_back_holds_the_queue_and_frees_the_card_resume_lets_it_go_on(mv, monkeypatch):
    name = new(mv); mv.jobs.queue(name, shots_again=()); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([])
    r = _pause_mid(mv, mv.jobs._run, job, monkeypatch)
    assert r["words"].startswith("Paused") and mv.jobs.paused() and mv.jobs.state(name)["status"] == "paused"
    q = mv.jobs._queue(); assert q == [{k: v for k, v in job.items() if k not in ("stop", "pause")}] and q[0]["id"] == job["id"]
    with pytest.raises(mv.lib.Wrong, match="already being made"): mv.jobs.queue(name)
    mv.jobs.resume_queue(); assert not mv.jobs.paused(); mv.jobs.stop(name); assert mv.jobs._queue() == []
    # a set: the set goes back, its song does not (it goes on with the set); Stop on the paused set clears the song's pause
    a = new(mv); sname, sets = make_set(mv, a); mv.jobs.set_queue(sname); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([])
    _pause_mid(mv, mv.jobs._run_set, job, monkeypatch)
    assert sets.state(sname)["status"] == "paused" and mv.jobs.state(a)["status"] == "paused"
    assert mv.jobs._queue() == [{"set": sname, "id": job["id"]}]
    mv.jobs.set_stop(sname); assert mv.jobs._queue() == [] and mv.jobs.state(a)["status"] == "stopped"
    mv.jobs.resume_queue()


def test_deleting_takes_the_file_and_everything_made_for_it(mv):
    name = new(mv); run(mv, name, "stills")
    mv.jobs.delete(name)
    assert name not in mv.jobs.names() and not mv.lib.video_dir(name).exists() and not mv.lib.work_dir(name).exists() and mv.lib.pictures().is_dir()


# -- another maker -----------------------------------------------------------------------------------------------

def test_a_stills_workflow_with_no_picture_input_draws_from_words_and_says_what_is_lost(mv, monkeypatch):
    from plugins.videomaker.engine import stills
    seen = []; flow = mv.tmp / "p.json"; flow.write_text("{}")
    cfm = type("cf", (), {"pick": staticmethod(lambda n: (n, str(flow))), "read": staticmethod(lambda p: ({"1": {"class_type": "SaveImage", "inputs": {}}}, {})),
                          "kind": staticmethod(lambda g: "image"), "image_slots": staticmethod(lambda g, m: []), "ComfyError": RuntimeError,
                          "plan": staticmethod(lambda c, g, m, name, prompt, seed, shape, extras, pics: (seen.append((prompt, shape, pics)), ({"1": {"class_type": "SaveImage", "inputs": {}}}, [], None))[1]),
                          "outputs_of": staticmethod(mv.comfy.cf().outputs_of)})
    monkeypatch.setattr(mv.comfy, "cf", lambda: cfm); mv.conf["stills_workflow"] = "mine"
    m = stills.maker()
    assert m["maker"] == "own:mine" and m["slots"] == 0 and "differ from shot to shot" in m["note"]
    name = new(mv); st = run(mv, name, "stills")
    assert st["status"] == "done" and st["makers"] == [m["note"]]
    assert all(pics is None for _, _, pics in seen) and not any("image 1" in p for p, _, _ in seen) and len(seen) == 8     # no cards, four stills of two drafts
    assert mv.jobs.view(name)["cards"]["her"]["fig"]["drafts"] == []


def test_every_still_is_told_to_spell_its_lettering_and_old_stills_are_not_redrawn_for_it(mv, tmp_path):
    from plugins.videomaker.engine import stills
    import io; from PIL import Image
    buf = io.BytesIO(); Image.new("RGB", (8, 8)).save(buf, format="PNG")
    seen = []; f = {"draw": lambda f, p, seed, size, refs: (seen.append(p), buf.getvalue())[1], "key": "k"}
    assert stills.one(f, tmp_path, "a", "A street.", (8, 8), [], 1, (), lambda *_: 0)
    assert seen == ["A street." + stills.LETTERING] and "correctly spelled" in seen[0]
    assert mv.lib.read_json(tmp_path / "a.json")["prompt"] == "A street."         # the key is the shot's own words
    assert not stills.one(f, tmp_path, "a", "A street.", (8, 8), [], 1, (), lambda *_: 0)
    from plugins.videomaker import director
    assert "gibberish" in director.still_look("normal") and "gibberish" not in director.still_look("easy")


def test_a_dark_line_the_drawer_leaves_along_an_edge_never_reaches_the_still(mv, tmp_path):
    """Qwen-Image now and then decodes a dark top row; on a beach sky the video model filmed it as a black rule."""
    import io; import numpy as np; from PIL import Image
    from plugins.videomaker.engine import stills
    img = Image.new("RGB", (1344, 736), (230, 220, 180)); img.paste((20, 20, 20), (0, 0, 1344, 1))
    buf = io.BytesIO(); img.save(buf, format="PNG")
    f = {"draw": lambda *a: buf.getvalue(), "key": "k"}
    assert stills.one(f, tmp_path, "sky", "A beach.", (1344, 736), [], 1, (), lambda *_: 0)
    out = Image.open(tmp_path / "sky-1.png"); a = np.asarray(out.convert("L")).astype(float)
    assert out.size == (1344, 736) and abs(a[0].mean() - a[40].mean()) < 3


def _live(g):
    """What a graph's save node needs, as the ComfyUI plugin's live() says it."""
    need, todo = set(), [k for k, n in g.items() if n["class_type"].startswith("Save")]
    while todo:
        k = todo.pop()
        if k not in need: need.add(k); todo += [v[0] for v in g[k]["inputs"].values() if isinstance(v, list) and len(v) == 2 and v[0] in g]
    return need or set(g)                                             # no save node it knows: the whole graph, as live() answers then


READS = {"live": staticmethod(_live), "title": staticmethod(lambda g, n: g.get(n, {}).get("class_type", n)), "seed_inputs": staticmethod(lambda g: []),
         "prompt_plan": staticmethod(lambda g, m=None: ([], []))}      # what maker() asks of the ComfyUI plugin to say what it found in a workflow


def test_a_video_workflow_must_start_from_a_picture(mv, monkeypatch):
    from plugins.videomaker.engine import shoot
    flow = mv.tmp / "p.json"; flow.write_text("{}")
    cfm = type("cf", (), {"pick": staticmethod(lambda n: (n, str(flow))), "read": staticmethod(lambda p: ({}, {})), "kind": staticmethod(lambda g: "video"),
                          "image_slots": staticmethod(lambda g, m: []), "controls": staticmethod(lambda g, m: []), **READS})
    monkeypatch.setattr(mv.comfy, "cf", lambda: cfm); mv.conf["video_workflow"] = "t2v"
    with pytest.raises(mv.lib.Wrong, match="takes no picture"): shoot.maker()
    cfm.image_slots = staticmethod(lambda g, m: ["3"]); cfm.controls = staticmethod(lambda g, m: [{"name": "Duration", "value": 6, "min": 1.5, "max": 24, "whole": False}])
    m = shoot.maker()
    assert m["lips"] is False and m["carry"] is False and m["clip"] == 6.0 and m["length"]["name"] == "Duration" and "takes no sound" in m["note"]
    cfm.controls = staticmethod(lambda g, m: [{"name": "Frames", "value": 121, "min": 30, "max": 484, "whole": True}, {"name": "Frame Rate", "value": 24}])
    assert shoot.maker()["clip"] == 5.0 and shoot.maker()["length"]["frames"] is True


def test_a_video_workflow_that_loads_a_sound_is_given_the_song_where_the_take_is(mv, monkeypatch):
    from plugins.videomaker.engine import shoot
    flow = mv.tmp / "s2v.json"; flow.write_text("{}")
    graph = {"3": {"class_type": "LoadImage", "inputs": {"image": "x.png"}}, "9": {"class_type": "LoadAudio", "inputs": {"audio": "their_song.mp3"}},
             "10": {"class_type": "TrimAudioDuration", "inputs": {"audio": ["9", 0], "start_index": 12.5, "duration": 5}}}
    cfm = type("cf", (), {"pick": staticmethod(lambda n: (n, str(flow))), "read": staticmethod(lambda p: (graph, {})), "kind": staticmethod(lambda g: "video"),
                          "image_slots": staticmethod(lambda g, m: ["3"]), "controls": staticmethod(lambda g, m: [{"name": "Duration", "value": 5}]),
                          "plan": staticmethod(lambda c, g, meta, *a: (json.loads(json.dumps(g)), [], None)), **READS})
    monkeypatch.setattr(mv.comfy, "cf", lambda: cfm); mv.conf["video_workflow"] = "s2v"
    m = shoot.maker()
    assert m["lips"] is True and m["lead"] is False and m["sound"] == ["9"] and "given the song" in m["note"]
    ran = []
    monkeypatch.setattr(mv.comfy, "run", lambda g, video=False: ran.append(g) or [{"kind": "video", "filename": "v.mp4"}])
    monkeypatch.setattr(mv.comfy, "fetch", lambda item, dest: Path(dest).write_bytes(b"mp4"))
    song = mv.tmp / "song.flac"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=20", str(song)], check=True)
    still = mv.tmp / "still.png"; still.write_bytes(png())
    shoot.own(m, "verse", 5.0, "She sings.", still, 1, mv.tmp / "verse.raw.mp4", song, 7.0)
    g = ran[-1]
    assert g["9"]["inputs"]["audio"] == mv.c.uploads[-1] and mv.c.uploads[-1].endswith(".wav") and g["10"]["inputs"]["start_index"] == 0
    assert not (mv.tmp / "verse.raw.wav").exists()
    monkeypatch.setattr(shoot, "sound", lambda g: [])
    assert shoot.maker()["lips"] is False


MODES = {   # a workflow with two modes behind switches, as ComfyUI's own LTX-2.5 template has nine: a choice, a math node that reads it, either/or switches
    "1": {"class_type": "LoadImage", "inputs": {"image": "saved.png"}}, "2": {"class_type": "LoadVideo", "inputs": {"file": "saved.mp4"}},
    "5": {"class_type": "CustomCombo", "inputs": {"choice": "T2V", "index": 0, "option1": "T2V", "option2": "I2V"}},
    "6": {"class_type": "ComfyMathExpression", "inputs": {"expression": "a == 1", "values.a": ["5", 1]}},
    "7": {"class_type": "PrimitiveInt", "_meta": {"title": "Length (s)"}, "inputs": {"value": 13}}, "8": {"class_type": "PrimitiveInt", "inputs": {"value": 45}},
    "10": {"class_type": "UNETLoader", "inputs": {"unet_name": "the_model.safetensors"}}, "11": {"class_type": "LoraLoaderModelOnly", "inputs": {"lora_name": "not_on_this_disk.safetensors", "model": ["10", 0]}},
    "20": {"class_type": "T2VBranch", "inputs": {"model": ["11", 0], "seconds": ["7", 0]}}, "21": {"class_type": "I2VBranch", "inputs": {"model": ["10", 0], "image": ["1", 0], "seconds": ["7", 0], "noise_seed": ["8", 0], "audio": None}},
    "22": {"class_type": "GetVideoComponents", "inputs": {"video": ["2", 0]}},
    "30": {"class_type": "ComfySwitchNode", "inputs": {"switch": ["6", 2], "on_false": ["20", 0], "on_true": ["21", 0]}},
    "31": {"class_type": "ComfySwitchNode", "inputs": {"switch": ["99", 0], "on_false": ["30", 0], "on_true": ["30", 0]}},      # set by something nobody can read: it stays
    "40": {"class_type": "SaveVideo", "inputs": {"video": ["31", 0]}}, "99": {"class_type": "SomebodysNode", "inputs": {}}}


def test_a_persons_lines_are_written_into_their_workflow_and_the_branches_not_taken_are_left_out(mv):
    from plugins.videomaker.engine import tweak
    rows = tweak.lines("# her mode\n5.choice = I2V\n5.index = 1\n\n21.audio = [\"22\", 1]\n2.file = {songvideo}\n8.value = 7")
    assert [r[1:] for r in rows] == [("5", "choice", None, "I2V"), ("5", "index", None, 1), ("21", "audio", None, ["22", 1]), ("2", "file", "songvideo", None), ("8", "value", None, 7)]
    with pytest.raises(mv.lib.Wrong, match="line 2: write it as node.input = value"): tweak.lines("5.index = 1\nsteps 8")
    with pytest.raises(mv.lib.Wrong, match=r"line 1: \{mood\} is not one of ours"): tweak.lines("5.index = {mood}")
    g = json.loads(json.dumps(MODES)); assert set(tweak.fold(g, _live)) == set(MODES) - {"1", "2", "21", "22", "8", "30", "5", "6"} and g == MODES      # as saved it is text-to-video: the picture's branch is left out, and the file's graph is not touched
    with pytest.raises(mv.lib.Wrong, match="line 1: this workflow has no node 77"): tweak.put(g, tweak.lines("77.steps = 8"))
    with pytest.raises(mv.lib.Wrong, match=r"line 1: node 5 \(CustomCombo\) has no input 'mode'. It has: choice, index, option1, option2"): tweak.put(g, tweak.lines("5.mode = 1"))
    tweak.put(g, rows); assert g["5"]["inputs"]["index"] == 1 and g["21"]["inputs"]["audio"] == ["22", 1] and g["2"]["inputs"]["file"] == "saved.mp4"      # one of ours waits for the take
    f = tweak.fold(g, _live)
    assert set(f) == {"1", "2", "7", "8", "10", "21", "22", "31", "40", "99"}                          # the other branch is gone, with the model only it loads and the nodes that chose; the switch nobody can read stays
    assert f["31"]["inputs"]["on_true"] == ["21", 0] and "11" not in f and g["30"]["inputs"]["on_true"] == ["21", 0]
    tweak.put(f, rows, {"songvideo": "take.mp4"}, late=True); assert f["2"]["inputs"]["file"] == "take.mp4"
    tweak.put(f, tweak.lines("20.seconds = 3"), {}, late=True)                                           # a line for a node that was folded away is no fault the second time


def test_a_workflow_fitted_by_lines_is_given_the_song_as_a_video_and_their_seed_has_the_last_word(mv, monkeypatch):
    from plugins.videomaker.engine import shoot
    flow = mv.tmp / "modes.json"; flow.write_text(json.dumps(MODES))
    def plan(c, g, meta, name, prompt, seed, shape, extras, pics):
        g = json.loads(json.dumps(g)); g["8"]["inputs"]["value"] = seed; g["7"]["inputs"]["value"] = (extras or {}).get("Length (s)", g["7"]["inputs"]["value"]); return g, [], None
    cfm = type("cf", (), {**READS, "pick": staticmethod(lambda n: (n, str(flow))), "read": staticmethod(lambda p: (json.loads(Path(p).read_text()), {})), "kind": staticmethod(lambda g: "video"),
                          "image_slots": staticmethod(lambda g, m: [k for k in g if g[k]["class_type"] == "LoadImage"]), "seed_inputs": staticmethod(lambda g: [("8", "value")] if "8" in g else []),
                          "controls": staticmethod(lambda g, m: [{"name": "Length (s)", "value": 13, "min": 3, "max": 52, "whole": True}]), "plan": staticmethod(plan)})
    monkeypatch.setattr(mv.comfy, "cf", lambda: cfm); mv.conf["video_workflow"] = "modes"
    with pytest.raises(mv.lib.Wrong, match="takes no picture"): shoot.maker()                            # as saved: text-to-video
    mv.conf["video_extra"] = "5.choice = I2V\n5.index = 1\n21.audio = [\"22\", 1]\n2.file = {songvideo}"
    m = shoot.maker()
    assert m["lips"] is True and m["fed"] == ["songvideo"] and m["sound"] == [] and "given the song" in m["note"] and m["length"] == {"name": "Length (s)", "frames": False, "min": 3, "max": 52, "whole": True}
    assert m["reads"] == "As it is set, 10 of its 15 nodes run. Found in it: the picture (node 1, 'LoadImage'), the seed, the length ('Length (s)'), the song (your line). Not found: the prompt."
    key = m["key"]; mv.conf["video_extra"] += "\n8.value = 7"; m = shoot.maker(); assert m["key"] != key      # their lines are part of what a take is made by
    ran = []
    monkeypatch.setattr(mv.comfy, "run", lambda g, video=False: ran.append(g) or [{"kind": "video", "filename": "v.mp4"}])
    monkeypatch.setattr(mv.comfy, "fetch", lambda item, dest: Path(dest).write_bytes(b"mp4"))
    song = mv.tmp / "song.flac"; subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=20", str(song)], check=True)
    still = mv.tmp / "still.png"; still.write_bytes(png())
    shoot.own(m, "verse", 4.4, "She sings.", still, 123, mv.tmp / "verse.raw.mp4", song, 7.0)
    g = ran[-1]
    assert "11" not in g and "20" not in g and g["2"]["inputs"]["file"] == mv.c.uploads[-1] and mv.c.uploads[-1].endswith(".mp4") and g["21"]["inputs"]["audio"] == ["22", 1]
    assert g["8"]["inputs"]["value"] == 7 and g["7"]["inputs"]["value"] == 5                           # their seed, not the take's; the length in whole seconds, never shorter than the take
    assert not list(mv.tmp.glob("verse.raw.*wav")) and not list(mv.tmp.glob("verse.raw.song*"))
    shoot.own(m, "quiet", 4.0, "She waits.", still, 1, mv.tmp / "quiet.raw.mp4", None, 0.0, True)       # a take with no sound of its own: silence goes where their line asks for the song
    assert ran[-1]["2"]["inputs"]["file"].endswith(".mp4") and ran[-1]["2"]["inputs"]["file"] != g["2"]["inputs"]["file"]
    mv.conf["video_extra"] = "5.index = 1\n77.steps = 8"
    with pytest.raises(mv.lib.Wrong, match="Extra settings, line 2: this workflow has no node 77"): shoot.maker()


def test_a_shot_filmed_again_keeps_the_take_before_and_one_button_goes_back_and_forth(mv):
    name = new(mv); run(mv, name); d = mv.lib.work_dir(name) / "shots"; p = mv.lib.read_json(mv.lib.work_dir(name) / "plan.json")
    pieces = [n for n, _ in mv.jobs._pieces(p, "chorus")]; film = lambda: [(d / f"{n}.tail0.png").read_bytes() for n in pieces]; note = lambda: mv.lib.read_json(d / f"{pieces[0]}.json")
    assert pieces and mv.jobs.view(name)["shots"]["chorus"]["before"] is False
    with pytest.raises(mv.lib.Wrong, match="no take of 'chorus' from before"): mv.jobs.queue(name, back=["chorus"])
    first = film(); run(mv, name, shots_again=["chorus"]); second = film()
    assert second != first and note()["turn"] == 1 and mv.jobs.view(name)["shots"]["chorus"]["before"] is True and mv.jobs.view(name)["shots"]["verse"]["before"] is False
    made = len(mv.c.runs); st = run(mv, name, back=["chorus"])
    assert len(mv.c.runs) == made and film() == first and note()["turn"] == 1 and "adopt" not in note() and st["status"] == "done"      # nothing is filmed: the take before is in the video again
    assert any("back to the take before: chorus" in x for x in st["log"]) and mv.jobs.view(name)["shots"]["chorus"]["before"] is True
    run(mv, name); assert len(mv.c.runs) == made and film() == first                                     # and it stays, make after make
    run(mv, name, back=["chorus"]); assert len(mv.c.runs) == made and film() == second                   # the same button: the other take again
    run(mv, name, shots_again=["chorus"]); third = film()
    assert len(mv.c.runs) == made + len(pieces) and note()["turn"] == 2 and third not in (first, second)  # filmed once more: a seed neither had, and the take before is now the second
    run(mv, name, back=["chorus"]); assert film() == second
    job = {"video": name, "upto": "video", "stills": [], "shots": [], "chat": "", "id": "sameagain", "back": ["chorus"]}
    mv.jobs._run(dict(job)); assert film() == third
    mv.jobs._run(dict(job)); assert film() == third                                                      # the same job taken up again after a restart does not go back twice


def test_close_and_medium_shots_filmed_small_are_sharpened_in_pieces_and_the_video_is_the_full_picture(mv, monkeypatch):
    """RelayVSR x2, optional. Tried 2026-12-21: a medium shot filmed at 1280x704 comes out as sharp as one filmed at
    1920x1088; a full-body face stays soft. A whole take at twice its size is more frames than a 32 GB computer holds."""
    from plugins.videomaker.engine import shoot
    monkeypatch.setattr(mv.c, "stats", lambda: {"system": {"ram_total": 32 * 2 ** 30}, "devices": [{"vram_total": 16 * 2 ** 30, "vram_free": 15 * 2 ** 30}]})
    monkeypatch.setattr(shoot, "PIECE", 48)
    name = new(mv); mv.conf["sharpen"] = True; d = mv.lib.work_dir(name) / "shots"
    size = lambda: subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(mv.lib.final(name))], capture_output=True, text=True).stdout.strip()
    ups = lambda: [g for g in mv.c.runs if any(n["class_type"] == "RelayVSRConditioning" for n in g.values())]
    m = shoot.maker(); c = mv.setup.check()
    assert m["sharp"] is None and m["out"] == (32, 18) and "its two files are not in ComfyUI yet" in m["note"]      # switched on, not fetched: videos are made without it
    assert c["sharp"]["on"] and c["sharp"]["applies"] and not c["sharp"]["ok"] and c["sharp"]["gb"] == 5.3 and [f["folder"] for f in c["sharp"]["files"]] == ["diffusion_models", "vae"] and "Apache-2.0" in c["licence"]["sharp"]
    run(mv, name); assert size() == "32,18" and not ups()
    mv.c.models["diffusion_models"].append(shoot.VSR["unet"][1][0]); mv.c.models["vae"].append(shoot.VSR["vae"][1][0])
    m = shoot.maker(); assert m["sharp"] == {"unet": shoot.VSR["unet"][1][0], "vae": shoot.VSR["vae"][1][0]} and m["out"] == (64, 36) and m["size"] == (32, 18) and m["key"] == ":small" and mv.setup.check()["sharp"]["ok"]
    made = len(mv.c.runs); st = run(mv, name); p = mv.lib.read_json(mv.lib.work_dir(name) / "plan.json")
    sharp = sorted(f.name[:-len(".sharp.mp4")] for f in d.glob("*.sharp.mp4")); want = sorted(s["name"] for t in p["takes"] if t["shot"] in ("verse", "chorus") for s in t["stretches"])
    assert st["status"] == "done" and size() == "64,36" and sharp == want and len(mv.c.runs) - made == len(ups())    # no take is filmed again for it: only the close and the medium shot go through, the room and the clock do not
    assert len(ups()) > len(want) and all(g["fit"]["inputs"]["width"] == 64 and g["m"]["inputs"]["unet_name"] == shoot.VSR["unet"][1][0] for g in ups())      # in pieces, each a job of its own
    assert any("sharpened" in x for x in st["log"]) and not list(d.glob("_sharp_*"))
    made = len(mv.c.runs); run(mv, name); assert len(mv.c.runs) == made and size() == "64,36"                       # made once for each film
    run(mv, name, shots_again=["chorus"]); assert len(ups()) > 0 and len(mv.c.runs) > made + 1                    # a take filmed again is sharpened again
    made = len(mv.c.runs); mv.conf["sharpen"] = False; run(mv, name); assert len(mv.c.runs) == made and size() == "32,18"      # switched off: the films as they were shot, nothing made
    monkeypatch.setattr(mv.c, "stats", lambda: {"system": {"ram_total": 123 * 2 ** 30}, "devices": [{"vram_total": 32 * 2 ** 30}]}); mv.conf["sharpen"] = True
    m = shoot.maker(); assert m["sharp"] is None and m["out"] == (64, 36) and m["key"] == "" and mv.setup.check()["sharp"]["applies"] is False      # the full picture needs none


def test_ltx_2_3_is_the_same_film_loaded_from_its_own_files_and_asks_for_no_account(mv):
    from plugins.videomaker.engine import shoot
    mv.conf["video_model"] = "ltx-2.3"
    mv.c.models.update({f: mv.c.models.get(f, []) + [n[0]] for f, n in shoot.ROLES23.values()})
    mv.c.nodes += mv.setup.NODES23
    c = mv.setup.check()
    assert c["video"]["ok"] and c["video"]["gated"] is False and c["video_title"] == "LTX-2.3"
    assert {f["url"] for f in c["video"]["files"]} >= {"https://huggingface.co/Lightricks/LTX-2.3-fp8/resolve/main/ltx-2.3-22b-dev-fp8.safetensors"}
    m = shoot.maker(); assert m["key"] == "ltx-2.3" and m["lips"] and m["carry"]
    name = new(mv); run(mv, name)
    g = next(g for g in mv.c.runs if "SaveVideo" in {n["class_type"] for n in g.values()})
    kinds = {n["class_type"] for n in g.values()}
    assert {"CheckpointLoaderSimple", "LoraLoaderModelOnly", "LTXVAudioVAELoader", "LTXAVTextEncoderLoader"} <= kinds and "UNETLoader" not in kinds
    assert g["dec"]["inputs"]["vae"] == ["ck", 2] and g["unet"]["inputs"]["strength_model"] == 0.5
    mv.conf["video_model"] = "ltx-2.5"; assert shoot.maker()["key"] == "" and mv.setup.check()["video"]["gated"] is True


# -- her tools ---------------------------------------------------------------------------------------------------

@pytest.fixture
def tool(mv, monkeypatch):
    import plugins.videomaker.tools.video_tools as t
    monkeypatch.setattr(t, "_private", lambda: False); monkeypatch.setattr(t, "_chat", lambda: "trinity")
    monkeypatch.setattr(mv.setup, "missing_words", lambda *a, **k: "")
    return lambda fn, **a: t.execute(fn, a)


def test_she_writes_makes_looks_and_is_told_when_it_ends(mv, tool):
    text, ok = tool("video_guide")
    assert ok and "## The file" in text and "her" in text.split("Pictures a cast member")[1]
    text, ok = tool("video_write", title="Test Song", file=FILE)
    assert ok and "cannot be made yet" in text and "no song has been brought" in text      # saved, and told what it still needs
    name = "test_song"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=20", str(mv.lib.video_dir(name) / "song.flac")], check=True)
    text, ok = tool("video_write", name=name, file=FILE)
    assert ok and "The file is good" in text
    text, ok = tool("video_make", name=name, upto="stills")
    assert ok and "told when it ends" in text and mv.jobs._queue()[0]["chat"] == "trinity"
    job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._run(job)
    assert mv.told[-1][0] == "trinity" and "stills are drawn" in mv.told[-1][1] and mv.told[-1][2] == 1
    out, ok = tool("video_look", name=name, what="stills")
    assert ok and len(out["images"]) == 1
    assert tool("video_pick", name=name, still="verse", draft=2)[1]
    tool("video_make", name=name); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._run(job)
    assert "the video is made" in mv.told[-1][1] and "A person has to watch" in mv.told[-1][1] and mv.told[-1][2] >= 1
    out, ok = tool("video_look", name=name, what="chorus")
    assert ok and len(out["images"]) == 1
    text, ok = tool("video_read", name=name)
    assert ok and "- chorus:" in text and "not yet watched by a person" in text and f"{name}.mp4" in text
    assert tool("video_note", name=name, shot="chorus", ok=False, why="camera moved in")[1] and mv.jobs.state(name)["notes"]["chorus"]["her"]["by"] == "her"
    text, ok = tool("video_read")
    assert ok and "test_song" in text
    text, ok = tool("video_redo", name=name, shots=["verse"])
    assert ok and mv.jobs._queue()[0]["shots"] == ["verse"] and mv.jobs._queue()[0]["upto"] == "video"
    job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._run(job)
    text, ok = tool("video_redo", name=name, shots=["chorus"], what="before")              # only a shot that was filmed again has a take before
    assert not ok and "no take of 'chorus' from before" in text
    text, ok = tool("video_redo", name=name, shots=["verse"], what="before")
    assert ok and "Nothing is filmed" in text and mv.jobs._queue()[0]["back"] == ["verse"] and mv.jobs._queue()[0]["shots"] == []
    assert tool("video_look", name=name, what="nope")[1] is False and tool("video_read", name="nope")[1] is False


def test_nothing_is_made_or_read_from_a_private_chat(mv, monkeypatch):
    import plugins.videomaker.tools.video_tools as t
    monkeypatch.setattr(t, "_private", lambda: True)
    for fn in ("video_guide", "video_read", "video_write", "video_make"):
        text, ok = t.execute(fn, {"name": "x", "file": FILE})
        assert not ok and "private chat" in text
    assert mv.jobs.names() == []


# -- writing from an idea ----------------------------------------------------------------------------------------

def test_the_model_is_shown_what_its_file_needs_and_an_unfinished_one_is_kept(mv):
    good = FILE.replace("  file: true\n", "  style: pop\n"); asked = []

    def ask(messages):
        asked.append(messages[-1]["content"])
        return "Here it is:\n```yaml\n" + (good if len(asked) > 1 else good.replace("shot: close", "shot: huge")) + "```\n"
    text = mv.director.write("a test", ask=ask)
    assert text == good and len(asked) == 2 and "'huge' is not one of" in asked[1]
    with pytest.raises(mv.director.Unfinished) as e: mv.director.write("a test", ask=lambda m: "```yaml\ntitle: T\nshots: []\n```")
    assert e.value.text.startswith("title: T")
    mv.conf["house_rules"] = "Never show the street sign."
    assert "Never show the street sign." in mv.director.guide() and "her" in mv.director.guide()


# -- setup -------------------------------------------------------------------------------------------------------

def test_the_checklist_says_what_is_missing_and_where_it_would_go(mv, tmp_path):
    for folder in ("diffusion_models", "vae", "text_encoders", "latent_upscale_models", "checkpoints"): (tmp_path / "comfy" / folder).mkdir(parents=True)
    mv.c.paths = {f: [str(tmp_path / "comfy" / f)] for f in ("diffusion_models", "vae", "text_encoders", "latent_upscale_models", "checkpoints")}
    mv.c.models = {k: [m for m in v if "ltx" not in m] for k, v in mv.c.models.items()}
    c = mv.setup.check()
    assert c["comfy"]["ok"] and c["nodes"]["ok"] and c["stills"]["ok"] and not c["video"]["ok"] and c["video"]["can_download"] and c["video"]["gb"] == 39.8
    assert not c["ready"] and not c["song"]["ok"] and c["song"]["can_download"] and c["song"]["gb"] == 7.8 and c["pictures"] == ["her"]
    assert c["song"]["files"][0]["url"] == "https://huggingface.co/Comfy-Org/YuE2/resolve/main/checkpoints/yue2_3b_bf16.safetensors"      # the song model goes into ComfyUI too
    mv.conf["song_precision"] = "int8"; assert mv.setup.check()["song"]["files"][0]["name"] == "yue2_3b_int8_convrot.safetensors"; mv.conf.clear()
    assert all(f["url"].startswith("https://huggingface.co/Lightricks/LTX-2.5/resolve/main/") and f["to"] for f in c["video"]["files"])
    assert "the video model" in mv.setup.missing_words()
    with pytest.raises(mv.lib.Wrong, match="Hugging Face account"): mv.setup.download("video")
    mv.c.url = "http://192.168.1.20:8188"                               # ComfyUI on another computer: nothing can be written from here
    c = mv.setup.check()
    assert not c["video"]["can_download"] and "another computer" in c["video"]["words"]
    assert not c["song"]["can_download"] and "another computer" in c["song"]["words"] and c["song"]["files"][0]["folder"] == "checkpoints"      # told where it goes, with its link
    mv.c.url = "http://127.0.0.1:8188"; mv.c.nodes = list(mv.setup.NODES); mv.setup._nodes[:] = [0.0, None]
    c = mv.setup.check(); assert c["nodes"]["ok"] and "no YuE2" in c["song"]["words"] and "song" not in [t["what"] for t in c["todo"]]      # a ComfyUI before YuE2: told to update, nothing fetched for it
    mv.c.nodes = ["KSampler"]; mv.setup._nodes[:] = [0.0, None]
    assert "too old" in mv.setup.check()["nodes"]["words"]


def test_a_model_file_is_picked_up_where_it_left_off_and_never_written_over(mv, tmp_path, monkeypatch):
    from core import net
    whole = bytes(range(256)) * 40; calls = []

    class R:
        def __init__(self, code, body=b"", total=None): self.status_code, self.body, self.headers = code, body, {"Content-Length": str(len(body) if total is None else total)}
        def iter_content(self, n): yield self.body

    def get(url, headers=None, **kw):
        calls.append(dict(headers or {})); at = int((headers or {}).get("Range", "bytes=0-")[6:-1])
        if len(calls) == 1: return R(200, whole[:3000], total=len(whole))        # the line drops after 3000 bytes
        return R(206, whole[at:])
    monkeypatch.setattr(net, "get", get); monkeypatch.setattr(mv.setup.time, "sleep", lambda s: None)
    mv.conf["hf_token"] = "hf_test"; f = {"to": str(tmp_path), "name": "m.safetensors", "url": mv.setup.PAGES["video"] + "/resolve/main/m.safetensors"}      # the repo that asks for an account
    mv.setup._fetch(f, lambda done, total: None)
    assert (tmp_path / "m.safetensors").read_bytes() == whole and not (tmp_path / "m.safetensors.part").exists()
    assert calls[1]["Range"] == "bytes=3000-" and all(c["Authorization"] == "Bearer hf_test" for c in calls)
    n = len(calls); mv.setup._fetch(f, lambda done, total: None)
    assert len(calls) == n                                               # there already: left alone
    # the token goes to that repo alone: one mistyped or run out is refused by Hugging Face on every file, open ones too
    n = len(calls); mv.setup._fetch({**f, "name": "open.safetensors", "url": "https://huggingface.co/Comfy-Org/x/resolve/main/open.safetensors"}, lambda d, t: None)
    assert len(calls) > n and not any("Authorization" in c for c in calls[n:])
    monkeypatch.setattr(net, "get", lambda url, **kw: R(401))
    with pytest.raises(mv.lib.Wrong, match="press Agree"): mv.setup._fetch({**f, "name": "gated.safetensors"}, lambda d, t: None)
    seen = []; monkeypatch.setattr(net, "get", lambda url, headers=None, **kw: seen.append(dict(headers or {})) or R(401))
    with pytest.raises(mv.lib.Wrong, match=r"Open https://huggingface.co/Comfy-Org/x while signed in"):   # an open repo that began to ask: tried once more with the token, and the refusal names the file's own page
        mv.setup._fetch({**f, "name": "o2.safetensors", "url": "https://huggingface.co/Comfy-Org/x/resolve/main/o2.safetensors"}, lambda d, t: None)
    assert ["Authorization" in h for h in seen] == [False, True]
    monkeypatch.setattr(net, "get", lambda url, **kw: R(404))                                               # moved by its makers: said at once, not tried six times
    with pytest.raises(mv.lib.Wrong, match="no longer where it was"): mv.setup._fetch({**f, "name": "gone.safetensors"}, lambda d, t: None)
    page = R(200, b"<html>sign in</html>"); page.headers["Content-Type"] = "text/html; charset=utf-8"
    monkeypatch.setattr(net, "get", lambda url, **kw: page)                                                 # a network's sign-in page is never kept as a model
    with pytest.raises(RuntimeError, match="would not come down"): mv.setup._fetch({**f, "name": "page.safetensors"}, lambda d, t: None)
    assert not (tmp_path / "page.safetensors").exists()


# -- found by the review --------------------------------------------------------------------------------------------

def test_a_file_nobody_foresaw_still_opens_and_says_so(mv):
    name = new(mv)
    lib_text = "title: T\nsong: {style: pop, lyrics: la}\ncast:\n  her: [x]\nshots: []\n"
    mv.lib.write(mv.lib.video_dir(name) / "video.yaml", lib_text)        # written by hand, past every check
    v = mv.jobs.view(name)
    assert v["data"] is None and "fields of its own" in v["error"] and v["text"] == lib_text
    mv.lib.write(mv.lib.video_dir(name) / "video.yaml", "title: T\nsong: {style: pop, lyrics: la}\nshots:\n  - {at: .nan, frame: x}\n")
    assert mv.jobs.view(name)["name"] == name                           # whatever it holds, the page gets an answer


def test_a_job_taken_up_again_does_not_redo_what_it_already_redid(mv):
    name = new(mv); run(mv, name); made = len(mv.c.runs)
    mv.jobs.queue(name, shots_again=["chorus"], stills_again=["open"]); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([])
    mv.jobs._run(dict(job)); once = len(mv.c.runs)
    assert once == made + 4                                             # two drafts of one still, the take from it, and the chorus
    mv.jobs._run(dict(job))                                             # the same job again, as after a restart half way
    assert len(mv.c.runs) == once
    run(mv, name, shots_again=["chorus"])                               # asked anew: another job, done once more
    assert len(mv.c.runs) == once + 1


def test_a_shot_with_no_name_and_a_reprise_show_and_pick_their_stills(mv):
    text = FILE.replace("  - name: open\n", "  - ").replace("    at: Intro", "at: Intro", 1) + "  - name: again\n    at: Stay with me\n    still: chorus\n    action: She smiles.\n"
    name = new(mv, text); run(mv, name, "stills"); v = mv.jobs.view(name)
    assert len(v["shots"]["s01"]["drafts"]) == 2 and v["shots"]["again"]["src"] == "chorus" and len(v["shots"]["again"]["drafts"]) == 2
    assert mv.jobs.pick(name, "again", 2)["chorus"] == 2 and mv.jobs.view(name)["shots"]["again"]["picked"] == 2
    made = len(mv.c.runs); mv.jobs.queue(name, "stills", stills_again=["again"])
    assert mv.jobs._queue()[0]["stills"] == ["chorus"]
    mv.jobs._save_queue([]); mv.jobs.put(name, status="done")
    text2 = text + "  - name: song\n    at: 17.4\n    frame: A room.\n"       # a shot may be called song: the song's pick has a key of its own
    mv.jobs.save(name, text2); mv.jobs.pick(name, "song", "given_x") if False else None
    run(mv, name, "stills"); assert mv.jobs.view(name)["shots"]["song"]["picked"] == 1 and len(mv.c.runs) == made + 2


def test_more_drafts_draws_only_the_new_ones(mv):
    name = new(mv); run(mv, name, "stills"); made = len(mv.c.runs)
    first = (mv.lib.work_dir(name) / "stills" / "verse-1.png").read_bytes()
    mv.jobs.save(name, FILE.replace("film: Plain test look", "film: Plain test look\ndrafts: 3"))
    run(mv, name, "stills")
    assert len(mv.c.runs) == made + 4 and (mv.lib.work_dir(name) / "stills" / "verse-1.png").read_bytes() == first      # one more for each of four shots; cards stay at two


def test_a_whole_part_file_is_kept_when_the_server_has_nothing_more_to_send(mv, tmp_path, monkeypatch):
    from core import net

    class R:
        status_code, headers = 416, {"Content-Range": "bytes */5"}
    (tmp_path / "w.safetensors.part").write_bytes(b"12345")
    monkeypatch.setattr(net, "get", lambda url, **kw: R())
    mv.setup._fetch({"to": str(tmp_path), "name": "w.safetensors", "url": "https://huggingface.co/x/resolve/main/w.safetensors"}, lambda d, t: None)
    assert (tmp_path / "w.safetensors").read_bytes() == b"12345"


def test_a_second_download_is_refused_while_the_first_is_being_checked(mv, monkeypatch):
    seen = []

    def slow(what, c=None):
        seen.append(mv.setup._dl["running"])
        with pytest.raises(mv.lib.Wrong, match="running already"): mv.setup.download("ears")
        raise mv.lib.Wrong("nothing is missing")
    monkeypatch.setattr(mv.setup, "_ready", slow)
    with pytest.raises(mv.lib.Wrong, match="nothing is missing"): mv.setup.download("stills")
    assert seen == [True] and mv.setup._dl["running"] is False


def test_the_shipped_test_video_is_made_at_once_refused_until_set_up_and_deleted_like_any(mv, monkeypatch):
    from plugins.videomaker.engine import spec
    monkeypatch.setattr(mv.setup, "missing_words", lambda upto="video", name=None: "Music videos are not set up yet (the song model).")
    with pytest.raises(mv.lib.Wrong, match="not set up"): mv.jobs.test_video()
    assert not mv.jobs.names()
    monkeypatch.setattr(mv.setup, "missing_words", lambda upto="video", name=None: "")
    name = mv.jobs.test_video(); sp = spec.load(name)
    assert mv.jobs._queue()[0]["video"] == name and mv.jobs._queue()[0]["upto"] == "video"
    assert {s["kind"] for s in sp["shots"]} >= {"scene", "medium", "close"} and any(s["cutaway"] for s in sp["shots"]) and any(s["still"] for s in sp["shots"])
    assert mv.jobs.test_video() != name                                   # a second one is a second video, never the first written over
    mv.jobs._save_queue([]); mv.jobs.delete(name); assert name not in mv.jobs.names()


def test_what_a_job_needs_depends_on_how_far_it_goes(mv, monkeypatch):
    name = new(mv)                                                       # a song was brought: the song model is not needed
    base = {k: {"ok": True, "own": False, "words": ""} for k in ("plugin", "comfy", "nodes", "video", "stills", "ears", "ffmpeg", "song")}
    monkeypatch.setattr(mv.setup, "check", lambda: {**base, "video": {"ok": False, "own": False}, "song": {"ok": False}})
    assert mv.setup.missing_words("stills", name) == "" and "the video model" in mv.setup.missing_words("video", name)
    assert "the song model" in mv.setup.missing_words("stills", None)


def test_a_judge_that_reasons_first_is_given_room_to_answer(mv, monkeypatch):
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 0; budgets = []

    def ask(key, image, prompt, private, max_tokens):                     # GLM 5.3 Flash: its thinking comes first, and 200 tokens held only that
        budgets.append(max_tokens)
        if max_tokens < 1000: return "", "Eyes", "returned nothing"
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        return '{"ok": true, "why": ""}', "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    run(mv, name)
    st = mv.jobs.state(name)
    assert budgets and min(budgets) >= 1000 and not st.get("judge_note") and st["stills_judged"] and st["notes"]


def test_the_judge_is_never_shown_the_fade_in_or_the_fade_out(mv, tmp_path):
    from plugins.videomaker.engine import check
    v = tmp_path / "v.mp4"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x36:rate=24:duration=20", "-pix_fmt", "yuv420p", str(v)], check=True)
    hide = check.fades(v); assert hide[0] == (0.0, 1.0) and abs(hide[1][0] - 17.5) < 0.1 and check.fades(v, False) == []
    last = check.moments(12.0, 8.0, 8, hide)                                  # the last take runs into the fade-out: its frames stop before it
    assert max(last) < 17.5 and min(check.moments(0.0, 6.0, 8, hide)) > 1.0


def test_the_judge_the_ai_and_a_person_each_keep_their_own_note_on_a_shot(mv, monkeypatch):
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 0; asked = []

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""      # the stills: not what this test is about
        asked.append(prompt); bad = "close-up" in prompt
        return ('{"ok": false, "why": "the face changed by frame 6"}' if bad else 'Looks right. {"ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    run(mv, name)
    assert len(asked) == 4 and mv.jobs.state(name)["notes"]["chorus"]["ai"]["ok"] is False and mv.jobs.state(name)["notes"]["verse"]["ai"]["ok"] is True
    mv.jobs.verdict(name, "chorus", True, by="her")                     # she says fine: the judge's word stays beside hers
    rows = mv.jobs.view(name)["shots"]["chorus"]["notes"]
    assert [(n["by"], n["ok"]) for n in rows] == [("her", True), ("ai", False)]
    mv.jobs.verdict(name, "chorus", True); mv.jobs.verdict(name, "chorus", None, by="her")
    assert [(n["by"], n["ok"]) for n in mv.jobs.view(name)["shots"]["chorus"]["notes"]] == [("person", True), ("ai", False)]
    n = len(asked); run(mv, name, shots_again=["verse"])                # filmed anew: only that shot is judged again, and its notes start over
    assert len(asked) == n + 1 and set(mv.jobs.state(name)["notes"]["verse"]) == {"ai"} and "person" in mv.jobs.state(name)["notes"]["chorus"]
    mv.conf["auto_judge"] = False; run(mv, name, shots_again=["verse"])
    assert len(asked) == n + 1


def test_the_judge_level_sets_what_it_looks_for_and_how_many_frames_and_it_can_look_again(mv, monkeypatch):
    from core import image_describe
    d = mv.director; name = new(mv); mv.conf["judge"] = "eyes"; asked = []
    assert d.frames("easy", 50) == 8 and d.frames("normal", 6) == 8 and d.frames("normal", 30) == 10 and d.frames("normal", 90) == 12 and d.frames("picky", 90) == 16
    assert "fingers" in d.look("picky") and "fingers" not in d.look("normal") and "camera moved in" not in d.look("easy")
    reply = ['{"ok": true, "why": ""}']

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""      # the stills: not what this test is about
        asked.append(prompt); return reply[0], "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    run(mv, name)
    said = next(a for a in asked if "a grown woman (a blue dress)" in a)                 # who she is, written out; and that she sings
    assert "{her}" not in said and "sings in this take" in said and "minor" not in said
    with pytest.raises(mv.lib.Wrong, match="nothing for the judge"): mv.jobs.queue(new(mv), "judge")
    mv.conf["judge_level"] = "picky"; reply[0] = '{"ok": false, "minor": true, "why": "six fingers in frame 3"}'; n = len(asked)
    st = run(mv, name, "judge")                                                          # every take again, at the new level
    assert len(asked) == 2 * n and '"minor": true when' in asked[-1] and "fingers" in asked[-1]
    assert st["notes"]["verse"]["ai"]["minor"] is True and "flagged" in st["text"]
    reply[0] = "I think it looks lovely!"; st = run(mv, name, "judge")                  # an answer that cannot be read is said, not lost
    assert "could not be read" in st["judge_note"] and not any("ai" in v for v in st["notes"].values())
    mv.conf["judge"] = ""
    with pytest.raises(mv.lib.Wrong, match="No judge"): mv.jobs.queue(name, "judge")


def test_a_shot_the_judge_flags_is_filmed_again_up_to_the_budget(mv, monkeypatch):
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 2; seen = []

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""      # the stills: not what this test is about
        bad = "close shot of a clock" in prompt; seen.append(bad)
        return ('{"ok": false, "why": "the clock melts"}' if bad and seen.count(True) < 3 else '{"ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name)
    assert seen.count(True) == 3 and st["notes"]["cut"]["ai"]["ok"] is True                   # the clock cutaway: flagged, filmed again twice, fine the third time
    assert any("Filmed again" in x and "cut" in x for x in st["makers"])
    runs = len(mv.c.runs); seen.clear(); mv.conf["judge_redo"] = 0
    st = run(mv, name, shots_again=["cut"])                                                    # 0: only flagged
    assert seen.count(True) == 1 and st["notes"]["cut"]["ai"]["ok"] is False and not any("Filmed again" in x for x in st.get("makers") or [])
    plan_ = mv.lib.read_json(mv.lib.video_dir(name) / "made_plan.json")
    was = st["notes"]["cut"]["ai"]["run"]
    assert mv.jobs._flagged_by_judge(name, plan_, was) == ["cut"]
    mv.conf["judge_redo"] = 2; runs = len(mv.c.runs); seen.clear()
    st = run(mv, name)                                                                         # a later make: the flag an earlier one left is a note, and is not filmed again by itself
    assert len(mv.c.runs) == runs and not seen and st["notes"]["cut"]["ai"]["ok"] is False and st["notes"]["cut"]["ai"]["run"] == was
    assert mv.jobs._flagged_by_judge(name, plan_, st["job"]["id"]) == []
    mv.jobs.verdict(name, "cut", True)                                                            # a person said fine: never filmed again for the judge
    assert mv.jobs._flagged_by_judge(name, plan_, was) == []


def test_a_shot_the_camera_creeps_in_is_filmed_again_in_more_takes_and_kept_so(mv, monkeypatch):
    """The same words creep the same way: the judge's flag on a push-in cuts the shot into one take more instead."""
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 1; mv.conf["judge_level"] = "picky"; seen = []      # only the Picky judge minds it

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        bad = "A medium shot" in prompt; seen.append(bad)
        assert '"moved": true when the camera moved in' in prompt and "the camera moved in until the face fills" in prompt
        return ('{"ok": false, "moved": true, "why": "the camera pushes in"}' if bad and seen.count(True) == 1 else '{"ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name)
    takes = [t["name"] for t in mv.lib.read_json(mv.lib.video_dir(name) / "made_plan.json")["takes"] if t["shot"] == "verse"]
    assert takes == ["verse-a", "verse-b"] and st["split"]["verse"] == [2, "auto"]
    assert any("moved in on verse (2 takes)" in x for x in st["makers"]) and st["notes"]["verse"]["ai"]["ok"] is True
    runs = len(mv.c.runs); run(mv, name)                                                          # kept: a later make plans it the same and films nothing
    assert len(mv.c.runs) == runs and "verse-a" in (mv.jobs.spec.load(name)["work"] / "plan.txt").read_text()
    assert mv.jobs.view(name)["shots"]["verse"]["cut"] == 2                                       # the page says so on the shot's Take, where a person can put it back
    text, r = mv.jobs.read(name); mv.jobs.save(name, text.replace("    shot: medium\n", "    shot: medium\n    take: one\n")); assert not mv.jobs.view(name)["shots"]["verse"]["cut"]
    sp = mv.jobs._split(name, mv.jobs.spec.load(name))                                            # the person's own take: theirs wins
    assert next(x for x in sp["shots"] if x["name"] == "verse")["take"] == "one"


def test_a_take_starts_again_from_its_still_every_24_s_unless_set_and_take_one_says_it_wears(mv):
    """Every carry wears a take's top and left edges and dulls it (the VAE, measured on a 140 s beach take)."""
    from plugins.videomaker.engine import plan, spec
    sp = spec.parse(FILE.replace("  file: true\n", ""), "t")
    takes = lambda p: [t for t in p["takes"] if t["shot"] == "chorus"]
    assert plan.longest() == 24.0
    mv.conf["longest_take"] = 99; assert plan.longest() == 60.0
    mv.conf["longest_take"] = "x"; assert plan.longest() == 24.0
    mv.conf["longest_take"] = 12; assert plan.longest() == 12.0
    sp["shots"][-1]["take"] = "one"
    p = plan.build(sp, WORDS, 140.0)
    worn = [m for m in p["moved"] if "worn" in m]
    assert worn and worn[0]["shot"] == "chorus" and len(takes(p)) == 1 and "wear" in plan.moved_words(worn[0])
    sp["shots"][-1]["take"] = "auto"; mv.conf["longest_take"] = 24
    p = plan.build(sp, WORDS, 140.0)
    assert len(takes(p)) >= 5 and not [m for m in p["moved"] if "worn" in m]
    mv.conf["longest_take"] = 60                                                           # allowed, and named: every take past 24 s will wear
    p = plan.build(sp, WORDS, 140.0)
    assert [m["shot"] for m in p["moved"] if "worn" in m] == ["chorus"] and "Longest take" in plan.table(p)


def test_the_frames_a_long_take_carries_are_mended_when_asked(mv, tmp_path):
    import numpy as np; from PIL import Image
    from plugins.videomaker.engine import shoot
    rng = np.random.default_rng(1); a = np.full((200, 320, 3), 200, np.float32)
    a[:30, :, :] += rng.normal(0, 40, (30, 320, 3)); a[:, :30, :] += rng.normal(0, 40, (200, 30, 3))      # a rough top and left band
    Image.fromarray(a.clip(0, 255).astype(np.uint8)).save(tmp_path / "f.png")
    out = np.asarray(Image.open(__import__("io").BytesIO(shoot.mend(tmp_path / "f.png", [[215.0, 1.0]] * 3))), dtype=np.float32)
    assert out[:24, 60:].std() < 0.5 * a.clip(0, 255)[:24, 60:].std() and abs(out[100:, 100:].mean() - 215) < 2      # smoothed, and brought to the take's colours


def test_the_lyrics_go_on_screen_as_a_track_burned_in_or_not_at_all(mv):
    import subprocess
    from plugins.videomaker.engine import captions, spec
    subs = lambda f: subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s", "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(f)], capture_output=True, text=True).stdout.split()
    name = new(mv); run(mv, name); vd = mv.lib.video_dir(name)
    srt = (vd / f"{name}.srt").read_text()
    assert "One two three four five" in srt and " --> " in srt and (vd / f"{name}.vtt").read_text().startswith("WEBVTT")
    assert subs(mv.lib.final(name)) == ["mov_text"] and mv.jobs.view(name)["video"]["vtt"]           # the default: a track to switch on
    for mode, track, kept in (("burned", [], True), ("off", [], False)):
        text, r = mv.jobs.read(name); d = spec.raw(text); d["captions"] = mode; mv.jobs.save(name, data=d, was=r)
        assert spec.load(name)["captions"] == mode and spec.raw(spec.path(name).read_text())["captions"] == mode
        runs = len(mv.c.runs); run(mv, name)
        assert len(mv.c.runs) == runs and subs(mv.lib.final(name)) == track and (vd / f"{name}.srt").exists() is kept      # only the finished file is made again
    assert captions.cues([{"text": "a", "start": 1.0, "end": 1.0}, {"text": "b", "start": 2.0, "end": 3.0}], 10) == [(1.8, 4.2, "b")]
    with pytest.raises(mv.lib.Wrong, match="captions:"): spec.parse(FILE.replace("film: Plain", "captions: loud\nfilm: Plain"), name)
    assert spec.parse(FILE.replace("film: Plain", "captions: off\nfilm: Plain"), name)["captions"] == "off"            # YAML's bare off


def test_a_thumbnail_is_set_in_a_look_whose_options_the_file_may_change_and_is_drawn_again_when_saved(mv):
    import io
    from PIL import Image
    from plugins.videomaker.engine import spec, thumb
    o, bad = thumb.style({}); assert not bad and o["look"] == thumb.DEFAULT == "bold" and o["edge"] == "thick" and o["words"] is True
    o, bad = thumb.style({"look": "Neon", "side": "center", "color": "FFE600", "glow": False, "still": "verse", "text": "Hi"})
    assert not bad and (o["side"], o["colour"], o["glow"], o["back"]) == ("centre", "#ffe600", "none", "dim")       # the look's own where the entry says nothing
    assert [b.split(":")[0] for b in thumb.style({"look": "nope", "side": "up", "colour": "red", "shine": 1})[1]] == ["thumbnail.look", "thumbnail.side", "thumbnail.colour", "thumbnail.shine"]
    assert {l["key"] for l in thumb.table()["looks"]} == set(thumb.LOOKS) and set(thumb.table()["choices"]) == set(thumb.CHOICES)
    with pytest.raises(mv.lib.Wrong, match="thumbnail.look"): spec.parse(FILE + "thumbnail: {look: nope}\n", "x")
    name = new(mv); st = run(mv, name); tp = mv.lib.video_dir(name) / "thumbnail.jpg"; was = tp.read_bytes(); runs = len(mv.c.runs)
    seen = {k: mv.jobs.thumb_preview(name, {"look": k, "text": "Two\nLines"}, 320) for k in thumb.LOOKS}
    assert len(set(seen.values())) == len(thumb.LOOKS) and Image.open(io.BytesIO(seen["neon"])).size == (320, 180) and tp.read_bytes() == was      # every look its own picture, nothing written
    assert seen["picture"] == mv.jobs.thumb_preview(name, {"look": "picture", "text": "Other words"}, 320)                              # the picture alone
    assert mv.jobs.thumb_preview(name, {"look": "bold", "side": "left"}, 320) != mv.jobs.thumb_preview(name, {"look": "bold", "side": "right"}, 320)
    with pytest.raises(mv.lib.Wrong, match="thumbnail.size"): mv.jobs.thumb_preview(name, {"size": "huge"})
    text, r = mv.jobs.read(name); d = spec.raw(text); d["thumbnail"] = {"look": "scifi", "text": "Stay"}; new_rev = mv.jobs.save(name, data=d, was=r)["rev"]
    assert tp.read_bytes() != was and mv.jobs.state(name)["rev"] == new_rev != st["rev"] and len(mv.c.runs) == runs       # drawn at once, and the video is still up to date
    assert Image.open(tp).size == (1280, 720) and spec.load(name)["thumbnail"]["glow"] == "#18b4ff"
    text, r = mv.jobs.read(name); d = spec.raw(text); d["title"] = "Another"; d["thumbnail"]["look"] = "band"; mv.jobs.save(name, data=d, was=r)
    assert mv.jobs.state(name)["rev"] == new_rev                                                                          # more than the thumbnail changed: that is a make's to bring up to date


def test_the_judge_picks_the_best_draft_of_each_still_and_draws_again_one_with_none(mv, monkeypatch):
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 1; asked = []
    monkeypatch.setattr(mv.comfy, "counts", lambda: (2, 2))                    # two drafts of each still

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" not in prompt: return '{"ok": true, "why": ""}', "Eyes", ""
        asked.append(prompt); bad = "clock" in prompt and sum("clock" in a for a in asked) == 1
        return ('{"best": 1, "ok": false, "why": "the clock melts in both"}' if bad else '{"best": 2, "ok": true, "why": "sharp"}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name, "stills"); pk = mv.jobs.picks(name)
    assert pk["verse"] == 2 and pk["chorus"] == 2 and pk["cut"] == 2                     # its best, and the clock drawn again then picked
    assert sum("clock" in a for a in asked) == 2 and st["stills_judged"]["cut"]["ok"] is True
    assert "a grown woman (a blue dress)" in next(a for a in asked if "verse" in a or "medium shot" in a.lower())
    assert mv.jobs.view(name)["shots"]["verse"]["still_note"] == {"ok": True, "best": 2, "why": "sharp"}
    mv.jobs.pick(name, "verse", 1); n = len(asked)                                      # a person's pick: kept, and nothing asked again for drafts it saw
    run(mv, name, "stills")
    assert mv.jobs.picks(name)["verse"] == 1 and len(asked) == n


def test_a_still_the_judge_refused_is_drawn_again_by_the_make_that_refused_it_and_by_no_later_one(mv, monkeypatch):
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 1; asked = []

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" not in prompt: return '{"ok": true, "why": ""}', "Eyes", ""
        asked.append(prompt); return ('{"best": 1, "ok": false, "why": "the clock melts"}' if "clock" in prompt else '{"best": 1, "ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name, "stills")
    assert sum("clock" in a for a in asked) == 2 and st["stills_judged"]["cut"]["ok"] is False       # refused, drawn again once, refused again: kept and flagged
    drawn, n = len(mv.c.runs), len(asked); run(mv, name, "stills")                                  # a later make (or Film again on another shot)
    assert len(mv.c.runs) == drawn and len(asked) == n


def test_a_song_brought_gets_its_look_and_shots_written_around_its_words(mv, monkeypatch):
    heard = "[Verse]\nOne two three four five\nSix seven eight nine ten\n\n[Chorus]\nRed green blue and gold\nStay with me tonight\n"
    monkeypatch.setattr(mv.jobs.song, "transcribe", lambda f, ears="turbo", log=print, cancel=None: {"lyrics": heard, "lang": "en", "ears": ears, "words": WORDS, "secs": 20.0})
    asked = []
    good = """title: Something the model made up
song:
  lyrics: |
    [Verse]
    Words the model changed
film: Warm dusk light, photorealistic
cast:
  singer:
    who: a grown woman with short dark hair
    look: a yellow raincoat
places:
  pier: a wooden pier at dusk
shots:
  - name: open
    at: Verse
    frame: "A medium shot: {singer} stands on {pier}, facing the camera."
    action: She sings, the wind in her hair.
  - name: gull
    at: Six seven
    cutaway: 3
    frame: "A gull on a post of {pier}. No people."
    action: It flaps once.
  - name: loud
    at: Chorus
    shot: wide
    frame: "A wide shot: {singer} small at the end of {pier}."
    action: She sings and spreads her arms.
"""
    def ask(messages):
        asked.append(messages)
        return "```yaml\n" + (good.replace("{pier}.", "{dock}.") if len(asked) == 1 else good) + "```"      # the first has a mistake: shown it, fixed
    monkeypatch.setattr(mv.director, "_ask", ask)
    f = mv.tmp / "Pier_Song.flac"; subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=20", str(f)], check=True)
    with pytest.raises(mv.lib.Wrong, match="no picture named"): mv.jobs.from_song(f.name, f.read_bytes(), "", "turbo", {"idea": "", "picture": "nobody_here"})
    name = mv.jobs.from_song(f.name, f.read_bytes(), "", "turbo", {"idea": "a pier at dusk", "picture": ""})
    job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._now[0] = job
    try: mv.jobs._run(job)
    finally: mv.jobs._now[0] = None
    st = mv.jobs.state(name)
    d = mv.jobs.spec.raw(mv.jobs.read(name)[0])
    assert d["title"] == "Pier Song" and d["song"]["lyrics"].strip() == heard.strip() and d["song"]["file"] is True        # the song is theirs, as it was
    assert [x["name"] for x in d["shots"]] == ["open", "gull", "loud"] and "3 shots are written" in st["text"] and len(asked) == 2
    said = asked[0][1]["content"]
    assert "a pier at dusk" in said and "- [Verse] 0:04 to" in said and "is not in cast or places" in asked[1][-1]["content"]
    assert mv.jobs.problems(name, mv.jobs.read(name)[0]) == ""
    with pytest.raises(mv.lib.Wrong, match="has shots already"): mv.jobs.write_rest(name)
    loud = mv.jobs.song.loudness(f)
    assert len(loud) == 4 and all(-30 < v < 0 for v in loud)                                            # 20 s, a value every 5 s


def test_after_the_song_she_is_told_where_every_shot_landed(mv):
    name = new(mv); run(mv, name, "song", chat="trinity")
    text = mv.told[-1][1]
    assert "the song is made" in text and "- verse:" in text and "- cut: laid over at" in text and "video_make upto stills" in text


def test_a_card_is_drawn_only_for_someone_a_shot_names(mv):
    text = FILE.replace("places:", "  parrot:\n    who: a green parrot\n    look: ruffled\nplaces:")
    name = new(mv, text); run(mv, name, "stills")
    v = mv.jobs.view(name)
    assert v["cards"]["parrot"]["fig"]["drafts"] == [] and len(v["cards"]["her"]["fig"]["drafts"]) == 2


def test_she_is_not_let_to_make_a_second_video_by_the_same_name_by_mistake(mv, tool):
    tool("video_write", title="Test Song", file=FILE)
    text, ok = tool("video_write", title="Test Song", file=FILE)
    assert not ok and "already exists" in text and mv.jobs.names() == ["test_song"]


def test_one_shot_is_changed_added_and_removed_without_writing_the_file(mv, tool):
    name = new(mv)
    text, ok = tool("video_shot", name=name, shot="verse", fields={"at": "One two", "shot": "close"})
    assert ok and "The file is good" in text and "shot: close" in mv.jobs.read(name)[0].split("name: verse")[1].split("- name")[0]
    text, ok = tool("video_shot", name=name, shot="bridge", fields={"at": "Red green", "frame": "A rainy window. No people."}, after="cut")
    names = [s["name"] for s in mv.jobs.view(name)["data"]["shots"]]
    assert ok and names == ["open", "verse", "cut", "bridge", "chorus"]
    assert "not a field" in tool("video_shot", name=name, shot="verse", fields={"colour": "red"})[0]
    text, ok = tool("video_shot", name=name, shot="bridge", remove=True)
    assert ok and "bridge" not in [s["name"] for s in mv.jobs.view(name)["data"]["shots"]]


def test_warnings_name_what_is_allowed_but_likely_wrong(mv):
    text = FILE.replace("places:", "  parrot:\n    look: green\nplaces:").replace("    [Chorus]\n", "    [Bridge]\n    (instrumental)\n\n    [Chorus]\n")
    w = mv.jobs.warnings(text)
    assert any("cast.parrot" in x for x in w) and any("(instrumental)" in x for x in w) and not any("cast.her" in x for x in w)


def test_the_image_describer_reads_the_stills_in_numbered_grids_for_quality(mv, monkeypatch):
    from core import image_describe
    from plugins.videomaker import describe
    asked = []
    monkeypatch.setattr(image_describe, "engine", lambda: "glm")
    monkeypatch.setattr(image_describe, "ask", lambda key, img, prompt, private, max_tokens: (asked.append((key, prompt)), ("1: a woman, waist up; no quality problems seen.\nWorst: none", "GLM", ""))[1])
    name = new(mv); run(mv, name, "stills")
    words = describe.stills(name)
    assert words.startswith("What the image describer (glm) saw") and len(asked) == 1 and asked[0][0] == "glm"      # the draft in use of 2 cards and 4 stills: one grid
    assert "QUALITY only" in asked[0][1] and "1 = cast card for her (full figure)" in asked[0][1] and "one or two sentences" in asked[0][1]
    assert describe.stills(name) == words and len(asked) == 1                  # asked again (her wake-up, then video_look): from what was kept
    monkeypatch.setattr(image_describe, "engine", lambda: "clip"); mv.conf["judge"] = ""
    assert describe.stills(name) == ""


def test_the_judge_switched_off_describes_nothing_either(mv, monkeypatch):
    from core import image_describe
    from plugins.videomaker import describe
    monkeypatch.setattr(image_describe, "engine", lambda: "clip"); mv.conf["judge"] = "eyes"
    assert describe.who() == ["eyes"]
    mv.conf["judge"] = ""; assert describe.who() == []                        # nobody: the one switch
    mv.conf["judge"] = "eyes"; mv.conf["auto_judge"] = False                   # the old second switch, still in a settings file
    assert describe.who() == [] and mv.lib.judge() == ""
    mv.conf["auto_judge"] = None; assert mv.lib.judge() == "eyes"             # cleared by the page when a judge is picked
    mv.conf["auto_judge"] = False
    monkeypatch.setattr(image_describe, "engine", lambda: "glm")
    assert describe.who() == ["glm"]                                           # the describer picked in Settings > Images is its own choice


def test_a_describer_that_refuses_pictures_hands_over_to_the_judge(mv, monkeypatch):
    from core import image_describe
    from plugins.videomaker import describe
    monkeypatch.setattr(image_describe, "engine", lambda: "blind"); mv.conf["judge"] = "eyes"; asked = []

    def ask(key, img, prompt, private, max_tokens):
        asked.append(key)
        return ("", key, "failed (400 Invalid image)") if key == "blind" else ("1: fine. Worst: none", "Eyes", "")
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    name = new(mv); run(mv, name, "stills"); asked.clear(); words = describe.stills(name)      # the still judge looked first: not counted here
    assert asked == ["blind", "eyes"] and "describer (eyes) saw (blind (failed (400 Invalid image)) could not read" in words and "could not read pictures 1" not in words


def test_a_song_in_english_and_spanish_is_timed_by_both_hearings(mv):
    from plugins.videomaker.engine import plan
    ls = [{"sec": "Verse", "text": "Walk with me tonight"}, {"sec": "Verse", "text": "Mi corazón no duerme"}]
    heard = {"langs": ["en", "es"], "en": [["Walk", 1.0, 1.2], ["with", 1.3, 1.4], ["me", 1.5, 1.6], ["tonight", 1.7, 2.0], ["me", 3.0, 3.2], ["core", 3.3, 3.5]],
             "es": [["walk", 1.0, 1.2], ["mi", 3.0, 3.2], ["corazon", 3.3, 3.8], ["no", 3.9, 4.0], ["duerme", 4.1, 4.6]]}
    words, share = plan.align(ls, heard, 10.0)
    assert share == 1.0 and [round(w["t"], 1) for w in words[4:]] == [3.0, 3.3, 3.9, 4.1]
    assert plan.tok("Mi corazón, niño") == ["mi", "corazon", "nino"]
    assert plan.align(ls[:1], [["Walk", 1.0, 1.2], ["with", 1.3, 1.4], ["me", 1.5, 1.6], ["tonight", 1.7, 2.0]], 5.0)[1] == 1.0     # the old plain list still reads


def test_the_language_line_is_checked_and_kept(mv):
    from plugins.videomaker.engine import spec
    name = new(mv, FILE.replace("  file: true\n", "  file: true\n  language: en, es\n"))
    assert spec.load(name)["song"]["langs"] == ["en", "es"] and "language: en, es" in spec.dump(spec.raw(mv.jobs.read(name)[0]))
    with pytest.raises(mv.lib.Wrong, match="two-letter codes"): spec.parse(FILE.replace("  file: true\n", "  file: true\n  language: spanish\n"), name)


def test_a_judge_is_never_shown_the_cutaway_lying_over_a_take(mv):
    from plugins.videomaker.engine import check
    t = check.moments(10.0, 10.0, 8, avoid=[(13.0, 17.0)])
    assert len(t) == 8 and not any(12.9 <= x <= 17.1 for x in t) and t[0] < 11 and t[-1] > 19
    assert len(check.moments(10.0, 4.0, 8, avoid=[(9.0, 15.0)])) == 8          # all of it covered: the take as it is


def test_a_still_of_one_person_drawn_from_her_two_cards_says_there_is_one_of_her(mv):
    name = new(mv); run(mv, name, "stills")
    prompts = [g["enc"]["inputs"]["prompt"] for g in mv.c.runs if "enc" in g]
    verse = next(p for p in prompts if p.startswith("A medium shot"))
    assert "exactly one woman in the picture" in verse and not any("exactly one" in p for p in prompts if "No people" in p)


def test_a_place_people_are_in_is_drawn_once_and_every_still_set_there_is_drawn_from_it(mv, monkeypatch):
    import yaml
    from plugins.videomaker.engine import spec
    talk(mv, monkeypatch); text = EPISODE.replace("  room: a dim station module\n", "  room:\n    card: yes\n    what: a dim station module\n")
    name = mv.jobs.create("Empty Universe", text); sp = spec.load(name); assert sp["rooms"] == ["room"] and sp["places"]["room"] == "a dim station module" and not sp["pics"]
    assert yaml.safe_load(spec.dump(spec.raw(text)))["places"]["room"] == {"what": "a dim station module", "card": True}      # the form keeps it
    st = run(mv, name, "stills"); assert st["status"] == "done", st.get("error")
    runs = [g for g in mv.c.runs if "enc" in g]; prompts = [g["enc"]["inputs"]["prompt"] for g in runs]
    card = [p for p in prompts if p.startswith("The whole of a dim station module, empty. The camera stands at the front of it and looks back")]
    assert len(card) == 2 and "Nobody is in the picture" in card[0]                               # the place, empty, drawn from its words: two drafts, since a wrong one is in every still after it
    v = mv.jobs.view(name); assert len(v["rooms"]["room"]["drafts"]) == 2 and v["rooms"]["room"]["picked"] == 1      # shown on the page, to pick or draw again
    hello = next(g for g in runs if g["enc"]["inputs"]["prompt"].startswith("A close-up of the woman from image 1"))
    assert "in a dim station module (the very place shown in image 2: the same walls" in hello["enc"]["inputs"]["prompt"] and sum(n["class_type"] == "LoadImage" for n in hello.values()) == 2      # her card, then the room's
    speaker = next(g for g in runs if g["enc"]["inputs"]["prompt"].startswith("A close-up of an intercom"))
    assert "the very place shown in image 1" in speaker["enc"]["inputs"]["prompt"]                # a picture with nobody in it is drawn from the room too
    n = len(mv.c.runs); run(mv, name, "stills"); assert len(mv.c.runs) == n                       # kept: nothing is drawn twice
    plain = mv.jobs.create("Empty Universe", EPISODE); run(mv, plain, "stills")                   # a place that is only a sentence: as it always was
    assert not [p for p in [g["enc"]["inputs"]["prompt"] for g in mv.c.runs[n:] if "enc" in g] if "the very place" in p or p.startswith("The whole of")] and not mv.jobs.view(plain)["rooms"]


# -- models a person already has, Get everything, damaged downloads ----------------------------------------------------

def test_a_model_the_person_has_under_another_name_or_in_a_subfolder_is_used_and_never_fetched(mv, tmp_path):
    for folder in ("diffusion_models", "vae", "text_encoders", "latent_upscale_models"): (tmp_path / "comfy" / folder).mkdir(parents=True)
    mv.c.paths = {f: [str(tmp_path / "comfy" / f)] for f in ("diffusion_models", "vae", "text_encoders", "latent_upscale_models")}
    mv.c.models["diffusion_models"] = ["qwen_image_2.1_int8_convrot.safetensors", "LTX\\ltx-2.5-22b-distilled-transformer-nvfp4.safetensors"]    # Windows names, in a subfolder, the other build
    mv.c.models["text_encoders"] = ["qwen/qwen3vl_8b_bf16.safetensors", "gemma4-12b-with-proj-ltx-2.5-bf16.safetensors"]
    from plugins.videomaker.engine import shoot, stills
    c = mv.setup.check()
    assert c["video"]["ok"] and c["stills"]["ok"] and not c["video"]["can_download"] and not c["stills"]["can_download"]
    assert next(f for f in c["video"]["files"] if f["folder"] == "diffusion_models")["as"] == "LTX\\ltx-2.5-22b-distilled-transformer-nvfp4.safetensors"
    assert shoot.models()["unet"] == "LTX\\ltx-2.5-22b-distilled-transformer-nvfp4.safetensors" and stills.files()["clip"] == "qwen/qwen3vl_8b_bf16.safetensors"
    assert all(t["what"] not in ("video", "stills") for t in c["todo"])
    with pytest.raises(mv.lib.Wrong, match="Nothing is missing"): mv.setup.download("video")


def test_get_everything_fetches_what_is_missing_in_order_and_one_failure_does_not_stop_the_rest(mv, tmp_path, monkeypatch):
    for folder in ("diffusion_models", "vae", "text_encoders", "latent_upscale_models", "checkpoints"): (tmp_path / "comfy" / folder).mkdir(parents=True)
    mv.c.paths = {f: [str(tmp_path / "comfy" / f)] for f in ("diffusion_models", "vae", "text_encoders", "latent_upscale_models", "checkpoints")}
    mv.c.models = {k: [m for m in v if "ltx" not in m] for k, v in mv.c.models.items()}
    monkeypatch.setattr(mv.setup, "_build_env", lambda c: "")
    done, threads = [], []
    monkeypatch.setattr(mv.setup, "_one", lambda what, todo, stopped=None: done.append((what, len(todo))))
    monkeypatch.setattr(mv.setup.threading, "Thread", lambda target, args=(), **kw: type("T", (), {"start": lambda self: threads.append(lambda: target(*args)), "join": lambda self, *a: None})())
    mv.setup.download("all")
    assert mv.setup._dl["plan"] == ["ears", "song", "video"]               # the pictures model is there already
    threads.pop()()                                                       # the thread's work, here
    assert done == [("ears", 0), ("song", 1)] and "Hugging Face account" in mv.setup._dl["error"] and not mv.setup._dl["running"]
    mv.conf["hf_token"] = "hf_x"; done.clear(); mv.setup.download("all"); threads.pop()()
    assert done == [("ears", 0), ("song", 1), ("video", 5)] and mv.setup._dl["error"] == ""


def test_a_reload_keeps_the_plan_and_the_plugin_start_takes_it_up_a_stop_drops_it(mv, monkeypatch, tmp_path):
    (tmp_path / "comfy" / "checkpoints").mkdir(parents=True); mv.c.paths = {"checkpoints": [str(tmp_path / "comfy" / "checkpoints")]}      # the song model can be fetched into ComfyUI
    monkeypatch.setattr(mv.setup, "_build_env", lambda c: "")
    done, threads = [], []

    def one(what, todo, stopped=None):
        done.append(what)
        if what == "ears": mv.setup.stop_download(keep=True); raise mv.lib.Stopped()      # the reload came in the middle of it
    monkeypatch.setattr(mv.setup, "_one", one)
    monkeypatch.setattr(mv.setup.threading, "Thread", lambda target, args=(), **kw: type("T", (), {"start": lambda self: threads.append(lambda: target(*args)), "join": lambda self, *a: None})())
    mv.setup.download("all"); threads.pop()()
    assert done == ["ears"] and mv.lib.shared().plan == ["ears", "song"] and not mv.setup._dl["running"]
    monkeypatch.setattr(mv.setup, "_one", lambda what, todo, stopped=None: done.append(what))
    mv.setup.resume(); threads.pop()()
    assert done == ["ears", "ears", "song"] and mv.lib.shared().plan == []
    mv.lib.shared().plan = ["song"]; mv.setup.stop_download(); mv.setup.resume()
    assert not threads                                                    # a person's Stop: nothing is taken up


def test_a_download_that_does_not_match_its_sha256_is_thrown_away(mv, tmp_path, monkeypatch):
    import hashlib
    from core import net
    body = b"model bytes" * 100

    class R:
        def __init__(self, sha): self.status_code, self.headers, self.history = 200, {"Content-Length": str(len(body)), "X-Linked-Etag": f'"{sha}"'}, []
        def iter_content(self, n): yield body
    f = {"to": str(tmp_path), "name": "m.safetensors", "url": "https://huggingface.co/x/resolve/main/m.safetensors"}
    monkeypatch.setattr(net, "get", lambda url, **kw: R("0" * 64))
    with pytest.raises(RuntimeError, match="damaged"): mv.setup._fetch(f, lambda d, t: None)
    assert not (tmp_path / "m.safetensors").exists() and not (tmp_path / "m.safetensors.part").exists()
    monkeypatch.setattr(net, "get", lambda url, **kw: R(hashlib.sha256(body).hexdigest()))
    mv.setup._fetch(f, lambda d, t: None)
    assert (tmp_path / "m.safetensors").read_bytes() == body


# -- import and export -------------------------------------------------------------------------------------------------

def test_a_bundle_carries_the_file_its_pictures_and_song_and_imports_without_writing_over_anything(mv):
    import io, zipfile
    name = new(mv); mv.jobs.song_put(name, "mine.mp3", b"ID3 fake song")
    fname, data, mime = mv.jobs.export(name, whole=True)
    z = zipfile.ZipFile(io.BytesIO(data))
    assert fname == f"{name}.zip" and set(z.namelist()) == {"video.yaml", "pictures/her.png", "song.mp3"}
    assert mv.jobs.export(name)[1].decode() == mv.jobs.read(name)[0]
    first = mv.jobs.import_file(fname, data)                               # here already, the same picture: used as it is
    assert first != name and mv.jobs.picture_names() == ["her"] and "Test Song (2)" in mv.jobs.read(first)[0]
    assert (mv.lib.video_dir(first) / "song.mp3").read_bytes() == b"ID3 fake song"
    mv.jobs.picture_put("her", png((10, 20, 30), (80, 160)))                # someone else's "her": not the same picture
    mine = mv.lib.picture("her").read_bytes()
    second = mv.jobs.import_file(fname, data)
    assert mv.lib.picture("her").read_bytes() == mine and "her_2" in mv.jobs.picture_names()
    assert "ref: her_2" in mv.jobs.read(second)[0] and "Test Song (3)" in mv.jobs.read(second)[0]


def test_an_import_refuses_what_is_not_a_video(mv):
    import io, zipfile
    with pytest.raises(mv.lib.Wrong, match="not a video"): mv.jobs.import_file("x.yaml", b"\xff\xfe\x00bad")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z: z.writestr("../evil.yaml", "title: x"); z.writestr("pictures/../../a.png", b"x")
    with pytest.raises(mv.lib.Wrong, match="no video.yaml"): mv.jobs.import_file("x.zip", buf.getvalue())
    name = mv.jobs.import_file("plain.yaml", FILE.encode())
    assert mv.jobs.read(name)[0] == FILE


# -- found by the second hunt -----------------------------------------------------------------------------------------

def test_a_title_with_an_emoji_and_a_quote_is_kept_whole(mv):
    name = mv.jobs.create("Don't Stop 🎶")
    assert mv.jobs.view(name)["data"]["title"] == "Don't Stop 🎶" and mv.jobs.listing()[0]["title"] in ("Don't Stop 🎶", "Test Song")
    json.dumps(mv.jobs.view(name), ensure_ascii=False).encode("utf-8")     # what the page is sent can be sent
    for t in ("*NSYNC tribute", "yes", "- Untitled -", "@midnight"):
        assert mv.jobs.view(mv.jobs.create(t))["data"]["title"] == t


def test_a_file_with_aliases_or_poison_values_is_refused_or_cleaned(mv):
    with pytest.raises(mv.lib.Wrong, match="anchors or aliases"):
        mv.jobs.create("Bomb", "title: x\na: &a [x, x]\nb: [*a, *a]\nsong: {style: pop, lyrics: la}\nshots: []\n")
    name = mv.jobs.create("Odd", "title: Odd\nsong: {style: pop, lyrics: \"la \\ud83c\\udfb6\"}\nshots:\n  - {name: a, at: Intro, frame: x, cutaway: .nan, still: !!binary /w==}\n")
    v = mv.jobs.view(name)
    json.dumps(v, ensure_ascii=False, allow_nan=False).encode("utf-8")
    assert v["data"]["song"]["lyrics"] == "la 🎶" and v["data"]["shots"][0].get("cutaway") is None


def test_a_long_picture_name_that_clashes_gets_a_name_of_its_own_and_never_loops(mv):
    import io, zipfile
    long = "p" * 60
    mv.jobs.picture_put(long, png((1, 2, 3), (40, 40)))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("video.yaml", FILE.replace("ref: her", f"ref: {long}")); z.writestr(f"pictures/{long}.png", png((9, 9, 9), (40, 40)))
        z.writestr("pictures/unused.png", png((5, 5, 5), (10, 10)))
    name = mv.jobs.import_file("x.zip", buf.getvalue())
    ref = next(c["ref"] for c in mv.jobs.view(name)["data"]["cast"].values())
    assert ref != long and len(ref) <= 60 and mv.lib.picture(ref).stem == ref and "unused" not in mv.jobs.picture_names()
    again = mv.jobs.import_file("x.zip", buf.getvalue())                  # the same bundle again: the picture is found by its pixels, not copied a third time
    assert next(c["ref"] for c in mv.jobs.view(again)["data"]["cast"].values()) == ref and len(mv.jobs.picture_names()) == 3


def test_an_eps_behind_a_png_name_is_not_opened(mv):
    with pytest.raises(mv.lib.Wrong, match="not a picture"): mv.jobs.picture_put("x", b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\nshowpage\n")


def test_crlf_files_are_kept_with_single_line_ends(mv):
    name = mv.jobs.import_file("w.yaml", FILE.replace("\n", "\r\n").encode())
    assert "\r" not in mv.jobs.read(name)[0]


def test_a_form_save_keeps_fields_it_does_not_know_and_the_page_is_told_about_comments(mv):
    text = "# my notes\n" + FILE.replace("film: Plain test look", "film: Plain test look\nmood: wistful")
    name = mv.jobs.create("Kept", text)
    assert "comments" in mv.jobs.view(name)["form_loses"]
    mv.jobs.save(name, data=mv.jobs.view(name)["data"])
    assert "mood: wistful" in mv.jobs.read(name)[0] and mv.jobs.view(name)["form_loses"] == ""


def test_video_shot_takes_fields_as_text_and_refuses_a_change_of_nothing(mv):
    name = new(mv)
    r = mv.jobs.shot(name, "verse", '{"action": "She laughs.", "mute": "true"}')
    assert r["shot"]["action"] == "She laughs." and r["shot"]["mute"] is True
    with pytest.raises(mv.lib.Wrong, match="Nothing to change"): mv.jobs.shot(name, "verse", {})


def test_reserved_windows_names_never_become_a_folder(mv):
    assert mv.lib.slug("Con") == "con_" and mv.lib.slug(mv.lib.slug("Con")) == "con_" and mv.lib.slug("console") == "console"
    assert mv.lib.slug("a" * 59 + "_b") == "a" * 59 and mv.lib.slug("x" * 59 + "_") == "x" * 59


def test_a_song_model_left_running_is_found_by_its_script_and_ended_and_nothing_else_is(mv, monkeypatch):
    import sys, time
    from plugins.videomaker.engine import song
    nap = [sys.executable, "-c", "import time; time.sleep(60)"]
    left = subprocess.Popen(nap + [str(song.HERE / "yue2_takes.py"), "job.json"])        # the cmdline names our script, as a real one does
    other = subprocess.Popen(nap + ["somebody_elses.py"])
    ours = subprocess.Popen(nap + [str(song.HERE / "hear.py")]); monkeypatch.setattr(song, "_child", [ours])   # the running job's own: never swept
    try:
        time.sleep(0.5)
        assert [p.pid for p in song.leftovers()] == [left.pid]
        assert song.sweep() == 1 and left.wait(10) is not None
        assert other.poll() is None and ours.poll() is None and song.sweep() == 0
        mv.jobs._now[0] = {"video": "x"}
        with pytest.raises(mv.lib.Wrong, match="Stop"): mv.jobs.free_card()
        mv.jobs._now[0] = None
        assert "Nothing of this plugin was left running here" in mv.jobs.free_card()["words"]
    finally:
        mv.jobs._now[0] = None
        for p in (left, other, ours): p.kill()


def test_small_song_model_takes_go_by_a_name_of_their_own_and_full_keeps_the_old_one(mv):
    import json as j, zlib
    from plugins.videomaker.engine import song
    s = {"style": "pop", "lyrics": "la"}
    old = f"{zlib.crc32(j.dumps(['pop', 'la']).encode()):08x}"
    assert song.precision() == "full" and song.key(s) == old
    mv.conf["song_precision"] = "int8"
    assert song.precision() == "int8" and song.key(s) != old
    fp8 = f"{zlib.crc32(j.dumps(['pop', 'la', 'fp8']).encode()):08x}"
    assert song.key(s) == fp8                                                    # the small model finds the FP8 takes made before it
    mv.conf["song_precision"] = "fp8"; assert song.precision() == "int8"         # the old FP8 choice is the small one now


def test_the_song_waits_until_comfyui_has_really_let_go_of_the_card(mv, monkeypatch):
    held = [6, 3, 0.2]
    def stats(): return {"system": {}, "devices": [{"vram_total": 16 * 2 ** 30, "vram_free": (14 - held[0]) * 2 ** 30, "torch_vram_total": held[0] * 2 ** 30}]}
    def stats_then(): v = stats(); held.pop(0) if len(held) > 1 else None; return v
    monkeypatch.setattr(mv.c, "stats", stats_then); monkeypatch.setattr("time.sleep", lambda s: None)
    said = []
    got = mv.comfy.let_go(said.append)
    assert got[0] < 1 and len(held) == 1 and "free" in said[-1]


def test_a_song_is_sung_in_comfyui_one_take_per_seed_and_out_of_memory_is_told_as_what_to_do(mv, monkeypatch, tmp_path):
    from plugins.videomaker.engine import song
    mv.c.models["checkpoints"] = ["yue2/yue2_3b_bf16.safetensors"]; said = []
    todo = [(1001, str(tmp_path / "a.flac")), (1002, str(tmp_path / "b.flac"))]
    song.sing("pop", "[Verse]\nla", todo, said.append)
    g = mv.c.runs[-1]; assert {"YuE2GenerateABC", "YuE2GenerateMusic", "SaveAudio"} <= {n["class_type"] for n in g.values()}
    assert [r["sing"]["inputs"]["seed"] for r in mv.c.runs] == [1001, 1002] and g["ckpt"]["inputs"]["ckpt_name"] == "yue2/yue2_3b_bf16.safetensors"
    assert all(Path(p).stat().st_size > 1000 for _, p in todo) and "20 s of song" in said[0]
    def oom(*a, **k): raise RuntimeError("torch.OutOfMemoryError: CUDA out of memory. Tried to allocate 2.53 GiB")
    monkeypatch.setattr(mv.c, "run", oom)
    with pytest.raises(mv.lib.Wrong, match="smaller song model"): song.sing("pop", "la", todo[:1], print)
    mv.c.models["checkpoints"] = []
    with pytest.raises(mv.lib.Wrong, match="not in ComfyUI yet"): song.sing("pop", "la", todo[:1], print)
    monkeypatch.setattr(mv.c, "run", type(mv.c).run.__get__(mv.c)); mv.c.models["checkpoints"] = ["yue2_3b_bf16.safetensors"]     # ComfyUI sings again
    monkeypatch.setattr(mv.comfy.cf(), "outputs_of", lambda out: [])            # an older ComfyUI plugin that knows no sound
    Path(todo[0][1]).unlink(); song.sing("pop", "la", todo[:1], print); assert Path(todo[0][1]).stat().st_size > 1000


def test_a_written_song_is_sung_by_comfyui_in_the_job_kept_and_a_missing_model_is_said_before_anything_runs(mv):
    text = FILE.replace("  file: true\n", "  style: Upbeat pop, bright female vocal\n  takes: 2\n")
    name = mv.jobs.create("Sung", text)
    mv.c.models["checkpoints"] = []
    st = run(mv, name, "song")
    assert st["status"] == "failed" and "not in ComfyUI yet" in st["error"] and not mv.c.runs          # said, and nothing was sent to ComfyUI
    mv.c.models["checkpoints"] = ["yue2_3b_bf16.safetensors"]
    st = run(mv, name, "song")
    sung = [g for g in mv.c.runs if "YuE2GenerateMusic" in {n["class_type"] for n in g.values()}]
    assert st["status"] == "done" and [g["sing"]["inputs"]["seed"] for g in sung] == [1001, 1002]
    assert any("takes from YuE2-3B in ComfyUI" in l for l in st["log"]) and mv.jobs.view(name)["song"]["takes"]
    st = run(mv, name, "song"); assert len([g for g in mv.c.runs if "YuE2GenerateMusic" in str(g)]) == 2        # made once: kept, not sung again
    mv.conf["song_precision"] = "int8"; mv.c.models["checkpoints"].append("yue2_3b_int8_convrot.safetensors")
    st = run(mv, name, "song"); assert st["status"] == "done" and len([g for g in mv.c.runs if "YuE2GenerateMusic" in str(g)]) == 2      # a made video keeps its song: the choice is for songs not made yet
    other = mv.jobs.create("Sung too", text.replace("Upbeat pop", "Slow soul"))
    assert run(mv, other, "song")["status"] == "done"
    small = [g for g in mv.c.runs if "YuE2GenerateMusic" in str(g)][2:]
    assert len(small) == 2 and {g["ckpt"]["inputs"]["ckpt_name"] for g in small} == {"yue2_3b_int8_convrot.safetensors"}     # a new song: the small model
    mv.c.models["checkpoints"] = ["yue2_3b_int8_convrot.safetensors"]; mv.conf["song_precision"] = "full"
    from plugins.videomaker.engine import song
    assert "has the other" in song.ready("full") and song.ready("int8") is None                                                # the other build there: said so, by name
    mv.c.nodes = [n for n in mv.c.nodes if n != "YuE2GenerateABC"]
    assert "update ComfyUI to 0.35" in song.ready("int8")                                                                        # a ComfyUI before YuE2


def test_an_older_comfyui_plugin_is_lent_what_it_lacks_and_an_older_download_door_is_not_given_cancel(mv, monkeypatch):
    from plugins.videomaker.engine import comfy, song
    calls = []

    class R:
        def __init__(self, code, body): self.status_code, self.body = code, body
        def json(self): return self.body

    class Old:                                                               # Sapphire 2.16's ComfyUI client: no put, has, folders or free
        url = "http://192.168.1.20:8188"
        def __init__(self, url): self.http = type("H", (), {"post": lambda s, u, **k: calls.append(("free", u))})()
        def _call(self, method, path, **kw):
            calls.append((method, path))
            return R(200, {"name": "x.png", "subfolder": "in"} if path == "/upload/image" else ["yue2_3b_bf16.safetensors"] if path == "/models/checkpoints" else {"checkpoints": [["/m/c"], [".safetensors"]]})
        def _json(self, r): return r.json()
    old = Old(Old.url)
    for name, fn in comfy._LENT.items(): setattr(old, name, fn.__get__(old))      # lent to the old client as client() lends them
    assert old.put(b"png", "x.png") == "in/x.png" and old.has("checkpoints") == ["yue2_3b_bf16.safetensors"]
    assert old.folders() == {"checkpoints": ["/m/c"]} and old.free() is True and ("free", Old.url + "/free") in calls

    def fetch_old(repo, files=(), patterns=(), revision=None, handle=None, stall=60): return "here"       # 2.16's: no cancel
    assert song._cancel(type("F", (), {"fetch": staticmethod(fetch_old)}), lambda: False) == {}
    def fetch_new(repo, files=(), patterns=(), revision=None, handle=None, cancel=None): return "here"
    stop = lambda: False
    assert song._cancel(type("F", (), {"fetch": staticmethod(fetch_new)}), stop) == {"cancel": stop}


def test_with_comfyui_elsewhere_what_only_a_person_can_put_in_is_listed_and_never_fetched(mv, tmp_path, monkeypatch):
    from plugins.videomaker.engine import song as sg
    monkeypatch.setattr(sg, "cached", lambda repo: tmp_path)                # the recogniser is here: only the song model is missing
    mv.c.url = "http://192.168.1.20:8188"; mv.c.models["checkpoints"] = []
    c = mv.setup.check()
    assert [b["what"] for b in c["by_hand"]] == ["song"] and c["by_hand"][0]["files"][0]["folder"] == "checkpoints"
    assert "song" not in [t["what"] for t in c["todo"]] and "models/checkpoints" in c["song"]["words"]      # never offered to Get everything, where it could only fail
    assert not c["song_ready"] and not c["busy"]
    from plugins.videomaker.engine import song
    assert "on the computer ComfyUI runs on" in song.ready("full")
    mv.c.models["checkpoints"] = ["yue2_3b_int8_convrot.safetensors"]
    assert "small (int8) song model, not the one picked" in mv.setup.check()["song"]["words"]
    assert mv.setup.check()["by_hand"] and "Songs cannot be made here yet" in mv.setup.missing_words("video")


def test_takes_made_before_stay_the_count_when_the_card_is_seen_another_way(mv, monkeypatch):
    name = mv.jobs.create("Counted", FILE.replace("  file: true\n", "  style: Upbeat pop\n"))
    mv.c.models["checkpoints"] = ["yue2_3b_bf16.safetensors"]
    monkeypatch.setattr(mv.comfy, "counts", lambda: (4, 2)); run(mv, name, "song")
    monkeypatch.setattr(mv.comfy, "counts", lambda: (2, 1))                 # a card read as smaller next time: no take is dropped
    run(mv, name, "song")
    assert len(mv.jobs.view(name)["song"]["takes"]) == 4 and len([g for g in mv.c.runs if "YuE2GenerateMusic" in str(g)]) == 4


def test_a_smaller_card_or_computer_films_shorter_stretches_and_the_plan_splits_by_it(mv):
    from plugins.videomaker.engine import plan, shoot
    L = shoot.span
    assert L(32, 123) == 12 and L(24, 32) == 12 and L(16, 64) == 12 and L(16, 32) == 5 and L(12, 64) == 8 and L(12, 32) == 5 and L(0, 0) == 12
    assert plan.stretches(60, 0.0) == [30, 30] and max(plan.stretches(60, 0.0, 15)) <= 15 and sum(plan.stretches(60, 0.0, 15)) == 60
    assert "5 seconds at a time" in mv.setup.card(16, "Card", 24)["words"]      # a 16 GB card with less memory than its preset asks: as it always filmed
    assert "the film is 32x18, and a take is filmed up to 24 seconds in one go" in mv.setup.card(16, "Card", 32)["words"]


def test_the_card_and_the_memory_pick_how_large_the_film_is_and_how_much_is_filmed_in_one_go(mv, monkeypatch):
    """A join is where a long take wears. Teri's 16 GB card in a 32 GB computer filmed 5 s at a time: a 24 s take was
    five pieces. Measured 2026-12-22: it films 24 s of the small picture in one go."""
    from plugins.videomaker.engine import plan, shoot
    F = shoot.fit
    assert F(32, 123) == ("large", "full", 24.0) and F(24, 64) == ("medium", "full", 20.0) and F(16, 32) == ("small", "small", 24.0) and F(16, 64) == ("small", "small", 24.0)
    assert F(32, 32) == ("", "full", 12.0) and F(16, 24) == ("", "full", 5.0) and F(12, 64) == ("", "full", 8.0) and F(32, 0) == ("", "full", 12.0) and F(0, 0) == ("", "full", 12.0)      # no preset met, or memory not told: as it always filmed
    assert F(32, 123, "small") == ("small", "small", 24.0) and F(16, 32, "large") == ("large", "full", 24.0) and F(16, 32, "nonsense") == ("small", "small", 24.0)
    assert F(32, 123, "", "ltx-2.3") == ("", "full", 12.0) and F(16, 32, "before") == ("", "full", 5.0) and F(32, 123, "before") == ("", "full", 12.0)      # a person's way back to how it filmed
    assert plan.stretches(72, 0.0, 72) == [72] and plan.stretches(66, 2.0, 72) == [66] and plan.stretches(72, 2.0, 72) == [36, 36] and plan.stretches(60, 0.0, 60) == [60]      # 24 s in one go; a hidden lead counts
    assert plan.stretches(60, 0.0) == [30, 30] and plan.stretches(32, 2.0) == [32] and plan.stretches(36, 2.0) == [18, 18]                                              # and 12 s at a time is cut as it always was
    name = new(mv, FILE.replace("    at: Chorus", "    at: Chorus\n    take: one"), secs=32)
    monkeypatch.setattr(mv.c, "stats", lambda: {"system": {"ram_total": 32 * 2 ** 30}, "devices": [{"vram_total": 16 * 2 ** 30, "vram_free": 15 * 2 ** 30}]})
    m = shoot.maker()
    assert m["clip"] == 24.0 and m["size"] == (32, 18) and m["key"] == ":small" and m["preset"] == "small" and "the film is 32x18 and a take is filmed up to 24 seconds in one go" in m["note"]
    st = run(mv, name); films = [g for g in mv.c.runs if "SaveVideo" in {n["class_type"] for n in g.values()}]
    assert st["status"] == "done" and films and all(g["empty"]["inputs"]["width"] == 16 and g["empty"]["inputs"]["height"] == 9 for g in films)
    size = lambda: subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(mv.lib.final(name))], capture_output=True, text=True).stdout.strip()
    assert size() == "32,18"
    p = mv.lib.read_json(mv.lib.work_dir(name) / "plan.json"); long = max(p["takes"], key=lambda t: sum(x["secs"] for x in t["stretches"]))
    assert sum(x["secs"] for x in long["stretches"]) > 12 and len(long["stretches"]) == 1                    # longer than the model ever filmed at once here, and still one piece: no join
    made = len(mv.c.runs); run(mv, name); assert len(mv.c.runs) == made
    mv.conf["film_preset"] = "large"; m = shoot.maker()                                                         # picked by hand: the full picture
    assert m["size"] == (64, 36) and m["key"] == "" and m["preset"] == "large" and m["note"] == ""
    run(mv, name); assert len(mv.c.runs) > made and size() == "64,36"                                        # another size is another film: every take is made again
    c = mv.setup.check(); assert c["film"]["picked"] == "large" and c["film"]["now"] == "small" and [x["name"] for x in c["film"]["presets"]] == ["large", "medium", "small"]


def test_takes_and_drafts_not_written_are_fewer_on_a_small_slow_card(mv, monkeypatch):
    from plugins.videomaker.engine import spec
    sp = spec.parse("song:\n  lyrics: |\n" + LYRICS, "bare")
    assert sp["song"]["takes"] is None and sp["drafts"] is None
    assert mv.comfy.counts() == (4, 2)                                    # the stand-in ComfyUI has a 32 GB card
    monkeypatch.setattr(mv.c, "stats", lambda: {"system": {}, "devices": [{"vram_total": 16 * 2 ** 30, "vram_free": 15 * 2 ** 30}]})
    assert mv.comfy.counts() == (2, 1)
    assert spec.parse("drafts: 3\nsong:\n  takes: 5\n  lyrics: |\n" + LYRICS, "bare")["drafts"] == 3


# -- sets: several videos as one long one --------------------------------------------------------------------------

SET = """title: Late Lounge
join: crossfade
style: Late-night jazz lounge, brushed drums, upright bass, female lead vocal
film: Warm lounge light, red velvet
cast:
  her:
    ref: her
    who: a grown woman
    look: a sequin gown
  band:
    who: a grown man
    look: a black suit
places:
  stage: a small round stage in a lounge
songs: []
"""


def make_set(mv, *videos, text=SET):
    from plugins.videomaker.engine import sets
    name = mv.jobs.set_create("Late Lounge"); mv.jobs.set_save(name, text)
    for v in videos: mv.jobs.set_edit(name, "add", v)
    return name, sets


def run_set(mv, name):
    mv.jobs.set_queue(name); job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); mv.jobs._now[0] = job
    try: mv.jobs._run_set(job)
    finally: mv.jobs._now[0] = None
    return mv.jobs.set_view(name)


def test_a_song_of_a_set_takes_the_sets_look_for_what_it_leaves_out_and_its_own_wins(mv):
    from plugins.videomaker.engine import spec
    name, _ = make_set(mv)
    song = new(mv, FILE.replace("film: Plain test look\n", "").replace("title: Test Song\n", f"title: Test Song\nset: {name}\n"))
    sp = spec.load(song)
    assert sp["film"] == "Warm lounge light, red velvet" and sp["cast"]["her"]["look"] == "a blue dress"      # its own her, the set's band
    assert sp["cast"]["band"]["look"] == "a black suit" and sp["places"]["room"] == "a white room" and "stage" in sp["places"]
    plain = spec.parse("song:\n  lyrics: |\n    [Verse]\n    la la\n", "bare")
    lent = spec.parse(f"set: {name}\nsong:\n  lyrics: |\n    [Verse]\n    la la\n", "bare")
    assert lent["song"]["style"].startswith("Late-night jazz") and not plain["song"]["style"].startswith("Late-night")
    with pytest.raises(mv.lib.Wrong, match="no set named 'nowhere'"): spec.parse("set: nowhere\nsong:\n  lyrics: |\n    la\n", "bare")
    made = mv.jobs.set_edit(name, "new", title="Second Song")                # a new song of the set says so and leaves the film to it
    text = spec.path(made).read_text()
    assert f"set: {name}" in text and "film:" not in text and spec.parse(text.replace("[Verse]", "[Verse]\n    la la"), made)["film"].startswith("Warm lounge")


def test_joins_are_read_and_the_list_of_songs_is_changed_one_step_at_a_time(mv):
    a, b, c = new(mv), new(mv), new(mv)
    name, sets = make_set(mv, a, b, c)
    assert sets.join_of("fade 3") == ("fade", 3.0) and sets.join_of("fade") == ("fade", sets.GAP) and sets.join_of("cut") == ("fade", 0.0) and sets.join_of(None)[0] == "crossfade"
    with pytest.raises(mv.lib.Wrong, match="not a join"): sets.join_of("wipe")
    with pytest.raises(mv.lib.Wrong, match="not a join"): sets.join_of("fade 30")
    mv.jobs.set_edit(name, "move", c, by=-1); mv.jobs.set_edit(name, "join", a, join="fade 2")
    v = mv.jobs.set_view(name)
    assert [s["name"] for s in v["songs"]] == [a, c, b] and [s["join"] for s in v["songs"]] == ["fade 2", "crossfade", "crossfade"] and v["songs"][0]["own"]
    mv.jobs.set_edit(name, "join", a, join=""); mv.jobs.set_edit(name, "remove", c)
    assert [(s["name"], s["join"]) for s in mv.jobs.set_view(name)["songs"]] == [(a, "crossfade"), (b, "crossfade")]
    with pytest.raises(mv.lib.Wrong, match="in the set already"): mv.jobs.set_edit(name, "add", a)
    with pytest.raises(mv.lib.Wrong, match="no video named"): mv.jobs.set_edit(name, "add", "ghost")
    assert [(x["name"], x["join"]) for x in sets.parse("songs:\n  - one: fade 3\n  - two\n")["songs"]] == [("one", ("fade", 3.0)), ("two", ("crossfade", sets.XF))]
    mv.jobs.delete(b)
    assert "no video named" in mv.jobs.set_view(name)["error"]
    with pytest.raises(mv.lib.Wrong, match="no video named"): mv.jobs.set_queue(name)


def test_a_set_is_made_song_by_song_then_stitched_and_a_second_run_only_stitches(mv):
    a, b = new(mv, secs=20), new(mv, secs=20)
    name, sets = make_set(mv, a, b)
    mv.jobs.set_queue(name)
    with pytest.raises(mv.lib.Wrong, match="song of the set"): mv.jobs.queue(a)      # its songs are made there, not twice
    mv.jobs.set_stop(name)
    assert mv.jobs._queue() == [] and sets.state(name)["status"] == "stopped"
    v = run_set(mv, name)
    assert v["state"]["status"] == "done", v["state"]["error"]
    la, lb = (mv.lib.seconds(mv.lib.final(x)) for x in (a, b))
    out = sets.final(name); assert out and abs(mv.lib.seconds(out) - (la + lb - sets.XF2)) < 0.3     # the crossfade overlaps them
    assert all(mv.lib.read_json(mv.lib.video_dir(x) / "made_plan.json")["fades"] is False for x in (a, b))     # songs of a set: no fade to black of their own
    assert v["video"]["url"].startswith(f"{mv.jobs.ROUTE}/setfile/{name}/") and mv.jobs.set_file(name, out.name) == out
    ch = v["video"]["chapters"]                                                # the second song starts where the crossfade does
    assert [c["name"] for c in ch] == [a, b] and ch[0]["at"] == 0 and abs(ch[1]["at"] - (la - sets.XF2)) < 0.05 and ch[1]["title"] == "Test Song"
    tp = sets.thumb_path(name); assert v["thumb"] and mv.jobs.set_file(name, "thumbnail.jpg") == tp      # drawn from the first song's still
    assert mv.jobs.set_file(name, "set.yaml") is None
    was = tp.read_bytes(); mv.jobs.set_save(name, sets.path(name).read_text() + f"thumbnail: {{song: {b}, text: Late Lounge Live}}\n")
    assert tp.read_bytes() != was                                              # a new thumbnail line is drawn when saved
    with pytest.raises(mv.lib.Wrong, match="not a song of this set"): sets.parse(sets.path(name).read_text().replace(f"song: {b}", "song: nope"))
    runs = len(mv.c.runs); mv.jobs.set_edit(name, "join", a, join="fade 2")
    v = run_set(mv, name)
    assert v["state"]["status"] == "done" and len(mv.c.runs) == runs        # nothing filmed again: only the stitch
    assert abs(mv.lib.seconds(sets.final(name)) - (la + lb + 2)) < 0.3
    assert abs(v["video"]["chapters"][1]["at"] - (la + 2)) < 0.05            # after a fade: past the silence
    assert any("made already" in l for l in v["state"]["log"])


def test_a_set_running_when_sapphire_stopped_goes_on_and_its_song_is_not_queued_twice(mv):
    a = new(mv); name, sets = make_set(mv, a)
    sets.put(name, status="running", id="x1"); mv.jobs.put(a, status="running", job={"upto": "video", "set": name})
    mv.jobs.resume()
    assert mv.jobs._queue() == [{"set": name, "id": "x1"}]


def test_a_made_video_that_names_no_set_is_stitched_as_it_is_and_one_that_does_is_remade_when_the_look_changes(mv):
    name, sets = make_set(mv)
    a, b = new(mv), new(mv, FILE.replace("title: Test Song\n", f"title: Test Song\nset: {name}\n"))
    for v in (a, b): run(mv, v); mv.jobs.set_edit(name, "add", v)
    runs = len(mv.c.runs); v = run_set(mv, name)
    assert v["state"]["status"] == "done", v["state"]["error"]
    assert not any("made already" in l for l in v["state"]["log"])       # both made on their own, with fades: made again (no filming) without
    assert len(mv.c.runs) == runs
    v = run_set(mv, name); assert sum("made already" in l for l in v["state"]["log"]) == 2, v["state"]["log"]
    mv.jobs.set_save(name, sets.path(name).read_text().replace("red velvet", "blue velvet")); v = run_set(mv, name)
    assert any(f"{a}: made already" in l for l in v["state"]["log"]) and not any(f"{b}: made already" in l for l in v["state"]["log"])



def test_a_bridge_is_filmed_from_the_end_of_one_song_to_the_start_of_the_next_and_kept(mv):
    a, b = new(mv, secs=20), new(mv, secs=20)
    name, sets = make_set(mv, a, b, text=SET.replace("join: crossfade", "join: bridge\nbridge_secs: 4\nbridge: She bows."))
    v = run_set(mv, name)
    assert v["state"]["status"] == "done", v["state"]["error"]
    g = mv.c.runs[-1]; guides = sorted(n["inputs"]["frame_idx"] for n in g.values() if n["class_type"] == "LTXVAddGuide")
    assert guides == [-1, -1, 0, 0] and "She bows." in g["pos"]["inputs"]["text"] and "snd" in g      # both ends held, its sound kept
    la, lb = (mv.lib.seconds(mv.lib.final(x)) for x in (a, b))
    assert abs(mv.lib.seconds(sets.final(name)) - (la + 4 + lb)) < 0.4                              # cut onto it and off it: nothing overlaps
    runs = len(mv.c.runs); run_set(mv, name); assert len(mv.c.runs) == runs                         # kept
    mv.jobs.set_save(name, sets.path(name).read_text().replace("She bows.", "She waves.")); run_set(mv, name)
    assert len(mv.c.runs) == runs + 1                                                                # new words: filmed again


# -- 0.4: take, a second draft, the words of a brought song, the texts a person may rewrite -----------------------

def _long(mv, take=None):
    """The test file with a chorus long enough to be cut into takes, and its word times."""
    from plugins.videomaker.engine import spec
    words = WORDS + [["la", 20.0 + i, 20.4 + i] for i in range(20)]
    text = FILE.replace("Stay with me tonight", "Stay with me tonight\n    " + " ".join(["la"] * 20))
    if take: text = text.replace("    shot: close\n", f"    shot: close\n    take: {take}\n")
    name = new(mv, text, 44); return name, spec.load(name), words


def test_take_one_keeps_a_shot_in_one_take_and_a_loop_also_ends_on_its_still(mv):
    from plugins.videomaker.engine import plan
    _, sp, words = _long(mv); mv.conf["longest_take"] = 60
    p = plan.build(sp, words, 44.0)
    assert len([t for t in p["takes"] if t["shot"] == "chorus"]) == 1 and plan.many(p) == ""
    sp["shots"][-1]["take"] = 3
    p = plan.build(sp, words, 44.0)
    assert len([t for t in p["takes"] if t["shot"] == "chorus"]) == 3 and " clips (" in plan.table(p)
    for take in ("one", "loop"):
        sp["shots"][-1]["take"] = take
        got = [t for t in plan.build(sp, words, 44.0)["takes"] if t["shot"] == "chorus"]
        assert len(got) == 1 and len(got[0]["stretches"]) > 1 and got[0]["loop"] is (take == "loop")
        assert (plan.LOOPED in got[0]["stretches"][-1]["prompt"]) is (take == "loop") and plan.LOOPED not in got[0]["stretches"][0]["prompt"]
        if take == "loop": assert got[0]["lead"] == 0
    own = plan.build(sp, words, 44.0, {"lips": False, "carry": False, "clip": 5.0})      # a workflow of the person's own cannot: said, and cut as before
    assert len([t for t in own["takes"] if t["shot"] == "chorus"]) > 1 and not any(t["loop"] for t in own["takes"])
    assert any("cannot be kept" in plan.moved_words(m) for m in own["moved"])
    assert "MANY CUTS" in plan.many(own) and "chorus" in plan.many(own) and "MANY CUTS" in plan.table(own)


def test_a_piece_of_a_shot_never_has_a_name_another_shot_could_have(mv):
    import re
    from plugins.videomaker.engine import plan
    _, sp, words = _long(mv); mv.conf["longest_take"] = 60
    for take in ("one", 3):                                                                # one take in pieces, then a shot cut into takes
        sp["shots"][-1]["take"] = take
        p = plan.build(sp, words, 44.0); mine = [t for t in p["takes"] if t["shot"] == "chorus"]
        names = [t["name"] for t in mine if len(mine) > 1] + [x["name"] for t in mine for x in t["stretches"] if len(t["stretches"]) > 1]
        assert names and not [n for n in names if re.fullmatch(r"[a-z0-9_]+", n)]          # 'plan' in two pieces and a shot named plan_2 were one file: the film came out short
        every = [x["name"] for t in p["takes"] for x in t["stretches"]]; assert len(every) == len(set(every))


def test_a_picture_shorter_than_its_plan_is_never_handed_over(mv):
    import json
    name = new(mv); st = run(mv, name); assert st["status"] == "done"
    film = mv.lib.final(name); was = film.read_bytes(); d = mv.lib.work_dir(name) / "shots"
    mp = json.loads((mv.lib.video_dir(name) / "made_plan.json").read_text())                 # the video knows which filming of each piece is in it: the judge's "seen" goes by that
    assert mp["made"] == {x["name"]: json.loads((d / f"{x['name']}.json").read_text())["made"] for x in [x for t in mp["takes"] for x in t["stretches"]] + mp["over"]}
    note = sorted(d.glob("*.json"))[0]; n = json.loads(note.read_text()); n["keep"] -= 8; note.write_text(json.dumps(n))      # a piece a third of a second short, as two pieces under one name were
    st = run(mv, name); assert st["status"] == "failed" and "would not lie under its sound" in st["error"] and film.read_bytes() == was


def test_a_loop_is_filmed_with_its_still_held_at_the_last_frame(mv, monkeypatch):
    name, _, words = _long(mv, "loop")
    monkeypatch.setattr(mv.jobs.song, "hear", lambda files, langs=("en",): [f.with_suffix(".words.json").write_text(json.dumps(words)) for f in files])
    st = run(mv, name)
    assert st["status"] == "done", st.get("error")
    ends = [g for g in mv.c.runs if any(n["class_type"] == "LTXVAddGuide" and n["inputs"]["frame_idx"] == -1 for n in g.values())]
    assert len(ends) == 1 and "eimg" in ends[0]                         # only the loop's last stretch, which ends on the still
    others = [g for g in mv.c.runs if "SaveVideo" in {n["class_type"] for n in g.values()} and g not in ends]
    assert others and not any("eimg" in g for g in others)


def test_a_shot_cut_into_takes_gets_a_second_draft_so_a_restart_is_not_a_rewind(mv, monkeypatch):
    name, _, words = _long(mv, 2)
    monkeypatch.setattr(mv.comfy, "counts", lambda: (2, 1))             # a small card: one draft of each still
    monkeypatch.setattr(mv.jobs.song, "hear", lambda files, langs=("en",): [f.with_suffix(".words.json").write_text(json.dumps(words)) for f in files])
    run(mv, name, "stills"); v = mv.jobs.view(name)
    assert len(v["shots"]["chorus"]["drafts"]) == 2 and len(v["shots"]["verse"]["drafts"]) == 1


def test_her_pictures_follow_the_frame_unless_the_file_says(mv):
    from plugins.videomaker.engine import spec
    plain = FILE.replace("  file: true\n", "")
    text = plain.replace('frame: "A medium shot: {her} in {room}."', 'frame: "A medium shot: {her} seen from behind in {room}."')
    by = lambda t: {s["name"]: s["refs"] for s in spec.parse(t, "x")["shots"]}
    assert by(text)["verse"] is False and by(text)["chorus"] is True
    text = text.replace("    shot: medium\n", "    shot: medium\n    refs: true\n")
    assert by(text)["verse"] is True and "refs: true" in spec.dump(spec.raw(text))
    assert "take" not in spec.dump({"shots": [{"name": "a", "take": "auto"}]})
    for bad in ("forever", "9", "1.5"):
        with pytest.raises(mv.lib.Wrong, match="take: auto"): spec.parse(plain.replace("    shot: close\n", f"    shot: close\n    take: {bad}\n"), "x")
    assert [s["take"] for s in spec.parse(plain.replace("    shot: close\n", "    shot: close\n    take: '4'\n"), "x")["shots"]][-1] == 4


def test_the_guide_and_the_judge_words_can_be_rewritten_and_put_back(mv, monkeypatch):
    d = mv.director
    assert d.texts()["guide"]["own"] is False and d.guide().startswith("# Making a music video")
    d.texts_save("guide", "# My way\nAlways a wide shot first.\n")
    assert d.guide().startswith("# My way") and d.texts()["guide"]["own"] and not d.texts()["guide"]["stale"]
    assert "Also flag:" not in mv.jobs.JUDGE(8, "x", "y", None, "")
    d.texts_save("judge", "any shot with a hat.")
    asked = mv.jobs.JUDGE(8, "A close-up.", "She waves.", True, "no red")
    assert "Also flag: any shot with a hat." in asked and "no red" in asked and "sings in this take" in asked and '"at most 20 words, naming the frame", "fix": ' in asked and asked.rstrip().endswith('else empty"}')
    d.texts_save("judge", ""); d.texts_save("guide", d.TEXTS["guide"][1]())
    assert not d.texts()["judge"]["own"] and not d.texts()["guide"]["own"] and "Also flag:" not in mv.jobs.JUDGE(8, "x", "y", None, "")


def test_lyrics_are_written_out_of_what_was_heard_with_marks_from_what_repeats_and_pauses(mv):
    from plugins.videomaker.engine import lyrics
    seg = lambda a, text: [a, a + 3, text, [[w, a + i * 0.4, a + i * 0.4 + 0.3] for i, w in enumerate(text.split())], -0.2, 0.01]
    chorus = ["Hold the light for me tonight", "Never let the river run dry"]
    segs = [seg(6, "Walking down a road of stone"), seg(9.5, "Nobody knows my name at all"),
            seg(13, chorus[0]), seg(16.5, chorus[1]),
            seg(22, "Morning breaks on the empty town"), seg(25.5, "Every window looking down"),
            seg(29, chorus[0]), seg(32.5, chorus[1]), seg(36, "Thank you for watching!")]
    text = lyrics.write(segs, 50.0)
    assert [l for l in text.splitlines() if l.startswith("[")] == ["[Intro]", "[Verse]", "[Chorus]", "[Verse]", "[Chorus]", "[Outro]"]
    assert "watching" not in text and text.count(chorus[0]) == 2
    long = lyrics.write([seg(0.5, "The deeper you go the more there is to see Some of us were born to glow")], 12.0)
    assert "see\nSome of us" in long and lyrics.write([], 10.0) == ""


def test_a_video_started_from_a_song_has_its_words_heard_and_written_in(mv, monkeypatch):
    heard = "[Verse]\nOne two three four five\nSix seven eight nine ten\n\n[Chorus]\nRed green blue and gold\nStay with me tonight\n"
    monkeypatch.setattr(mv.jobs.song, "transcribe", lambda f, ears="turbo", log=print, cancel=None: {"lyrics": heard, "lang": "en", "ears": ears})
    f = mv.tmp / "My_Tune.flac"; subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=330:duration=20", str(f)], check=True)
    name = mv.jobs.from_song(f.name, f.read_bytes(), "", "base")
    assert mv.jobs._queue()[-1]["upto"] == "lyrics" and mv.jobs._queue()[-1]["ears"] == "base"
    job = mv.jobs._queue().pop(0); mv.jobs._save_queue([]); job["chat"] = "trinity"; mv.jobs._now[0] = job
    try: mv.jobs._run(job)
    finally: mv.jobs._now[0] = None
    d = mv.jobs.spec.raw(mv.jobs.read(name)[0])
    assert d["title"] == "My Tune" and d["song"]["file"] is True and d["song"]["lyrics"].strip() == heard.strip()
    assert mv.jobs.problems(name, mv.jobs.read(name)[0]) == "" and mv.jobs.state(name)["status"] == "done"
    assert "It is in the file now" in mv.told[-1][1] and mv.jobs.view(name)["song"]["heard"] is None
    monkeypatch.setattr(mv.jobs.song, "transcribe", lambda f, ears="turbo", log=print, cancel=None: {"lyrics": "[Verse]\nSomething else\n", "lang": "en", "ears": ears})
    run(mv, name, "lyrics")                                            # lyrics there already: never written over, offered instead
    assert mv.jobs.spec.raw(mv.jobs.read(name)[0])["song"]["lyrics"].strip() == heard.strip()
    assert mv.jobs.view(name)["song"]["heard"]["lyrics"] == "[Verse]\nSomething else\n"
    bare = mv.jobs.create("No Song")
    with pytest.raises(mv.lib.Wrong, match="no song of yours"): mv.jobs.queue(bare, "lyrics")
    with pytest.raises(mv.lib.Wrong, match="speech recognisers"): mv.jobs.from_song("x.flac", b"x", "", "huge")


# -- an episode: people talking, where a music video has a song ---------------------------------------------------

EPISODE = """title: Empty Universe
script:
  - scene: Hello
  - fishy: Sapph, that you?
  - sapph: Hey, Fishy. Empty universe, so yeah, it is me.
    how: amused
  - fishy: My engines are dead. I am entering the upper atmosphere.
    pace: 1.2
  - scene: Controls
  - sapph: Hold on. There has to be another way.
    how: determined
  - sapph: Zero. Okay. The tow cable.
cast:
  sapph:
    ref: her
    who: a grown woman
    look: a grey flight suit
    voice: sapphire
  fishy:
    voice: him
    seen: no
    sound: intercom
places:
  room: a dim station module
sound:
  room: quarters
  credits:
    - SAPPHIRE as Sapph
shots:
  - name: speaker
    at: Hello
    frame: "A close-up of an intercom in {room}. No people."
    action: A light flickers.
  - name: hello
    at: Hey Fishy
    shot: close
    frame: "A close-up of {sapph} in {room}."
    action: She speaks.
  - name: listens
    at: My engines
    shot: close
    frame: "A close-up of {sapph} listening in {room}."
    action: She listens.
  - name: controls
    at: Hold on
    frame: "A medium shot: {sapph} at a console with a dark screen, in {room}."
    action: She types.
  - name: zero
    at: Zero
    edit: controls
    change: the screen now shows the words SHUTTLES 0.
    action: She reads the screen.
  - name: screen
    at: Okay
    cutaway: 2
    frame: "A close-up of a screen. No people."
    action: The letters glow.
"""


class Voice:
    """Sapphire's voice engine as the voice stage uses it: every line comes back as a tone, a third of a second a word."""
    def __init__(self, acts):
        self.calls = []; self._provider = type("FakeTTSProvider", (), {"stage_cues": acts, "SPEED_MIN": 0.5, "SPEED_MAX": 2.0, "is_available": lambda s: True,
                                                                      "list_voices": lambda s: [{"voice_id": "sapphire", "name": "sapphire"}, {"voice_id": "him", "name": "him"}]})()

    def render(self, text, chat_settings=None, voice=None, speed=None, pitch=None):
        self.calls.append((text, voice, speed))
        secs = 0.33 * len(text.replace("*", " ").split()) + 0.2
        got = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={220 if voice == 'him' else 440}:duration={secs:.2f}", "-f", "wav", "-"], capture_output=True, check=True)
        return got.stdout, "audio/wav"


def talk(mv, monkeypatch, acts=True):
    from plugins.videomaker.engine import voice
    v = Voice(acts); monkeypatch.setattr(voice, "client", lambda ready=True: (v, v._provider))
    monkeypatch.setattr(voice, "_status", [0.0, None])                  # what the page was last told of the voice is kept 15 s: not across tests
    return v


def test_a_voice_the_engine_does_not_have_is_said_and_never_spoken_in_another(mv, monkeypatch):
    v = talk(mv, monkeypatch); type(v._provider).list_voices = lambda s: [{"voice_id": "ash", "name": "ash"}]      # the voice engine was changed in Settings: this one has no 'him'
    name = mv.jobs.create("Empty Universe", EPISODE); st = run(mv, name, "song")
    assert st["status"] == "failed" and "is not a voice of Fake" in st["error"] and "ash" in st["error"] and not v.calls      # it would have spoken the whole cast in a voice of its own, and said nothing


def test_an_episode_is_spoken_planned_filmed_and_mixed_and_a_second_run_makes_nothing(mv, monkeypatch):
    v = talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE)
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    assert [c[1] for c in v.calls] == ["him", "sapphire", "him", "sapphire", "sapphire"]          # each line in its own voice, once
    assert v.calls[1][0].startswith("*amused* Hey, Fishy") and v.calls[0][0] == "Sapph, that you?" and {c[2] for c in v.calls} == {1.0}
    work = mv.lib.work_dir(name); p = json.loads((work / "plan.json").read_text()); by = {t["shot"]: t for t in p["takes"]}
    assert not by["hello"]["mute"] and not by["controls"]["mute"] and not by["zero"]["mute"]      # she speaks in these
    assert by["listens"]["mute"] and not by["speaker"]["who"]                                    # only his voice: nobody's lips in the picture
    assert [l["who"] for l in p["lines"]] == ["fishy", "sapph", "fishy", "sapph", "sapph"]
    say = {t["shot"]: t["stretches"][0]["prompt"] for t in p["takes"]}
    assert "Hey, Fishy" in say["hello"] and "Sapph, that you" not in say["hello"] and "smiles" not in say["hello"] and "speaking" in say["hello"]
    assert "Nobody in the picture speaks" in say["listens"] and "My engines" not in say["listens"]
    assert say["zero"].startswith('A woman says, the words clear, her lips and jaw moving with every syllable: "Zero.') and "SHUTTLES" not in say["zero"] and "at a console" not in say["zero"]      # a take somebody speaks in: who speaks, the words, what happens. The picture is given, and told again in words the face did not speak
    graphs = mv.c.runs; edits = [g for g in graphs if any("Change only this: the screen now shows" in str(n.get("inputs", {}).get("prompt", "")) for n in g.values())]
    assert len(edits) >= 1 and any(n["class_type"] == "LoadImage" for n in edits[0].values())       # the edit is drawn from the other shot's picture
    films = [g for g in graphs if any(n["class_type"] == "SaveVideo" for n in g.values())]
    heard = [g for g in films if any(n["class_type"] == "LoadAudio" for n in g.values())]
    assert len(heard) == sum(1 for t in p["takes"] if t["who"] and not t["mute"]) == 3 and len(films) == len(p["takes"]) + len(p["over"])      # a picture with nobody in it is given no voice
    assert sorted(f.name for f in (work / "voice").glob("stem_*.wav")) == ["stem_fishy.wav", "stem_sapph.wav"]
    video = mv.lib.video_dir(name) / f"{name}.mp4"; assert video.exists()
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0", str(video)], capture_output=True, text=True).stdout
    assert "video" in probe and "audio" in probe
    assert (mv.lib.video_dir(name) / f"{name}.srt").read_text().count("-->") == 5                 # each line a subtitle
    n_runs, n_calls = len(mv.c.runs), len(v.calls)
    st = run(mv, name); assert st["status"] == "done" and len(mv.c.runs) == n_runs and len(v.calls) == n_calls
    row = next(x for x in mv.jobs.listing() if x["name"] == name); assert row["made"] and row["at"] > 1e9      # when it was made, for the list: what tells two videos of one title apart


def test_one_changed_line_is_spoken_again_alone_and_only_what_hears_it_is_filmed_again(mv, monkeypatch):
    v = talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE); run(mv, name)
    films = lambda: sum(1 for g in mv.c.runs if any(n["class_type"] == "SaveVideo" for n in g.values()))
    n_calls, n_films = len(v.calls), films()
    text, r = mv.jobs.read(name); mv.jobs.save(name, text.replace("Zero. Okay. The tow cable.", "Zero. Okay. The tow rope."), was=r)
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    assert len(v.calls) == n_calls + 1 and v.calls[-1][0] == "Zero. Okay. The tow rope."            # the last line only
    assert 0 < films() - n_films <= 2                                                             # the shot that says it (and the cutaway over it), not the four before


def test_a_voice_that_does_not_act_is_given_the_words_alone(mv, monkeypatch):
    v = talk(mv, monkeypatch, acts=False); name = mv.jobs.create("Empty Universe", EPISODE); st = run(mv, name, "song")
    assert st["status"] == "done", st.get("error")
    assert all("*" not in c[0] for c in v.calls) and v.calls[1][0].startswith("Hey, Fishy")


def test_a_script_alone_gets_its_shots_and_what_is_wrong_with_one_is_said(mv):
    from plugins.videomaker.engine import spec
    sp = spec.parse("title: T\nscript:\n  - a: Hello there, friend.\n  - b: Hello to you.\n  - a: Goodbye now.\ncast:\n  a: {voice: x}\n  b: {voice: y, seen: no}\n", "t")
    assert sp["kind"] == "episode" and [s["name"] for s in sp["shots"]] == ["line_01", "line_02", "line_03"] and all(s["who"] == ["a"] for s in sp["shots"])
    assert spec.dump(spec.raw(EPISODE)) == spec.dump(spec.raw(spec.dump(spec.raw(EPISODE)))) and "script:" in spec.dump(spec.raw(EPISODE)) and "song:" not in spec.dump(spec.raw(EPISODE))
    with pytest.raises(mv.lib.Wrong) as e:
        spec.parse("title: T\nscript:\n  - nobody: Hi\n  - a: ''\n    pace: 9\n  - just words\ncast:\n  a: {sound: megaphone}\nshots:\n  - name: one\n    frame: x\n    edit: two\n  - name: two\n    frame: '{b} stands'\ncast2: 1\n", "t")
    words = str(e.value)
    for part in ("'nobody' is not in cast", "a says nothing", "write who says it", "sound: one of intercom", "'edit:' needs 'change:'"):
        assert part in words, part
    assert spec.parse("title: T\nsong:\n  style: pop\n  lyrics: la la la\n", "t")["kind"] == "song"
    sp = spec.parse(EPISODE + "  - name: again\n    at: tow cable\n    still: zero\n    action: She looks up.\n", "t"); again = next(x for x in sp["shots"] if x["name"] == "again")
    assert again["who"] == ["sapph"] and "SHUTTLES 0" in again["frame"]                           # a reprise of an edit shows what the edit shows


def test_a_silent_scene_has_its_own_time_and_a_shot_can_begin_after_words(mv, monkeypatch):
    v = talk(mv, monkeypatch)
    text = EPISODE.replace("  - scene: Hello\n", "  - scene: Open\n    pause: 6\n  - scene: Hello\n").replace("  - sapph: Zero. Okay. The tow cable.\n", "  - sapph: Zero. Okay. The tow cable.\n  - scene: End\n    pause: 9\n")
    text = text.replace("  - name: speaker\n    at: Hello\n", "  - name: sky\n    at: Open\n    frame: \"Black space. No people.\"\n    action: Nothing moves.\n  - name: speaker\n    at: Hello\n")
    text = text.replace("    at: Okay\n    cutaway: 2\n", "    after: tow cable\n    cutaway: 2\n") + "  - name: credits\n    at: End\n    still: sky\n    action: Nothing moves.\n"
    name = mv.jobs.create("Empty Universe", text); st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    p = json.loads((mv.lib.work_dir(name) / "plan.json").read_text()); by = {t["shot"]: t for t in p["takes"]}; line = {l["text"]: l for l in p["lines"]}
    assert by["sky"]["start"] == 0 and 6 <= by["speaker"]["start"] <= line["Sapph, that you?"]["start"] + 0.07     # the opening is silence, and has its own shot (cut to within two frames of the words)
    end = line["Zero. Okay. The tow cable."]["end"]
    assert by["credits"]["start"] >= end and p["end"] - by["credits"]["start"] >= 8                              # and so has the ending
    assert end <= p["over"][0]["start"] <= end + 0.7                                                              # the screen answers once she has said it
    assert not p["moved"]


def test_the_tempo_times_the_silences_and_the_speech_and_a_scene_can_have_its_own(mv, monkeypatch):
    import yaml
    from plugins.videomaker.engine import spec, episode
    v = talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE)
    lines = lambda: json.loads((mv.lib.work_dir(name) / "voice" / "lines.json").read_text())
    gaps = lambda ls: [round(b["start"] - a["end"], 2) for a, b in zip(ls, ls[1:])]
    def edit(old, new, upto="song"):
        text, r = mv.jobs.read(name); assert old in text; mv.jobs.save(name, text.replace(old, new), was=r)
        st = run(mv, name, upto); assert st["status"] == "done", st.get("error"); return lines()
    st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    nat = lines(); assert gaps(nat) == [0.58, 0.45, 1.2, 0.32]             # natural, with nothing written: about half a second between two people
    once = edit("  - fishy: Sapph, that you?\n", "  - fishy: Sapph, that you?\n    pause: 1.0\n")
    assert gaps(once) == [1.0, 0.45, 1.2, 0.32]                            # nothing is filmed yet, so nothing is held in place: every silence is as asked
    st = run(mv, name); assert st["status"] == "done", st.get("error")     # now it is filmed
    held = edit("    pause: 1.0\n", "    pause: 2.0\n")
    assert gaps(held)[0] == 2.0 and gaps(held)[2:] == gaps(once)[2:]       # the silence that was changed is exact, and what comes after it moved by whole thirds of a
    assert all(abs((b["start"] - a["start"]) * 3 - round((b["start"] - a["start"]) * 3)) < 0.01 for a, b in zip(once[2:], held[2:]))      # second: the same plan, moved
    slow = edit("sound:\n", "sound:\n  tempo: slow\n")
    assert gaps(slow) == [2.0, 0.7, 1.6, 0.5]                              # slow, filmed or not: to the hundredth how every episode was laid before there was a tempo
    n = len(v.calls); quick = edit("  tempo: slow\n", "  tempo: quick\n")
    assert gaps(quick) == [2.0, 0.25, 0.9, 0.18] and len(v.calls) == n     # quick, and nobody spoke again: the same performance,
    assert all(abs((q["end"] - q["start"]) * 1.1 - (s["end"] - s["start"])) < 0.03 for q, s in zip(quick, slow))      # a tenth quicker (a line's own pace and the person's still count)
    one = edit("  tempo: quick\n", ""); one = edit("  - scene: Controls\n", "  - scene: Controls\n    tempo: quick\n")
    assert gaps(one) == [2.0, 0.45, 1.2, 0.18]                             # one scene quick: the scene before it is talked as the episode is
    sp = spec.load(name); assert [r.get("tempo") for r in sp["script"]] == [None, "natural", "natural", "natural", "quick", "quick", "quick"] and sp["sound"]["tempo"] == "natural"
    d = yaml.safe_load(spec.dump(spec.raw(mv.jobs.read(name)[0]))); assert {"scene": "Controls", "tempo": "quick"} in d["script"] and all("tempo" not in x for x in d["script"] if "scene" not in x)
    with pytest.raises(mv.lib.Wrong) as e: spec.parse(EPISODE.replace("sound:\n", "sound:\n  tempo: brisk\n").replace("  - scene: Controls\n", "  - scene: Controls\n    tempo: allegro\n"), "t")
    assert "sound.tempo: one of quick, natural, slow" in str(e.value) and "script[5]: tempo: one of" in str(e.value)
    assert episode.gap({"say": "Well...", "who": "a", "pause": None, "tempo": "slow"}, {"who": "b"}) == 1.0 and episode.gap({"say": "No.", "who": "a", "pause": 2.5, "tempo": "quick"}, {"who": "b"}) == 2.5      # a pause of its own wins


def test_a_take_somebody_speaks_in_is_told_who_speaks_and_not_the_picture_again(mv):
    """Object 47, episode 2: half of the talk had no lip-sync. The film model was told each still again in words (the
    room in full, the face as drawn, 'her lips closed') and filmed faces that did not speak; with only those words
    gone 16 of 19 dead takes spoke (2026-12-20). An episode planned before keeps its words: other words are other takes."""
    from plugins.videomaker.engine import spec, plan, voice
    text = ("title: T\nscript:\n  - a: Did you take the last one?\n  - b: No. Absolutely not.\n  - a: You did.\n  - b: Fine. I did.\n"
            "cast:\n  a: {voice: x, who: 'a woman in her thirties, red hair', look: a green coat}\n  b: {voice: y, noun: man, who: 'an old man, white beard', look: a grey suit}\n"
            "places:\n  hall: 'the long hall of an old house, a row of tall windows down one side, a worn red carpet'\n"
            "shots:\n  - {name: empty, at: 0, frame: 'A wide view of {hall}, empty.', action: Dust drifts.}\n  - {name: asks, at: Did you, frame: 'A close-up of {a} in {hall}, her lips closed.', action: 'She looks at {b} in {hall}.'}\n"
            "  - {name: denies, at: No Absolutely, frame: 'A close-up of {b} in {hall}.', action: He shakes his head.}\n"
            "  - {name: both, at: You did, frame: 'A two-shot of {a} on the left and {b} on the right in {hall}.', action: They face each other.}\n"
            )
    sp = spec.parse(text, "t"); t, words = 4.0, []
    for r in sp["script"]: d = 0.4 * len(r["say"].split()); words += voice._spread(r["say"], t, t + d); t += d + 0.6
    words_all = words
    old = {x["shot"]: x["stretches"][0]["prompt"] for x in plan.build(sp, words, t + 8)["takes"]}
    sp["cuts"] = "near"; near = {x["shot"]: x["stretches"][0]["prompt"] for x in plan.build(sp, words, t + 8)["takes"]}
    sp["cuts"] = "lean"; p = plan.build(sp, words, t + 8); lean = {x["shot"]: x["stretches"][0]["prompt"] for x in p["takes"]}
    for was in (old, near): assert "a row of tall windows" in was["asks"] and "her lips closed" in was["asks"] and "a green coat" in was["asks"]      # as it always was
    assert lean["asks"].startswith('A woman says, the words clear, her lips and jaw moving with every syllable: "Did you take the last one?" She looks at an old man in the long hall of an old house.')
    assert lean["denies"].startswith('A man says, the words clear, his lips and jaw moving') and "Audio: a man speaking" in lean["denies"]
    assert lean["both"].startswith('A woman and a man. The woman says: "You did." The man says: "Fine. I did." Whoever is speaking moves lips and jaw')
    for v in (lean["asks"], lean["denies"], lean["both"]): assert "tall windows" not in v and "lips closed." not in v.split("Whoever")[0] and "green coat" not in v and "does not move or zoom" in v
    assert [(x["shot"], x["start"], x["lead"]) for x in p["takes"]] == [(x["shot"], x["start"], x["lead"]) for x in plan.build({**sp, "cuts": "near"}, words, t + 8)["takes"]]      # only the words differ
    assert "a row of tall windows" in lean["empty"] and lean["empty"] == near["empty"]              # nobody speaks in it: told its picture, as before
    by = {x["name"]: x for x in sp["shots"]}; words = lambda: {x["shot"]: x["stretches"][0]["prompt"] for x in plan.build(sp, words_, t + 8)["takes"]}; words_ = words_all
    sp["cuts"] = "near"; by["asks"]["lipwords"] = 1; w = words()                                   # an older episode, a shot whose mouth did not follow (jobs._relip): that shot alone is told in the new words
    assert w["asks"] == lean["asks"] and w["denies"] == near["denies"] and w["both"] == near["both"]
    ways = lambda: {x["shot"]: (x["stretches"][0]["prompt"], bool(x.get("close"))) for x in plan.build(sp, words_, t + 8)["takes"]}
    by["asks"]["lipwords"] = by["both"]["lipwords"] = 2; w = ways()                                # its next try (plan.lipway): the same words, filmed from a closer cut of its picture
    assert w["asks"] == (lean["asks"], True) and w["both"] == (lean["both"], False) and w["denies"] == (near["denies"], False)      # never two people: a cut on one face cuts the other out
    by["asks"]["lipwords"] = by["both"]["lipwords"] = 3; w = ways()                                # the next: who speaks and the words, nothing of what happens
    assert w["asks"][0].startswith('A woman says, the words clear, her lips and jaw moving with every syllable: "Did you take the last one?" The camera is locked off') and not w["asks"][1]
    assert w["both"][0].startswith('A woman and a man. The woman says: "You did." The man says: "Fine. I did." Whoever is speaking') and "lips closed. The camera is locked off" in w["both"][0]
    by["asks"]["lipwords"] = 4; assert ways()["asks"] == (lean["asks"], False)                       # and round again: as written (the job gives every try a new seed)
    sp["cuts"] = "lean"; by["both"]["lipwords"] = 0                                                  # a new episode is in the lean words from the start: its first try is the closer cut
    for n, want in ((0, (lean["asks"], False)), (1, (lean["asks"], True)), (3, (lean["asks"], False))): by["asks"]["lipwords"] = n; assert ways()["asks"] == want
    assert plan.lipway({"cuts": "near"}, {"who": ["a"], "lipwords": 0}) == (False, False, False) and plan.lipway({"cuts": "lean"}, {"who": ["a"], "lipwords": 2}) == (True, False, True)


def test_the_checks_measure_whether_each_mouth_follows_its_own_voice_and_only_measure_a_take_once(mv, monkeypatch, tmp_path):
    import types
    import numpy as np
    from plugins.videomaker.engine import check, lips
    sp = {"kind": "episode", "work": tmp_path / "w", "dir": tmp_path / "v"}; (sp["work"] / "voice").mkdir(parents=True); sp["dir"].mkdir()
    for w in ("a", "b"): (sp["work"] / "voice" / f"stem_{w}.wav").write_bytes(b"x")
    take = lambda n, at, who, mute=False: {"name": n, "shot": n, "start": at, "who": who, "mute": mute, "stretches": [{"name": n, "secs": 4.0}]}
    p = {"takes": [take("one", 0.0, ["a"]), take("two", 4.0, ["a", "b"]), take("quiet", 8.0, ["a"], True), take("room", 12.0, [])], "over": []}
    assert check.lips(sp, p, "v.mp4") == (None, "the plugin's environment is not built")           # the fixture has no env
    monkeypatch.setattr(mv.lib, "env_python", lambda: tmp_path / "python")
    got, why = check.lips(sp, p, "v.mp4"); assert got is None and why == "the lip-sync check is not installed (it is optional: Settings, Judge tab)"      # said, never a guess, and no path of the person's
    monkeypatch.setattr(mv.lib, "MODELS", tmp_path / "m"); (tmp_path / "m" / "lipsync").mkdir(parents=True)
    for f in check.LIPS: (tmp_path / "m" / "lipsync" / f).write_bytes(b"x")
    calls = []
    def worker(cmd, **k):
        ask = json.loads(cmd[3]); calls.append([t[0] for t in ask["takes"]]); assert cmd[1].endswith("lips.py") and all(Path(x[1]).name.startswith("stem_") for t in ask["takes"] for x in t[3])
        ans = {"one": {"a": {"conf": 0.4, "shift": -3, "speech": 2.0, "parts": [0.4, 0.5], "seen": 1.0, "face": 0.15}},
               "two": {"a": {"conf": 7.5, "shift": -2, "speech": 2.0, "parts": [7.5, 7.0], "seen": 1.0, "face": 0.2}, "b": {"conf": None, "seen": 0.2}}}
        return types.SimpleNamespace(stdout=json.dumps({n: ans[n] for n in calls[-1]}), stderr="", returncode=0)
    monkeypatch.setattr(subprocess, "run", worker)
    sync, why = check.lips(sp, p, "v.mp4", {"one": 1.0, "two": 1.0}); assert why == "" and calls == [["one", "two"]] and set(sync) == {"one", "two"}      # the takes somebody speaks in, each with the voices of the people in it
    bad, said = check.lip_lines(p, sync)
    assert [b[0] for b in bad] == ["one"] and bad[0][1] == "a's mouth does not follow the voice in the take at 0.0 s (lip-sync 0.4 of 10, in sync from 4). The face is small (15% of the picture's height): lips rarely follow one under a quarter, so frame it closer"
    assert said[0].startswith("lip-sync: 50% of the talk in sync, 50% not, over 2 takes. Film those shots again (the Video tab)") and said[1] == "lip-sync: no face found to measure in two"
    half = {"one": {"a": {"conf": 4.0, "speech": 3.0, "parts": [1.1, 7.0, 0.6], "at": [0.4, 2.0, 5.1], "seen": 1.0, "face": 0.3}}, "two": {"a": {"conf": 0.2, "speech": 0.6, "parts": [0.2], "at": [1.0], "seen": 1.0, "face": 0.3},
                                                                                                                              "b": {"conf": 9.0, "speech": 2.4, "parts": [9.0, 8.0], "at": [0.0, 2.0], "seen": 1.0, "face": 0.3}}}
    bad, said = check.lip_lines(p, half)                                                             # a take that follows on the whole and leaves the voice for a second or two is said, with where; so is a short line
    assert bad == [("one", "a's mouth leaves the voice for a while in the take at 0.0 s (0 s and 5 s into it)"), ("two", "a's mouth does not follow the voice in the take at 4.0 s (lip-sync 0.2 of 10, in sync from 4)")]
    assert said[0].startswith("lip-sync: 57% of the talk in sync, 43% not, over 3 takes (a 28%, b 100%).")      # counted by the second of speech, and each speaker's own share
    assert check.lip_scores(p, half) == {"one": 2.57, "two": 4.07}                                    # each second held between 0 and 6: one fine second does not hide a dead one
    check.lips(sp, p, "v.mp4", {"one": 1.0, "two": 1.0}); assert len(calls) == 1                    # nothing was filmed again: nothing is measured again
    check.lips(sp, p, "v.mp4", {"one": 2.0, "two": 1.0}); assert calls[-1] == ["one"]                # one take filmed again: that one
    m = lips.mfcc(np.sin(np.arange(16000) * 2 * np.pi * 440 / 16000) * 8000)                          # the worker's sums need only numpy: a second of a tone, 13 numbers every hundredth of a second
    assert m.shape == (99, 13) and abs(m[50, 0] - 19.066) < 0.01 and np.allclose(m[40], m[60], atol=0.2)
    y = lips.resample(np.sin(np.arange(48000) * 2 * np.pi * 440 / 48000), 48000); assert len(y) == 16000 and abs(np.abs(y[2000:14000]).max() - 1.0) < 0.02


def test_a_shot_whose_mouth_did_not_follow_is_filmed_again_another_way_and_the_take_that_follows_best_is_kept(mv, monkeypatch):
    import zlib
    from plugins.videomaker.engine import check, spec
    talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE); real = check.look; script = []; seen = []; W = mv.lib.work_dir(name)
    def look(sp, p, video, log=print):                                   # the checks, with the lip-sync a test says: ([shots whose mouth did not follow], {shot: how well})
        out = real(sp, p, video, log); out["lips"], out["sync"] = script.pop(0) if script else ([], {}); n = mv.lib.read_json(W / "shots" / "hello.json"); t = next(t for t in p["takes"] if t["shot"] == "hello")
        seen.append({"made": n.get("made"), "turn": n.get("turn"), "zero": mv.lib.read_json(W / "shots" / "zero.json").get("made"), "words": t["stretches"][0]["prompt"], "close": bool(t.get("close"))}); return out
    monkeypatch.setattr(mv.jobs.check, "look", look)
    films = lambda: sum(any(n["class_type"] == "SaveVideo" for n in g.values()) for g in mv.c.runs)
    base = zlib.crc32(b"hello") % 1000000; seeds = lambda: [g["n1"]["inputs"]["noise_seed"] for g in mv.c.runs if "n1" in g and base <= g["n1"]["inputs"]["noise_seed"] < base + 9]
    script += [(["hello"], {"hello": 1.0}), (["hello"], {"hello": 0.5}), (["hello"], {"hello": 1.0}), ([], {"hello": 5.0})]
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    a, b, c, d = seen; assert st["lipdead"] == [] and st["lipsync"] == {"hello": 5.0}
    assert (a["close"], b["close"], c["close"], d["close"]) == (False, True, False, False) and b["words"] == a["words"] == c["words"]      # the first try: the same words, from a closer cut of its picture
    assert b["made"] != a["made"] and c["made"] == a["made"] and d["made"] not in (a["made"], b["made"])      # it followed worse: the take before went back. The second try stayed:
    assert "She speaks." in a["words"] and "She speaks." not in d["words"] and st["lipwords"] == {"hello": 2} and st["liptried"] == {"hello": 2}      # another way again, nothing of what happens
    assert [x["turn"] for x in seen] == [0, 1, 1, 2] and seeds() == [base, base + 1, base + 2] and all(x["zero"] == a["zero"] for x in seen)      # every try a new seed, and nobody else's shot filmed
    assert any("hello: filmed again another way (1 of 3)" in l for l in st["log"]) and any("the take before followed the voice better in hello: it is put back" in l for l in st["log"]) and not (W / "kept").exists()
    n = films(); script += [(["zero"], {"zero": 2.0, "hello": 5.0})]
    st = run(mv, name); assert films() == n and st["lipdead"] == ["zero"] and mv.jobs.view(name)["relip"] == ["zero"]      # a later make: 'zero' was not filmed in it, so it is offered on the page, not tried
    was = seen[-1]["zero"]; script += [(["zero"], {"zero": 1.0})] + [(["zero"], {"zero": 2.0}), (["zero"], {"zero": 0.0})] * 3 + [(["zero"], {"zero": 2.0})]
    st = run(mv, name, shots_again=["zero"], lips=True); assert films() == n + 4 and not script         # the page's button: four tries, each worse than the take there
    assert seen[-1]["zero"] == was and st["lipdead"] == ["zero"] and st["lipsync"]["zero"] == 2.0 and "zero" not in st["lipwords"] and st["liptried"]["zero"] == 4      # so that take is still the one in the video
    script += [([], {"zero": 0.5})]; st = run(mv, name, shots_again=["zero"]); assert films() == n + 5 and seen[-1]["zero"] != was and st["lipwords"]["zero"] == 5      # Film again on the shot's own card: the person's will, the new take stays
    mv.jobs.put(name, cuts="near", lipwords={}, liptried={}); sp = mv.jobs._split(name, spec.load(name))      # an older episode: its dead shot goes into the lean words first, then the same round
    assert mv.jobs._relip(name, sp, {"hello", "speaker"}) == ["hello"] and mv.jobs.state(name)["lipwords"] == {"hello": 1}      # (never a shot with nobody in it)
    assert mv.jobs._relip(name, sp, {"hello"}) == ["hello"] and mv.jobs._relip(name, sp, {"hello"}, {"hello": 1}) == ["hello"] and mv.jobs.state(name)["lipwords"] == {"hello": 1}      # a better take put back
    assert mv.jobs._relip(name, sp, {"hello"}) == ["hello"] and mv.jobs.state(name)["lipwords"] == {"hello": 3}      # goes on to a way it has not had
    mv.jobs.unlip(name, "hello"); assert mv.jobs.state(name)["lipwords"] == {"hello": 1}                # a person's "back to the whole picture": it keeps the lean words, which are why it speaks
    mv.jobs.put(name, cuts="lean"); mv.jobs.unlip(name, "hello"); assert mv.jobs.state(name)["lipwords"] == {}


def test_a_closer_cut_of_a_still_is_made_once_and_is_the_whole_still_when_no_face_is_found(mv, monkeypatch, tmp_path):
    import os, types
    from PIL import Image
    from plugins.videomaker.engine import stills
    pic = tmp_path / "stills" / "hello-1.png"; pic.parent.mkdir(); im = Image.new("RGB", (1344, 736), (10, 10, 10)); im.paste((200, 150, 120), (560, 150, 780, 420)); im.save(pic)
    assert stills.closer(pic) == pic                                                                  # the fixture has no env to find a face in: the whole picture
    calls = []; face = ["[0.5, 0.39, 0.37]"]
    def worker(cmd, **k): calls.append(cmd); assert cmd[1].endswith("faces.py") and cmd[2].endswith("-1.png"); return types.SimpleNamespace(stdout=face[0], stderr="", returncode=0)
    monkeypatch.setattr(mv.lib, "env_python", lambda: tmp_path / "python"); monkeypatch.setattr(subprocess, "run", worker)
    out = stills.closer(pic); assert out == pic.parent / "close" / "hello-1.png" and Image.open(out).size == (1344, 736) and stills.drafts(pic.parent, "hello") == [pic]      # never taken for a draft
    assert Image.open(out).getpixel((672, 300)) == (200, 150, 120) and Image.open(out).getpixel((540, 300)) == (200, 150, 120) and im.getpixel((540, 300)) == (10, 10, 10)      # the face, larger
    assert stills.closer(pic) == out and len(calls) == 1                                               # made once for a picture as it is
    os.utime(pic, (out.stat().st_mtime + 5,) * 2); stills.closer(pic); assert len(calls) == 2           # the picture drawn anew: its closer cut too
    other = pic.with_name("zero-1.png"); im.save(other); face[0] = "null"; assert stills.closer(other) == other      # no face found in it: the whole picture


def test_the_lip_sync_check_is_optional_and_its_files_are_brought_by_the_person(mv, monkeypatch, tmp_path):
    import io, types, zipfile
    from plugins.videomaker.engine import check
    from plugins.videomaker import setup
    monkeypatch.setattr(mv.lib, "MODELS", tmp_path / "m"); d = tmp_path / "m" / "lipsync"; lip, aud = check.LIPS
    assert check.lips_have() == [] and check.measures({"kind": "episode"}) is False                    # not installed: nothing is measured, and nothing else minds
    for bad in (("notes.txt", b"hello"), ("model.onnx", b"x" * 99)):
        with pytest.raises(mv.lib.Wrong, match="not the lip-sync check's file"): check.lips_put(*bad)
    with pytest.raises(mv.lib.Wrong, match="could not be opened"): check.lips_put("a.zip", b"PK\x03\x04 not a zip")
    assert check.lips_put("C:\\Downloads\\" + lip, b"L" * 10) == {"have": [lip]} and (d / lip).read_bytes() == b"L" * 10      # one of the two, by its own name (no env here: tried at first use)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z: z.writestr("videomaker-lipsync/" + lip, b"l" * 20); z.writestr("videomaker-lipsync/" + aud, b"a" * 20); z.writestr("videomaker-lipsync/LICENSE.txt", "words"); z.writestr("../evil.onnx", b"e")
    assert check.lips_put("videomaker-lipsync.zip", buf.getvalue()) == {"have": [lip, aud]} and sorted(p.name for p in d.iterdir()) == sorted([lip, aud])      # a zip of both: only those two are taken out of it
    assert (d / lip).read_bytes() == b"l" * 20 and not (tmp_path / "m" / "evil.onnx").exists() and not (tmp_path / "evil.onnx").exists()
    calls = []; answer = ['{"ok": true}']
    def worker(cmd, **k): calls.append(cmd); return types.SimpleNamespace(stdout=answer[0], stderr="", returncode=0)
    monkeypatch.setattr(mv.lib, "env_python", lambda: tmp_path / "python"); monkeypatch.setattr(subprocess, "run", worker)
    assert check.lips_put(aud, b"A" * 30) == {"have": [lip, aud]} and calls[-1][1].endswith("lips.py") and calls[-1][2] == "--check" and check.measures({"kind": "episode"}) is True      # both here and an env: tried once
    answer[0] = "Traceback: not a model"
    with pytest.raises(mv.lib.Wrong, match="could not be read as the lip-sync model"): check.lips_put(aud, b"junk")
    assert check.lips_have() == [lip, aud] and (d / aud).read_bytes() == b"A" * 30 and sorted(p.name for p in d.iterdir()) == sorted([lip, aud])      # what was just brought is not kept, and what was installed stays
    assert check.lips_drop() == {"have": []} and check.lips_have() == [] and check.lips_drop() == {"have": []}


def test_the_judge_leaves_the_mouth_to_the_lip_check_where_lip_sync_is_measured(mv, monkeypatch, tmp_path):
    from plugins.videomaker.engine import check, spec
    d, J = mv.director, mv.jobs.JUDGE
    assert "mouth closed in every frame" in d.look("normal", True) and "mouth closed" not in d.look("normal", True, True) and "(3) a picture that is broken or melted. Small" in d.look("normal", True, True)
    asked = J(8, "f", "a", True, "", talk=True, lips=True)
    assert "measured apart from you: never flag the mouth" in asked and "so their lips move" not in asked and "mouth closed in every frame" not in asked
    assert "every mouth stays closed" in J(8, "f", "a", False, "", talk=True, lips=True)             # a take nobody speaks in is not measured: a mouth that moves there is still the judge's
    assert "so their lips move" in J(8, "f", "a", True, "", talk=True) and "mouth closed in every frame" in J(8, "f", "a", True, "")      # not measured (no files, or a song): as before
    M = mv.jobs.MOUTH
    assert all(M.search(x) for x in ("Her lips part and move as she speaks softly.", "He keeps a stern face, mouth moving slightly.", "She reads it aloud facing the camera.", "He whispers it."))
    assert not any(M.search(x) for x in ("She keeps her brows drawn together, eyes locked on the camera.", "The square stays the same size, centered and still."))
    assert check.measures({"kind": "song"}) is False and check.measures({"kind": "episode"}) is False       # the fixture has no env
    monkeypatch.setattr(mv.lib, "env_python", lambda: tmp_path / "python"); monkeypatch.setattr(mv.lib, "MODELS", tmp_path / "m"); (tmp_path / "m" / "lipsync").mkdir(parents=True)
    assert check.measures({"kind": "episode"}) is False
    for x in check.LIPS: (tmp_path / "m" / "lipsync" / x).write_bytes(b"x")
    assert check.measures({"kind": "episode"}) is True and check.measures({"kind": "song"}) is False
    name = mv.jobs.create("Empty Universe", EPISODE); mv.jobs.put(name, cuts="near", fixes={"hello": ["Her lips move as she speaks.", "She looks at the camera."], "zero": ["His mouth opens."]})
    sp = mv.jobs._split(name, spec.load(name)); act = lambda n: next(x["action"] for x in sp["shots"] if x["name"] == n)
    assert act("hello").endswith("Her lips move as she speaks. She looks at the camera.")
    assert mv.jobs._relip(name, sp, {"hello"}) == ["hello"]                                             # its words are moved on for its lips: what the judge wrote about the mouth comes off, here and for good
    assert "lips move" not in act("hello") and act("hello").endswith("She looks at the camera.") and act("zero").endswith("His mouth opens.")
    assert mv.jobs.state(name)["fixes"] == {"hello": ["She looks at the camera."], "zero": ["His mouth opens."]}


def test_a_quick_answer_is_cut_to_with_no_hidden_lead_and_somebody_who_goes_on_speaking_keeps_theirs(mv, monkeypatch):
    from plugins.videomaker.engine import spec, plan, voice
    text = ("title: T\nscript:\n  - a: Did you take the last one?\n  - b: No. Absolutely not. I would never do that.\n  - a: You did. I can see it on your face right now.\n  - a: And another thing. You never ask first.\n"
            "cast:\n  a: {voice: x, who: a woman}\n  b: {voice: y, who: a man}\nshots:\n  - {name: asks, at: Did you, frame: 'A close-up of {a}.', action: She speaks.}\n"
            "  - {name: denies, at: No Absolutely, frame: 'A close-up of {b}.', action: He speaks.}\n  - {name: sure, at: You did, frame: 'A close-up of {a}.', action: She speaks.}\n"
            "  - {name: more, at: And another, frame: 'A wider shot of {a}.', action: She speaks.}\n")
    sp = spec.parse(text, "t"); t, words, at = 0.6, [], []
    for r, gap in zip(sp["script"], (0.25, 0.25, 0.0, 0.0)):            # laid as the voice stage lays a quick talk: a quarter of a second between two people; her last two lines run on
        d = 0.3 * len(r["say"].split()); words += voice._spread(r["say"], t, t + d); at.append(t); t += d + gap
    p = plan.build(sp, words, t + 3); by = {x["shot"]: x for x in p["takes"]}
    assert by["denies"]["lead"] == 0 and by["sure"]["lead"] == 0 and not p["moved"]                # somebody else's last word is no reason to begin out of sight:
    assert all(0.1 <= at[i] - by[n]["start"] <= 0.5 for i, n in ((1, "denies"), (2, "sure")))     # the cut falls before the answer, on the grid (the rule a video planned before 0.13 keeps)
    assert by["more"]["lead"] == 2.0                                                              # she is still talking when her own next shot begins: as in a song, she is filmed from 2 s before
    sp["cuts"] = "near"; p = plan.build(sp, words, t + 3); by = {x["shot"]: x for x in p["takes"]}      # a new episode: the cut is moved up to the words
    assert all(-0.07 <= at[i] - by[n]["start"] <= 0.27 for i, n in ((1, "denies"), (2, "sure"))) and by["denies"]["lead"] == 0 == by["sure"]["lead"] and by["more"]["lead"] == 2.0 and not p["moved"]
    talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE); st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    assert mv.jobs.state(name)["cuts"] == "lean" and mv.jobs._split(name, spec.load(name))["cuts"] == "lean"      # kept with the video from its first plan on
    st = mv.jobs.state(name); st.pop("cuts"); mv.lib.write_json(mv.lib.video_dir(name) / "state.json", st)        # an episode planned before there was a choice: it has a plan and no mark
    assert mv.jobs._split(name, spec.load(name))["cuts"] == "early"; run(mv, name, "song"); assert mv.jobs.state(name)["cuts"] == "early"      # the old rule, for all its life


def test_the_form_keeps_an_episode_an_episode_and_a_pause_of_one_second(mv):
    import yaml
    from plugins.videomaker.engine import spec, episode
    name = mv.jobs.create("A New One", kind="episode"); sp = spec.load(name)                    # the page's "Start an episode"
    assert sp["kind"] == "episode" and [r["who"] for r in episode.spoken(sp["script"])] == ["anna", "ben"]
    rows = [{"scene": "Open", "pause": 2}, {"who": "anna", "say": "Hello.", "how": "amused", "pace": 1.0, "pause": 1.0}, {"who": "ben", "say": "Yes?", "pace": 1.2, "pause": 0}]
    d = yaml.safe_load(spec.dump({"title": "T", "script": rows, "sound": {"credits": ["A  as  B"]}, "cast": {"anna": {}, "ben": {"seen": False, "sound": "radio"}}}))
    assert d["script"] == [{"scene": "Open", "pause": 2}, {"anna": "Hello.", "how": "amused", "pause": 1.0}, {"ben": "Yes?", "pace": 1.2, "pause": 0}]
    assert "song" not in d and d["cast"]["ben"] == {"seen": False, "sound": "radio"}
    d = yaml.safe_load(spec.dump({"title": "T", "script": [], "cast": {}}))                      # every line removed on the page: still an episode
    assert d["script"] == [] and "song" not in d


def test_one_line_is_played_from_the_take_the_video_uses_and_a_new_take_replaces_it(mv, monkeypatch):
    v = talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE)
    got = mv.jobs.line(name, "sapph", "Hey,  Fishy. Empty universe, so yeah, it is me."); first = got["url"].split("/line/")[1].split("?")[0]
    assert len(v.calls) == 1 and v.calls[0][1] == "sapphire" and mv.jobs.file(name, "line", first)
    assert mv.jobs.line(name, "sapph", "Hey, Fishy. Empty universe, so yeah, it is me.")["url"] == got["url"] and len(v.calls) == 1     # kept
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    work = mv.lib.work_dir(name); lines = json.loads((work / "voice" / "lines.json").read_text())
    assert lines[1]["file"] == first and len(v.calls) == 5                                      # the video used the take that was played
    again = mv.jobs.line(name, "sapph", "Hey, Fishy. Empty universe, so yeah, it is me.", again=True)["url"].split("/line/")[1].split("?")[0]
    assert again != first and len(v.calls) == 6
    run(mv, name); assert json.loads((work / "voice" / "lines.json").read_text())[1]["file"] == again and len(v.calls) == 6
    with pytest.raises(mv.lib.Wrong, match="not in the saved script"): mv.jobs.line(name, "sapph", "Words nobody wrote.")
    view = mv.jobs.view(name)
    assert view["talk"]["acts"] and [x["voice_id"] for x in view["talk"]["voices"]] == ["sapphire", "him"] and "Hello" in view["anchors"]["sections"]
    track = view["talk"]["url"].split("/talk/")[1].split("?")[0]                                  # the voices alone as they were laid: the page plays it (Hear the talk)
    assert track.startswith("talk_") and mv.jobs.file(name, "talk", track).parent.name == "voice" and mv.jobs.file(name, "talk", "stem_sapph.wav") is None


def test_a_direction_the_voice_does_not_know_is_left_out_not_read_aloud(mv, monkeypatch):
    v = talk(mv, monkeypatch); v._provider.knows_cue = lambda cue: cue != "amused"
    name = mv.jobs.create("Empty Universe", EPISODE); st = run(mv, name); assert st["status"] == "done", st.get("error")
    assert v.calls[1][0].startswith("Hey, Fishy") and any("does not know the direction 'amused'" in l for l in mv.jobs.state(name)["log"])


def test_the_director_writes_an_episode_and_is_told_when_it_wrote_a_song(mv, monkeypatch):
    talk(mv, monkeypatch); asked = []
    song = "```yaml\ntitle: T\nsong:\n  lyrics: |\n    [Verse]\n    la la\n```"
    def ask(messages): asked.append(messages[-1]["content"]); return song if len(asked) == 1 else "```yaml\n" + EPISODE + "```"
    text = mv.director.write("two people at the end of time", ask=ask, kind="episode")
    assert text.startswith("title: Empty Universe") and len(asked) == 2 and "Write an episode" in asked[1]
    g = mv.director.guide()
    assert "An episode: people talking" in g and "sapphire, him" in g                         # the format, and the voices this computer has


def test_a_line_still_being_said_when_a_take_starts_again_is_said_in_it(mv, monkeypatch):
    talk(mv, monkeypatch)                                              # a spoken line runs for seconds: the second take of a shot cut in two begins in the middle of it
    long = "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
    text = EPISODE.replace("Hold on. There has to be another way.", long).replace("    at: Hold on\n", "    at: One two three\n    take: 2\n").replace("    at: Zero\n", "    at: Zero Okay\n")
    name = mv.jobs.create("Empty Universe", text); st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    p = json.loads((mv.lib.work_dir(name) / "plan.json").read_text()); a, b = [t for t in p["takes"] if t["shot"] == "controls"]
    first, second = a["stretches"][0]["prompt"], b["stretches"][0]["prompt"]
    assert "One two three" in first and "lips are closed; she listens" not in second
    assert "nineteen twenty" in second and "One two three" not in second and "speaking" in second      # from the word it has reached, not from the top
    assert all("at" not in l for l in p["lines"])                                                     # the word times are the planner's own


def test_every_take_of_a_spoken_shot_starts_from_its_picked_picture_and_an_edit_may_say_what_it_shows_now(mv, monkeypatch):
    from plugins.videomaker.engine import spec
    talk(mv, monkeypatch)                                              # a second draft is another room (lights on that were off) and nobody passed it
    long = "One two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
    text = EPISODE.replace("Hold on. There has to be another way.", long).replace("    at: Hold on\n", "    at: One two three\n    take: 2\n").replace("    at: Zero\n", "    at: Zero Okay\n")
    name = mv.jobs.create("Empty Universe", text); st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    p = json.loads((mv.lib.work_dir(name) / "plan.json").read_text())
    assert [t["alt"] for t in p["takes"] if t["shot"] == "controls"] == [0, 0]
    sp = spec.parse(EPISODE.replace("    change: the screen now shows the words SHUTTLES 0.\n", "    change: the screen now shows the words SHUTTLES 0.\n    frame: A screen with the words SHUTTLES 0.\n"), "t")
    zero = next(s for s in sp["shots"] if s["name"] == "zero")
    assert zero["frame"] == "A screen with the words SHUTTLES 0." and zero["who"] == ["sapph"]      # the film is told what it shows now, not the old picture and the change


def test_a_sung_line_still_going_when_a_take_starts_is_sung_in_it(mv):
    from plugins.videomaker.engine import plan, spec
    name = new(mv); sp = spec.load(name); s = next(x for x in sp["shots"] if x["who"])      # as in an episode: told "lips closed", the mouth shut in the middle of a line
    l = {"text": "One two three four five", "start": 4.0, "end": 9.0, "at": [("One", 4.0), ("two", 5.0), ("three", 6.0), ("four", 7.0), ("five", 8.0)]}
    got = plan.say(sp, s, [l], 7.0, 12.0, False, True)
    assert '"four five."' in got and "lips are closed" not in got and "One two" not in got
    assert "lips are closed" in plan.say(sp, s, [l], 8.6, 12.0, False, True)                # only its last breath is left: nobody sings here
    assert all("at" not in x for x in plan.build(sp, WORDS, 20.0)["lines"])                 # the word times are the planner's own


def test_a_draft_the_judge_turned_down_is_never_filmed_in_turn(mv, monkeypatch):
    from core import image_describe
    from plugins.videomaker.engine import spec, stills
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 0
    monkeypatch.setattr(mv.comfy, "counts", lambda: (2, 2))                    # two drafts of each still
    monkeypatch.setattr(image_describe, "ask", lambda key, image, prompt, private, max_tokens:
                        ('{"best": 2, "ok": true, "bad": [1, 2, 7, true], "why": "1 has two heads"}' if "drafts, numbered" in prompt else '{"ok": true, "why": ""}', "Eyes", ""))
    st = run(mv, name, "stills"); pk = mv.jobs.picks(name); sp = spec.load(name)
    assert st["stills_judged"]["verse"]["bad"] == [1] and pk["verse"] == 2                 # its best is never bad when it can be used; a number that is no draft is dropped
    second = stills.path(sp, "verse", pk, 1); assert second != stills.path(sp, "verse", pk, 0)      # in a song a shot's second take starts from the other draft
    sp["bad"] = {"verse": [1]}
    assert stills.path(sp, "verse", pk, 1) == stills.path(sp, "verse", pk, 0)              # not from one the judge turned down
    pk["verse"] = 1; assert stills.path(sp, "verse", pk, 0).name == second.name            # a person's own pick films it all the same


def test_a_line_spoken_again_moves_what_follows_by_whole_thirds_and_only_its_own_shot_is_filmed_again(mv, monkeypatch):
    v = talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE); run(mv, name)
    work = mv.lib.work_dir(name); laid = lambda: dict(map(tuple, json.loads((work / "voice" / "laid.json").read_text())["rows"]))
    films = lambda: sum(1 for g in mv.c.runs if any(n["class_type"] == "SaveVideo" for n in g.values()))
    before, n_films = laid(), films()
    text, r = mv.jobs.read(name); mv.jobs.save(name, text.replace("so yeah, it is me.", "so yeah, it is only ever me."), was=r)      # the second line of five, two words longer: 0.66 s by this voice
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    moved = {k: laid()[k] - at for k, at in before.items() if k in laid()}
    assert len(moved) == len(before) - 1 and set(moved.values()) == {0, 32000} and moved["end#1"] == 32000                 # laid end to end it would be 31680 samples: what follows lands two thirds of a second on, exactly
    assert films() - n_films == 1                                                               # the shot that says it. The three after it only moved: the same sound, the same film
    from plugins.videomaker.engine import voice as voice_; monkeypatch.setattr(voice_, "WAIT", 0)
    v._provider.is_available = lambda: False; calls = len(v.calls)                             # the voice asleep: every line is spoken already, so the film is made all the same
    st = run(mv, name); assert st["status"] == "done", st.get("error"); assert len(v.calls) == calls
    text, r = mv.jobs.read(name); mv.jobs.save(name, text.replace("Zero. Okay.", "Zero. Right."), was=r)
    st = run(mv, name); assert st["status"] == "failed" and "not ready yet" in st["error"]      # a line to speak: said plainly, nothing made
    seq = iter([False, False, True]); v._provider.is_available = lambda: next(seq); freed = []      # with time to wait: the card is handed over once, and the voice is waited for
    monkeypatch.setattr(mv.comfy, "let_go", lambda *a, **k: freed.append(1)); monkeypatch.setattr(voice_.time, "sleep", lambda s: None)
    voice_.awake(v._provider, 60); assert freed == [1]
    n_films = films(); st = run(mv, name); assert films() == n_films                            # and they are found again where they now lie


def test_a_take_ends_on_the_picture_the_next_one_starts_from_when_it_is_the_same_camera(mv, monkeypatch):
    from plugins.videomaker.engine import plan
    v = talk(mv, monkeypatch)
    text = EPISODE.replace("  - name: screen\n", "  - name: back\n    at: Good\n    still: controls\n    action: She sits back.\n  - name: screen\n")
    text = text.replace("  - sapph: Zero. Okay. The tow cable.\n", "  - sapph: Zero. Okay. The tow cable.\n  - sapph: Good. That will do for now, I think.\n")      # she goes on speaking into the next picture, a third of a second between her lines: the cut falls in it
    name = mv.jobs.create("Empty Universe", text); st = run(mv, name); assert st["status"] == "done", st.get("error")
    p = json.loads((mv.lib.work_dir(name) / "plan.json").read_text()); by = {t["shot"]: t for t in p["takes"]}
    assert by["hello"]["into"] is None and by["listens"]["into"] is None                          # another picture: a cut
    assert by["controls"]["into"] == "zero" and "by the last frame it shows: The screen now shows the words SHUTTLES 0. Audio:" in by["controls"]["stretches"][-1]["prompt"].replace("the screen", "The screen")
    assert by["zero"]["into"] == "controls" and "the picture changes into the last frame it is given" in by["zero"]["stretches"][-1]["prompt"] and "A medium shot" not in by["zero"]["stretches"][-1]["prompt"]      # back to the picture it was drawn from: given as its last frame, and (a new episode) not told again in words
    assert "ends on the still zero" in plan.table(p)
    two = [g for g in mv.c.runs if any(n["class_type"] == "SaveVideo" for n in g.values()) and sum(n["class_type"] == "LoadImage" for n in g.values()) == 2]
    assert len(two) == 2                                                                          # each of the two is held at both ends: its own still, and the next one's


def test_the_judge_writes_words_for_the_next_try_and_a_person_may_take_them_off(mv, monkeypatch):
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 1; seen = []

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        bad = "close shot of a clock" in prompt; seen.append(prompt) if bad else None
        return ('{"ok": false, "why": "the clock melts", "fix": "The {clock} hands stay still"}' if bad and len(seen) < 2 else '{"ok": true, "why": "", "fix": "never used"}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    assert st["fixes"] == {"cut": ["The clock hands stay still."]} and len(seen) == 2 and "The clock hands stay still." in seen[1]      # filmed again with them, and the judge is told what was asked
    over = json.loads((mv.lib.work_dir(name) / "plan.json").read_text())["over"][0]
    assert over["name"] == "cut" and "The clock hands stay still." in over["prompt"] and any("judge's words added: cut" in x for x in st["log"])
    assert mv.jobs.view(name)["shots"]["cut"]["fixes"] == ["The clock hands stay still."]
    films = lambda: sum(1 for g in mv.c.runs if any(n["class_type"] == "SaveVideo" for n in g.values()))
    n = films(); run(mv, name); assert films() == n                                             # kept with the video: the next make is the same film
    mv.jobs.unfix(name, "cut"); assert not mv.jobs.state(name)["fixes"] and not mv.jobs.view(name)["shots"]["cut"]["fixes"]
    assert mv.jobs._fix_words("ok") == "" and mv.jobs._fix_words('  "Her face stays toward the camera"  ') == "Her face stays toward the camera."


def test_the_camera_moving_in_is_the_picky_judges_alone_and_no_shot_is_cut_for_it_otherwise(mv, monkeypatch):
    from core import image_describe
    from plugins.videomaker import director
    talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE.replace("    how: determined\n", "    how: determined\n    pause: 3\n"))      # long enough that the credits (the last 8 s) begin after she has listened
    mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 1; seen, asked = [], []

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        assert "camera moved in" not in prompt and "a short film" in prompt and "broken or melted" in prompt
        bad = "at a console" in prompt and "SHUTTLES" not in prompt; seen.append(bad); asked.append(prompt)
        return ('{"ok": false, "moved": true, "why": "her hand melts"}' if bad and seen.count(True) == 1 else '{"ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    assert seen.count(True) == 2 and st["redone"] == {"controls": 1} and not st.get("split")      # filmed again for what the judge did flag, in one take as before
    assert [t["name"] for t in mv.lib.read_json(mv.lib.video_dir(name) / "made_plan.json")["takes"] if t["shot"] == "controls"] == ["controls"]
    ours = [x for x in asked if "title or credits are written over this take" in x]             # the take under the title and the one under the credits: its own letters are no flaw
    assert any("an intercom" in x for x in ours) and any("SHUTTLES" in x for x in ours) and any("listening" in x for x in asked) and not any("listening" in x for x in ours)
    assert all("camera moved in" not in director.look(lv, k) for lv in ("easy", "normal") for k in (False, True)) and "(3) a picture that is broken" in director.look("normal", True)
    assert "camera moved in" in director.look("picky") and "camera moved in" in director.look("picky", True)                 # a song and an episode alike
    assert '"moved"' not in mv.jobs.JUDGE(8, "f", "a", True, "", "normal") and '"moved": true' in mv.jobs.JUDGE(8, "f", "a", True, "", "picky", talk=True)


def test_a_take_with_none_of_its_shots_words_is_quiet_and_the_judge_is_not_told_she_speaks(mv, monkeypatch):
    from core import image_describe
    from plugins.videomaker.engine import plan
    talk(mv, monkeypatch); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 0; asked = {}
    name = mv.jobs.create("Empty Universe", EPISODE.replace("  - scene: Controls\n", "  - scene: Controls\n    pause: 9\n").replace("    at: Hold on\n", "    at: Controls\n    take: 2\n"))

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        if "at a console" in prompt and "SHUTTLES" not in prompt: asked[len(asked)] = prompt
        return '{"ok": true, "why": ""}', "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name); assert st["status"] == "done", st.get("error")
    a, b = [t for t in mv.lib.read_json(mv.lib.video_dir(name) / "made_plan.json")["takes"] if t["shot"] == "controls"]
    assert a.get("quiet") and not a["mute"] and "lips are closed; she listens" in a["stretches"][0]["prompt"] and not b.get("quiet") and "Hold on" in b["stretches"][0]["prompt"]
    assert "Nobody in the picture speaks in this take, whatever is written above" in asked[0] and "A person in the picture speaks in this take" in asked[1]


def test_a_flag_on_one_take_of_a_shot_stays_when_its_other_take_is_fine(mv, monkeypatch):
    """The fine take was never marked as seen, so the next make asked about it again and its "fine" replaced the flag."""
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 0; asked = []
    text, r = mv.jobs.read(name); mv.jobs.save(name, text.replace("    shot: medium\n", "    shot: medium\n    take: 2\n"))

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        asked.append(prompt); first = "A medium shot" in prompt and sum("A medium shot" in x for x in asked) == 1
        return ('{"ok": false, "why": "a second head"}' if first else '{"ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", agreeing(ask))
    st = run(mv, name); n = len(asked)
    assert sum("A medium shot" in x for x in asked) == 2 and st["notes"]["verse"]["ai"]["ok"] is False and st["notes"]["verse"]["ai"]["take"] == "verse-a"
    st = run(mv, name); assert len(asked) == n and st["notes"]["verse"]["ai"]["ok"] is False      # nothing new to look at: the flag is still the shot's note


def test_a_flag_stands_only_when_a_second_look_agrees(mv, monkeypatch):
    """One look in ten flags a fine take, and a flag costs a refilm: the judge is asked again before it counts."""
    from core import image_describe
    name = new(mv); mv.conf["judge"] = "eyes"; mv.conf["judge_redo"] = 1; asked = []

    def ask(key, image, prompt, private, max_tokens):
        if "drafts, numbered" in prompt: return '{"best": 1, "ok": true, "why": ""}', "Eyes", ""
        asked.append("clock" if "close shot of a clock" in prompt else "verse" if "A medium shot" in prompt else "other")
        if asked[-1] == "clock": return '{"ok": false, "why": "the clock melts", "fix": "The hands stay still"}', "Eyes", ""      # both looks
        return ('{"ok": false, "why": "a second head"}' if asked[-1] == "verse" and asked.count("verse") == 1 else '{"ok": true, "why": ""}'), "Eyes", ""
    monkeypatch.setattr(image_describe, "ask", ask)
    films = lambda: sum(1 for g in mv.c.runs if any(n["class_type"] == "SaveVideo" for n in g.values()))
    st = run(mv, name)
    assert asked.count("verse") == 2 and st["notes"]["verse"]["ai"]["ok"] is True and "verse" not in st["redone"]      # the second look said fine: no flag, nothing filmed again
    assert st["redone"] == {"cut": 1} and asked.count("clock") == 4 and st["notes"]["cut"]["ai"]["ok"] is False      # two looks agreed, before the redo and after it
    assert asked.count("other") == len(set(t["name"] for t in mv.lib.read_json(mv.lib.video_dir(name) / "made_plan.json")["takes"])) - 1      # a fine take is looked at once


def test_a_persons_pace_is_exact_and_a_new_pace_keeps_the_same_take(mv, monkeypatch):
    import soundfile as sf
    v = talk(mv, monkeypatch); name = mv.jobs.create("Empty Universe", EPISODE.replace("    voice: him\n", "    voice: him\n    pace: 1.25\n"))
    st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    assert {c[2] for c in v.calls} == {1.0} and len(v.calls) == 5                                 # the voice speaks at its own speed: an engine's speed setting is not trusted
    ls = json.loads((mv.lib.work_dir(name) / "voice" / "lines.json").read_text()); secs = lambda i: ls[i]["end"] - ls[i]["start"]
    assert abs(secs(0) - (0.33 * 3 + 0.2) / 1.25) < 0.06 and abs(secs(1) - (0.33 * 10 + 0.2)) < 0.06      # his line a quarter quicker, hers as spoken
    assert abs(secs(2) - (0.33 * 10 + 0.2) / 1.5) < 0.06                                          # his own 1.25 times that line's 1.2
    text, r = mv.jobs.read(name); mv.jobs.save(name, text.replace("    pace: 1.25\n", "    pace: 1.1\n"), was=r)
    st = run(mv, name, "song"); assert st["status"] == "done" and len(v.calls) == 5                # another pace: the same takes, nothing spoken again
    ls = json.loads((mv.lib.work_dir(name) / "voice" / "lines.json").read_text()); assert abs(secs(0) - (0.33 * 3 + 0.2) / 1.1) < 0.06
    with pytest.raises(mv.jobs.Wrong, match="cast.fishy.pace"): mv.jobs.spec.parse(EPISODE.replace("    voice: him\n", "    voice: him\n    pace: 3\n"), "x")


def test_a_scene_changes_the_air_names_open_the_film_and_a_shot_fades_in(mv, monkeypatch):
    import soundfile as sf
    from plugins.videomaker.engine import check, episode, plan, shoot, spec, voice
    talk(mv, monkeypatch)
    text = (EPISODE.replace("  - scene: Controls\n", "  - scene: Controls\n    room: wind\n    pause: 4\n").replace("  credits:\n", "  opening:\n    - SAPPHIRE\n    - A FISH\n  credits:\n")
            .replace("  - name: controls\n", "  - name: controls\n    fade: yes\n"))
    name = mv.jobs.create("Empty Universe", text); st = run(mv, name); assert st["status"] == "done", st.get("error")
    work = mv.lib.work_dir(name); facts = json.loads((work / "song.json").read_text()); sp = spec.load(name)
    assert [r for _, r in facts["rooms"]] == ["quarters", "wind"] and facts["rooms"][0][0] == 0 and abs(facts["rooms"][1][0] - facts["scenes"][1][0]) < 0.01      # the ship's room, then the storm from where its scene begins
    assert any("the air of quarters, then wind" in l for l in st["log"]) and len(list((work / "voice").glob("room_wind_*.flac"))) == 1
    y, sr = sf.read(next((work / "voice").glob("room_wind_*.flac")), dtype="float32"); assert y.shape[1] == 2 and sr == 48000 and 0.005 < float((y ** 2).mean()) ** 0.5 < 0.2
    for bad in ("    room: wind\n", "  room: quarters\n"):
        with pytest.raises(mv.jobs.Wrong, match="room: one of"): spec.parse(text.replace(bad, bad.replace("wind", "gale").replace("quarters", "gale")), "x")
    cards = shoot.lettering({**sp, "title_at": None}, 60.0)                                     # the names one at a time, then the title, then the credits at the end
    assert [(c[0], c[3]) for c in cards[:3]] == [("SAPPHIRE", 1.5), ("A FISH", 5.5), ("E M P T Y   U N I V E R S E", 8.8)] and cards[0][4] < cards[1][3] and cards[-1][3] > 50
    for shade, ink in (("white", "fontcolor=0x14181c"), ("black", "fontcolor=white")):        # letters take the colour that reads on the picture under them: white names over a blizzard were hardly there
        f = work / f"{shade}.mp4"; subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color={shade}:s=1920x1088:d=60:r=1", str(f)], check=True)
        assert all(ink in w for w in shoot.titles({**sp, "title_at": None}, 60.0, film=f)) and shoot.bright(f, 30, 0.5, 50) == (1.0 if shade == "white" else 0.0)
    p = json.loads((mv.lib.video_dir(name) / "made_plan.json").read_text()); by = {t["shot"]: t for t in p["takes"]}
    assert by["controls"].get("fade") is True and not any(t.get("fade") for t in p["takes"] if t["shot"] != "controls")
    assert check.dissolves(p) == [(by["controls"]["start"] - 1.5, by["controls"]["start"])]      # the judge is not shown two pictures at once
    assert abs(mv.lib.seconds(mv.lib.final(name)) - p["end"]) < 0.1                                # nothing moved in time for it
    again = plan.build(spec.parse(text.replace("    edit: controls\n", "    edit: controls\n    fade: yes\n"), "x") | {"scenes": facts["scenes"]}, json.loads((work / facts["file"]).with_suffix(".words.json").read_text()), facts["secs"], mv.jobs.shoot.maker())
    assert not next(t for t in again["takes"] if t["shot"] == "controls")["into"]                 # a take never flows into a shot that fades in
    rows = episode.dump(episode.read([{"scene": "A", "room": "cave", "pause": 3}], {}, [])); assert rows == [{"scene": "A", "pause": 3.0, "room": "cave"}]


# -- a voice engine of the videos' own, and the card left to them ---------------------------------------------------

def engines(mv, monkeypatch, own="house"):
    """A Sapphire with two voice engines and ears, as the voice stage sees her: what she is asked is kept in `asked`."""
    import config
    from core.tts.providers import tts_registry
    from core.stt.providers import stt_registry
    from plugins.videomaker.engine import voice
    made = lambda n, **kw: type(n, (), {"stage_cues": False, "is_available": lambda s: True, "list_voices": lambda s: [], **kw})
    House, Other, Null, Ears, NoEars = made("HouseTTSProvider"), made("OtherTTSProvider"), made("NullTTSProvider"), made("Ears"), made("NullWhisperClient")
    classes = {"house": House, "other": Other, "cloud": House}
    monkeypatch.setattr(tts_registry, "get_all", lambda: [{"key": "house", "display_name": "House", "is_local": True}, {"key": "other", "display_name": "Other", "is_local": True},
                                                          {"key": "cloud", "display_name": "Cloud", "is_local": False}, {"key": "none", "display_name": "None", "is_local": True}])
    monkeypatch.setattr(tts_registry, "get_entry", lambda k: {"class": classes[k]} if k in classes else None)
    monkeypatch.setattr(tts_registry, "create", lambda k, **kw: classes[k]())
    monkeypatch.setattr(stt_registry, "get_all", lambda: [{"key": "ears", "display_name": "Ears", "is_local": True}])
    monkeypatch.setattr(config, "TTS_PROVIDER", own, raising=False); monkeypatch.setattr(config, "STT_PROVIDER", "ears", raising=False)
    asked = []

    class System:
        tts = type("Client", (), {"_provider": classes[own]()})(); whisper_client = Ears()
        def hold_voice(self, key, on=True): asked.append(("hold" if on else "let go", key))
        def switch_tts_provider(self, k): asked.append(("voice", k)); self.tts = type("Client", (), {"_provider": (Null if k == "none" else classes[k])()})()
        def switch_stt_provider(self, k): asked.append(("hearing", k)); self.whisper_client = (NoEars if k == "none" else Ears)()
    s = System(); monkeypatch.setattr(voice, "_system", lambda: s); monkeypatch.setattr(voice, "_quiet", lambda p: ("ours", p)); monkeypatch.setattr(voice, "_own", {})
    for k, v in (("held", set()), ("rested", set()), ("timer", None)): monkeypatch.setattr(voice._sh, k, v)
    return voice, s, asked


def test_an_engine_picked_for_videos_is_held_for_its_lines_and_let_go_and_hers_is_not_touched(mv, monkeypatch):
    voice, s, asked = engines(mv, monkeypatch)
    assert voice.client(False) == (s.tts, s.tts._provider) and not asked                 # none picked: Sapphire's own, as ever
    mv.conf["voice_engine"] = "gone"; assert voice.engine() == "" and voice.client(False)[0] is s.tts      # its plugin was turned off: hers again
    mv.conf["voice_engine"] = "other"; tts, p = voice.client(False)
    assert tts == ("ours", p) and type(p).__name__ == "OtherTTSProvider" and not asked   # a client of ours; nothing starts until a line is asked of it
    assert voice.client(False)[1] is p                                                   # the same one each time
    voice.awake(p); voice.awake(p)
    assert asked == [("hold", "other")] and voice._sh.timer is not None                  # held once, and a clock runs for the day nobody lets it go
    voice.release(); assert asked == [("hold", "other"), ("let go", "other")] and voice._sh.timer is None and not voice._sh.held
    mv.conf["voice_engine"] = "house"; assert voice.client(False)[0] is s.tts             # the one she speaks with was picked: hers is used, nothing is held
    st = mv.setup.check()["voice"]
    assert st["engine"] == "house" and st["own"] == "House" and [e["key"] for e in st["engines"]] == ["house", "other", "cloud", "comfy:higgs"] and st["free"] is False
    monkeypatch.delattr(type(s), "hold_voice"); mv.conf["voice_engine"] = "other"         # a Sapphire from before the hold: said, not a voice that never comes
    with pytest.raises(mv.lib.Wrong, match="needs an update"): voice.awake(voice.client(False)[1])


def test_free_the_card_rests_her_voice_and_hearing_and_brings_back_what_the_settings_say(mv, monkeypatch):
    from core import provider_switch
    voice, s, asked = engines(mv, monkeypatch); said = []; back = []
    monkeypatch.setattr(provider_switch, "start", lambda items, **kw: back.append((items, kw)))
    monkeypatch.setattr(mv.comfy, "let_go", lambda *a, **k: back.append("ComfyUI lets go"))
    voice.rest(said.append); assert not asked and not said                               # not asked for: nothing is touched
    mv.conf["free_card"] = True
    voice.rest(said.append, voice=False); assert asked == [("hearing", "none")]          # an episode: her voice has the talk to speak first
    voice.rest(said.append); voice.rest(said.append)
    assert asked == [("hearing", "none"), ("voice", "none")] and voice._sh.rested == {"hearing", "voice"} and "unloaded while videos are made" in said[0]
    tts, p = voice.client(False); assert tts == ("ours", p) and type(p).__name__ == "HouseTTSProvider"      # a line spoken now goes through a client of ours, her engine held for it
    voice.rouse(said.append)
    assert back == ["ComfyUI lets go", ([("STT_PROVIDER", "ears"), ("TTS_PROVIDER", "house")], {"persist": False, "keep": True})] and not voice._sh.rested      # the card first (a film leaves its models there), then as the settings say, and nothing saved
    voice.rouse(said.append); assert len(back) == 2


def test_a_voice_in_the_cloud_or_one_being_changed_is_left_alone(mv, monkeypatch):
    from core import provider_switch
    voice, s, asked = engines(mv, monkeypatch, own="cloud"); mv.conf["free_card"] = True
    monkeypatch.setattr(provider_switch, "busy", lambda key: {"value": "x"} if key == "STT_PROVIDER" else None)
    voice.rest(lambda m: None); assert not asked and not voice._sh.rested                 # it holds nothing on this card; and her hearing is being switched in Settings this minute


def test_a_client_of_ours_opens_no_speaker():
    from core.tts.tts_client import TTSClient
    from plugins.videomaker.engine import voice
    assert "_init_output_device" in vars(TTSClient)                                      # what ours leaves out: renamed in core, ours would open and test the speakers again
    c = voice._quiet(type("FakeTTSProvider", (), {})())
    assert isinstance(c, TTSClient) and c.audio_available is False and c.output_device is None


# -- Higgs inside ComfyUI: an episode spoken with nothing of Sapphire's --------------------------------------------

def comfy_higgs(mv, monkeypatch, have=True):
    """A ComfyUI with (or without) the Higgs node pack, as it describes its two nodes; no clip but the ones a test adds."""
    from plugins.videomaker.engine import comfyvoice, voice
    spec = {"HiggsV3LoadModel": {"input": {"required": {"model": [["Higgs (auto-download)", "mine"], {"default": "Higgs (auto-download)"}], "dtype": [["auto", "bf16"], {"default": "auto"}],
                                                        "download_if_missing": ["BOOLEAN", {"default": True}]}}},
            "HiggsV3VoiceClone": {"input": {"required": {"higgs_model": ["HIGGSV3TTS_MODEL"], "text": ["STRING", {"default": "Hello"}], "reference_audio": ["AUDIO", {}], "reference_text": ["STRING", {"default": ""}],
                                                         "max_new_tokens": ["INT", {"default": 2048}], "temperature": ["FLOAT", {"default": 1.0}], "seed": ["INT", {"default": 0}], "a_newer_input": [["x", "y"]]}}}}
    monkeypatch.setattr(type(mv.c), "info", lambda self: spec if have else {"SaveAudio": {}})
    monkeypatch.setattr(comfyvoice, "_info", [0.0, None]); monkeypatch.setattr(comfyvoice, "PROJECT_ROOT", mv.tmp / "nowhere")
    monkeypatch.setattr(voice, "_own", {}); monkeypatch.setattr(voice, "_status", [0.0, None]); monkeypatch.setattr(voice, "_system", lambda: None)
    for k, v in (("held", set()), ("rested", set()), ("timer", None)): monkeypatch.setattr(voice._sh, k, v)
    mv.conf["voice_engine"] = comfyvoice.KEY
    return comfyvoice, voice


def tone(secs=2):
    return subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"sine=frequency=200:duration={secs}", "-f", "wav", "-"], capture_output=True, check=True).stdout


def test_higgs_in_comfyui_is_said_to_be_missing_until_its_nodes_are_there(mv, monkeypatch):
    cv, voice = comfy_higgs(mv, monkeypatch, have=False)
    assert voice.engine() == cv.KEY and any(e["key"] == cv.KEY for e in mv.setup.check()["voice"]["engines"])
    st = voice.status(); assert "Higgs v3 TTS" in st["why"] and "Manager" in st["why"] and st["engine"] == cv.TITLE and st["picked"]
    assert "Higgs v3 TTS" in mv.setup.check()["voice"]["comfy"]["why"]
    name = mv.jobs.create("Empty Universe", EPISODE); st = run(mv, name, "song")
    assert st["status"] == "failed" and "Higgs v3 TTS" in st["error"] and not mv.c.runs      # said in words, and nothing was sent


def test_higgs_in_comfyui_speaks_an_episode_from_clips_with_the_packs_own_values(mv, monkeypatch):
    cv, voice = comfy_higgs(mv, monkeypatch)
    with pytest.raises(mv.lib.Wrong, match="exact words"): cv.put("him", tone(), "")
    with pytest.raises(mv.lib.Wrong, match="could not be read as sound"): cv.put("him", b"not sound at all", "Hello there.")
    assert cv.put("Him", tone(), "Hello  there.") == "him" and cv.put("sapphire", tone(), "Good morning.") == "sapphire"
    got = mv.setup.check()["voice"]["comfy"]
    assert got["why"] == "" and got["download"] is False and [(v["name"], v["mine"], v["words"]) for v in got["voices"]] == [("him", True, True), ("sapphire", True, True)]
    assert [v["voice_id"] for v in voice.status()["voices"]] == ["him", "sapphire"] and voice.status()["acts"] and not voice.status()["why"]
    name = mv.jobs.create("Empty Universe", EPISODE); st = run(mv, name, "song"); assert st["status"] == "done", st.get("error")
    said = [g for g in mv.c.runs if any(n["class_type"] == "HiggsV3VoiceClone" for n in g.values())]; assert len(said) == 5      # a line, a run
    g = said[1]; clone = g["v"]["inputs"]; load = g["m"]["inputs"]
    assert "<|emotion:amusement|>" in clone["text"] and "*" not in clone["text"] and "[" not in clone["text"] and "Fishy" in clone["text"]      # *amused* became Higgs's own token, after a word
    assert clone["reference_text"] == "Good morning." and clone["higgs_model"] == ["m", 0] and clone["reference_audio"] == ["a", 0] and clone["temperature"] == 0.8
    assert clone["max_new_tokens"] == 2048 and clone["a_newer_input"] == "x"                 # the pack's own values, one it added since included
    assert load == {"download_if_missing": False, "model": "Higgs (auto-download)", "dtype": "auto"}      # nothing is downloaded that nobody agreed to
    assert g["a"]["class_type"] == "LoadAudio" and g["a"]["inputs"]["audio"].startswith("mvm_voice_") and g["s"]["class_type"] == "SaveAudio"
    assert not voice._sh.held                                                                 # no engine of Sapphire's was started for it
    mv.conf["comfy_higgs_download"] = True; cv.speak("Hi there.", "him"); assert mv.c.runs[-1]["m"]["inputs"]["download_if_missing"] is True
    with pytest.raises(mv.lib.Wrong, match="no voice clip named 'nobody'"): cv.speak("Hi.", "nobody")

    def no_model(self, graph, timeout, queued=None): raise RuntimeError("Missing model.safetensors. Put it in /x or /y, or enable download_if_missing.")
    monkeypatch.setattr(type(mv.c), "run", no_model)
    with pytest.raises(mv.lib.Wrong, match="The Higgs model may be downloaded"): cv.speak("Hi there.", "him")
    cv.drop("him"); assert "him" not in cv.clips()
    import numpy as np, soundfile as sf
    quiet = subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=200:duration=2", "-af", "volume=0.1", "-f", "wav", "-"], capture_output=True, check=True).stdout
    cv.put("mouse", quiet, "Hello there."); line = tone(1)
    loud = lambda b: float(np.sqrt((sf.read(io.BytesIO(b), dtype="float32", always_2d=True)[0] ** 2).mean()))
    assert loud(cv.level(line, cv.clips()["mouse"][0])) > 2.5 * loud(line)                        # a quiet clip's lines are raised, by what its clip lacks
    assert 0.8 < loud(cv.level(line, cv.clips()["sapphire"][0])) / loud(line) < 1.25             # a clip near the mark hardly moves


def test_the_higgs_model_is_fetched_from_here_only_when_agreed_and_comfyui_is_on_this_computer(mv, monkeypatch):
    cv, voice = comfy_higgs(mv, monkeypatch)
    c = mv.setup.check(); m = c["voice"]["comfy"]["model"]
    assert m["local"] is False and m["have"] is False and not c["higgs"]["can_download"] and "bosonai/higgs-tts-3-4b/resolve/main/model.safetensors" in m["url"]      # ComfyUI did not say where it lives
    home = mv.tmp / "ComfyUI"; (home / "custom_nodes").mkdir(parents=True); (home / "models").mkdir(); mv.c.paths = {"custom_nodes": [str(home / "custom_nodes")], "checkpoints": [str(mv.tmp / "elsewhere")]}
    place = home / "models" / "higgsv3tts" / "higgs-audio-v3-tts-4b"
    c = mv.setup.check(); assert c["voice"]["comfy"]["model"]["to"] == str(place) and not c["higgs"]["can_download"] and "Tick the box" in c["higgs"]["words"]      # found, and nobody agreed yet
    assert not any(t["what"] == "higgs" for t in c["todo"])
    mv.conf["comfy_higgs_download"] = True
    c = mv.setup.check(); assert c["higgs"]["can_download"] and [t["gb"] for t in c["todo"] if t["what"] == "higgs"] == [9.3]      # Get everything takes it along
    got = []
    monkeypatch.setattr(mv.setup, "_fetch", lambda f, tell: (got.append(f), (Path(f["to"]) / f["name"]).write_bytes(b"x")))
    mv.setup._one("higgs", mv.setup._ready("higgs")); assert got[0]["to"] == str(place) and (place / "model.safetensors").is_file()      # the pack's own folder, made for it
    c = mv.setup.check(); assert c["higgs"]["ok"] and c["voice"]["comfy"]["model"]["have"] and not c["higgs"]["can_download"]
    mv.conf["voice_engine"] = ""; c = mv.setup.check(); assert c["higgs"]["ok"] and not any(t["what"] == "higgs" for t in c["todo"])      # another voice: nothing of Higgs is asked for


def test_a_pack_that_did_not_load_is_told_apart_and_the_command_is_for_this_comfyui(mv, monkeypatch):
    cv, voice = comfy_higgs(mv, monkeypatch, have=False)
    c = mv.setup.check()["voice"]["comfy"]
    assert "does not have" in c["why"] and "Manager" in c["why"] and "transformers 5.3 to 5.5" in c["why"] and c["fix"][1] == 'python -m pip install "transformers==5.5.0"'
    logs = type("R", (), {"status_code": 200})()
    monkeypatch.setattr(type(mv.c), "_call", lambda self, how, path, **kw: logs, raising=False)
    monkeypatch.setattr(type(mv.c), "_json", lambda self, r: "x\nCannot import /c/custom_nodes/Higgs_v3-TTS-ComfyUI module for custom nodes: cannot import name 'HiggsAudioV2TokenizerConfig'\n", raising=False)
    monkeypatch.setattr(type(mv.c), "stats", lambda self: {"system": {"os": "nt", "embedded_python": True}, "devices": [{"vram_total": 32 * 2 ** 30}]})
    monkeypatch.setattr(cv, "_info", [0.0, None, False])
    c = mv.setup.check()["voice"]["comfy"]
    assert "did not load" in c["why"] and "Manager" not in c["why"] and c["fix"][1] == 'python_embeded\\python.exe -m pip install "transformers==5.5.0"' and "ComfyUI_windows_portable" in c["fix"][0]
    cv2, _ = comfy_higgs(mv, monkeypatch); assert mv.setup.check()["voice"]["comfy"]["fix"] is None      # the nodes are there: nothing to fix


def test_a_first_voice_clip_is_made_by_sapphires_own_voice(mv, monkeypatch):
    cv, voice = comfy_higgs(mv, monkeypatch)
    assert voice.own_voices() == {"engine": "", "voices": []} and mv.setup.check()["voice"]["comfy"]["own"]["voices"] == []
    with pytest.raises(mv.lib.Wrong, match="no voice turned on"): voice.starter("", "amy")
    asked = []

    class PiperTTSProvider:
        def list_voices(self): return [{"voice_id": "amy", "name": "Amy"}, {"voice_id": "joe", "name": "Joe"}]

    class Tts:
        _provider = PiperTTSProvider()
        def render(self, text, chat_settings=None, voice=None, speed=None, pitch=None): asked.append((text, voice, speed)); return tone(), "audio/wav"
    monkeypatch.setattr(voice, "_system", lambda: type("S", (), {"tts": Tts()})()); monkeypatch.setattr(voice, "_ownv", [0.0, None, []])
    assert voice.own_voices() == {"engine": "Piper", "voices": [{"voice_id": "amy", "name": "Amy"}, {"voice_id": "joe", "name": "Joe"}]}
    with pytest.raises(mv.lib.Wrong, match="no voice 'nobody'"): voice.starter("", "nobody")
    assert voice.starter("", "amy") == "amy" and voice.starter("The Captain", "joe") == "the_captain" and asked[0] == (voice.STARTER, "amy", 1.0)
    clips = cv.clips(); assert clips["amy"][1] == " ".join(voice.STARTER.split()) and clips["the_captain"][0].is_file()      # the clip and its exact words: a voice Higgs can copy
    assert [v["voice_id"] for v in voice.status()["voices"]] == ["amy", "the_captain"]
    with pytest.raises(mv.lib.Wrong, match="A voice named amy is here already"): voice.starter("", "amy")      # a clip is never laid over another: lines it spoke would stay in the old voice
    long = cv.put("Recording 2026-12-19 at 14.32.11 my voice sample", tone(), "one two three")
    assert len(long) <= 40 and long in cv.clips()                                                             # a name as long as the list shows: saved and then never listed, before


def test_the_test_episode_is_made_in_two_of_the_voices_the_engine_has(mv, monkeypatch, tmp_path):
    from plugins.videomaker.engine import spec, voice
    said = {"voices": [{"voice_id": "af_heart", "name": "Heart"}, {"voice_id": "af_bella", "name": "Bella"}, {"voice_id": "bm_george", "name": "George"}], "why": ""}
    monkeypatch.setattr(voice, "status", lambda: said); monkeypatch.setattr(voice, "engine", lambda: "")
    asked = []; monkeypatch.setattr(mv.setup, "missing_words", lambda upto="video", name=None, talk=False: asked.append(talk) or "")
    name = mv.jobs.test_episode(); sp = spec.load(name); assert asked == [True]                # asked as an episode: the song model is not among what it needs
    assert name == "test_episode" and sp["kind"] == "episode" and [j["video"] for j in mv.jobs._queue()] == [name]
    assert (sp["cast"]["mara"]["voice"], sp["cast"]["tom"]["voice"]) == ("af_heart", "bm_george") and sp["cast"]["tom"]["seen"]      # a man's voice for him where the names tell one
    assert len(sp["shots"]) == 13 and {s["still"] or s["name"] for s in sp["shots"]} == {"point", "mara", "tom", "boat", "shout", "lit", "lamp", "beam"}      # eight pictures, thirteen shots:
    assert {s["name"]: s["edit"] for s in sp["shots"] if s["edit"]} == {"shout": "mara", "lit": "tom"}      # the quick scene has faces of its own, each the calm one changed (a shot that starts calm and then shouts reads as a reset)
    assert [r.get("tempo") for r in sp["script"] if "scene" in r] == ["slow", "quick", None, None] and not [r for r in sp["script"] if "say" in r and r["pause"] is not None]      # slow, quick, then the episode's own: the tempo times it, no line has a pause
    assert mv.setup._talks(name) and not mv.setup._talks(new(mv))                              # an episode asks for no song model: its music is extra
    piper = [{"voice_id": f"en_US-{n}-medium", "name": n} for n in ("hfc_female", "kristin", "hfc_male")]
    assert mv.jobs._two(piper) == ("en_US-hfc_female-medium", "en_US-hfc_male-medium") and mv.jobs._two(piper[:2]) == ("en_US-hfc_female-medium", "en_US-kristin-medium")
    clips = [{"voice_id": n, "name": n} for n in ("him", "leader", "sapph")]                    # voices that are clips carry no word of whose they are, and the first in the list is a man's:
    assert mv.jobs._two(clips) == ("him", "leader") and mv.jobs._two(clips, {"him": 102.0, "leader": 93.0, "sapph": 195.0}) == ("sapph", "leader")      # by how high each is, she gets the woman's and he the lowest
    assert mv.jobs._two(clips, {"him": 102.0, "leader": 0.0, "sapph": 0.0}) == ("him", "leader") and mv.jobs._two(piper, {"en_US-kristin-medium": 210.0}) == ("en_US-kristin-medium", "en_US-hfc_male-medium")
    import numpy as np, soundfile as sf
    from plugins.videomaker.engine import comfyvoice
    for f0 in (105, 198):                                                                       # a voice-like tone: a fundamental and its overtones, in bursts as words are
        t = np.arange(48000 * 4) / 48000; y = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in range(1, 9)) * (np.sin(2 * np.pi * 2.5 * t) > -0.3) * 0.1
        sf.write(tmp_path / f"tone{f0}.wav", y.astype("float32"), 48000); assert abs(comfyvoice.pitch(tmp_path / f"tone{f0}.wav") - f0) < f0 * 0.04
    sf.write(tmp_path / "hiss.wav", (np.random.default_rng(1).standard_normal(48000 * 2) * 0.05).astype("float32"), 48000)
    assert comfyvoice.pitch(tmp_path / "hiss.wav") == 0.0 and comfyvoice.pitch(tmp_path / "none.wav") == 0.0      # no voice in it, or no file: not told, and such a clip is not chosen by ear
    said["voices"] = []; other = mv.jobs.test_episode()                                        # an engine that lists no voices: both speak in the one it has
    assert other == "test_episode_2" and spec.load(other)["cast"]["mara"]["voice"] is None
    said["why"] = "Sapphire has no voice turned on."
    with pytest.raises(mv.lib.Wrong, match="no voice turned on"): mv.jobs.test_episode()
    said["why"] = ""; monkeypatch.setattr(voice, "engine", lambda: "comfy:higgs")
    with pytest.raises(mv.lib.Wrong, match="it has no voice yet"): mv.jobs.test_episode()


def test_comfyui_desktop_on_its_own_port_is_found_and_taken_with_one_press(mv, monkeypatch):
    """ComfyUI Desktop listens on 8000 and Sapphire's first address is 8188: the page then said nothing answers."""
    import sys
    up = [mv.setup.DESKTOP]

    class Desk:
        def __init__(self, url): self.url = url
        def stats(self):
            if self.url not in up: raise RuntimeError("nothing answers")
            return {"system": {}}
    monkeypatch.setattr(mv.comfy.cf(), "Comfy", Desk)
    monkeypatch.setattr(mv.setup, "desktop", mv.desktop)
    assert mv.desktop("http://127.0.0.1:8188") == mv.setup.DESKTOP and mv.desktop("http://localhost:8000") == "" and mv.desktop("http://192.168.1.5:8188") == ""
    assert "found" not in mv.setup.check()["comfy"]                                           # ComfyUI answers where Sapphire looks: nobody is asked
    monkeypatch.setattr(mv.c, "stats", lambda: (_ for _ in ()).throw(RuntimeError("down")))
    c = mv.setup.check()["comfy"]
    assert c["ok"] is False and c["found"] == mv.setup.DESKTOP and "ComfyUI answers at http://127.0.0.1:8000" in c["words"]
    saved = {}
    monkeypatch.setitem(sys.modules, "core.routes.plugins", type("M", (), {"patch_plugin_settings": staticmethod(lambda name, patch: saved.update({name: patch}))}))      # the app's own save, stood in for
    assert mv.setup.use_desktop() == {"url": mv.setup.DESKTOP} and saved == {"comfyui": {"comfy_url": mv.setup.DESKTOP}}
    up.clear(); saved.clear()
    with pytest.raises(mv.lib.Wrong, match="does not answer there any more"): mv.setup.use_desktop()
    assert saved == {} and mv.setup.check()["comfy"]["found"] == ""


# -- the lettering, fetched and never shipped ------------------------------------------------------------------------

def test_the_lettering_is_fetched_checked_and_used_and_the_computers_own_serves_until_then(mv, monkeypatch):
    import hashlib
    from core import net
    from plugins.videomaker.engine import thumb
    monkeypatch.setattr(thumb, "lacking", mv.lacking)
    assert thumb.lacking() == list(thumb.FETCHED) and thumb.table()["lacking"] == 6 and not mv.setup.check()["letters"]["ok"]
    assert [t["what"] for t in mv.setup.check()["todo"]][0] == "letters" and set(thumb.FETCHED) == set(thumb.CHOICES["font"]) == set(thumb.FACES)
    was = thumb.face("heavy"); assert was is None or "videomaker" not in str(was)              # this computer's own, or none
    real = {path: b"font " + kind.encode() for kind, (path, _) in thumb.FETCHED.items()}
    monkeypatch.setattr(thumb, "FETCHED", {kind: (path, hashlib.sha256(real[path]).hexdigest()) for kind, (path, _) in thumb.FETCHED.items()})
    asked = []

    def get(url, **kw):
        asked.append(url); path = url.split("/ofl/")[1]; first = url.startswith("https://raw.githubusercontent.com/")
        bad = (path.startswith("anton") and first) or path.startswith("bangers")              # one address hands over something else; one file is wrong at both
        return type("R", (), {"status_code": 404 if path.startswith("lato") and first else 200, "content": b"<html>" if bad else real[path]})()
    monkeypatch.setattr(net, "get", get)
    with pytest.raises(mv.lib.Wrong, match=r"Bangers-Regular.ttf \(not the file it should be\)"): thumb.fetch()
    assert thumb.lacking() == ["comic"] and all(thumb.COMMIT in u for u in asked) and thumb.fetched("narrow").read_bytes() == real["anton/Anton-Regular.ttf"]      # the second address served two of them
    assert thumb.face("heavy") == str(thumb.fetched("heavy")) and thumb.fetched("heavy").parent == mv.lib.MODELS / "fonts"      # used from now on, and kept where backups do not go
    monkeypatch.setattr(net, "get", lambda url, **kw: type("R", (), {"status_code": 200, "content": real[url.split("/ofl/")[1]]})())
    mv.setup._one("letters", mv.setup._ready("letters")); assert not thumb.lacking() and mv.setup.check()["letters"]["ok"]      # Get everything's step brings the rest
    thumb.face.cache_clear()


# -- the old Music Video plugin's videos, copied in ---------------------------------------------------------------

def old_plugin(mv, names=("beach",), status="done"):
    """What the Music Video plugin left: a video with a take cut in two and a take in two pieces, a set, a picture."""
    from plugins.videomaker import takeover
    old, work = takeover.old(), takeover.old_models() / "work"
    plan = {"takes": [{"name": "open", "shot": "open", "stretches": [{"name": "open"}]},
                      {"name": "verse_a", "shot": "verse", "stretches": [{"name": "verse_a_1"}, {"name": "verse_a_2"}]}, {"name": "verse_b", "shot": "verse", "stretches": [{"name": "verse_b"}]}],
            "over": [{"name": "amp"}]}
    for n in names:
        v, w = old / n, work / n; (w / "shots").mkdir(parents=True); (w / "stills").mkdir(); v.mkdir(parents=True)
        (v / "video.yaml").write_text(FILE, encoding="utf-8"); (v / f"{n}.mp4").write_bytes(b"film " * 50); (v / "made_plan.json").write_text(json.dumps(plan))
        (v / "state.json").write_text(json.dumps({"status": status, "rev": "abc", "made": 1.0, "judged": {"verse_a": 3, "open": 1}, "notes": {"verse": {"judge": {"ok": False, "take": "verse_b"}}}}))
        (w / "plan.json").write_text(json.dumps(plan)); (w / "stills" / "verse.png").write_bytes(b"still")
        for f in ("open.mp4", "verse_a_1.raw.mp4", "verse_a_2.mp4", "verse_b.mp4", "_over_amp.mp4"): (w / "shots" / f).write_bytes(f.encode())
        (w / "shots" / "verse_a_1.json").write_text(json.dumps({"name": "verse_a_1", "raw": "verse_a_1.raw.mp4", "tail": ["verse_a_1.tail0.png"]}))
    (old / "_sets" / "night").mkdir(parents=True); (old / "_sets" / "night" / "set.yaml").write_text("title: Night\n")
    (old / "_pictures").mkdir(); (old / "_pictures" / "her.png").write_bytes(png((10, 20, 30), (80, 160))); (old / "_pictures" / "him.png").write_bytes(png((1, 2, 3), (80, 160)))
    (old / "_guide.md").write_text("my guide"); (old / "_queue.json").write_text("[]")
    return old, work


def test_the_old_plugins_videos_are_copied_in_renamed_to_our_names_and_the_old_ones_untouched(mv, monkeypatch):
    import os
    from plugins.videomaker import takeover
    from plugins.videomaker.engine import spec
    assert takeover.there() is None and mv.setup.check()["old"] is None                       # no old plugin: the page shows nothing of it
    old, work = old_plugin(mv, ("beach", "taken"), status="running"); mine = new(mv)          # "test_song" is ours; "taken" is made ours below
    mv.jobs.create("Taken", FILE)
    before = {p: p.read_bytes() for p in list(old.rglob("*")) + list(work.rglob("*")) if p.is_file()}
    got = mv.setup.check()["old"]; assert (got["videos"], got["new"], got["sets"], got["running"]) == (2, 1, 1, False)
    patched = []
    monkeypatch.setattr(takeover, "_settings", lambda: patched.append(1) or ["judge"])
    monkeypatch.setattr(takeover.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda self: target(*args)})())      # the copy, run here
    assert takeover.start() == {"videos": 1, "sets": 1, "gb": 0.0} and takeover._st["error"] == "", takeover._st
    assert "1 video and 1 set copied" in takeover._st["result"] and "came in under a new one" in takeover._st["result"] and patched
    assert {p: p.read_bytes() for p in before} == before and sorted(mv.jobs.names()) == ["beach", "taken", mine]      # nothing of the old plugin changed
    v, w = mv.lib.video_dir("beach"), mv.lib.work_dir("beach")
    assert os.stat(v / "beach.mp4").st_ino != os.stat(old / "beach" / "beach.mp4").st_ino and (v / "beach.mp4").read_bytes() == b"film " * 50      # a copy of its own, never a link
    p = json.loads((w / "plan.json").read_text())
    assert [(t["name"], [x["name"] for x in t["stretches"]]) for t in p["takes"]] == [("open", ["open"]), ("verse-a", ["verse-a-1", "verse-a-2"]), ("verse-b", ["verse-b"])]
    assert sorted(f.name for f in (w / "shots").iterdir()) == ["_over_amp.mp4", "open.mp4", "verse-a-1.json", "verse-a-1.raw.mp4", "verse-a-2.mp4", "verse-b.mp4"]
    assert json.loads((w / "shots" / "verse-a-1.json").read_text()) == {"name": "verse-a-1", "raw": "verse-a-1.raw.mp4", "tail": ["verse-a-1.tail0.png"]}
    assert [t["name"] for t in json.loads((v / "made_plan.json").read_text())["takes"]] == ["open", "verse-a", "verse-b"]
    st = mv.jobs.state("beach")
    assert st["status"] == "stopped" and st["judged"] == {"verse-a": 3, "open": 1} and st["notes"]["verse"]["judge"]["take"] == "verse-b"      # not taken for a job of ours broken off
    assert mv.lib.final("beach") and (w / "stills" / "verse.png").read_bytes() == b"still"
    assert mv.lib.picture("him") and mv.lib.picture("her_2") and spec.raw((v / "video.yaml").read_text(encoding="utf-8"))["cast"]["her"]["ref"] == "her_2"      # our "her" is another picture: theirs came under a new name
    assert (mv.lib.sets_dir() / "night" / "set.yaml").is_file() and (mv.lib.DATA / "_guide.md").read_text() == "my guide"
    assert not [x for x in mv.lib.DATA.iterdir() if x.name.startswith(takeover.COMING)] and not (mv.lib.video_dir("taken") / "taken.mp4").exists()      # ours of that name was left alone
    got = mv.setup.check()["old"]; assert (got["new"], got["sets"]) == (0, 0) and got["result"]
    with pytest.raises(mv.lib.Wrong, match="here already"): takeover.start()
    mv.jobs.resume(); assert not mv.jobs._queue()                                              # and the plugin's start makes nothing of it


def test_a_copy_that_has_no_room_or_is_stopped_leaves_nothing_half_here(mv, monkeypatch):
    from plugins.videomaker import takeover
    old, work = old_plugin(mv, ("beach", "dune")); room = shutil.disk_usage
    monkeypatch.setattr(takeover.shutil, "disk_usage", lambda p: type("U", (), {"free": 2 ** 30})())
    with pytest.raises(mv.lib.Wrong, match="this disk has 1.0 GB free"): takeover.start()
    assert not takeover._st["running"] and mv.jobs.names() == []
    monkeypatch.setattr(takeover.shutil, "disk_usage", room)
    (old / "_queue.json").write_text('[{"video": "beach"}]'); monkeypatch.setattr(takeover, "_busy", lambda: True)
    with pytest.raises(mv.lib.Wrong, match="making a video"): takeover.start()
    monkeypatch.setattr(takeover, "_busy", lambda: False); monkeypatch.setattr(takeover, "_settings", lambda: [])
    monkeypatch.setattr(takeover.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda self: target(*args)})())
    real = takeover._copy

    def copy(src, dst):
        if Path(src).name == "dune" and Path(src).parent.name != "work": takeover._st["stop"] = True      # a Stop as the second video's own folder begins
        real(src, dst)
    monkeypatch.setattr(takeover, "_copy", copy)
    takeover.start()
    assert "Stopped after 1 of 2" in takeover._st["result"] and mv.jobs.names() == ["beach"]
    assert not [x for d in (mv.lib.DATA, mv.lib.MODELS / "work") for x in d.iterdir() if x.name.startswith(takeover.COMING)]
    assert mv.lib.work_dir("dune").is_dir() and takeover.there()["new"] == 1                   # its working files came whole; the video itself did not, so it is not listed
    monkeypatch.setattr(takeover, "_copy", real); takeover.start()                            # Copy again goes on with the rest, and keeps the working files that came
    assert mv.jobs.names() == ["beach", "dune"] and mv.jobs.state("dune")["judged"] == {"verse-a": 3, "open": 1}
    assert sorted(f.name for f in (mv.lib.work_dir("dune") / "shots").iterdir())[2] == "verse-a-1.json"
    with pytest.raises(mv.lib.Wrong, match="here already"): takeover.start()


def test_a_video_that_came_from_the_old_plugin_is_not_filmed_again(mv, monkeypatch):
    """The old plugin kept each filmed piece by other marks than this one: without the mark the copy leaves on them,
    the first Make of a copied video films every piece again and lays the new film over the finished one."""
    from plugins.videomaker import takeover
    name = new(mv); run(mv, name); v, w = mv.lib.video_dir(name), mv.lib.work_dir(name)
    old, work = takeover.old() / name, takeover.old_models() / "work" / name
    shutil.copytree(v, old); shutil.copytree(w, work); mv.jobs.delete(name); assert not v.exists() and not w.exists()
    notes = sorted((work / "shots").glob("*.json")); assert notes
    for f in notes:                                                     # as the old plugin wrote them: a key this plugin never computes
        n = json.loads(f.read_text()); n["key"] = "kept-the-old-way"; f.write_text(json.dumps(n))
    monkeypatch.setattr(takeover, "_settings", lambda: [])
    monkeypatch.setattr(takeover.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda self: target(*args)})())
    takeover.start(); assert takeover._st["error"] == "" and mv.jobs.names() == [name], takeover._st
    assert all(json.loads(f.read_text()).get("adopt") for f in (w / "shots").glob("*.json") if "raw" in json.loads(f.read_text()))
    film = (v / f"{name}.mp4").read_bytes(); runs = len(mv.c.runs)
    st = run(mv, name)
    assert st["status"] == "done" and len(mv.c.runs) == runs, mv.c.runs[runs:]      # no song, still or take made again: only the stitch
    assert not any(json.loads(f.read_text()).get("adopt") for f in (w / "shots").glob("*.json"))      # taken once: from here on they are kept as any other
    assert all(json.loads(f.read_text())["key"] != "kept-the-old-way" for f in (w / "shots").glob("*.json") if "raw" in json.loads(f.read_text()))
    run(mv, name, shots_again=["verse"]); assert len(mv.c.runs) == runs + 1        # and a shot asked for again is one take filmed, as ever
    assert all(json.loads(f.read_text())["key"] == "kept-the-old-way" for f in notes) and film      # the old plugin's own notes were never written


def test_a_copy_goes_on_past_a_video_that_will_not_come_and_sets_and_the_guide_come_right(mv, monkeypatch):
    from plugins.videomaker import director, takeover
    from plugins.videomaker.engine import spec
    old, work = old_plugin(mv, ("beach", "dune")); new(mv)                                    # ours has a "her" of its own: theirs comes in as her_2
    (old / "_sets" / "night" / "set.yaml").write_text("title: Night\ncast:\n  her:\n    ref: her\n    look: [a woman]\n")
    (old / "_sets" / "night" / "state.json").write_text(json.dumps({"status": "running", "text": "song 2 of 5"}))      # the old plugin was closed half way through the set
    (old / "_texts.json").write_text(json.dumps({"guide": "sha-of-the-old-built-in"}))
    monkeypatch.setattr(takeover, "_settings", lambda: [])
    monkeypatch.setattr(takeover.threading, "Thread", lambda target, args, **kw: type("T", (), {"start": lambda self: target(*args)})())
    real = takeover._video
    monkeypatch.setattr(takeover, "_video", lambda n, r: (_ for _ in ()).throw(OSError("the path is too long")) if n == "beach" else real(n, r))
    takeover.start()
    assert mv.jobs.names()[:1] == ["dune"] and "beach" not in mv.jobs.names() and takeover._st["error"] == ""
    assert "1 video and 1 set copied" in takeover._st["result"] and "NOT copied: beach (OSError: the path is too long)" in takeover._st["result"]
    assert takeover.there()["new"] == 1                                                        # and Copy again tries it once more
    st = json.loads((mv.lib.sets_dir() / "night" / "state.json").read_text())
    assert st["status"] == "stopped"                                                           # not begun again by itself at the next start
    assert spec.raw((mv.lib.sets_dir() / "night" / "set.yaml").read_text(encoding="utf-8"))["cast"]["her"]["ref"] == "her_2"
    assert director.texts()["guide"]["own"] and director.texts()["guide"]["stale"]             # her guide was written from the old built-in one: the page says ours has changed
    (mv.lib.sets_dir() / "_in_ghost").mkdir(); (mv.lib.sets_dir() / "_in_ghost" / "set.yaml").write_text("title: G\n")
    from plugins.videomaker.engine import sets
    assert sets.names() == ["night"]                                                           # a half-made copy of a set is never listed


def test_the_cue_helpers_are_the_acting_voices_own():
    from core.paths import PROJECT_ROOT
    a, b = PROJECT_ROOT / "user" / "plugins" / "higgs" / "cues.py", PROJECT_ROOT / "user" / "plugins" / "videomaker" / "engine" / "cues.py"
    if not a.is_file(): pytest.skip("the Acting Voice plugin is not in this tree")
    assert a.read_text(encoding="utf-8").split('"""', 2)[2] == b.read_text(encoding="utf-8").split('"""', 2)[2]      # one text in two plugins: a change goes in both


# -- a thing with a picture of its own ----------------------------------------------------------------------------

THING = FILE.replace("places:\n", "places:\n  relic:\n    ref: relic\n    what: a black shard as tall as a house\n", 1)


def test_a_thing_with_a_picture_is_drawn_from_a_card_of_it_wherever_a_frame_names_it(mv, monkeypatch):
    from plugins.videomaker.engine import spec, stills
    assert "relic:" in THING
    with pytest.raises(mv.lib.Wrong, match="no picture named 'relic'"): spec.parse(THING, "x")
    mv.jobs.picture_put("relic", png((10, 10, 10)))
    d = spec.raw(THING); text = spec.dump(d)
    assert spec.raw(text)["places"]["relic"] == {"ref": "relic", "what": "a black shard as tall as a house"} and spec.dump(spec.raw(text)) == text      # the form keeps it as written
    with pytest.raises(mv.lib.Wrong, match="places.relic.what"): spec.parse(THING.replace("    what: a black shard as tall as a house\n", ""), "x")
    name = new(mv, THING.replace("  room: a white room\n", "  room: a white room\n  yard: a walled yard\n").replace('frame: "A white room. No people."', 'frame: "A white room with {relic} in it, seen from {yard}. No people."')
                        .replace('frame: "A medium shot: {her} in {room}."', 'frame: "A medium shot: {her} in {room}, beside {relic}."'))
    sp = spec.parse(mv.jobs.read(name)[0], name); assert sp["pics"]["relic"].name == "relic.png" and sp["places"]["relic"] == "a black shard as tall as a house"
    st = run(mv, name, "stills"); assert st["status"] == "done", st.get("error")
    said = lambda g: next((n["inputs"].get("prompt", "") for n in g.values() if n["class_type"] == "TextEncodeQwenImage21"), "")
    pics = lambda g: sum(n["class_type"] == "LoadImage" for n in g.values())
    card = [g for g in mv.c.runs if "taken out of that picture's plain backdrop" in said(g)]
    assert len(card) == 1 and pics(card[0]) == 1 and "A black shard as tall as a house, the very thing shown in image 1" in said(card[0]) and "this scene, with room around it: a walled yard." in said(card[0])      # itself, once, in the place it is first seen in (not the video's first place)
    alone = [g for g in mv.c.runs if "A white room with a black shard as tall as a house, exactly as it looks in image 1 in it, seen from a walled yard" in said(g)]
    both = [g for g in mv.c.runs if "beside a black shard as tall as a house, exactly as it looks in image 2" in said(g)]
    assert alone and all(pics(g) == 1 for g in alone) and both and all(pics(g) == 2 for g in both)      # with her in the frame her card is image 1 and the thing's card image 2
    assert not any("black shard" in said(g) for g in mv.c.runs if g not in card + alone + both)        # a shot that does not name it is drawn as ever
    assert (mv.lib.work_dir(name) / "stills" / "cast_relic_card-1.png").is_file()
    fname, data, kind = mv.jobs.export(name, whole=True)
    import zipfile
    with zipfile.ZipFile(io.BytesIO(data)) as z: assert "pictures/relic.png" in z.namelist()      # its picture travels with the file, as a person's does
