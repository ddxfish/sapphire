"""[REGRESSION_GUARD] Backup exclude patterns + size estimate (Remembrance Stage 1).

Privacy floor always applies; user fnmatch globs add on top; the estimator sums
uncompressed sizes with a per-folder breakdown, and the preview uses the SAME
exclusion logic as the real tar filter.
"""
from core.backup import _cache_excluded, _is_excluded, _privacy_excluded, backup_manager


def test_cache_floor_models_always_excluded():
    """user/models/ is rebuildable-cache territory by contract (2026-07-18) —
    hardcoded so existing installs get it (settings defaults never reach a
    persisted settings.json)."""
    assert _cache_excluded("models")
    assert _cache_excluded("models/hf/blobs/abc123")
    assert _cache_excluded("models/geonames/cities.npz")
    assert not _cache_excluded("models-custom/x")     # no false prefix match
    assert not _cache_excluded("history/chat.db")
    assert _is_excluded("models/hf/x.onnx", [])       # wired into the shared filter
    assert not _is_excluded("memory/library.db", [])


def test_cache_floor_game_library_always_excluded():
    """Uploaded game files (WADs, ROMs) are re-uploadable; saves ride the chat db."""
    assert _cache_excluded("game-room/library")
    assert _cache_excluded("game-room/library/abc123.wad")
    assert _is_excluded("game-room/library/abc123.wad", [])
    assert not _cache_excluded("game-room/library-notes.txt")
    assert not _cache_excluded("game-room/settings.json")
    assert not _is_excluded("history/sapphire_history.db", [])


def test_privacy_floor_always_excluded():
    assert _privacy_excluded("plugin_state/foo.bad-123")
    assert _privacy_excluded("x.tmp")
    assert _privacy_excluded("a/b.tmp.456")
    assert _privacy_excluded("plugins/discord_mcp_key.json")
    assert _privacy_excluded("mcp_client.json")
    assert _privacy_excluded("sapphire-health.token")
    assert _privacy_excluded("mcp-persona.token")                     # the MCP bridge's bearer token
    # any *.token file, wherever a plugin keeps it (one kept its OAuth token at the top of user/: it was in every backup)
    assert _privacy_excluded("some-plugin-oauth.token") and _privacy_excluded("plugin_state/thing/Session.TOKEN")
    assert not _privacy_excluded("metrics/token_usage.db") and not _privacy_excluded("notes/tokens.md")
    assert not _privacy_excluded("mcp-persona.tools.json")            # its tool list: no secret
    assert _privacy_excluded("browser/sapphire/Default/Cookies")      # the browser plugin's live sessions
    assert not _privacy_excluded("browsers.json")
    assert not _privacy_excluded("history/sapphire_history.db")


def test_is_excluded_user_globs():
    pats = ["rag/*", "*.log"]
    assert _is_excluded("rag/doc.pdf", pats)
    assert _is_excluded("rag/sub/deep.txt", pats)   # * crosses /
    assert _is_excluded("logs/app.log", pats)
    assert not _is_excluded("history/chat.db", pats)
    assert _is_excluded("x.tmp", [])                # privacy floor wins regardless
    # bare folder name excludes its whole subtree (the piper-voices case)
    assert _is_excluded("piper-voices/en_US.onnx", ["piper-voices"])
    assert _is_excluded("piper-voices", ["piper-voices"])
    assert not _is_excluded("piper-voices-extra/x", ["piper-voices"])  # no false prefix match


