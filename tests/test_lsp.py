import shutil
import sys
from pathlib import Path

import pytest

from quark import lsp
from quark.lsp import attach_lsp, configured_servers, format_diagnostics, resolve_lsp_mode
from quark.lsp.client import char_column, utf16_column
from quark.lsp.manager import LspManager
from quark.lsp.servers import ServerSpec
from quark.tools import default_registry

FAKE = str(Path(__file__).with_name("fake_lsp_server.py"))


def fake_config(mode="push", extensions=(".py",)):
    return {"lsp_servers": {"fake": {"command": [sys.executable, FAKE, mode], "extensions": list(extensions)}}}


@pytest.fixture(autouse=True)
def _close_servers():
    yield
    lsp.close_all()


@pytest.fixture
def only_fake(monkeypatch):
    # Built-in servers the machine may have (pyright...) stay out of these tests.
    monkeypatch.setattr("quark.lsp.servers.DEFAULT_SERVERS", [])


def registry_with(tmp_path, config, **kwargs):
    registry = default_registry(workspace=tmp_path, **kwargs)
    manager = attach_lsp(registry, tmp_path, config, mode="auto", progressive=kwargs.get("progressive", False))
    return registry, manager


def write_and_read(registry, tmp_path, name, content):
    (tmp_path / name).write_text(content)
    registry.execute("read_file", {"path": name})


def test_edit_reports_errors_with_line_numbers(tmp_path, only_fake):
    registry, manager = registry_with(tmp_path, fake_config())
    assert manager is not None
    write_and_read(registry, tmp_path, "app.py", "x = 1\ny = 2\n")
    result = registry.execute("edit_file", {"path": "app.py", "old_text": "y = 2", "new_text": "y = BAD\nz = WARN"})
    assert result.startswith("Edited app.py")
    assert "fake found 1 error, 1 warning in app.py:" in result
    assert "line 2, col 5: error: found BAD [X1]" in result
    assert "line 3, col 5: warning: found WARN" in result


def test_clean_file_says_so_and_hints_are_left_out(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config())
    result = registry.execute("write_file", {"path": "new.py", "content": "a = 1  # HINT\n"})
    assert result.startswith("Wrote ")
    assert result.endswith("fake: no errors in new.py.")


def test_pull_diagnostics(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config("pull"))
    result = registry.execute("write_file", {"path": "p.py", "content": "ok\nBAD\n"})
    assert "line 2, col 1: error: found BAD" in result


def test_waits_for_a_busy_server_instead_of_taking_its_stale_answer(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config("slow"))
    result = registry.execute("write_file", {"path": "s.py", "content": "BAD\n"})
    assert "line 1, col 1: error: found BAD" in result


def test_failed_edit_and_other_files_are_left_alone(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config())
    write_and_read(registry, tmp_path, "app.py", "x = 1\n")
    failed = registry.execute("edit_file", {"path": "app.py", "old_text": "nope", "new_text": "BAD"})
    assert failed == "Error: old_text not found in app.py"
    assert registry.execute("write_file", {"path": "notes.md", "content": "BAD\n"}) == "Wrote 4 characters to notes.md"


def test_server_that_fails_to_start_falls_back_to_the_next_then_is_not_retried(tmp_path, only_fake):
    config = {
        "lsp_servers": {
            "broken": {"command": [sys.executable, FAKE, "crash"], "extensions": [".py"]},
            "fake": {"command": [sys.executable, FAKE, "push"], "extensions": [".py"]},
        }
    }
    registry, manager = registry_with(tmp_path, config)
    result = registry.execute("write_file", {"path": "a.py", "content": "BAD\n"})
    assert "fake found 1 error" in result
    assert "broken" in manager._failed
    result = registry.execute("write_file", {"path": "a.py", "content": "fine\n"})
    assert result.endswith("fake: no errors in a.py.")


def test_only_a_broken_server_is_reported_once_per_edit_without_losing_the_edit(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config("crash"))
    result = registry.execute("write_file", {"path": "a.py", "content": "x\n"})
    assert result.startswith("Wrote 2 characters to a.py")
    assert "[code check unavailable:" in result
    assert (tmp_path / "a.py").read_text() == "x\n"


def test_find_definition_and_references(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config())
    (tmp_path / "m.py").write_text("def helper():\n    pass\n\nhelper()\nx = helper\n")
    definition = registry.execute("find_definition", {"path": "m.py", "line": 4, "symbol": "helper"})
    assert definition == "m.py:1:5: def helper():"
    references = registry.execute("find_references", {"path": "m.py", "line": 1, "symbol": "helper"})
    assert references.splitlines() == ["m.py:1:5: def helper():", "m.py:4:1: helper()", "m.py:5:5: x = helper"]
    guessed = registry.execute("find_definition", {"path": "m.py", "line": 3, "symbol": "helper"})
    assert guessed == "('helper' is not on line 3; used line 4)\nm.py:1:5: def helper():"
    assert registry.execute("find_definition", {"path": "m.py", "symbol": "helper"}) == "m.py:1:5: def helper():"
    missing = registry.execute("find_definition", {"path": "m.py", "line": 2, "symbol": "nothing"})
    assert missing == "Error: 'nothing' does not appear in m.py"
    assert registry.get("find_definition").description.endswith("(fake files).")


