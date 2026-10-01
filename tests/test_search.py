import pytest

from quark.tools.search import SearchFilesTool
from quark.tools.workspace import WorkspaceError


def test_search_finds_content_match(tmp_path):
    (tmp_path / "a.py").write_text("def resolve_within(workspace, path):\n    pass\n")

    result = SearchFilesTool(tmp_path).run(query="resolve_within", mode="content")

    assert "1 match(es)" in result
    assert "a.py:1:" in result
    assert "resolve_within" in result


def test_search_finds_filename_match(tmp_path):
    (tmp_path / "workspace.py").write_text("x = 1\n")
    (tmp_path / "other.py").write_text("y = 2\n")

    result = SearchFilesTool(tmp_path).run(query="workspace", mode="filename")

    assert "name  workspace.py" in result
    assert "other.py" not in result


def test_search_mode_both_combines_filename_and_content(tmp_path):
    (tmp_path / "config.py").write_text("CONFIG = {}\n")

    result = SearchFilesTool(tmp_path).run(query="config")

    assert "1 filename" in result
    assert "1 content" in result


def test_search_case_insensitive_by_default(tmp_path):
    (tmp_path / "a.txt").write_text("Hello World\n")

    result = SearchFilesTool(tmp_path).run(query="hello world", mode="content")

    assert "1 match(es)" in result


def test_search_case_sensitive(tmp_path):
    (tmp_path / "a.txt").write_text("Hello World\n")

    result = SearchFilesTool(tmp_path).run(query="hello world", mode="content", case_sensitive=True)

    assert "No matches" in result


def test_search_no_matches(tmp_path):
    (tmp_path / "a.txt").write_text("nothing interesting\n")

    result = SearchFilesTool(tmp_path).run(query="zzz_not_found")

    assert result == "No matches for 'zzz_not_found' in ."


def test_search_empty_query_is_rejected(tmp_path):
    assert "Error" in SearchFilesTool(tmp_path).run(query="")


def test_search_multiline_query_is_rejected(tmp_path):
    assert "Error" in SearchFilesTool(tmp_path).run(query="a\nb")


def test_search_invalid_mode_is_rejected(tmp_path):
    assert "Error" in SearchFilesTool(tmp_path).run(query="x", mode="bogus")


def test_search_skips_generated_directories(tmp_path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "leaked.js").write_text("needle here\n")
    (tmp_path / "real.js").write_text("needle here too\n")

    result = SearchFilesTool(tmp_path).run(query="needle", mode="content")

    assert "real.js" in result
    assert "node_modules" not in result


def test_search_skips_binary_files(tmp_path):
    (tmp_path / "binary.bin").write_bytes(b"\xff\xfe\x00needle\x00")
    (tmp_path / "text.txt").write_text("needle\n")

    result = SearchFilesTool(tmp_path).run(query="needle", mode="content")

    assert "text.txt" in result
    assert "binary.bin" not in result


def test_search_scoped_to_subdirectory(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_text("needle\n")
    (tmp_path / "root.txt").write_text("needle\n")

    result = SearchFilesTool(tmp_path).run(query="needle", path="sub", mode="content")

    assert "sub/a.txt" in result
    assert "root.txt" not in result


def test_search_rejects_path_outside_workspace(tmp_path):
    outside = tmp_path.parent / "outside_search_dir"
    outside.mkdir(exist_ok=True)
    try:
        with pytest.raises(WorkspaceError):
            SearchFilesTool(tmp_path).run(query="x", path="../outside_search_dir")
    finally:
        outside.rmdir()


def test_search_truncates_at_max_results(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.search.MAX_RESULTS", 3)
    for i in range(10):
        (tmp_path / f"file{i}.txt").write_text("needle\n")

    result = SearchFilesTool(tmp_path).run(query="needle", mode="content")

    assert "truncated at 3" in result
    lines = result.splitlines()
    assert len(lines) == 1 + 3  # header + 3 result lines, not the full 10 matches


def test_search_long_line_snippet_is_truncated(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.tools.search.MAX_SNIPPET_CHARS", 10)
    (tmp_path / "long.txt").write_text("needle " + "x" * 100 + "\n")

    result = SearchFilesTool(tmp_path).run(query="needle", mode="content")

    assert "…" in result