def test_estimate_size_with_exclusions(tmp_path, monkeypatch):
    user = tmp_path / "user"
    (user / "history").mkdir(parents=True)
    (user / "rag").mkdir(parents=True)
    (user / "history" / "chat.db").write_bytes(b"x" * 1000)
    (user / "rag" / "big.pdf").write_bytes(b"y" * 5000)
    (user / "notes.tmp").write_bytes(b"z" * 999)    # privacy floor

    monkeypatch.setattr(backup_manager, "user_dir", user)

    r = backup_manager.estimate_size(patterns=[])
    assert r["total_bytes"] == 6000
    assert r["excluded_bytes"] == 999
    # breakdown is by top-level entry (du --max-depth=1), sorted desc
    assert {b["name"]: b["bytes"] for b in r["breakdown"]} == {"rag": 5000, "history": 1000}

    r2 = backup_manager.estimate_size(patterns=["rag/*"])
    assert r2["total_bytes"] == 1000
    assert r2["excluded_bytes"] == 999 + 5000
    assert r2["breakdown"][0]["name"] == "history"


def test_rotation_keep_zero_retains_tier(tmp_path, monkeypatch):
    """keep<=0 = pause the tier (retain existing), NEVER purge it. War-campaign fix D."""
    import core.backup as B
    bdir = tmp_path / "backups"
    bdir.mkdir()
    for ts in ("2026-06-20_010101", "2026-06-21_010101", "2026-06-22_010101"):
        (bdir / f"sapphire_{ts}_daily.tar.gz").write_bytes(b"x")
    monkeypatch.setattr(B.backup_manager, "backup_dir", bdir)

    class Cfg:
        BACKUPS_KEEP_DAILY = 0
        BACKUPS_KEEP_WEEKLY = 4
        BACKUPS_KEEP_MONTHLY = 3
        BACKUPS_KEEP_MANUAL = 5
    monkeypatch.setattr(B, "config", Cfg)

    assert B.backup_manager.rotate_backups() == 0
    assert len(list(bdir.glob("sapphire_*_daily.tar.gz"))) == 3   # retained, not purged


def test_create_backup_refuses_empty(tmp_path, monkeypatch):
    """A too-broad exclude (`*`) → 0 files → refuse, never write an empty 'success'
    that rotation would keep while aging out the good ones. War-campaign fix A."""
    import core.backup as B
    user = tmp_path / "user"
    user.mkdir()
    (user / "settings.json").write_text("{}")
    bdir = tmp_path / "backups"
    bdir.mkdir()
    monkeypatch.setattr(B.backup_manager, "user_dir", user)
    monkeypatch.setattr(B.backup_manager, "backup_dir", bdir)

    class Cfg:
        BACKUPS_EXCLUDE_PATTERNS = ["*"]
    monkeypatch.setattr(B, "config", Cfg)

    assert B.backup_manager.create_backup("manual") is None
    assert list(bdir.glob("sapphire_*")) == []   # nothing written, not even a partial


def test_create_backup_offsite_params(tmp_path, monkeypatch):
    """create_backup(extra_patterns=, dest_dir=) → plain .tar.gz in dest_dir with
    the extra excludes applied. Core NEVER encrypts — local backups sit next to
    the live data; encryption is the Remembrance plugin's job, pre-upload only."""
    import tarfile
    import core.backup as B
    user = tmp_path / "user"
    (user / "keep").mkdir(parents=True)
    (user / "skipme").mkdir(parents=True)
    (user / "keep" / "a.txt").write_text("KEEP")
    (user / "skipme" / "b.txt").write_text("SKIP")
    dest = tmp_path / "offsite"
    monkeypatch.setattr(B.backup_manager, "user_dir", user)

    class Cfg:
        BACKUPS_EXCLUDE_PATTERNS = []
    monkeypatch.setattr(B, "config", Cfg)

    fn = B.backup_manager.create_backup("offsite", extra_patterns=["skipme"], dest_dir=dest)
    assert fn and fn.endswith(".tar.gz")               # always plaintext from core
    with tarfile.open(dest / fn) as t:
        names = t.getnames()
    assert any(n.endswith("keep/a.txt") for n in names)     # kept
    assert not any("skipme" in n for n in names)            # extra-excluded


