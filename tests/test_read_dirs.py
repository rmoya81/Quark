import pytest

from quark import config
from quark.agent import Agent
from quark.commands import read_dir_command
from quark.providers.base import CompletionResult, Provider
from quark.session import MemorySession
from quark.tools import default_registry
from quark.tools.workspace import ReadRoots


@pytest.fixture
def dirs(tmp_path):
    workspace = tmp_path / "ws"
    docs = tmp_path / "docs"
    secret = tmp_path / "secret"
    for d in (workspace, docs, secret):
        d.mkdir()
    (docs / "notes.txt").write_text("meeting at 10\n")
    (secret / "key.txt").write_text("hunter2\n")
    return workspace, docs, secret


def test_read_tools_reach_read_dirs_only(dirs):
    workspace, docs, secret = dirs
    registry = default_registry(workspace=workspace, read_dirs=[docs])

    assert registry.execute("read_file", {"path": str(docs / "notes.txt")}) == "meeting at 10\n"
    assert "f notes.txt" in registry.execute("list_dir", {"path": str(docs)})
    assert str(docs / "notes.txt") in registry.execute("search_files", {"query": "meeting", "path": str(docs)})
    assert "escapes the workspace" in registry.execute("read_file", {"path": str(secret / "key.txt")})
    assert "escapes the workspace" in registry.execute("read_file", {"path": "../secret/key.txt"})


def test_read_dirs_are_never_writable(dirs):
    workspace, docs, _ = dirs
    registry = default_registry(workspace=workspace, read_dirs=[docs])
    target = str(docs / "notes.txt")
    registry.execute("read_file", {"path": target})

    assert "escapes the workspace" in registry.execute("edit_file", {"path": target, "old_text": "10", "new_text": "11"})
    assert "escapes the workspace" in registry.execute("write_file", {"path": target, "content": "x"})
    assert "escapes the workspace" in registry.execute("delete_file", {"path": target})
    assert (docs / "notes.txt").read_text() == "meeting at 10\n"


def test_symlink_inside_read_dir_cannot_escape(dirs):
    workspace, docs, secret = dirs
    (docs / "link").symlink_to(secret)
    registry = default_registry(workspace=workspace, read_dirs=[docs])

    assert "escapes the workspace" in registry.execute("read_file", {"path": str(docs / "link" / "key.txt")})


def test_read_dir_command_changes_access_at_runtime(dirs):
    workspace, docs, _ = dirs
    registry = default_registry(workspace=workspace)
    roots = registry.read_roots

    assert "No read-only directories" in read_dir_command(roots, "")
    assert "can now read" in read_dir_command(roots, f"add {docs}")
    assert registry.execute("read_file", {"path": str(docs / "notes.txt")}) == "meeting at 10\n"
    assert str(docs) in read_dir_command(roots, "")
    assert "no longer read" in read_dir_command(roots, f"remove {docs}")
    assert "escapes the workspace" in registry.execute("read_file", {"path": str(docs / "notes.txt")})
    assert read_dir_command(roots, f"add {docs / 'missing'}").startswith("Error:")
    assert read_dir_command(roots, "frobnicate").startswith("Usage:")


def test_system_prompt_lists_read_dirs(dirs):
    workspace, docs, _ = dirs

    class Recorder(Provider):
        name = "fake"

        def __init__(self):
            super().__init__(api_key="x", model="m")
            self.systems = []

        def complete(self, messages, tools, system, on_delta=None):
            self.systems.append(system)
            return CompletionResult(content="ok")

    provider = Recorder()
    tools = default_registry(workspace=workspace)
    agent = Agent(provider=provider, tools=tools, session=MemorySession())
    agent.step("one")
    tools.read_roots.add(docs)
    agent.step("two")

    assert "Read-only directories" not in provider.systems[0]
    assert f"- {docs}" in provider.systems[1]


def test_resolve_read_dirs(monkeypatch, tmp_path):
    monkeypatch.delenv("QUARK_READ_DIRS", raising=False)
    assert config.resolve_read_dirs() == []
    config.save_config({"read_dirs": ["~/docs"]})
    assert config.resolve_read_dirs() == ["~/docs"]
    monkeypatch.setenv("QUARK_READ_DIRS", f"/a{__import__('os').pathsep}/b")
    assert config.resolve_read_dirs() == ["/a", "/b"]
    assert config.resolve_read_dirs(["/c"]) == ["/c"]


def test_read_roots_reject_files(tmp_path):
    (tmp_path / "f.txt").write_text("")
    with pytest.raises(ValueError):
        ReadRoots([tmp_path / "f.txt"])


def test_at_mentions_can_attach_files_from_read_dirs(dirs):
    from quark.attachments import expand_attachments

    workspace, docs, secret = dirs
    registry = default_registry(workspace=workspace, read_dirs=[docs])

    text = expand_attachments(f"see @{docs / 'notes.txt'} and @{secret / 'key.txt'}", registry)

    assert "meeting at 10" in text
    assert "hunter2" not in text
