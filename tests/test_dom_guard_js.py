"""shared/dom-guard.js corpus, run under node (same pattern as
test_checklist_modal_js.py). The four moves every surgical refresh reaches
for — editable check, deferred soft refresh (+ busy / kick), scroll carry,
focus carry — and the focus policy. DOM-refresh hunt, 2026-09-08. Skips
cleanly without node.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS = PROJECT_ROOT / "tests" / "js" / "dom-guard.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_dom_guard_corpus_passes():
    assert CORPUS.exists(), CORPUS
    result = subprocess.run(["node", str(CORPUS)], capture_output=True, text=True,
                            timeout=30, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        pytest.fail(f"dom-guard corpus failed (exit {result.returncode}):\n"
                    f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    assert "passed" in result.stdout.lower(), result.stdout


def test_the_chat_sidebar_repaints_on_any_settings_echo():
    """Custom Context typed in one tab never reached another (2026-12): the
    sidebar's listener refetched only when the echo carried the model pair.
    The rule is in the corpus above (echoTouchesForm); this pins the wiring."""
    src = (PROJECT_ROOT / "interfaces" / "web" / "static" / "views" / "chat.js").read_text(encoding="utf-8")
    start = src.index("eventBus.on(eventBus.Events.CHAT_SETTINGS_CHANGED, (data) => {")
    body = src[start:src.index("eventBus.on('scope_changed'", start)]
    assert "if (!foreign && echoTouchesForm(s, ['background', 'motion'])) {" in body
    assert "'llm_primary' in s" not in body            # the old gate is gone, not kept beside the new one
    assert body.count("softSidebar();") == 1           # held while this tab types or saves: never loadSidebar()
    assert "loadSidebar(" not in body