def test_backup_filter_skips_symlinks():
    """Symlinks/hardlinks are dropped from backups — path leak + cross-platform
    restore hazard. War-campaign fix E."""
    import tarfile
    from core.backup import _backup_filter
    sym = tarfile.TarInfo("user/plugins/drives")
    sym.type = tarfile.SYMTYPE
    sym.linkname = "/mnt/private"
    assert _backup_filter(sym) is None
    reg = tarfile.TarInfo("user/history/chat.db")
    reg.type = tarfile.REGTYPE
    assert _backup_filter(reg) is not None


def test_db_walks_skip_the_privacy_floor(tmp_path, monkeypatch):
    # Chromium's own .db files under user/browser are open in Chromium: no
    # checkpoint, snapshot or VACUUM may touch them (privacy scout 2026-10-27)
    user = tmp_path / "user"
    (user / "history").mkdir(parents=True)
    (user / "browser" / "sapphire" / "Default").mkdir(parents=True)
    (user / "history" / "chat.db").write_bytes(b"")
    (user / "browser" / "sapphire" / "Default" / "heavy_ad_intervention_opt_out.db").write_bytes(b"")
    monkeypatch.setattr(backup_manager, "user_dir", user)
    assert [p.name for p in backup_manager._user_dbs()] == ["chat.db"]


def test_comfyui_media_is_out_unless_its_plugin_says_in(monkeypatch):
    """What ComfyUI made is left out of every backup (one clip can outweigh the rest of
    user/); the plugin's own switch brings it back. Its workflows are always in."""
    from core.plugin_loader import plugin_loader
    said = {}
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: dict(said) if name == 'comfyui' else {})
    assert _is_excluded("comfyui/outputs", [])
    assert _is_excluded("comfyui/outputs/wave-20261124-101010-ab12cd34.mp4", [])
    assert not _is_excluded("comfyui/workflows/wave.json", [])
    assert not _is_excluded("comfyui/outputs-old/x.mp4", [])        # no false prefix match
    said['backup_outputs'] = True
    assert not _is_excluded("comfyui/outputs/wave-20261124-101010-ab12cd34.mp4", [])
    assert _is_excluded("comfyui/outputs/x.mp4", ["comfyui"])       # the person's own pattern still decides

    def boom(name):
        raise OSError('settings unreadable')
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', boom)
    assert _is_excluded("comfyui/outputs/x.mp4", [])                # cannot tell: as shipped, out
    assert not _is_excluded("memory/library.db", [])                # and nothing else is touched


# ── any plugin's media, declared in its manifest (2026-12-09) ──

def _plugins(monkeypatch, infos, settings):
    from core import backup
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(backup, '_RULES', [0.0, ()])            # the rules are read from the manifests every 2 s: read them now
    monkeypatch.setattr(plugin_loader, 'get_all_plugin_info', lambda: infos)
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: dict(settings.get(name) or {}))


def _plugin(name, entries, band='user', enabled=True, switches=None):
    """A plugin that declares media, with each rule's switch among its own on/off settings (as a real one has)."""
    keys = switches if switches is not None else sorted({e.get('setting') for e in entries if isinstance(e, dict) and isinstance(e.get('setting'), str)})
    return {'name': name, 'band': band, 'enabled': enabled, 'manifest': {'capabilities': {
        'backup_media': entries, 'settings': [{'key': k, 'type': 'boolean', 'default': False} for k in keys]}}}


def test_a_plugin_declares_the_media_it_keeps_out_of_backups(monkeypatch):
    """The rule was hard-coded to ComfyUI's one folder. The music video maker kept 3.2 GB in its own folder: every
    nightly archive carried it and the offsite copy was refused each day for its size."""
    said = {}
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '', 'setting': 'backup_media'}])], said)
    assert _is_excluded("musicvideo", []) and _is_excluded("musicvideo/last_call/final.mp4", [])
    assert not _is_excluded("musicvideo-old/final.mp4", []), "no false prefix match"
    assert not _is_excluded("memory/mind.db", []) and not _is_excluded("history/chats.db", [])
    said['musicvideo'] = {'backup_media': True}
    assert not _is_excluded("musicvideo/last_call/final.mp4", []), "its own switch brings it back in"


