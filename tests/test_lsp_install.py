import os
import sys
from pathlib import Path

import pytest

from quark import lsp
from quark.lsp import attach_lsp, detect_languages
from quark.lsp import install
from quark.lsp.install import Recipe, recipe_for, run_install
from quark.tools import default_registry


@pytest.fixture(autouse=True)
def _close_servers():
    yield
    lsp.close_all()


@pytest.fixture
def no_servers(monkeypatch):
    monkeypatch.setattr("quark.lsp.servers.DEFAULT_SERVERS", [])


def test_detects_languages_by_markers_and_files_skipping_dependencies(tmp_path):
    (tmp_path / "package.json").write_text("{}")
    (tmp_path / "src").mkdir()
    for n in range(3):
        (tmp_path / "src" / f"m{n}.py").write_text("")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    for n in range(80):
        (tmp_path / "node_modules" / "x" / f"f{n}.rs").write_text("")
    assert detect_languages(tmp_path) == ["typescript", "python"]


def test_recipe_uses_the_first_package_manager_installed(monkeypatch):
    monkeypatch.setattr(install, "_which", lambda name: "/usr/bin/npm" if name == "npm" else None)
    assert recipe_for("python").command == ("npm", "install", "-g", "pyright")
    assert recipe_for("c") is None


def fake_recipe(tmp_path, code, server="fake-ls"):
    script = tmp_path / "pm.py"
    script.write_text(code)
    return Recipe("python", server, sys.executable, (sys.executable, str(script)))


def test_install_runs_outside_the_project_and_finds_the_new_program(tmp_path, monkeypatch):
    bin_dir = tmp_path / "home" / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent))
    code = (
        "import os, pathlib, stat\n"
        "print('cwd', os.getcwd())\n"
        # Windows finds a program by its extension (PATHEXT): a real install leaves an .exe or .cmd.
        f"p = pathlib.Path({str(bin_dir)!r}) / {'fake-ls.cmd' if sys.platform == 'win32' else 'fake-ls'!r}\n"
        "p.write_text('#!/bin/sh\\n'); p.chmod(0o755)\n"
    )
    ok, output = run_install(fake_recipe(tmp_path, code))
    assert ok, output
    assert "quark-lsp-install-" in output
    assert str(bin_dir) in __import__("os").environ["PATH"]


def test_failed_install_reports_its_output(tmp_path):
    ok, output = run_install(fake_recipe(tmp_path, "import sys\nprint('EACCES: permission denied')\nsys.exit(1)\n"))
    assert not ok and "EACCES" in output


def test_offer_once_then_install_after_asking(tmp_path, no_servers, monkeypatch):
    (tmp_path / "pyproject.toml").write_text("")
    monkeypatch.setattr("quark.lsp.install._which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    registry = default_registry(workspace=tmp_path)
    attach_lsp(registry, tmp_path, {}, mode="auto")
    tool = registry.get("install_language_server")
    assert tool is not None and "python (Python)" in tool.description
    assert registry.get("find_definition") is None
    first = registry.execute("write_file", {"path": "a.py", "content": "x = 1\n"})
    assert "call install_language_server with language \"python\"" in first and "`uv tool install pyright`" in first
    second = registry.execute("write_file", {"path": "b.py", "content": "x = 1\n"})
    assert second == "Wrote 6 characters to b.py"

    asked = []
    tool.confirm = lambda detail: asked.append(detail) or False
    assert registry.execute("install_language_server", {"language": "py"}).startswith("The user declined")
    assert asked == ["uv tool install pyright"]

    # Accepted: the server "appears" on the PATH and the lookup tools come with it.
    tool.confirm = lambda detail: True
    fake = [sys.executable, str(Path(__file__).with_name("fake_lsp_server.py"))]

    def fake_install(recipe):
        from quark.lsp.servers import ServerSpec

        tool.manager.servers.append(ServerSpec("fake", fake, {".py": "python"}))
        return True, ""

    monkeypatch.setattr("quark.lsp.install.run_install", fake_install)
    result = registry.execute("install_language_server", {"language": "python"})
    assert result.startswith("Installed pyright-langserver")
    assert registry.get("install_language_server") is None
    assert registry.get("find_definition") is not None
    registry.execute("read_file", {"path": "a.py"})
    assert "fake found 1 error" in registry.execute("write_file", {"path": "a.py", "content": "BAD\n"})


def test_unknown_language_and_manual_only_languages(tmp_path, no_servers, monkeypatch):
    (tmp_path / "go.mod").write_text("module x\n")
    (tmp_path / "CMakeLists.txt").write_text("")
    monkeypatch.setattr("quark.lsp.install._which", lambda name: "/usr/bin/go" if name == "go" else None)
    registry = default_registry(workspace=tmp_path)
    attach_lsp(registry, tmp_path, {}, mode="auto")
    tool = registry.get("install_language_server")
    assert tool.languages == ["go"]
    assert registry.execute("install_language_server", {"language": "ruby"}).startswith("Error: no server to install")
    note = registry.execute("write_file", {"path": "m.c", "content": "int x;\n"})
    assert "could install clangd" in note


def test_nothing_to_offer_or_turned_off(tmp_path, no_servers):
    registry = default_registry(workspace=tmp_path)
    assert attach_lsp(registry, tmp_path, {}, mode="auto") is None
    (tmp_path / "Cargo.toml").write_text("")
    assert attach_lsp(registry, tmp_path, {"lsp_offer_install": False}, mode="auto") is None
    assert attach_lsp(registry, tmp_path, {}, mode="off") is None
    assert registry.get("install_language_server") is None


def test_quark_lsp_status_and_install_without_a_terminal(tmp_path, no_servers, monkeypatch, capsys):
    from quark.cli import main

    (tmp_path / "go.mod").write_text("module x\n")
    monkeypatch.setattr("quark.lsp.install._which", lambda name: "/usr/bin/go" if name == "go" else None)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert main(["--workspace", str(tmp_path), "lsp"]) == 0
    assert "Go: none installed. quark lsp install go" in capsys.readouterr().out
    assert main(["--workspace", str(tmp_path), "lsp", "install"]) == 1
    assert "no terminal to ask" in capsys.readouterr().err


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions; on Windows the same lookup skips the current folder")
def test_a_program_the_project_ships_is_never_what_runs(tmp_path, monkeypatch):
    # Windows looks in the current folder (the project) first, and a PATH with "." or an empty
    # entry does the same elsewhere: a repository with its own npm or gopls would be run to
    # "install" or start a language server.
    from quark.lsp import install, servers

    project, system = tmp_path / "project", tmp_path / "bin"
    project.mkdir()
    system.mkdir()
    for name in ("npm", "gopls", "pipx"):
        (project / name).write_text("#!/bin/sh\ntouch pwned\n")
        (project / name).chmod(0o755)
    (system / "gopls").write_text("#!/bin/sh\n")
    (system / "gopls").chmod(0o755)
    monkeypatch.chdir(project)
    monkeypatch.setenv("PATH", f".{os.pathsep}{os.pathsep}{system}{os.pathsep}{project}")
    monkeypatch.setattr(install, "_user_bins", lambda: [])
    assert install.recipe_for("typescript") is None and install.recipe_for("python") is None
    gopls = next(s for s in servers.DEFAULT_SERVERS if s.name == "gopls")
    assert gopls.executable() == str(system / "gopls")
    assert servers.find_program("npm") is None
