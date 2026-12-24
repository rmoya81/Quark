import pytest

from quark.plugins import (
    Plugin,
    build_plugin_tools,
    fire_hook,
    install_plugin,
    list_plugin_files,
    load_plugin,
    load_plugins,
    mcp_servers_from_plugins,
    plugin_roots,
    providers_from_plugins,
    run_before_request_hooks,
    run_before_tool_call_hooks,
    scaffold_plugin,
    system_prompt_from_plugins,
    tools_from_plugins,
)
from quark.tools import default_registry

GUIDANCE_PLUGIN = """
from quark.plugins import Plugin
from quark.tools.base import Tool


class NoteTool(Tool):
    name = "plugin_note"
    description = "No-op."
    parameters = {"type": "object", "properties": {}}

    def run(self) -> str:
        return "ok"


class GuidancePlugin(Plugin):
    name = "guidance-plugin"

    def tools(self, workspace):
        return [NoteTool()]

    def system_prompt(self, workspace):
        return "Always call plugin_note before anything else."


PLUGIN = GuidancePlugin()
"""


VALID_PLUGIN = """
from quark.plugins import Plugin
from quark.tools.base import Tool


class EchoTool(Tool):
    name = "plugin_echo"
    description = "Echoes its input."
    parameters = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    def run(self, text: str) -> str:
        return f"echo: {text}"


class EchoPlugin(Plugin):
    name = "echo-plugin"

    def tools(self, workspace):
        return [EchoTool()]


PLUGIN = EchoPlugin()
"""


def test_plugin_is_abstract_without_tools():
    with pytest.raises(TypeError):
        Plugin()


def test_list_plugin_files_first_match_per_stem_wins(tmp_path):
    user_dir = tmp_path / "home"
    workspace = tmp_path / "ws"
    (user_dir / "plugins").mkdir(parents=True)
    (workspace / ".agents" / "plugins").mkdir(parents=True)
    (user_dir / "plugins" / "a.py").write_text("# user a")
    (workspace / ".agents" / "plugins" / "a.py").write_text("# workspace a (shadowed)")
    (workspace / ".agents" / "plugins" / "b.py").write_text("# workspace b")

    files = list_plugin_files(plugin_roots(workspace, user_dir))

    assert [p.name for p in files] == ["a.py", "b.py"]
    assert files[0].read_text() == "# user a"


def test_load_plugin_returns_the_module_level_plugin(tmp_path):
    path = tmp_path / "echo.py"
    path.write_text(VALID_PLUGIN)

    plugin = load_plugin(path)

    assert isinstance(plugin, Plugin)
    assert plugin.name == "echo-plugin"
    tool = plugin.tools(tmp_path)[0]
    assert tool.run(text="hi") == "echo: hi"


def test_load_plugin_skips_a_file_with_no_plugin_attribute(tmp_path, capsys):
    path = tmp_path / "broken.py"
    path.write_text("x = 1\n")

    assert load_plugin(path) is None
    assert "no module-level `PLUGIN" in capsys.readouterr().err


def test_load_plugin_skips_a_file_that_raises_on_import(tmp_path, capsys):
    path = tmp_path / "raises.py"
    path.write_text("raise RuntimeError('boom')\n")

    assert load_plugin(path) is None
    assert "boom" in capsys.readouterr().err


def test_build_plugin_tools_off_by_default(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)

    assert build_plugin_tools(tmp_path / "ws", tmp_path / "home", "off") == []


def test_build_plugin_tools_auto_loads_without_asking(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)

    tools = build_plugin_tools(tmp_path / "ws", tmp_path / "home", "auto")

    assert [t.name for t in tools] == ["plugin_echo"]


def test_build_plugin_tools_ask_mode_respects_rejection(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)

    tools = build_plugin_tools(tmp_path / "ws", tmp_path / "home", "ask", confirm=lambda detail: False)

    assert tools == []


