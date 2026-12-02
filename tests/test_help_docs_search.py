"""search_help_docs — full-text search + unmarked-doc fallback (2026-08-05).

The AIX bug: search scanned only AI-marked content, so every doc without an
AI_INCLUDE_FULL marker or '## Reference for AI' section was invisible —
searching 'ghost message' whiffed while GHOST_MESSAGES.md sat in docs/, and
reading it by name errored. Search now scans raw files; unmarked reads
return the whole doc. Marked docs keep their read contract (AI section only).
"""
import pytest

from functions import docs


@pytest.fixture
def doc_dir(tmp_path, monkeypatch):
    d = tmp_path / "docs"
    d.mkdir()
    monkeypatch.setattr(docs, "DOCS_DIR", d)
    # Plugin READMEs are searched too, and they are no longer found beside
    # DOCS_DIR (the registry names the two plugin folders): without this the
    # "isolated" tests also ranked every shipped plugin's README.
    for band in ("SYSTEM_PLUGINS_DIR", "USER_PLUGINS_DIR"):
        monkeypatch.setattr(docs.paths, band, tmp_path / band.lower())
    return d


def write(d, name, text):
    (d / name).write_text(text, encoding="utf-8")


def test_unmarked_doc_is_searchable(doc_dir):
    write(doc_dir, "GHOSTS.md", "# Ghost Messages\n\nA ghost message is invisible.\n")
    out, ok = docs.execute("search_help_docs", {"query": "ghost message"}, None)
    assert ok
    assert "[ghosts]" in out
    assert "invisible" in out          # snippet carries context


def test_unmarked_doc_is_readable_by_name(doc_dir):
    write(doc_dir, "GHOSTS.md", "# Ghost Messages\n\nA ghost message is invisible.\n")
    out, ok = docs.execute("search_help_docs", {"doc_name": "ghosts"}, None)
    assert ok, out                      # was: "has no Reference for AI section" error
    assert "invisible" in out


def test_search_covers_human_prose_of_marked_docs(doc_dir):
    write(doc_dir, "SPICE.md",
          "# Spice\n\nHumans: paprika lives in the human half only.\n\n"
          "## Reference for AI\n\nTerse AI notes about spice categories.\n")
    out, ok = docs.execute("search_help_docs", {"query": "paprika"}, None)
    assert ok
    assert "[spice]" in out


def test_marked_doc_read_contract_unchanged(doc_dir):
    write(doc_dir, "SPICE.md",
          "# Spice\n\nHumans: paprika lives in the human half only.\n\n"
          "## Reference for AI\n\nTerse AI notes about spice categories.\n")
    out, ok = docs.execute("search_help_docs", {"doc_name": "spice"}, None)
    assert ok
    assert "Terse AI notes" in out
    assert "paprika" not in out         # AI read still excludes human half
    full, ok2 = docs.execute("search_help_docs", {"doc_name": "spice", "full": True}, None)
    assert ok2 and "paprika" in full


def test_ranking_and_no_match_message(doc_dir):
    write(doc_dir, "ONE.md", "# One\n\nbanana\n")
    write(doc_dir, "MANY.md", "# Many\n\nbanana banana banana\n")
    out, ok = docs.execute("search_help_docs", {"query": "banana"}, None)
    assert ok
    assert out.index("[many]") < out.index("[one]")   # most hits first
    miss, ok3 = docs.execute("search_help_docs", {"query": "nothing-here"}, None)
    assert ok3 and "No matches" in miss and "one" in miss


def test_no_args_returns_the_self_abstract(doc_dir):
    write(doc_dir, "SELF.md",
          "# Features\n\nTwilio VOIP\n\n## Reference for AI\n\nSapphire is the app you run in.\n")
    write(doc_dir, "OTHER.md", "# Other\n\nunrelated\n")
    out, ok = docs.execute("search_help_docs", {}, None)
    assert ok
    assert out == "Sapphire is the app you run in."   # the abstract alone, no doc list
    full, ok2 = docs.execute("search_help_docs", {"doc_name": "self", "full": True}, None)
    assert ok2 and "Twilio VOIP" in full and "app you run in" not in full


def test_no_args_without_self_names_the_docs(doc_dir):
    write(doc_dir, "ONE.md", "# One\n\nbanana\n")
    out, ok = docs.execute("search_help_docs", {}, None)
    assert ok and "one" in out


def test_shipped_abstract_and_top_docs():
    """The real docs/: every doc the tool description names exists, and the
    abstract fits the default wake-tool cap (1024 chars)."""
    available = docs._get_available_docs()
    assert not [d for d in docs.TOP_DOCS if d not in available]
    out, ok = docs.execute("search_help_docs", {}, None)
    assert ok and 0 < len(out) <= 1024
    assert "full=true" in out                          # points at the feature list


def test_plugin_readmes_are_searched_and_a_core_plugin_wins_its_name(doc_dir, tmp_path):
    """The half of the scan that had no test."""
    for band, text in (("system_plugins_dir", "the shipped zebra plugin"), ("user_plugins_dir", "a user copy about zebras")):
        (tmp_path / band / "Zebra").mkdir(parents=True)
        (tmp_path / band / "Zebra" / "README.md").write_text(f"# Zebra\n\n{text}\n", encoding="utf-8")
    (tmp_path / "user_plugins_dir" / "Okapi").mkdir()
    (tmp_path / "user_plugins_dir" / "Okapi" / "README.md").write_text("# Okapi\n\nokapi okapi okapi\n", encoding="utf-8")
    out, ok = docs.execute("search_help_docs", {"query": "zebra"}, None)
    assert ok and "[plugin/zebra]" in out and "shipped" in out and "user copy" not in out
    out, ok = docs.execute("search_help_docs", {"query": "okapi"}, None)
    assert ok and "[plugin/okapi]" in out
