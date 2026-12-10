"""shared/download.js: the name a saved file gets when the caller gives none
(the server's Content-Disposition), run under node. And the pin that the
library export goes through the helper: a bare address there is refused by
the browser's own download on the self-signed certificate. Skips cleanly
without node."""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS = PROJECT_ROOT / "tests" / "js" / "download.test.mjs"
STATIC = PROJECT_ROOT / "interfaces" / "web" / "static"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_download_corpus_passes():
    result = subprocess.run(["node", str(CORPUS)], capture_output=True, text=True, timeout=30, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        pytest.fail(f"download corpus failed (exit {result.returncode}):\n{result.stdout}\n{result.stderr}")
    assert result.stdout.strip().startswith("ok ")


def test_the_library_export_is_saved_through_the_helper():
    src = (STATIC / "views" / "palace" / "knowledge.js").read_text(encoding="utf-8")
    assert "saveUrl(`${API}/library/export" in src
    assert "location.href = `${API}/library/export" not in src
