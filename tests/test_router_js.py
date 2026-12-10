"""core/router.js corpus, run under node (the pattern of test_dom_guard_js.py).
An address that names no page landed on Chat without a word. Skips cleanly
without node."""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS = PROJECT_ROOT / "tests" / "js" / "router.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_router_corpus_passes():
    assert CORPUS.exists(), CORPUS
    result = subprocess.run(["node", str(CORPUS)], capture_output=True, text=True,
                            timeout=30, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        pytest.fail(f"router corpus failed (exit {result.returncode}):\n"
                    f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    assert "passed" in result.stdout.lower(), result.stdout


def test_the_page_says_the_unknown_name_as_text_and_cut_short():
    main = (PROJECT_ROOT / "interfaces/web/static/main.js").read_text(encoding="utf-8")
    assert "initRouter(needSetup ? 'setup' : 'chat', noSuchPage);" in main
    assert 'ui.showToast(`There is no page "${String(name).slice(0, 40)}" here.`, \'info\');' in main


def test_a_plugin_settings_tab_is_not_saved_before_it_is_on_the_page():
    """2.16.7 list 330: Save read the form off the page. Clicked while the tab
    was still loading (or after its load failed) every field read as its
    default, and those were written over the person's settings."""
    src = (PROJECT_ROOT / "interfaces/web/static/views/settings.js").read_text(encoding="utf-8")
    load = src[src.index("const settings = await reg.load();"):]
    assert load.index("reg.render(box, settings);") < load.index("box.dataset.painted = '1';") < load.index("} catch (e) {")
    save = src[src.index("async function onSaveClick()"):]
    assert save.index("if (box && !box.dataset.painted) {") < save.index("const s = reg.getSettings(box);")


def test_a_load_on_another_page_paints_that_page_first_and_skips_the_history():
    """List L33 + L37: a reload on #settings showed the Chat for the whole
    boot and fetched the open chat's whole history before anything else."""
    main = (PROJECT_ROOT / "interfaces/web/static/main.js").read_text(encoding="utf-8")
    first = main[main.index("const landing = landingContainer();"):]
    assert first.index("document.getElementById('view-chat').style.display = 'none';") < first.index("landing.style.display = '';") \
           < first.index("await loadViews();")                           # before anything is awaited
    assert "landing ? Promise.resolve(0) : bootBounded(refresh(false), 20000, 'history fetch')" in main
    chat = (PROJECT_ROOT / "interfaces/web/static/views/chat.js").read_text(encoding="utf-8")
    show = chat[chat.index("async show() {"):chat.index("hide() {")]
    assert "await refresh(false);" in show                              # why skipping it at boot loses nothing
    failed = main[main.index("} catch (e) {\n        console.error('Init error:', e);"):]
    assert failed.index("if (!getCurrentView()) {") < failed.index("// Still wire up core UI even on error")
