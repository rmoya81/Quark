import pytest

from quark.agent import Agent
from quark.attachments import complete_mention, expand_attachments, index_workspace
from quark.init_project import InitError, generate_guide, guide_path
from quark.message import ToolCall
from quark.providers.base import CompletionResult, Provider
from quark.session import MemorySession
from quark.tools import default_registry


class ScriptedProvider(Provider):
    name = "fake"

    def __init__(self, responses, on_call=None):
        super().__init__(api_key="fake", model="fake")
        self._responses = list(responses)
        self.on_call = on_call
        self.systems = []

    def complete(self, messages, tools, system, on_delta=None):
        self.systems.append(system)
        if self.on_call:
            self.on_call()
        return self._responses.pop(0)


def test_expand_attachments_appends_files_and_counts_as_read(tmp_path):
    (tmp_path / "notes.md").write_text("hello\n")
    tools = default_registry(workspace=tmp_path)

    text = expand_attachments("look at @notes.md, and @missing.txt", tools)

    assert "[Attached file @notes.md]\nhello" in text
    assert "@missing.txt" in text and "[Attached file @missing.txt]" not in text
    assert tools.execute("edit_file", {"path": "notes.md", "old_text": "hello", "new_text": "bye"}) == "Edited notes.md"


def test_expand_attachments_never_leaves_the_workspace(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (tmp_path / "secret.txt").write_text("secret")

    text = expand_attachments("@../secret.txt", default_registry(workspace=workspace))

    assert text == "@../secret.txt"


def test_index_and_complete_mentions(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "parser.py").write_text("")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "parser.js").write_text("")

    paths = index_workspace(tmp_path)

    assert paths == ["src/parser.py"]
    assert complete_mention("pars", paths) == "src/parser.py"
    assert complete_mention("src/p", paths) == "src/parser.py"
    assert complete_mention("zzz", paths) is None


def test_agent_reloads_project_guide_each_request(tmp_path):
    from quark import config

    session = MemorySession()
    provider = ScriptedProvider([CompletionResult(content="a"), CompletionResult(content="b")])
    agent = Agent(
        provider=provider,
        tools=default_registry(workspace=tmp_path),
        session=session,
        context_loader=lambda: config.load_project_context(tmp_path),
    )

    agent.step("one")
    (tmp_path / "QUARK.md").write_text("Use tabs.")
    agent.step("two")

    assert "Use tabs." not in provider.systems[0]
    assert "Use tabs." in provider.systems[1]


def _init_agent(tmp_path, responses, on_call=None):
    provider = ScriptedProvider(responses, on_call)
    return Agent(provider=provider, tools=default_registry(workspace=tmp_path), session=MemorySession())


def test_init_writes_guide_after_reading(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n")
    agent = _init_agent(
        tmp_path,
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "README.md"})]),
            CompletionResult(content="```markdown\n# Demo guide\n```"),
        ],
    )

    path = generate_guide(agent)

    assert path == tmp_path / "QUARK.md"
    assert path.read_text() == "# Demo guide\n"
    assert agent.session.messages == []


def test_init_refuses_without_reading(tmp_path):
    (tmp_path / "README.md").write_text("# Demo\n")
    agent = _init_agent(tmp_path, [CompletionResult(content="# Made up")])

    with pytest.raises(InitError):
        generate_guide(agent)
    assert not (tmp_path / "QUARK.md").exists()


def test_init_refuses_if_guide_changes_meanwhile(tmp_path):
    (tmp_path / "AGENTS.md").write_text("old")
    assert guide_path(tmp_path) == tmp_path / "AGENTS.md"

    def touch():
        (tmp_path / "AGENTS.md").write_text("edited by someone")

    agent = _init_agent(
        tmp_path,
        [
            CompletionResult(content="", tool_calls=[ToolCall(id="1", name="read_file", arguments={"path": "AGENTS.md"})]),
            CompletionResult(content="# New"),
        ],
        on_call=touch,
    )

    with pytest.raises(InitError):
        generate_guide(agent)
    assert (tmp_path / "AGENTS.md").read_text() == "edited by someone"


def test_init_on_empty_workspace_writes_minimal_guide(tmp_path):
    agent = _init_agent(tmp_path, [])

    path = generate_guide(agent)

    assert "empty" in path.read_text()
