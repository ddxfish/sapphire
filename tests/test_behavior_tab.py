"""Settings > Behavior: the app-wide rules for what she is told and what she reads (2026-12-11).

Krem: "NOBODY can find that idle timer, I lost it deep in LLM the other day."
The idle timer and spice delivery sat under Settings > LLM > General, below the
whole provider list; the memory split sat in Mind > Settings. One page now.
Only WHERE they are shown moved: the keys, their values and their stores did
not, so nothing migrates.

Source tripwires (the page is JS) and one server check of the write the memory
split switch makes.
"""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / 'interfaces' / 'web' / 'static'
TABS = STATIC / 'views' / 'settings-tabs'
MOVED = ('IDLE_NOTICE_MINUTES', 'SPICE_DELIVERY')


def _src(rel):
    return (STATIC / rel).read_text(encoding='utf-8')


def _defaults():
    out = {}

    def walk(o):
        for k, v in o.items():
            if isinstance(v, dict) and not k.isupper():
                walk(v)
            else:
                out[k] = v
    walk(json.loads((ROOT / 'core' / 'settings_defaults.json').read_text(encoding='utf-8')))
    return out


def test_the_page_is_on_the_rail_near_the_top():
    shell = _src('views/settings.js')
    assert "import behaviorTab from './settings-tabs/behavior.js';" in shell
    assert 'const STATIC_TABS = [dashboardTab, behaviorTab,' in shell
    tab = _src('views/settings-tabs/behavior.js')
    assert "id: 'behavior'," in tab and "name: 'Behavior'," in tab


def test_each_moved_setting_is_shown_by_one_page_only():
    """Two pages showing one key = two inputs, and the last one flushed wins."""
    for key in MOVED:
        owners = [p.name for p in TABS.glob('*.js') if f"'{key}'" in p.read_text(encoding='utf-8')]
        assert owners == ['behavior.js'], (key, owners)
    llm = _src('views/settings-tabs/llm.js')
    assert "generalKeys: ['LLM_MAX_HISTORY', 'CONTEXT_LIMIT', 'TOOL_EXPIRES_AFTER', 'LLM_REQUEST_TIMEOUT']," in llm
    assert 'id="llm-to-behavior"' in llm and "ctx.navigate('behavior')" in llm      # the old place says where they went


def test_the_page_lists_only_settings_that_exist():
    """renderFields drops a key it has no value for, silently: a typo is an empty page."""
    tab = _src('views/settings-tabs/behavior.js')
    keys = re.findall(r"'([A-Z_]+)'", re.search(r'toldKeys: \[(.*?)\]', tab).group(1))
    assert tuple(keys) == MOVED
    known = _defaults()
    assert all(k in known for k in keys), [k for k in keys if k not in known]
    assert "IDLE_NOTICE_MINUTES: 'Idle awareness (minutes)'," in _src('shared/settings-host.js')


def test_the_memory_split_switch_is_the_palaces_own_setting():
    tab = _src('views/settings-tabs/behavior.js')
    # only while Mind Palace runs, and only if its manifest still has the setting
    assert "const split = palace?.enabled && (palace.settings_schema || []).find(f => f.key === SPLIT);" in tab
    manifest = json.loads((ROOT / 'core/plugins/mindpalace/plugin.json').read_text(encoding='utf-8'))
    caps = manifest['capabilities']
    assert any(f['key'] == 'private_model_filter' for f in caps['settings'])
    assert 'private_model_filter' in caps['browser_only_settings']                  # an API key cannot turn it off
    # read the way the palace reads it (on unless false), written as ONE key
    assert "[SPLIT] !== false" in tab and "pluginsAPI.saveSettings(PALACE, { [SPLIT]: want })" in tab
    # the host takes every data-key input for a core setting: this one must not carry it
    box = re.search(r'<input type="checkbox" id="behavior-split"[^>]*>', tab).group(0)
    assert 'data-key' not in box and 'disabled' in box
    # turning the guard off is asked about first: the switch saves at once
    assert "if (!want && !confirm(" in tab