def test_a_plugin_may_keep_the_finished_work_in_and_the_working_files_out(monkeypatch):
    said = {'musicvideo': {'backup_finals': True}}
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '_sets', 'setting': 'backup_working'},
                                                  {'path': 'finals/', 'setting': 'backup_finals'}])], said)
    assert _is_excluded("musicvideo/_sets/still-001.png", [])
    assert not _is_excluded("musicvideo/finals/last_call.mp4", [])
    assert not _is_excluded("musicvideo/songs.json", []), "what it did not declare is backed up as ever"


def test_a_plugin_that_is_switched_off_still_has_its_files(monkeypatch):
    _plugins(monkeypatch, [_plugin('vidavatar', [{'path': 'clips', 'setting': 'backup_clips'}], enabled=False)], {})
    assert _is_excluded("vidavatar/clips/a.mp4", [])


def test_a_plugin_cannot_take_anything_but_its_own_folder_out_of_backups(monkeypatch):
    """A declaration that reaches out of user/<plugin name>/ is ignored, and so is one from a plugin that did not
    ship with Sapphire and carries the name of one of core's own folders: a plugin called `memory` would have taken
    her memory out of every backup. Ignored = that data stays in every backup."""
    from core import backup
    bad = [{'path': '../memory', 'setting': 's'}, {'path': '/etc', 'setting': 's'}, {'path': 'C:\\\\x', 'setting': 's'},
           {'path': '~/x', 'setting': 's'}, {'path': 'a/../../history', 'setting': 's'}, {'path': 'clips'},
           {'path': 'clips', 'setting': ''}, {'path': 7, 'setting': 's'}, 'clips']
    for entry in bad:
        assert backup._media_rule('musicvideo', entry, 'user') is None, entry
    for core_name in ('memory', 'history', 'documents', 'prompts', 'settings', 'plugins', 'plugin_state', 'webui', 'backups'):
        assert backup._media_rule(core_name, {'path': '', 'setting': 's'}, 'user') is None, core_name
    assert backup._media_rule('comfyui', {'path': 'outputs', 'setting': 'backup_outputs'}, 'system') == \
        ('comfyui', 'comfyui/outputs', 'backup_outputs', ()), "a plugin that ships with Sapphire owns its shipped folder"
    assert backup._media_rule('musicvideo', {'path': './_sets/', 'setting': ' keep '}, 'user') == ('musicvideo', 'musicvideo/_sets', 'keep', ())
    for files in (['*'], ['*.*'], ['a/b.mp4'], 'x', [7], ['']):
        assert backup._media_rule('musicvideo', {'path': '', 'setting': 's', 'files': files}, 'user') is None, files
    _plugins(monkeypatch, [_plugin('memory', [{'path': '', 'setting': 'x'}]), _plugin('musicvideo', bad)], {})
    assert not _is_excluded("memory/mind.db", []) and not _is_excluded("musicvideo/a.mp4", [])


def test_with_no_plugin_list_to_read_the_shipped_rule_still_holds(monkeypatch):
    from core import backup
    from core.plugin_loader import plugin_loader
    monkeypatch.setattr(backup, '_RULES', [0.0, ()])
    monkeypatch.setattr(plugin_loader, 'get_all_plugin_info', lambda: (_ for _ in ()).throw(RuntimeError('not scanned')))
    monkeypatch.setattr(plugin_loader, 'get_plugin_settings', lambda name: {})
    assert _is_excluded("comfyui/outputs/x.mp4", []) and not _is_excluded("memory/mind.db", [])
    import json
    from pathlib import Path
    manifest = json.loads((Path(__file__).resolve().parent.parent / 'core/plugins/comfyui/plugin.json').read_text(encoding='utf-8'))
    assert manifest['capabilities']['backup_media'] == [{'path': 'outputs', 'setting': 'backup_outputs'}]
    assert any(s.get('key') == 'backup_outputs' for s in manifest['capabilities']['settings'])