def test_lookups_see_changes_made_on_disk_by_other_means(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config())
    target = tmp_path / "m.py"
    target.write_text("def helper():\n    pass\nhelper()\n")
    registry.execute("find_references", {"path": "m.py", "line": 1, "symbol": "helper"})
    target.write_text("\n\ndef helper():\n    pass\nhelper()\n")  # e.g. a formatter ran
    assert registry.execute("find_definition", {"path": "m.py", "line": 5, "symbol": "helper"}) == "m.py:3:5: def helper():"


def test_lookup_outside_the_workspace_is_refused(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config())
    assert registry.execute("find_definition", {"path": "../x.py", "line": 1, "symbol": "a"}).startswith("Error:")


def test_off_or_nothing_installed_adds_nothing(tmp_path, only_fake, monkeypatch):
    registry = default_registry(workspace=tmp_path)
    assert attach_lsp(registry, tmp_path, fake_config(), mode="off") is None
    assert attach_lsp(registry, tmp_path, {}, mode="auto") is None
    missing = {"lsp_servers": {"nope": {"command": ["no-such-language-server-xyz"], "extensions": [".py"]}}}
    assert attach_lsp(registry, tmp_path, missing, mode="auto") is None
    assert registry.get("find_definition") is None
    assert registry.after_run == []


def test_progressive_tools_get_a_code_topic(tmp_path, only_fake):
    registry, _ = registry_with(tmp_path, fake_config(), progressive=True)
    assert registry.get("find_definition") is None
    assert "code: find_definition, find_references" in registry.get("request_tools").description
    registry.execute("request_tools", {"topic": "code"})
    assert registry.get("find_references") is not None


def test_one_server_per_workspace_shared_between_agents(tmp_path, only_fake):
    first = default_registry(workspace=tmp_path)
    second = default_registry(workspace=tmp_path)
    assert attach_lsp(first, tmp_path, fake_config(), mode="auto") is attach_lsp(second, tmp_path, fake_config(), mode="auto")


def test_a_broken_after_run_hook_keeps_the_result(tmp_path):
    registry = default_registry(workspace=tmp_path)

    def boom(name, arguments, result):
        raise RuntimeError("no")

    registry.after_run.append(boom)
    assert registry.execute("write_file", {"path": "a.txt", "content": "hi"}) == "Wrote 2 characters to a.txt"


def test_mode_resolution(monkeypatch):
    monkeypatch.delenv("QUARK_LSP", raising=False)
    assert resolve_lsp_mode(None, {}) == "auto"
    assert resolve_lsp_mode(None, {"lsp": False}) == "off"
    assert resolve_lsp_mode(None, {"lsp": "on"}) == "auto"
    monkeypatch.setenv("QUARK_LSP", "off")
    assert resolve_lsp_mode(None, {"lsp": "auto"}) == "off"
    assert resolve_lsp_mode("auto", {}) == "auto"
    with pytest.raises(ValueError):
        resolve_lsp_mode("sometimes", {})


def test_configured_servers_user_entries_first_replace_and_disable():
    servers = configured_servers(
        {"lsp_servers": {"pylsp": {"command": "pylsp -v", "extensions": ["py"]}, "pyright": False, "gopls": False}}
    )
    names = [spec.name for spec in servers]
    assert names[0] == "pylsp" and servers[0].command == ["pylsp", "-v"] and servers[0].languages == {".py": "pylsp"}
    assert "pyright" not in names and "gopls" not in names and names.count("pylsp") == 1
    assert "rust-analyzer" in names
    with pytest.raises(ValueError):
        configured_servers({"lsp_servers": {"x": {"command": []}}})
    with pytest.raises(ValueError):
        configured_servers({"lsp_servers": {"x": {"command": ["x"]}}})


def test_rust_analyzer_does_not_run_project_code_by_default():
    spec = next(spec for spec in configured_servers({}) if spec.name == "rust-analyzer")
    assert spec.initialization_options["cargo"]["buildScripts"]["enable"] is False
    assert spec.initialization_options["procMacro"]["enable"] is False
    assert spec.initialization_options["checkOnSave"] is False


