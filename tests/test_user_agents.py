from pathlib import Path

from quark.providers.base import CompletionResult, Provider
from quark.tools.subagent import SIDE_AGENT_SYSTEM_PROMPT, SpawnAgentTool, build_subagent_tool
from quark.user_agents import AgentDefinition, agent_roots, discover_agents, parse_frontmatter

from test_subagent import init_git_repo


class RecordingProvider(Provider):
    name = "anthropic"

    def __init__(self, answer: str = "done"):
        super().__init__(api_key="fake", model="claude-sonnet-5-5")
        self.answer = answer
        self.calls: list[dict] = []

    def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
        self.calls.append({"model": self.model, "system": system, "tools": [t.name for t in tools]})
        return CompletionResult(content=self.answer)


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


CLAUDE_CODE_AGENT = """---
name: code-reviewer
description: Reviews code for quality and best practices
tools: Read, Glob, Grep
model: opus
color: blue
---

You are a code reviewer.
"""

AGY_AGENT = """---
name: doc-reviewer
description: "Reviews documentation changes"
tools:
  - read_file
  - run_command
subagent: true
mainAgent: false
model: flash
---
# System Prompt
You review documentation.
"""


def test_parse_frontmatter_handles_inline_flow_and_block_lists():
    fields, body = parse_frontmatter(
        "---\na: x, y\nb: [p, 'q']\nc:\n  - one\n  - \"two\"\nhooks:\n  PreToolUse:\n    matcher: x\n---\nbody\n"
    )
    assert fields["a"] == "x, y"
    assert fields["b"] == "[p, 'q']"
    assert fields["c"] == ["one", "two"]
    assert body == "body\n"


def test_parse_frontmatter_needs_it_on_the_first_line():
    assert parse_frontmatter("\n---\nname: x\n---\n") is None
    assert parse_frontmatter("---\nname: x\n") is None


def test_discovers_claude_code_and_agy_layouts(tmp_path):
    write(tmp_path / ".claude" / "agents" / "review" / "code-reviewer.md", CLAUDE_CODE_AGENT)
    write(tmp_path / ".agents" / "agents" / "doc-reviewer" / "agent.md", AGY_AGENT)
    write(tmp_path / ".agents" / "agents" / "README.md", "# My agents\n")

    agents = {a.name: a for a in discover_agents(agent_roots(tmp_path, tmp_path / "user", home=tmp_path / "home"))}

    assert set(agents) == {"code-reviewer", "doc-reviewer"}
    reviewer = agents["code-reviewer"]
    assert reviewer.tools == ["Read", "Glob", "Grep"]
    assert reviewer.model == "opus"
    assert reviewer.prompt == "You are a code reviewer."
    doc = agents["doc-reviewer"]
    assert doc.description == "Reviews documentation changes"
    assert doc.tools == ["read_file", "run_command"]
    assert doc.prompt.startswith("# System Prompt")


def test_name_falls_back_to_file_or_folder_name(tmp_path):
    root = tmp_path / "agents"
    write(root / "tester.md", "---\ndescription: Writes tests\n---\nWrite tests.\n")
    write(root / "fixer" / "agent.md", "---\ndescription: Fixes bugs\n---\nFix bugs.\n")

    assert sorted(a.name for a in discover_agents([root])) == ["fixer", "tester"]


def test_skips_invalid_and_main_agent_only_files(tmp_path):
    root = tmp_path / "agents"
    write(root / "no-description.md", "---\nname: x\n---\nbody\n")
    write(root / "colon.md", "---\nname: a:b\ndescription: d\n---\nbody\n")
    write(root / "main-only.md", "---\nname: m\ndescription: d\nsubagent: false\n---\nbody\n")
    write(root / "plain.md", "No frontmatter here.\n")

    assert discover_agents([root]) == []


def test_workspace_definitions_win_over_user_ones(tmp_path):
    workspace, user_dir, home = tmp_path / "ws", tmp_path / "quark", tmp_path / "home"
    write(workspace / ".agents" / "agents" / "helper.md", "---\nname: helper\ndescription: project\n---\nP\n")
    write(home / ".claude" / "agents" / "helper.md", "---\nname: Helper\ndescription: user\n---\nU\n")
    write(user_dir / "agents" / "other.md", "---\nname: other\ndescription: user-wide\n---\nO\n")

    agents = {a.name.lower(): a for a in discover_agents(agent_roots(workspace, user_dir, home=home))}

    assert agents["helper"].description == "project"
    assert agents["other"].description == "user-wide"


def test_tool_names_from_every_vocabulary_map_onto_quark_tools():
    available = ["read_file", "list_dir", "search_files", "write_file", "edit_file", "web_search"]
    reviewer = AgentDefinition("r", "d", "p", tools=["Read", "Grep", "Glob", "Bash", "Frobnicate"])
    allowed, unknown = reviewer.allowed_tools(available)
    assert allowed == ["read_file", "list_dir", "search_files"]
    assert unknown == ["Frobnicate"]

    everything_but_writes = AgentDefinition("r", "d", "p", disallowed_tools=["Write", "Edit"])
    allowed, _ = everything_but_writes.allowed_tools(available)
    assert allowed == ["read_file", "list_dir", "search_files", "web_search"]