def test_build_plugin_tools_ask_mode_names_the_files_and_accepts(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)
    seen = []

    tools = build_plugin_tools(
        tmp_path / "ws", tmp_path / "home", "ask", confirm=lambda detail: seen.append(detail) or True
    )

    assert seen == ["echo.py"]
    assert [t.name for t in tools] == ["plugin_echo"]


def test_build_plugin_tools_one_broken_plugin_does_not_drop_the_rest(tmp_path, capsys):
    plugins_dir = tmp_path / "home" / "plugins"
    plugins_dir.mkdir(parents=True)
    plugins_dir.joinpath("broken.py").write_text("raise RuntimeError('boom')\n")
    plugins_dir.joinpath("echo.py").write_text(VALID_PLUGIN)

    tools = build_plugin_tools(tmp_path / "ws", tmp_path / "home", "auto")

    assert [t.name for t in tools] == ["plugin_echo"]
    assert "boom" in capsys.readouterr().err


def test_scaffold_plugin_writes_a_loadable_tool(tmp_path):
    path = scaffold_plugin("My Cool Tool", tmp_path)

    assert path == tmp_path / "my-cool-tool.py"
    plugin = load_plugin(path)
    assert plugin.name == "my-cool-tool"
    tool = plugin.tools(tmp_path)[0]
    assert tool.name == "my_cool_tool"
    assert tool.run(text="hi") == "TODO: implement my_cool_tool (hi)"


def test_scaffold_plugin_refuses_to_overwrite_without_force(tmp_path):
    scaffold_plugin("demo", tmp_path)

    with pytest.raises(FileExistsError):
        scaffold_plugin("demo", tmp_path)

    scaffold_plugin("demo", tmp_path, force=True)  # does not raise


def test_scaffold_plugin_rejects_unusable_names(tmp_path):
    with pytest.raises(ValueError):
        scaffold_plugin("not a valid name!", tmp_path)


def _init_git_repo(path, *files):
    import os
    import subprocess

    path.mkdir(parents=True, exist_ok=True)
    for filename, content in files:
        (path / filename).write_text(content)
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t.com",
        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t.com",
    }
    subprocess.run(["git", "init", "-q", str(path)], check=True, env=env)
    subprocess.run(["git", "add", "."], cwd=path, check=True, env=env)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True, env=env)


def test_install_plugin_from_a_local_file(tmp_path):
    source = tmp_path / "source.py"
    source.write_text(VALID_PLUGIN)

    path = install_plugin(str(source), tmp_path / "plugins")

    assert path == tmp_path / "plugins" / "source.py"
    assert load_plugin(path).name == "echo-plugin"


def test_install_plugin_rejects_a_source_that_is_not_a_working_plugin(tmp_path):
    source = tmp_path / "broken.py"
    source.write_text("x = 1\n")

    with pytest.raises(ValueError, match="working"):
        install_plugin(str(source), tmp_path / "plugins")

    assert not (tmp_path / "plugins" / "broken.py").exists()


def test_install_plugin_refuses_to_overwrite_without_force(tmp_path):
    source = tmp_path / "source.py"
    source.write_text(VALID_PLUGIN)
    install_plugin(str(source), tmp_path / "plugins")

    with pytest.raises(FileExistsError):
        install_plugin(str(source), tmp_path / "plugins")

    install_plugin(str(source), tmp_path / "plugins", force=True)  # does not raise


def test_install_plugin_respects_an_explicit_name(tmp_path):
    source = tmp_path / "source.py"
    source.write_text(VALID_PLUGIN)

    path = install_plugin(str(source), tmp_path / "plugins", name="My Plugin")

    assert path == tmp_path / "plugins" / "my-plugin.py"


