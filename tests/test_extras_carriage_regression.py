"""extra_toolsets carriage — the class is closed (v3 rung 4-6d, 2026-12-07).

A chat's `extra_toolsets` are tools laid over its toolset (the "include story
tools" checkbox). They used to be stripped by any re-apply that named the
toolset alone: `update_enabled_functions([name])` REPLACED a process-wide
"enabled" list, and there was a re-apply at every plugin toggle, reload,
install, toolset save, toolset switch and boot. Mid-story she lost story_act:
she narrated, nothing advanced, and the settings still said the extras were on.
It recurred TEN times in three days (extras-decay sites #1-#10, 2026-08-03 to
2026-08-05), and a static guard here checked that every call site passed
`extra_toolsets=`.

There are no call sites now. Nothing re-applies anything: a turn resolves its
tools from its chat's settings when it runs (core/brain.py), toolset and
extras in the same read. So the guard is the behaviour itself, on the real
engine: after each thing that used to trigger a re-apply, the next turn is
still sent the extras.
"""
import re
from pathlib import Path

import pytest

import turn_rig
from turn_rig import MOD

ROOT = Path(__file__).resolve().parent.parent
STORY = ['story_act', 'story_look']          # chat 'side': toolset rig_mind, extras rig_story + rig_mode


@pytest.fixture
def rig(tmp_path, monkeypatch):
    r = turn_rig.Rig(tmp_path, monkeypatch)
    r.open('side')
    yield r
    r.close()


def _sent(rig):
    rig.web('go on')
    return rig.take()[-1]['tools']


def test_there_is_no_reapply_left_to_forget_the_extras():
    for entry in ("sapphire.py", "core", "functions"):
        p = ROOT / entry
        for f in ([p] if p.is_file() else p.rglob("*.py")):
            if "tests" in f.parts:
                continue
            code = "\n".join(line.split("#", 1)[0] for line in f.read_text(encoding="utf-8").splitlines())
            # (the manager keeps a do-nothing method of that name for old plugins: no CALL of it anywhere)
            assert not re.search(r"\.update_enabled_functions\s*\(", code), f.relative_to(ROOT)


def test_the_extras_are_sent_and_stay_sent_when_a_plugin_comes_and_goes(rig):
    assert _sent(rig)[:4] == ['mind_save', 'mind_find'] + STORY
    rig.fm.register_dynamic_tools('late_plugin', [{'type': 'function', 'function': {'name': 'late_tool'}}],
                                  executor=lambda *a, **k: ('ok', True))
    import core.api_fastapi as api
    api.tools_changed(rig.system, 'plugin_toggle')            # what a toggle, install or reload does now: an event
    assert _sent(rig)[:4] == ['mind_save', 'mind_find'] + STORY
    rig.fm.unregister_dynamic_tools('late_plugin')
    assert _sent(rig)[:4] == ['mind_save', 'mind_find'] + STORY


def test_the_extras_stay_on_across_a_toolset_switch_and_a_toolset_save(rig):
    import core.api_fastapi as api
    assert rig.sm.update_chat_settings({'toolset': MOD + 'rig_core'})      # the activate route, her switch_toolset
    assert _sent(rig)[:4] == ['core_time', 'core_note'] + STORY
    api.reapply_if_active(rig.system, 'toolset', MOD + 'rig_core')         # a save of the toolset the chat wears
    assert _sent(rig)[:4] == ['core_time', 'core_note'] + STORY


def test_a_chat_with_no_toolset_and_only_extras_is_sent_the_extras(rig):
    """'none' + extras is the story engine's default cockpit."""
    assert rig.sm.update_chat_settings({'toolset': 'none', 'extra_toolsets': [MOD + 'rig_story']})
    assert _sent(rig) == STORY
