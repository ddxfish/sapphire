"""shared/fetch.js session id corpus, run under node (the pattern of
test_dom_guard_js.py). A duplicated browser tab shared its twin's id, so the
two dropped each other's events. Skips cleanly without node."""
import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CORPUS = PROJECT_ROOT / "tests" / "js" / "session-id.test.mjs"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_session_id_corpus_passes():
    assert CORPUS.exists(), CORPUS
    result = subprocess.run(["node", str(CORPUS)], capture_output=True, text=True,
                            timeout=30, cwd=str(PROJECT_ROOT))
    if result.returncode != 0:
        pytest.fail(f"session-id corpus failed (exit {result.returncode}):\n"
                    f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}")
    assert "passed" in result.stdout.lower(), result.stdout


def test_every_reader_reads_the_id_when_it_sends():
    """The id can change a moment after load (a copy takes a new one): a
    module that copied it into a constant of its own would keep the old one."""
    static = PROJECT_ROOT / "interfaces/web/static"
    for path in static.rglob("*.js"):
        if "vendor" in path.parts:
            continue
        src = path.read_text(encoding="utf-8")
        assert "= sessionId;" not in src and "sessionStorage.getItem('sapphire_session_id')" not in src \
               or path.name == "fetch.js", path
