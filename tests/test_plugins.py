import pytest

from quark.plugins import (
    Plugin,
    build_plugin_tools,
    list_plugin_files,
    load_plugin,
    plugin_roots,
    scaffold_plugin,
)
from quark.tools import default_registry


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


def test_default_registry_registers_and_runs_plugin_tools(tmp_path):
    (tmp_path / "home" / "plugins").mkdir(parents=True)
    (tmp_path / "home" / "plugins" / "echo.py").write_text(VALID_PLUGIN)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    registry = default_registry(workspace=workspace, plugins_mode="auto", user_dir=tmp_path / "home")

    assert registry.execute("plugin_echo", {"text": "hi"}) == "echo: hi"
