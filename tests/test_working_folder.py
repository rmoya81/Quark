"""Seen 2026-12-30 on a real Momentum run (glm-5.3-flash, quark web under WSL): the model told
the user a file was in C:\\ia\\... (a folder recalled from another project) because nothing said
where it was working; the goal's check was skipped because the shell topic was still locked;
the new file came out readable only by its owner; a first write held 41 KB of the model's own
tool-call markup; and search_files refused a file path."""

import os
import stat
import sys
from pathlib import Path

import pytest

from quark import momentum
from quark.agent import Agent, workspace_description
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import Session
from quark.tools import default_registry
from quark.tools.approval import approve_all
from quark.tools.fs import EditFileTool, ReadFileTool, WriteFileTool
from quark.tools.search import SearchFilesTool


class Scripted(Provider):
    name = "fake"

    def __init__(self, responses):
        super().__init__(api_key="x", model="fake")
        self.responses = list(responses)
        self.systems = []

    def complete(self, messages, tools, system, on_delta=None):
        self.systems.append(system)
        return self.responses.pop(0) if self.responses else CompletionResult(content="(end)")


def call(name, n, **arguments):
    return CompletionResult(content="", tool_calls=[ToolCall(id=f"c{n}", name=name, arguments=arguments)])


# -- the working folder in the system prompt --------------------------------------------------


def test_the_system_prompt_names_the_working_folder(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    root = tmp_path / "proj"
    root.mkdir()
    agent = Agent(provider=Scripted([]), tools=default_registry(workspace=root), session=Session("w"))
    prompt = agent.full_system_prompt()
    assert f"Working folder: {root.resolve()}" in prompt
    assert "never a path you recall or guess" in prompt


def test_no_folder_no_line(tmp_path, monkeypatch):
    from quark.tools.base import ToolRegistry

    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    agent = Agent(provider=Scripted([]), tools=ToolRegistry(), session=Session("w"))
    assert "Working folder" not in agent.full_system_prompt()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="WSL is Linux; resolve() maps the path elsewhere")