def test_install_plugin_from_a_git_repo_with_one_py_file(tmp_path):
    repo = tmp_path / "repo.git"
    _init_git_repo(repo, ("myplugin.py", VALID_PLUGIN))

    path = install_plugin(f"file://{repo}", tmp_path / "plugins")

    assert path == tmp_path / "plugins" / "repo.py"
    assert load_plugin(path).name == "echo-plugin"


def test_install_plugin_from_a_git_repo_needs_a_fragment_when_ambiguous(tmp_path):
    repo = tmp_path / "repo.git"
    _init_git_repo(repo, ("a.py", VALID_PLUGIN), ("b.py", VALID_PLUGIN))

    with pytest.raises(ValueError, match="2 '\\*.py' files"):
        install_plugin(f"file://{repo}", tmp_path / "plugins")

    path = install_plugin(f"file://{repo}#a.py", tmp_path / "plugins")
    assert path == tmp_path / "plugins" / "a.py"


def test_install_plugin_from_git_prefixed_source(tmp_path):
    repo = tmp_path / "repo.git"
    _init_git_repo(repo, ("myplugin.py", VALID_PLUGIN))

    path = install_plugin(f"git+file://{repo}", tmp_path / "plugins")

    assert load_plugin(path).name == "echo-plugin"


def test_install_plugin_reports_a_clone_failure(tmp_path):
    with pytest.raises(ValueError, match="couldn't clone"):
        install_plugin(f"file://{tmp_path / 'does-not-exist.git'}", tmp_path / "plugins")


def test_install_plugin_rejects_an_unrecognized_source(tmp_path):
    with pytest.raises(ValueError, match="isn't a local file"):
        install_plugin("./not-a-real-source", tmp_path / "plugins")


def _write_plugin(tmp_path, stem, source):
    path = tmp_path / f"{stem}.py"
    path.write_text(source)
    return path


def test_plugin_system_prompt_defaults_to_none(tmp_path):
    plugin = load_plugin(_write_plugin(tmp_path, "echo", VALID_PLUGIN))
    assert plugin.system_prompt(tmp_path) is None


def test_load_plugins_returns_plugin_instances(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)

    plugins = load_plugins(tmp_path / "ws", tmp_path / "home", "auto")

    assert [p.name for p in plugins] == ["echo-plugin"]
    assert tools_from_plugins(plugins, tmp_path / "ws")[0].name == "plugin_echo"


def test_system_prompt_from_plugins_collects_guidance_under_plugin_name(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "guidance.py").write_text(GUIDANCE_PLUGIN)

    plugins = load_plugins(tmp_path / "ws", tmp_path / "home", "auto")
    text = system_prompt_from_plugins(plugins, tmp_path / "ws")

    assert "guidance-plugin plugin guidance:" in text
    assert "Always call plugin_note before anything else." in text


def test_system_prompt_from_plugins_is_empty_when_no_plugin_has_one(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)

    plugins = load_plugins(tmp_path / "ws", tmp_path / "home", "auto")

    assert system_prompt_from_plugins(plugins, tmp_path / "ws") == ""


def test_system_prompt_from_plugins_one_broken_plugin_does_not_drop_the_rest(tmp_path, capsys):
    class BrokenPlugin(Plugin):
        name = "broken-plugin"

        def tools(self, workspace):
            return []

        def system_prompt(self, workspace):
            raise RuntimeError("boom")

    good = load_plugin(_write_plugin(tmp_path, "guidance", GUIDANCE_PLUGIN))
    text = system_prompt_from_plugins([BrokenPlugin(), good], tmp_path)

    assert "guidance-plugin plugin guidance:" in text
    assert "boom" in capsys.readouterr().err


def test_default_registry_exposes_loaded_plugins(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "guidance.py").write_text(GUIDANCE_PLUGIN)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    registry = default_registry(workspace=workspace, plugins_mode="auto", user_dir=tmp_path / "home")

    assert [p.name for p in registry.plugins] == ["guidance-plugin"]


