"""shared/modal.js setupModalClose corpus, run under node (the pattern of
test_dom_guard_js.py). One Escape used to close every stacked dialog.
Skips cleanly without node."""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS = PROJECT_ROOT / "tests" / "js" / "modal-close.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_modal_close_corpus_passes():
    assert CORPUS.exists(), CORPUS
    result = subprocess.run(["node", str(CORPUS)], capture_output=True, text=True,
                            timeout=30, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        pytest.fail(f"modal-close corpus failed (exit {result.returncode}):\n"
                    f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    assert "passed" in result.stdout.lower(), result.stdout