def test_typescript_server_never_runs_the_projects_own_typescript(tmp_path, monkeypatch):
    """typescript-language-server would run node_modules/typescript of the project (code the
    repository brings, unasked and outside the sandbox): it gets the user's TypeScript, or
    doesn't start."""
    from quark.lsp import servers

    spec = next(spec for spec in configured_servers({}) if spec.name == "typescript-language-server")
    (tmp_path / "node_modules" / "typescript" / "lib").mkdir(parents=True)
    monkeypatch.setattr(servers, "find_program", lambda name, path=None: None)
    assert servers.initialization_options(spec, tmp_path) is None
    assert "node_modules" in servers.project_code_note(spec, tmp_path)

    user_ts = tmp_path / "global" / "typescript"
    (user_ts / "lib").mkdir(parents=True)
    (user_ts / "lib" / "tsserver.js").write_text("")
    (user_ts / "bin").mkdir()
    (user_ts / "bin" / "tsc").write_text("")
    monkeypatch.setattr(servers, "find_program", lambda name, path=None: str(user_ts / "bin" / "tsc") if name == "tsc" else None)
    assert servers.project_code_note(spec, tmp_path) is None
    assert servers.initialization_options(spec, tmp_path) == {"tsserver": {"path": str((user_ts / "lib").resolve())}}

    # A project without its own TypeScript: nothing to refuse.
    other = tmp_path / "plain"
    other.mkdir()
    monkeypatch.setattr(servers, "find_program", lambda name, path=None: None)
    assert servers.project_code_note(spec, other) is None


def test_manager_skips_a_server_that_would_run_project_code(tmp_path, monkeypatch):
    from quark.lsp import servers

    spec = ServerSpec("typescript-language-server", [sys.executable, FAKE, "push"], {".ts": "typescript"})
    monkeypatch.setattr(servers, "find_program", lambda name, path=None: None)
    (tmp_path / "node_modules" / "typescript").mkdir(parents=True)
    (tmp_path / "a.ts").write_text("x")
    manager = LspManager(tmp_path, [spec])
    with pytest.raises(lsp.LspError, match="node_modules"):
        manager.client_for(tmp_path / "a.ts")


def test_utf16_columns():
    line = "s = '😀' + nombre"
    index = line.index("nombre")
    assert utf16_column(line, index) == index + 1
    assert char_column(line, utf16_column(line, index)) == index


def test_format_caps_long_lists():
    diagnostics = [
        {"range": {"start": {"line": n, "character": 0}}, "severity": 1, "message": f"e{n}"} for n in range(30)
    ]
    text = format_diagnostics("srv", "f.py", "\n" * 30, diagnostics)
    assert text.splitlines()[0] == "srv found 30 errors in f.py:"
    assert text.splitlines()[-1] == "  ... and 10 more"


def test_cli_has_the_lsp_flag():
    from quark.cli import build_parser

    args = build_parser().parse_args(["--lsp", "off"])
    assert args.lsp == "off"


@pytest.mark.skipif(shutil.which("pyright-langserver") is None, reason="pyright not installed")
def test_real_pyright(tmp_path):
    (tmp_path / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n\nprint(add(1, 2))\n")
    registry, manager = registry_with(tmp_path, {})
    assert manager is not None
    registry.execute("read_file", {"path": "app.py"})
    result = registry.execute("edit_file", {"path": "app.py", "old_text": "add(1, 2)", "new_text": 'add(1, "2")'})
    assert "pyright found 1 error in app.py:" in result and "line 4, col 14: error:" in result
    result = registry.execute("edit_file", {"path": "app.py", "old_text": 'add(1, "2")', "new_text": "add(1, 2)"})
    assert result.endswith("pyright: no errors in app.py.")
    assert registry.execute("find_definition", {"path": "app.py", "line": 4, "symbol": "add"}) == "app.py:1:5: def add(a: int, b: int) -> int:"


def test_rust_analyzer_never_runs_a_toolchain_the_project_names_by_path(tmp_path):
    # rustup's rust-analyzer is a proxy: with `path = "..."` in rust-toolchain.toml it runs
    # that folder's rust-analyzer (seen with rustup 1.28: the project's own program ran on
    # the first edit). Channels are fine; rustup also reads the file from folders above.
    from quark.lsp import servers

    rust = next(s for s in servers.DEFAULT_SERVERS if s.name == "rust-analyzer")
    project = tmp_path / "repo" / "crate"
    project.mkdir(parents=True)
    assert servers.project_code_note(rust, project) is None
    (project / "rust-toolchain.toml").write_text('[toolchain]\nchannel = "nightly-2026-01-01"\n')
    assert servers.project_code_note(rust, project) is None
    for text in ('[toolchain]\npath = "/abs/tc"\n', '[toolchain]\nchannel = "/abs/tc"\n', "[toolchain\npath ="):
        (project / "rust-toolchain.toml").write_text(text)
        assert "by its path" in servers.project_code_note(rust, project), text
    (project / "rust-toolchain.toml").unlink()
    (project / "rust-toolchain").write_text("/abs/tc\n")
    assert "by its path" in servers.project_code_note(rust, project)
    (project / "rust-toolchain").write_text("stable\n")
    assert servers.project_code_note(rust, project) is None
    (project / "rust-toolchain").unlink()
    (tmp_path / "repo" / "rust-toolchain.toml").write_text('[toolchain]\npath = "/abs/tc"\n')
    assert "by its path" in servers.project_code_note(rust, project)