def test_one_key_sent_leaves_the_palaces_other_settings_alone(tmp_path, monkeypatch):
    import core.api_fastapi  # noqa: F401  (the routes import through it)
    from core.routes import plugins as routes
    monkeypatch.setattr(routes, 'USER_PLUGIN_SETTINGS_DIR', tmp_path)
    monkeypatch.setattr(routes, '_propagate_settings_change', lambda *a, **k: None)
    monkeypatch.setattr(routes, '_settings_schema', lambda name: [])
    (tmp_path / 'mindpalace.json').write_text(json.dumps({'daily_enabled': False, 'librarian_enabled': True}), encoding='utf-8')
    merged = routes.patch_plugin_settings('mindpalace', {'private_model_filter': False})
    assert merged == {'daily_enabled': False, 'librarian_enabled': True, 'private_model_filter': False}
    assert json.loads((tmp_path / 'mindpalace.json').read_text(encoding='utf-8')) == merged


def test_the_split_starts_off_by_a_written_false_and_the_pages_say_what_a_mark_means():
    """2.18: the switch starts off. The palace reads only a written `false` as off (its own tests hold
    that); here, the pages: the tab says both states, a card can add a fact that is private from its
    first moment, and a mark made while the split is off says that every model still reads the row."""
    tab = _src('views/settings-tabs/behavior.js')
    assert 'Off: every model reads every memory.' in tab
    manifest = json.loads((ROOT / 'core/plugins/mindpalace/plugin.json').read_text(encoding='utf-8'))
    field = next(f for f in manifest['capabilities']['settings'] if f.get('key') == 'private_model_filter')
    assert 'default' not in field, "a default is seeded into a missing settings file: it would write the split off"
    card = _src('views/palace/entities.js')
    assert 'id="pal-ent-addlocal"' in card and 'id="pal-ent-factpriv"' in card
    assert "...(localOnly ? { private: true } : {})," in card         # sent only when ticked
    assert "factPriv.checked = false;" in card                         # Cancel clears the tick with the text
    common = _src('views/palace/common.js')
    assert "if (on && r && r.split === false)" in common and 'export const SPLIT_OFF_NOTE' in common
    assert 'markedToast(ui, on, r' in _src('views/palace/daily.js')
    # an import that switched the split on says so, as a row in the bell
    assert "if (r.split_switched_on) ui.showToast(SPLIT_SWITCHED_ON, 'warning');" in common
    assert "if (rep.split_switched_on) ui.showToast(SPLIT_SWITCHED_ON, 'warning');" in _src('views/palace/knowledge.js')
    # Mind > Settings draws the same switch from the manifest: never written = ON there too, or saving another
    # setting on that form writes the false
    assert "...(f.key === 'private_model_filter' ? { default: true } : {})" in _src('views/palace/admin.js')


# ─── The hunt before dev (2026-12-13) ────────────────────────────────────────

def test_the_mind_form_sends_the_split_only_when_this_form_changed_it():
    """The Memories form sent every field. Left open while an import (another tab) switched the
    split on, its next Save wrote the stale "off" back with the rest, with no question asked."""
    import shutil
    import subprocess
    src = _src('views/palace/admin.js')
    m = re.search(r"if \(('private_model_filter' in vals && .+?)\)\n\s+delete vals\.private_model_filter;", src)
    assert m, 'the guard is gone from the Mind settings save'
    node = shutil.which('node')
    if not node:
        pytest.skip('no node here')
    cases = [  # (what the form holds, what was loaded, is it left out of the save?)
        ('{private_model_filter: false, x: 1}', '{private_model_filter: false}', True),    # untouched, off
        ('{private_model_filter: true, x: 1}', '{private_model_filter: true}', True),      # untouched, on
        ('{private_model_filter: true, x: 1}', '{}', True),                                # never written = on
        ('{private_model_filter: false, x: 1}', '{private_model_filter: true}', False),    # switched off here
        ('{private_model_filter: false, x: 1}', '{}', False),
        ('{private_model_filter: true, x: 1}', '{private_model_filter: false}', False),    # switched on here
        ('{x: 1}', '{private_model_filter: false}', False),                                # another form
    ]
    for vals, settings, left_out in cases:
        js = f"const vals = {vals}, settings = {settings}; console.log(!!({m.group(1)}))"
        out = subprocess.run([node, '-e', js], capture_output=True, text=True, timeout=30).stdout.strip()
        assert out == ('true' if left_out else 'false'), (vals, settings, out)