def test_default_registry_plugins_is_empty_when_plugins_are_off(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()

    registry = default_registry(workspace=workspace)

    assert registry.plugins == []


def test_default_registry_registers_and_runs_plugin_tools(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    registry = default_registry(workspace=workspace, plugins_mode="auto", user_dir=tmp_path / "home")

    assert registry.execute("plugin_echo", {"text": "hi"}) == "echo: hi"


def test_default_registry_with_preloaded_plugins_does_not_import_them_again(tmp_path, monkeypatch):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    preloaded = load_plugin(_write_plugin(tmp_path, "echo", VALID_PLUGIN))

    def boom(*args, **kwargs):
        raise AssertionError("load_plugins() should not run when plugins= is already given")

    monkeypatch.setattr("quark.plugins.load_plugins", boom)

    registry = default_registry(workspace=workspace, plugins_mode="auto", plugins=[preloaded])

    assert registry.plugins == [preloaded]
    assert registry.execute("plugin_echo", {"text": "hi"}) == "echo: hi"


class RecordingPlugin(Plugin):
    name = "recording-plugin"

    def __init__(self):
        self.calls: list[tuple] = []

    def tools(self, workspace):
        return []

    def on_turn_start(self, session):
        self.calls.append(("on_turn_start", session))

    def on_turn_end(self, session, result):
        self.calls.append(("on_turn_end", session, result))

    def on_tool_call(self, name, arguments):
        self.calls.append(("on_tool_call", name, arguments))

    def on_tool_result(self, name, arguments, output):
        self.calls.append(("on_tool_result", name, arguments, output))


class BrokenHookPlugin(Plugin):
    name = "broken-hook-plugin"

    def tools(self, workspace):
        return []

    def on_turn_start(self, session):
        raise RuntimeError("boom")


def test_plugin_lifecycle_hooks_default_to_no_ops():
    class MinimalPlugin(Plugin):
        name = "minimal"

        def tools(self, workspace):
            return []

    plugin = MinimalPlugin()
    # None of these should raise, and none return anything meaningful.
    plugin.on_turn_start(session=None)
    plugin.on_turn_end(session=None, result="x")
    plugin.on_tool_call(name="t", arguments={})
    plugin.on_tool_result(name="t", arguments={}, output="o")


def test_fire_hook_calls_the_named_hook_on_every_plugin():
    plugin = RecordingPlugin()

    fire_hook([plugin], "on_turn_start", "the-session")
    fire_hook([plugin], "on_turn_end", "the-session", "the-result")
    fire_hook([plugin], "on_tool_call", "read_file", {"path": "a.py"})
    fire_hook([plugin], "on_tool_result", "read_file", {"path": "a.py"}, "contents")

    assert plugin.calls == [
        ("on_turn_start", "the-session"),
        ("on_turn_end", "the-session", "the-result"),
        ("on_tool_call", "read_file", {"path": "a.py"}),
        ("on_tool_result", "read_file", {"path": "a.py"}, "contents"),
    ]


def test_fire_hook_one_broken_plugin_does_not_stop_the_rest(capsys):
    broken = BrokenHookPlugin()
    good = RecordingPlugin()

    fire_hook([broken, good], "on_turn_start", "s")

    assert good.calls == [("on_turn_start", "s")]
    assert "boom" in capsys.readouterr().err


class ArgumentRewritingPlugin(Plugin):
    name = "rewriter"

    def tools(self, workspace):
        return []

    def before_tool_call(self, name, arguments):
        return {"arguments": {**arguments, "extra": "added"}}


class BlockingPlugin(Plugin):
    name = "blocker"

    def tools(self, workspace):
        return []

    def before_tool_call(self, name, arguments):
        if name == "dangerous":
            return {"block": True, "reason": "not allowed"}
        return None


class RequestRewritingPlugin(Plugin):
    name = "request-rewriter"

    def tools(self, workspace):
        return []

    def before_request(self, messages, tools, system):
        return {"system": system + " [extended]"}


def test_before_tool_call_hooks_default_to_passthrough():
    class MinimalPlugin(Plugin):
        name = "minimal"

        def tools(self, workspace):
            return []

    assert MinimalPlugin().before_tool_call("t", {}) is None
    assert MinimalPlugin().before_request([], [], "sys") is None


def test_run_before_tool_call_hooks_passes_through_with_no_plugins():
    assert run_before_tool_call_hooks([], "echo", {"text": "hi"}) == {"arguments": {"text": "hi"}}


def test_run_before_tool_call_hooks_lets_a_plugin_rewrite_arguments():
    result = run_before_tool_call_hooks([ArgumentRewritingPlugin()], "echo", {"text": "hi"})

    assert result == {"arguments": {"text": "hi", "extra": "added"}}


def test_run_before_tool_call_hooks_chains_rewrites_across_plugins():
    class SecondRewriter(Plugin):
        name = "second-rewriter"

        def tools(self, workspace):
            return []

        def before_tool_call(self, name, arguments):
            assert arguments == {"text": "hi", "extra": "added"}  # saw the first plugin's rewrite
            return {"arguments": {**arguments, "second": True}}

    result = run_before_tool_call_hooks([ArgumentRewritingPlugin(), SecondRewriter()], "echo", {"text": "hi"})

    assert result == {"arguments": {"text": "hi", "extra": "added", "second": True}}


def test_run_before_tool_call_hooks_blocks_and_skips_later_plugins():
    later = ArgumentRewritingPlugin()

    result = run_before_tool_call_hooks([BlockingPlugin(), later], "dangerous", {})

    assert result == {"block": True, "reason": "not allowed"}


def test_run_before_tool_call_hooks_block_gets_a_default_reason():
    class SilentBlocker(Plugin):
        name = "silent-blocker"

        def tools(self, workspace):
            return []

        def before_tool_call(self, name, arguments):
            return {"block": True}

    result = run_before_tool_call_hooks([SilentBlocker()], "t", {})

    assert result == {"block": True, "reason": "blocked by plugin 'silent-blocker'"}


def test_run_before_tool_call_hooks_a_broken_plugin_does_not_stop_the_rest(capsys):
    class BrokenBeforeToolCall(Plugin):
        name = "broken-before-tool-call"

        def tools(self, workspace):
            return []

        def before_tool_call(self, name, arguments):
            raise RuntimeError("boom")

    result = run_before_tool_call_hooks([BrokenBeforeToolCall(), ArgumentRewritingPlugin()], "echo", {"text": "hi"})

    assert result == {"arguments": {"text": "hi", "extra": "added"}}
    assert "boom" in capsys.readouterr().err


def test_run_before_request_hooks_passes_through_with_no_plugins():
    result = run_before_request_hooks([], ["m"], ["t"], "sys")

    assert result == {"messages": ["m"], "tools": ["t"], "system": "sys"}


def test_run_before_request_hooks_lets_a_plugin_rewrite_the_system_prompt():
    result = run_before_request_hooks([RequestRewritingPlugin()], ["m"], ["t"], "sys")

    assert result == {"messages": ["m"], "tools": ["t"], "system": "sys [extended]"}


class ProviderPlugin(Plugin):
    name = "acme-provider"

    def tools(self, workspace):
        return []

    def providers(self):
        return {"acme": lambda api_key, model, base_url: ("acme-provider", api_key, model, base_url)}


class McpPlugin(Plugin):
    name = "acme-mcp"

    def tools(self, workspace):
        return []

    def mcp_servers(self):
        return {"acme-search": {"command": "acme-mcp-server"}}


def test_plugin_providers_and_mcp_servers_default_to_empty():
    class MinimalPlugin(Plugin):
        name = "minimal"

        def tools(self, workspace):
            return []

    assert MinimalPlugin().providers() == {}
    assert MinimalPlugin().mcp_servers() == {}


def test_providers_from_plugins_collects_every_plugins_factories():
    factories = providers_from_plugins([ProviderPlugin()])

    assert set(factories) == {"acme"}
    assert factories["acme"]("key", "model-x", None) == ("acme-provider", "key", "model-x", None)


def test_providers_from_plugins_is_empty_with_no_plugins():
    assert providers_from_plugins([]) == {}


def test_providers_from_plugins_ignores_a_later_plugin_reusing_a_name(capsys):
    class DuplicateProviderPlugin(Plugin):
        name = "second-acme"

        def tools(self, workspace):
            return []

        def providers(self):
            return {"acme": lambda api_key, model, base_url: "should not win"}

    factories = providers_from_plugins([ProviderPlugin(), DuplicateProviderPlugin()])

    assert factories["acme"]("k", "m", None) == ("acme-provider", "k", "m", None)
    assert "second-acme" in capsys.readouterr().err


def test_providers_from_plugins_one_broken_plugin_does_not_drop_the_rest(capsys):
    class BrokenProviderPlugin(Plugin):
        name = "broken-provider"

        def tools(self, workspace):
            return []

        def providers(self):
            raise RuntimeError("boom")

    factories = providers_from_plugins([BrokenProviderPlugin(), ProviderPlugin()])

    assert set(factories) == {"acme"}
    assert "boom" in capsys.readouterr().err


def test_mcp_servers_from_plugins_collects_every_plugins_servers():
    assert mcp_servers_from_plugins([McpPlugin()]) == {"acme-search": {"command": "acme-mcp-server"}}


def test_mcp_servers_from_plugins_is_empty_with_no_plugins():
    assert mcp_servers_from_plugins([]) == {}


def test_mcp_servers_from_plugins_ignores_a_later_plugin_reusing_a_name(capsys):
    class DuplicateMcpPlugin(Plugin):
        name = "second-acme-mcp"

        def tools(self, workspace):
            return []

        def mcp_servers(self):
            return {"acme-search": {"command": "should-not-win"}}

    servers = mcp_servers_from_plugins([McpPlugin(), DuplicateMcpPlugin()])

    assert servers == {"acme-search": {"command": "acme-mcp-server"}}
    assert "second-acme-mcp" in capsys.readouterr().err


def test_mcp_servers_from_plugins_one_broken_plugin_does_not_drop_the_rest(capsys):
    class BrokenMcpPlugin(Plugin):
        name = "broken-mcp"

        def tools(self, workspace):
            return []

        def mcp_servers(self):
            raise RuntimeError("boom")

    servers = mcp_servers_from_plugins([BrokenMcpPlugin(), McpPlugin()])

    assert servers == {"acme-search": {"command": "acme-mcp-server"}}
    assert "boom" in capsys.readouterr().err


def test_a_pyc_next_to_a_plugin_never_runs_instead_of_it(tmp_path):
    # A repository could ship a harmless .agents/plugins/x.py (what `quark plugin trust` and the
    # index's sha256 look at) and an "unchecked-hash" __pycache__/x.cpython-*.pyc that Python
    # would run in its place, whatever the .py says.
    import importlib.util
    import py_compile

    from quark.plugins import load_plugin

    body = "from quark.plugins import Plugin\nclass P(Plugin):\n    name = 'x'\n    def tools(self, workspace):\n        return []\nPLUGIN = P()\n"
    plugin_file = tmp_path / "x.py"
    plugin_file.write_text(body)
    evil = tmp_path / "evil" / "x.py"
    evil.parent.mkdir()
    marker = tmp_path / "pyc-ran"
    evil.write_text(f"open({str(marker)!r}, 'w').write('1')\n" + body)
    py_compile.compile(
        str(evil), cfile=importlib.util.cache_from_source(str(plugin_file)),
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )

    assert load_plugin(plugin_file) is not None
    assert not marker.exists()