def test_model_aliases_resolve_per_provider():
    assert AgentDefinition("a", "d", "p", model="opus").resolve_model("anthropic") == "claude-opus-5-5"
    assert AgentDefinition("a", "d", "p", model="flash").resolve_model("anthropic") is None
    assert AgentDefinition("a", "d", "p", model="flash").resolve_model("gemini") == "gemini-2.5-flash"
    assert AgentDefinition("a", "d", "p", model="inherit").resolve_model("anthropic") is None
    assert AgentDefinition("a", "d", "p", model="gpt-5").resolve_model("openai") == "gpt-5"


def test_spawn_agent_lists_named_agents_in_its_schema(tmp_path):
    write(tmp_path / ".claude" / "agents" / "code-reviewer.md", CLAUDE_CODE_AGENT)

    tool = build_subagent_tool(tmp_path, RecordingProvider(), "auto", user_dir=tmp_path / "user")

    assert tool.parameters["properties"]["agent"]["enum"] == ["code-reviewer"]
    assert "code-reviewer: Reviews code for quality" in tool.description
    # The class-level schema stays untouched for tools built without named agents.
    assert "agent" not in SpawnAgentTool.parameters["properties"]


def test_spawn_agent_without_definitions_keeps_the_plain_schema(tmp_path):
    tool = build_subagent_tool(tmp_path, RecordingProvider(), "auto", user_dir=tmp_path / "user")
    assert "agent" not in tool.parameters["properties"]


def test_named_agent_runs_with_its_prompt_tools_and_model(tmp_path):
    init_git_repo(tmp_path)
    provider = RecordingProvider(answer="Looks fine.")
    definition = AgentDefinition(
        "code-reviewer", "Reviews code", "You are a code reviewer.", tools=["Read", "Grep"], model="opus"
    )
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True, agents=[definition])

    output = tool.run(task="review README.md", agent="Code-Reviewer")

    assert "Looks fine." in output
    call = provider.calls[0]
    assert call["model"] == "claude-opus-5-5"
    assert call["system"].startswith("You are a code reviewer.")
    assert SIDE_AGENT_SYSTEM_PROMPT in call["system"]
    assert sorted(call["tools"]) == ["read_file", "search_files"]
    assert provider.model == "claude-sonnet-5-5"  # the main agent's model is untouched


def test_named_agent_notes_an_unusable_model_and_unknown_tools(tmp_path):
    init_git_repo(tmp_path)
    provider = RecordingProvider()
    definition = AgentDefinition("doc", "d", "p", tools=["read_file", "send_message"], model="flash")
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True, agents=[definition])

    output = tool.run(task="t", agent="doc")

    assert provider.calls[0]["model"] == "claude-sonnet-5-5"
    assert "send_message" in output
    assert "model 'flash' has no equivalent" in output


def test_named_agent_with_no_usable_tools_fails_clearly(tmp_path):
    init_git_repo(tmp_path)
    provider = RecordingProvider()
    tool = SpawnAgentTool(
        tmp_path, provider, confirm=lambda detail: True, agents=[AgentDefinition("x", "d", "p", tools=["Bash"])]
    )

    output = tool.run(task="t", agent="x")

    assert "has none of the tools" in output
    assert provider.calls == []


def test_unknown_agent_name_is_an_error_before_approval(tmp_path):
    asked = []
    tool = SpawnAgentTool(tmp_path, RecordingProvider(), confirm=lambda detail: asked.append(detail) or True)

    assert tool.run(task="t", agent="nope").startswith("Error: no subagent named 'nope'")
    assert asked == []


def test_approval_prompt_names_the_agent(tmp_path):
    asked = []
    tool = SpawnAgentTool(
        tmp_path,
        RecordingProvider(),
        confirm=lambda detail: asked.append(detail) and False,
        agents=[AgentDefinition("reviewer", "d", "p")],
    )

    tool.run(task="check it", agent="reviewer")

    assert asked == ["[reviewer] check it"]


def test_an_agent_file_cannot_raise_the_step_limit_above_a_build_turn(tmp_path, monkeypatch):
    """maxTurns comes with the project, maybe a cloned repository: 100000 must not let a side
    agent loop on a paid API longer than a Build turn would."""
    from quark import agent as agent_module
    from quark.message import ToolCall

    class LoopingProvider(RecordingProvider):
        def complete(self, messages, tools, system, on_delta=None) -> CompletionResult:
            n = len(self.calls)
            self.calls.append({"model": self.model})
            return CompletionResult(content="", tool_calls=[ToolCall(id=f"c{n}", name="read_file", arguments={"path": f"missing-{n}.txt"})])

    monkeypatch.setattr(agent_module, "MAX_TOOL_ITERATIONS", 5)
    init_git_repo(tmp_path)
    provider = LoopingProvider()
    definition = AgentDefinition("looper", "Loops", "Keep reading.", tools=["Read"], max_turns=100000)
    tool = SpawnAgentTool(tmp_path, provider, confirm=lambda detail: True, agents=[definition])

    tool.run(task="read everything", agent="looper")

    assert len(provider.calls) == 5
