"""shared/usage.js corpus, run under node (same pattern as
test_dom_guard_js.py), plus the pin that ui.js draws the reply footer from it
and from nothing else. Skips cleanly without node.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS = PROJECT_ROOT / "tests" / "js" / "usage.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_usage_corpus_passes():
    assert CORPUS.exists(), CORPUS
    result = subprocess.run(["node", str(CORPUS)], capture_output=True, text=True,
                            timeout=30, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        pytest.fail(f"usage corpus failed (exit {result.returncode}):\n"
                    f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    assert "passed" in result.stdout.lower(), result.stdout


def test_the_reply_footer_has_one_rule():
    """The footer mixed the last call's cache % with the turn's "out" and
    "N calls" (2026-12). The arithmetic lives in shared/usage.js alone."""
    src = (PROJECT_ROOT / "interfaces" / "web" / "static" / "ui.js").read_text(encoding="utf-8")
    assert "import { usage } from './shared/usage.js';" in src
    assert "const used = usage(meta);" in src
    assert "parts.push(...used.line);" in src and "rows.push(...used.rows);" in src
    for old in ("cumulative_tokens", "cache_read_tokens", "cache_write_tokens", "cache miss"):
        assert old not in src, f"ui.js still does its own token arithmetic: {old}"
