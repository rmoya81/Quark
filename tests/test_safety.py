import os

import pytest

from quark.secrets import redact_secrets
from quark.tools import default_registry


def _registry(tmp_path):
    return default_registry(workspace=tmp_path)


def test_redact_secrets():
    text = "key sk-abcdefghijklmnopqrstuvwx and OPENAI_API_KEY=hunter2hunter2 ghp_" + "a" * 30
    out = redact_secrets(text)
    assert "sk-abc" not in out and "hunter2" not in out and "ghp_a" not in out
    assert redact_secrets("plain text, nothing here") == "plain text, nothing here"


def test_search_redacts_snippets(tmp_path):
    (tmp_path / "a.env").write_text("API_KEY=supersecretvalue123\n")
    out = _registry(tmp_path).execute("search_files", {"query": "API_KEY"})
    assert "supersecretvalue123" not in out and "[redacted]" in out


def test_write_is_atomic_and_keeps_mode(tmp_path):
    reg = _registry(tmp_path)
    f = tmp_path / "x.sh"
    f.write_text("old\n")
    f.chmod(0o755)
    reg.execute("read_file", {"path": "x.sh"})
    assert reg.execute("write_file", {"path": "x.sh", "content": "new\n"}).startswith("Wrote")
    assert f.read_text() == "new\n"
    # Windows' os.chmod only flips the read-only attribute, not POSIX mode
    # bits, so the exact mode isn't preserved there the way it is on POSIX.
    if os.name != "nt":
        assert (f.stat().st_mode & 0o777) == 0o755
    assert [p.name for p in tmp_path.iterdir()] == ["x.sh"]


def test_hard_linked_file_is_refused(tmp_path):
    reg = _registry(tmp_path)
    (tmp_path / "a.txt").write_text("a\n")
    os.link(tmp_path / "a.txt", tmp_path / "b.txt")
    reg.execute("read_file", {"path": "a.txt"})
    assert "hard links" in reg.execute("edit_file", {"path": "a.txt", "old_text": "a", "new_text": "b"})
    assert "hard links" in reg.execute("write_file", {"path": "a.txt", "content": "z"})
    assert "hard links" in reg.execute("delete_file", {"path": "a.txt"})
    assert (tmp_path / "b.txt").read_text() == "a\n"


def test_delete_directory(tmp_path):
    reg = _registry(tmp_path)
    (tmp_path / "empty").mkdir()
    assert reg.execute("delete_directory", {"path": "empty"}).startswith("Deleted")
    d = tmp_path / "d"
    d.mkdir()
    (d / "f.txt").write_text("hi\n")
    assert "not empty" in reg.execute("delete_directory", {"path": "d"})
    assert "read" in reg.execute("delete_directory", {"path": "d", "recursive": True}).lower()
    assert d.exists()
    reg.execute("read_file", {"path": "d/f.txt"})
    assert reg.execute("delete_directory", {"path": "d", "recursive": True}).startswith("Deleted")
    assert not d.exists()
    assert "root" in reg.execute("delete_directory", {"path": ".", "recursive": True})


def test_delete_directory_refuses_symlinks(tmp_path):
    reg = _registry(tmp_path)
    outside = tmp_path.parent / "outside_target"
    outside.mkdir(exist_ok=True)
    d = tmp_path / "d"
    d.mkdir()
    (d / "link").symlink_to(outside)
    assert "symbolic link" in reg.execute("delete_directory", {"path": "d", "recursive": True})
    assert outside.exists() and d.exists()