def test_under_wsl_the_windows_path_is_given(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.profile_setup.in_wsl", lambda: True)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    text = workspace_description(Path("/home/moyter/proyectos/apps/Quark"))
    assert "(Linux under WSL on Windows)" in text
    assert r"\\wsl.localhost\Ubuntu\home\moyter\proyectos\apps\Quark" in text
    # A Windows drive seen from WSL is opened from Windows by its own letter: no \\wsl path.
    assert "wsl.localhost" not in workspace_description(Path("/mnt/c/ia"))


# -- the Momentum check unlocks a locked shell ------------------------------------------------


@pytest.mark.skipif(sys.platform == "win32", reason="the check runs a POSIX shell command")
def test_momentum_check_unlocks_the_shell_with_progressive_tools(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    root = tmp_path / "proj"
    root.mkdir()
    registry = default_registry(
        workspace=root, progressive=True, allow_shell=True, shell_confirm=approve_all
    )
    assert registry.get("run_shell") is None
    provider = Scripted(
        [
            call("request_tools", 1, topic="files"),
            call("goal", 2, check="test -f doc.md && echo ok"),
            call("write_file", 3, path="doc.md", content="# Doc\n"),
            call("goal", 4, done="Wrote doc.md", proof={"1": "n/a: a document"}),
            CompletionResult(content="Wrote doc.md."),
        ]
    )
    agent = Agent(provider=provider, tools=registry, session=Session("m"), mode=momentum.MODE)
    agent.workspace = root
    agent.momentum_limits = momentum.Limits(steps=40, minutes=None, cost=None, proof=True)
    reply = agent.step("Write doc.md.")
    assert "not run" not in reply
    assert "check `test -f doc.md && echo ok` passed" in reply


def test_with_the_shell_off_the_check_is_still_reported_not_run(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "s")
    root = tmp_path / "proj"
    root.mkdir()
    registry = default_registry(workspace=root, progressive=True, allow_shell=False)
    provider = Scripted(
        [
            call("goal", 1, check="true"),
            call("write_file", 2, path="doc.md", content="# Doc\n"),
            call("goal", 3, done="Wrote doc.md", proof={"1": "n/a: a document"}),
            CompletionResult(content="Wrote doc.md."),
        ]
    )
    agent = Agent(provider=provider, tools=registry, session=Session("m"), mode=momentum.MODE)
    agent.workspace = root
    agent.momentum_limits = momentum.Limits(steps=40, minutes=None, cost=None, proof=True)
    reply = agent.step("Write doc.md.")
    assert "not run (no shell)" in reply
    assert registry.get("run_shell") is None


# -- new files get the usual permissions ------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_a_new_file_follows_the_umask(tmp_path):
    old = os.umask(0o022)
    try:
        WriteFileTool(tmp_path).run("new.md", "hi\n")
        assert stat.S_IMODE((tmp_path / "new.md").stat().st_mode) == 0o644
        os.umask(0o027)
        WriteFileTool(tmp_path).run("other.md", "hi\n")
        assert stat.S_IMODE((tmp_path / "other.md").stat().st_mode) == 0o640
    finally:
        os.umask(old)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_an_overwritten_file_keeps_its_mode(tmp_path):
    target = tmp_path / "run.sh"
    target.write_text("echo 1\n")
    target.chmod(0o750)
    tool = WriteFileTool(tmp_path)
    ReadFileTool(tmp_path, evidence=tool.evidence).run("run.sh")
    assert tool.run("run.sh", "echo 2\n").startswith("Wrote")
    assert stat.S_IMODE(target.stat().st_mode) == 0o750


# -- leaked tool-call markup ------------------------------------------------------------------

LEAK = (
    "## 2. Ventajas\n\n1. Bla.</think>Se me cortó el archivo; lo reescribo."
    "<tool_call>write_file<arg_key>content</arg_key><arg_value># Quark frente al mercado\n"
)


def test_write_with_leaked_markup_is_refused_once(tmp_path):
    tool = WriteFileTool(tmp_path)
    out = tool.run("doc.md", LEAK)
    assert out.startswith("Error: nothing written to doc.md") and "tool-call markup" in out
    assert not (tmp_path / "doc.md").exists()
    assert tool.run("doc.md", "# Clean\n").startswith("Wrote")
    # Meant on purpose (a parser's test fixture): the same call again goes through.
    tool2 = WriteFileTool(tmp_path)
    assert tool2.run("fixture.txt", LEAK).startswith("Error")
    assert tool2.run("fixture.txt", LEAK).startswith("Wrote")


@pytest.mark.parametrize(
    "markup",
    [
        "<tool_call>edit_file<arg_key>path</arg_key>",
        "<arg_key>content</arg_key>\n<arg_value>x",
        "<\uff5ctool\u2581calls\u2581begin\uff5c>",
        "<|tool_calls_section_begin|>",
    ],
)
def test_the_known_template_formats_are_caught(tmp_path, markup):
    assert WriteFileTool(tmp_path).run("a.md", f"text {markup} more").startswith("Error")


def test_ordinary_text_about_tags_is_written(tmp_path):
    for content in ["Use <tool_call> tags in Hermes.\n", "</think> ends reasoning.\n", "<arg_key> alone\n"]:
        (tmp_path / "ok.md").unlink(missing_ok=True)
        assert WriteFileTool(tmp_path).run("ok.md", content).startswith("Wrote"), content


def test_edit_with_leaked_markup_is_refused_but_existing_markup_is_fine(tmp_path):
    target = tmp_path / "doc.md"
    target.write_text("# Title\nend\n")
    tool = EditFileTool(tmp_path)
    ReadFileTool(tmp_path, evidence=tool.evidence).run("doc.md")
    out = tool.run("doc.md", old_text="end\n", new_text="end\n" + LEAK)
    assert out.startswith("Error: nothing written")
    assert target.read_text() == "# Title\nend\n"
    # A file that already holds such markup (a parser's fixture) can be edited elsewhere.
    fixture = tmp_path / "fixture.txt"
    fixture.write_text(LEAK + "tail\n", encoding="utf-8")
    ReadFileTool(tmp_path, evidence=tool.evidence).run("fixture.txt")
    assert tool.run("fixture.txt", old_text="tail\n", new_text="tail\n" + LEAK).startswith("Edited")


# -- search_files on one file -----------------------------------------------------------------


def test_search_files_takes_a_file(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "doc.md").write_text("alpha\nloop guard here\n")
    (tmp_path / "other.md").write_text("loop guard elsewhere\n")
    out = SearchFilesTool(tmp_path).run("loop guard", path="docs/doc.md", mode="content")
    assert "docs/doc.md:2:1: loop guard here" in out
    assert "other.md" not in out
    assert "is not a file or directory" in SearchFilesTool(tmp_path).run("x", path="missing.md")