def test_a_plugin_may_leave_out_only_the_large_files_and_keep_the_project_beside_them(monkeypatch):
    """The music video maker keeps each song's small project files beside its one large video."""
    said = {}
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '', 'files': ['*.mp4', '*.wav'], 'setting': 'backup_videos'},
                                                  {'path': '_sets', 'setting': 'backup_working'}])], said)
    assert _is_excluded("musicvideo/last_call/last_call.mp4", []) and _is_excluded("musicvideo/last_call/takes/Song.WAV", [])
    assert not _is_excluded("musicvideo/last_call/state.json", []) and not _is_excluded("musicvideo/last_call/thumbnail.jpg", [])
    assert not _is_excluded("musicvideo", []) and not _is_excluded("musicvideo/last_call", []), "the folders are still walked"
    assert _is_excluded("musicvideo/_sets", []) and _is_excluded("musicvideo/_sets/still-001.png", [])
    said['musicvideo'] = {'backup_videos': True}
    assert not _is_excluded("musicvideo/last_call/last_call.mp4", []) and _is_excluded("musicvideo/_sets/still-001.png", [])


# ── what is left out, said from the rule itself; and a backup that says how large it is (2026-12-09) ──

def test_the_rule_says_why_a_path_is_left_out(monkeypatch):
    from core.backup import _excluded_why
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '', 'files': ['*.mp4'], 'setting': 'backup_videos'}])], {})
    assert _excluded_why("memory/mind.db", []) is None
    assert _excluded_why("browser/Default/Cookies", [])['kind'] == 'always'
    assert _excluded_why("plugin_state/x.json.tmp.1a2b", []) == {'kind': 'always', 'name': 'half-written and set-aside files'}
    assert _excluded_why("models/hf/x.onnx", []) == {'kind': 'cache', 'name': 'models/'}
    assert _excluded_why("comfyui/outputs/a.png", []) == {'kind': 'plugin', 'name': 'comfyui/outputs/', 'plugin': 'comfyui', 'setting': 'backup_outputs'}
    assert _excluded_why("musicvideo/last_call/last_call.mp4", []) == {
        'kind': 'plugin', 'name': 'musicvideo/ (*.mp4)', 'plugin': 'musicvideo', 'setting': 'backup_videos'}
    assert _excluded_why("piper-voices/a.onnx", ["piper-voices"]) == {'kind': 'pattern', 'name': 'piper-voices'}
    assert _excluded_why("person-id.json", ["*"]) is None, "never left out by a pattern of the person's own"
    for rel in ("memory/mind.db", "browser/x", "models/x", "comfyui/outputs/a.png", "piper-voices/a.onnx", "x.tmp"):
        assert _is_excluded(rel, ["piper-voices"]) is (_excluded_why(rel, ["piper-voices"]) is not None)


def test_the_size_check_lists_what_is_left_out_from_the_files_themselves(tmp_path, monkeypatch):
    """The page's note about what a backup leaves out was typed by hand; a plugin's 3 GB was in neither list."""
    from core import backup
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '', 'files': ['*.mp4'], 'setting': 'backup_videos'}])], {})
    user = tmp_path / 'user'
    for rel, size in (("memory/mind.db", 500), ("musicvideo/song/song.mp4", 4000), ("musicvideo/song/state.json", 30),
                      ("models/hf/big.bin", 9000), ("browser/Default/Cookies", 700), ("piper-voices/a.onnx", 250)):
        p = user / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * size)
    monkeypatch.setattr(backup.backup_manager, 'user_dir', user)
    r = backup.backup_manager.estimate_size(patterns=["piper-voices"])
    assert r["total_bytes"] == 530 and r["excluded_bytes"] == 4000 + 9000 + 700 + 250
    got = [(s["kind"], s["name"], s["bytes"], s["files"]) for s in r["skipped"]]
    assert got == [('cache', 'models/', 9000, 1), ('plugin', 'musicvideo/ (*.mp4)', 4000, 1),
                   ('always', "her browser's logins and cache (browser/)", 700, 1), ('pattern', 'piper-voices', 250, 1)], got
    assert r["skipped"][1]["plugin"] == 'musicvideo' and r["skipped"][1]["setting"] == 'backup_videos'
    assert r["info_mb"] == 100


def test_a_finished_backup_says_when_it_is_large_and_of_what(monkeypatch):
    """A backup grew to 3.4 GB and nobody saw it until the offsite copy was refused every day for its size."""
    import config
    from core import backup
    monkeypatch.setattr(config, 'BACKUPS_MAX_SIZE_WARN_MB', 500, raising=False)
    tops = {'musicvideo': 3200 * 1024 * 1024, 'memory': 73 * 1024 * 1024, 'wardrobe': 50 * 1024 * 1024,
            'history': 24 * 1024 * 1024, 'avatar': 21 * 1024 * 1024}
    assert backup.size_note(40, tops) == (None, '')
    level, words = backup.size_note(150, tops)
    assert level == 'info' and words.startswith("Largest in it (before compression): musicvideo 3.1 GB, memory 73 MB, wardrobe 50 MB, history 24 MB.")
    assert 'avatar' not in words and 'Settings > Backup' in words
    assert backup.size_note(3400, tops)[0] == 'warning'
    monkeypatch.setattr(config, 'BACKUPS_MAX_SIZE_WARN_MB', 0, raising=False)
    assert backup.size_note(3400, tops)[0] == 'info', "0 = no warning; it still says what is large"
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core/backup.py').read_text(encoding='utf-8')
    made = src.split('def create_backup(')[1].split('\n    def ', 1)[0]
    assert "_level, _words = size_note(size_mb, tops)" in made and "level='warning')" in made and "level='info', origin=_origin)" in made
    import json
    defaults = json.loads((Path(__file__).resolve().parent.parent / 'core/settings_defaults.json').read_text(encoding='utf-8'))
    assert '"BACKUPS_MAX_SIZE_WARN_MB": 500' in json.dumps(defaults)


def test_a_rule_needs_a_real_switch_of_the_plugins_own_and_a_yes_is_a_yes(monkeypatch):
    """A rule naming a setting the plugin does not have could never be switched back on: it is no rule, and the
    folder is backed up. And only `true` brings media in: the word "false" saved as text counted as on."""
    said = {}
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '', 'setting': 'no_such_setting'}], switches=['backup_videos'])], said)
    assert not _is_excluded("musicvideo/a.mp4", []), "no rule: backed up"
    _plugins(monkeypatch, [_plugin('musicvideo', [{'path': '', 'setting': 'backup_videos'}])], said)
    assert _is_excluded("musicvideo/a.mp4", [])
    for not_a_yes in ('false', 'true', 1, 'on', None, 0):
        said['musicvideo'] = {'backup_videos': not_a_yes}
        assert _is_excluded("musicvideo/a.mp4", []), repr(not_a_yes)
    said['musicvideo'] = {'backup_videos': True}
    assert not _is_excluded("musicvideo/a.mp4", [])


def test_a_user_plugin_cannot_borrow_a_shipped_plugins_name_or_the_persons_code_folders(monkeypatch):
    from core import backup
    _plugins(monkeypatch, [_plugin('wardrobe', [], band='system'),
                           _plugin('wardrobe', [{'path': '', 'setting': 'x'}], band='user')], {})
    assert not _is_excluded("wardrobe/outfit.png", []), "the shipped plugin's folder is not a user plugin's to leave out"
    for name in ('tools', 'functions'):
        assert backup._media_rule(name, {'path': '', 'setting': 's'}, 'user') is None, name


def test_a_copy_made_for_somewhere_else_is_never_a_warning_of_its_own():
    from pathlib import Path
    src = (Path(__file__).resolve().parent.parent / 'core/backup.py').read_text(encoding='utf-8')
    made = src.split('def create_backup(')[1].split('\n    def ', 1)[0]
    assert "if _level == 'warning' and dest_dir is not None:" in made, "the offsite copy's own row says it; two yellow rows for one upload is noise"
