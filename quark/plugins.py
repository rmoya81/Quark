"""Typed Python plugins: the extension point for someone who needs more than a skill
(text) or an MCP server (a separate process) and is willing to write Python that runs
inside Quark's own process.

A plugin is a `*.py` file directly under `~/.quark/plugins/` or the workspace's
`.agents/plugins/`, defining one module-level `PLUGIN = MyPlugin()`:

    from quark.plugins import Plugin
    from quark.tools.base import Tool

    class WordCountTool(Tool):
        name = "word_count"
        description = "Count words in a string."
        parameters = {
            "type": "object",
            "properties": {"text": {"type": "string"}},
            "required": ["text"],
        }

        def run(self, text: str) -> str:
            return str(len(text.split()))

    class MyPlugin(Plugin):
        name = "word-count"

        def tools(self, workspace):
            return [WordCountTool()]

    PLUGIN = MyPlugin()

A plugin can also override `system_prompt(self, workspace) -> str | None` to add its
own instructions to the agent's system prompt (e.g. how/when the model should use the
tools it just contributed) — most plugins only need `tools()`; this is for the rarer
case where a bare tool description isn't enough context for the model to use it well.

A plugin's code runs in Quark's own process with its full permissions the instant the
file is imported — unlike a skill or an MCP call, there's no per-call approval the
model can be asked for, since importing *is* running it. That's why --plugins-mode is
off by default, and why `ask` mode asks before importing anything, naming the files it
found: only enable plugins you wrote yourself or fully trust.

`quark plugin install <source>` fetches someone else's plugin instead of writing your
own: a local file, an http(s) URL to a `*.py` file, or a git repo (`#path/to/plugin.py`
if it isn't exactly one `*.py` file at the repo's root). It's written into
`~/.quark/plugins/` (or the workspace's `.agents/plugins/` with `--project`) only after
it imports cleanly and defines a real `PLUGIN` — same trust model as any other plugin,
it still needs `--plugins-mode` to actually load.

A plugin can also register a provider or an MCP server instead of (or alongside) tools —
override `providers(self) -> dict[str, factory]` to make a name selectable with
`--provider`, or `mcp_servers(self) -> dict[str, dict]` to contribute extra `mcpServers`-
shaped entries. Both default to `{}` and are read once, while plugins load, well before
any tool runs.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import urllib.request
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .tools.approval import ApprovalCallback, stdin_approver

if TYPE_CHECKING:
    from .providers.base import Provider
    from .session import Session

    ProviderFactory = Callable[[str, str, str | None], Provider]
from .tools.base import Tool

PLUGIN_QUESTION = "Load plugins?"
MAX_PLUGINS = 16
GIT_PREFIXES = ("git+", "github.com/", "https://github.com/", "http://github.com/")

PLUGIN_TEMPLATE = '''"""{name} plugin for Quark. Registered with --plugins-mode ask|auto."""

from quark.plugins import Plugin
from quark.tools.base import Tool


class {class_name}Tool(Tool):
    name = "{tool_name}"
    description = "Describe what this tool does and when the model should call it."
    parameters = {{
        "type": "object",
        "properties": {{
            "text": {{"type": "string", "description": "Describe this argument."}},
        }},
        "required": ["text"],
    }}

    def run(self, text: str) -> str:
        return f"TODO: implement {{self.name}} ({{text}})"


class {class_name}Plugin(Plugin):
    name = "{name}"

    def tools(self, workspace):
        return [{class_name}Tool()]


PLUGIN = {class_name}Plugin()
'''


PANEL_TEMPLATE = '''"""{name} plugin for Quark, with a panel of its own.

The panel shows beside the conversation in quark web and the desktop app (Panels, in the
sidebar), and in the terminal with `/panel {panel_id}`. Its page runs isolated, with no network:
it reaches Python only through the actions below (`await quark.call("name", {{...}})`).
Registered with --plugins-mode ask|auto.
"""

from pathlib import Path

from quark.plugins import Panel, Plugin

PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  /* The app's colours and fonts are CSS variables: --bg, --text, --muted, --accent, --border... */
  body {{ padding: 12px 14px; }}
  li {{ padding: 4px 0; }}
  button {{ border: 1px solid var(--border); background: var(--surface); color: var(--text);
           border-radius: var(--radius); padding: 4px 10px; cursor: pointer; }}
</style></head>
<body>
  <p id="summary">Loading…</p>
  <ul id="list"></ul>
  <button id="ask">Ask Quark about it</button>
<script>
  async function load() {{
    const data = await quark.call("summary");             // runs summary() in Python
    document.getElementById("summary").textContent = data.headline;
    document.getElementById("list").replaceChildren(...data.items.map((item) => {{
      const li = document.createElement("li"); li.textContent = item; return li;  // text, never HTML
    }}));
  }}
  document.getElementById("ask").onclick = () =>
    quark.suggest("Describe this project's folder layout in a few lines.");  // the user still sends it
  quark.on("turn_end", load);                              // Quark finished an answer
  quark.on("push", load);                                  // the plugin's Python called panel.push()
  load().catch((err) => (document.getElementById("summary").textContent = err.message));
</script>
</body></html>"""


class {class_name}Plugin(Plugin):
    name = "{name}"

    def tools(self, workspace):
        return []  # a plugin can be only a panel

    def panels(self, workspace: Path):
        def summary(args: dict) -> dict:
            # Replace this with what your panel is for. It runs in Quark's own process.
            entries = sorted(p.name for p in workspace.iterdir() if not p.name.startswith("."))
            return {{"headline": f"{{len(entries)}} entries in {{workspace.name}}", "items": entries[:50]}}

        def as_text() -> str:  # the terminal's version (Markdown), for /panel {panel_id}
            data = summary({{}})
            return data["headline"] + "\\n\\n" + "\\n".join(f"- {{item}}" for item in data["items"])

        return [Panel("{panel_id}", "{title}", PAGE, actions={{"summary": summary}}, text=as_text)]


PLUGIN = {class_name}Plugin()
'''


def scaffold_plugin(name: str, directory: Path, force: bool = False, panel: bool = False) -> Path:
    """Writes a starter plugin file named after `name` into `directory`, filled in
    from PLUGIN_TEMPLATE (PANEL_TEMPLATE with `panel`). Raises FileExistsError if it's
    already there and not `force`, and ValueError for a name that wouldn't make a valid
    filename/class."""
    stem = name.strip().lower().replace(" ", "-").replace("_", "-")
    if not stem or not all(c.isalnum() or c == "-" for c in stem):
        raise ValueError(f"'{name}' isn't a usable plugin name (letters, digits, '-' only)")
    path = directory / f"{stem}.py"
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists")
    class_name = "".join(part.capitalize() for part in stem.split("-"))
    tool_name = stem.replace("-", "_")
    directory.mkdir(parents=True, exist_ok=True)
    if panel:
        title = " ".join(part.capitalize() for part in stem.split("-"))
        text = PANEL_TEMPLATE.format(name=stem, class_name=class_name, panel_id=tool_name.replace("_", "-"), title=title)
    else:
        text = PLUGIN_TEMPLATE.format(name=stem, class_name=class_name, tool_name=tool_name)
    path.write_text(text)
    return path


def _fetch_plugin_source(source: str) -> str:
    """Returns the plugin's raw `*.py` text from `source`: a local file path, an http(s) URL
    ending in `.py`, or a git repo (optionally `#path/to/plugin.py` to pick one file out of it,
    needed whenever the repo doesn't have exactly one `*.py` at its root)."""
    repo_url, _, fragment = source.removeprefix("git+").partition("#")
    if repo_url.startswith(GIT_PREFIXES) or repo_url.endswith(".git"):
        # A bare "host/path" shorthand (no scheme, not a local path or an scp-like git@
        # address) needs a scheme for `git clone` to treat it as a URL rather than a path.
        if "://" not in repo_url and not repo_url.startswith(("/", "~", "git@")):
            repo_url = f"https://{repo_url}"
        with tempfile.TemporaryDirectory() as tmp:
            clone = subprocess.run(
                ["git", "clone", "--depth", "1", "-q", repo_url, tmp], capture_output=True, text=True
            )
            if clone.returncode != 0:
                raise ValueError(f"couldn't clone '{repo_url}': {clone.stderr.strip()}")
            if fragment:
                candidate = Path(tmp) / fragment
                if not candidate.is_file():
                    raise ValueError(f"'{fragment}' isn't a file in {repo_url}")
            else:
                found = sorted(Path(tmp).glob("*.py"))
                if len(found) != 1:
                    raise ValueError(
                        f"{repo_url} has {len(found)} '*.py' files at its root; "
                        f"pick one with '{source}#path/to/plugin.py'"
                    )
                candidate = found[0]
            return candidate.read_text()
    if source.startswith("http://") or source.startswith("https://"):
        if not source.endswith(".py"):
            raise ValueError(f"'{source}' doesn't look like a *.py file or a git repo")
        with urllib.request.urlopen(source, timeout=30) as response:  # noqa: S310 - a URL the user gave us
            return response.read().decode("utf-8")
    path = Path(source).expanduser()
    if not path.is_file():
        raise ValueError(f"'{source}' isn't a local file, an http(s) URL to a *.py file, or a git repo")
    return path.read_text()


def install_plugin(source: str, directory: Path, name: str | None = None, force: bool = False) -> Path:
    """Fetches a plugin from `source` (see `_fetch_plugin_source`) and writes it into
    `directory` as `<name>.py` — `name` defaults to the source's own filename (or the repo
    name, for a git source with no '#fragment'), slugified the same way `scaffold_plugin`
    does. Validates it with `load_plugin()` before keeping it: a file that doesn't actually
    define a working `PLUGIN` is removed instead of being left installed half-broken."""
    text = _fetch_plugin_source(source)
    if name is None:
        repo_url, _, fragment = source.removeprefix("git+").partition("#")
        stem = Path(fragment).stem if fragment else Path(repo_url.rstrip("/")).stem.removesuffix(".git")
        name = stem
    stem = name.strip().lower().replace(" ", "-").replace("_", "-")
    if not stem or not all(c.isalnum() or c == "-" for c in stem):
        raise ValueError(f"'{name}' isn't a usable plugin name (letters, digits, '-' only)")
    path = directory / f"{stem}.py"
    if path.exists() and not force:
        raise FileExistsError(f"{path} already exists")
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    if load_plugin(path) is None:
        path.unlink()
        raise ValueError(f"'{source}' doesn't define a working `PLUGIN = YourPlugin()` — see stderr above")
    return path


MAX_PANELS = 8  # per plugin
MAX_PANEL_HTML = 512 * 1024  # characters of a panel's page
PANEL_ID_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-_")


class Panel:
    """A page a plugin shows in quark web and the desktop app (not in the terminal), beside
    the conversation: a list, a dashboard, a form. See `Plugin.panels()`.

    `html` is the page (a string, or a Path to read it from each time it's opened). It runs
    in a sandboxed frame with no network and an origin of its own: it can't read the page
    around it, the sign-in cookie or the phone's key, can't reach Quark's API or any other
    server, and can't open windows or leave its frame. All it can do is talk to Quark through
    `window.quark`, which only offers:

      await quark.call("action", {...})  runs one of this panel's `actions` (Python, below)
                                          and returns what it returned (JSON)
      quark.on("turn_end", fn)           Quark finished answering (also "theme", "push")
      quark.suggest("text")              puts text in the message box, if it's empty; only
                                          the user can send it
      quark.theme                        "light" or "dark"; the app's colours are CSS
                                          variables: --bg, --fg, --muted, --accent, --border…

    `actions` maps a name to a Python function taking one dict (the arguments the page
    passed) and returning something JSON can carry. Like the rest of the plugin, they run
    in Quark's own process, with the plugin's full trust (see the module docstring): the
    sandbox is for the page, which is where a plugin would show what it read from files or
    the web. `push(data)` sends `data` to the open page as a "push" event, e.g. from a hook.

    `text`, optional, is the terminal's version: a function returning Markdown, shown beside
    the conversation in `quark tui` with `/panel <id>`, read again after each answer and on
    every `push()`. Without it the panel only exists in quark web and the desktop app.
    """

    def __init__(
        self,
        id: str,
        title: str,
        html: "str | Path",
        actions: dict[str, Callable[[dict], object]] | None = None,
        icon: str = "panel",
        text: Callable[[], str] | None = None,
    ):
        if not id or len(id) > 40 or not set(id) <= PANEL_ID_CHARS:
            raise ValueError(f"panel id '{id}' must be 1-40 of a-z, 0-9, '-' or '_'")
        self.id = id
        self.title = str(title)[:60] or id
        self.html = html
        self.actions = dict(actions or {})
        self.icon = icon
        self.text = text
        self._listeners: list[Callable[[object], None]] = []

    def page(self) -> str:
        text = self.html.read_text(encoding="utf-8") if isinstance(self.html, Path) else str(self.html)
        if len(text) > MAX_PANEL_HTML:
            raise ValueError(f"panel '{self.id}' is too large ({len(text)} characters, at most {MAX_PANEL_HTML})")
        return text

    def push(self, data: object) -> None:
        """Sends `data` (anything JSON can carry) to this panel wherever it's open."""
        for listener in list(self._listeners):
            try:
                listener(data)
            except Exception as exc:  # noqa: BLE001 - a front end gone mustn't break the plugin
                print(f"Panel '{self.id}': {exc}", file=sys.stderr)


class Plugin(ABC):
    """Base class for a Quark plugin. See the module docstring for a minimal example."""

    name: str = ""

    @abstractmethod
    def tools(self, workspace: Path) -> list[Tool]:
        """Additional Tool instances this plugin contributes."""

    def system_prompt(self, workspace: Path) -> str | None:
        """Extra instructions appended to the agent's system prompt, under this
        plugin's name (see `system_prompt_from_plugins()`). None (the default) adds
        nothing — most plugins only need `tools()`."""
        return None

    def panels(self, workspace: Path) -> list[Panel]:
        """Pages this plugin shows in quark web and the desktop app (see `Panel`). None by
        default; a plugin can be only panels, with `tools()` returning []."""
        return []

    # Lifecycle hooks — all optional, all no-ops by default. Observation points, not
    # interception: none of these can change, cancel or replace what's happening
    # (contrast a plugin's own Tool, which the model chooses to call and whose
    # output genuinely feeds back into the conversation). Called from Agent.step()'s
    # own thread; a long-running hook delays the turn, and an exception is caught
    # and logged by fire_hook() rather than stopping the agent — see its docstring.

    def on_turn_start(self, session: "Session") -> None:
        """Called once at the start of Agent.step(), before the model is asked anything."""

    def on_turn_end(self, session: "Session", result: str) -> None:
        """Called once at the end of Agent.step(), with its final reply text (the
        same string step() returns, including a cancelled/truncated/stopped one)."""

    def on_tool_call(self, name: str, arguments: dict) -> None:
        """Called just before a tool runs (after approval, if the tool needs it)."""

    def on_tool_result(self, name: str, arguments: dict, output: str) -> None:
        """Called just after a tool runs, with its (already truncated, secret-redacted)
        output — the same string that goes into the tool-result message."""

    # Intercepting hooks — optional, return None to leave things alone. Unlike the on_*
    # hooks above, these genuinely change what happens: a plugin can rewrite a tool
    # call's arguments, block it outright, or rewrite the request before it reaches the
    # provider. A badly-behaved plugin can break the turn this way, which is exactly why
    # --plugins-mode defaults to off — see the module docstring.

    def before_tool_call(self, name: str, arguments: dict) -> dict | None:
        """Called just before `on_tool_call`, with the chance to change what actually
        runs. Return None to leave the call alone, `{"arguments": {...}}` to replace its
        arguments, or `{"block": True, "reason": "..."}` to stop it from running at all
        — its result becomes that reason, reported to the model as an error. When more
        than one plugin defines this hook, each sees the previous plugin's override."""
        return None

    def before_request(self, messages: list, tools: list, system: str) -> dict | None:
        """Called just before a request is sent to the provider. Return None to leave it
        alone, or a dict with any of "messages"/"tools"/"system" to override that value
        for this request only. Chained like `before_tool_call`."""
        return None

    # Registration hooks — contribute things Quark itself knows how to build (a
    # provider, an MCP server), rather than something the plugin builds itself (a
    # Tool). Called once, while plugins are loaded, well before any tool runs.

    def providers(self) -> dict[str, "ProviderFactory"]:
        """Extra providers this plugin makes selectable with `--provider <name>`.
        Each factory takes the same (api_key, model, base_url) a built-in provider's
        `get_provider()` call would get — a plugin provider is never asked for a
        Quark-managed API key (see `PROVIDERS_WITHOUT_REQUIRED_KEY`), so a factory
        that needs credentials reads its own environment variable, the same way
        `BedrockProvider` does. Empty dict (the default) contributes none."""
        return {}

    def mcp_servers(self) -> dict[str, dict]:
        """Extra MCP server configs this plugin contributes, keyed by server name,
        each value shaped like one entry of `mcpServers` in `mcp.json` (e.g.
        `{"command": "npx", "args": [...]}`). Merged in only where the user's own
        `mcp.json` doesn't already define that name — a plugin can add a server, not
        override one the user configured themselves. Empty dict (the default)
        contributes none."""
        return {}


def plugin_roots(workspace: Path, user_dir: Path) -> list[Path]:
    return [user_dir / "plugins", workspace / ".agents" / "plugins"]


def list_plugin_files(roots: list[Path]) -> list[Path]:
    """Candidate plugin files under `roots` (not recursive, not yet imported), first
    match per filename stem wins, at most MAX_PLUGINS."""
    files: dict[str, Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.glob("*.py")):
            if path.stem not in files:
                files[path.stem] = path
                if len(files) >= MAX_PLUGINS:
                    return list(files.values())
    return list(files.values())


# --- trusting a project's plugins -----------------------------------------------------------
# Same idea as a project's hooks (hooks.py): what's trusted is the exact content of every plugin
# file in the project's .agents/plugins/, recorded per project folder. Any change (a git pull,
# the agent editing one, a new file) makes them untrusted again until approved anew.


def trusted_plugins_path(user_dir: Path) -> Path:
    return user_dir / "trusted-plugins.json"


def is_project_plugin(path: Path, workspace: Path, user_dir: Path) -> bool:
    user_root, project_root = plugin_roots(workspace, user_dir)
    return path.parent.resolve() == project_root.resolve() and project_root.resolve() != user_root.resolve()


def project_plugin_files(workspace: Path, user_dir: Path) -> list[Path]:
    """The project's plugin files that would load (not shadowed by a user plugin of that name)."""
    return [p for p in list_plugin_files(plugin_roots(workspace, user_dir)) if is_project_plugin(p, workspace, user_dir)]


def _project_digest(workspace: Path, user_dir: Path) -> str | None:
    """A hash of every project plugin file's name and content; None if there are none."""
    _, project_root = plugin_roots(workspace, user_dir)
    if not project_root.is_dir():
        return None
    files = sorted(project_root.glob("*.py"))
    if not files:
        return None
    digest = hashlib.sha256()
    for path in files:
        try:
            data = path.read_bytes()
        except OSError:
            data = b"\0unreadable"
        digest.update(path.name.encode("utf-8") + b"\0" + hashlib.sha256(data).digest())
    return digest.hexdigest()


def _load_plugin_trust(user_dir: Path) -> dict:
    try:
        data = json.loads(trusted_plugins_path(user_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_plugin_trust(user_dir: Path, store: dict) -> None:
    path = trusted_plugins_path(user_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(store, indent=2) + "\n", encoding="utf-8")
    os.replace(temp, path)


def project_plugins_trusted(workspace: Path, user_dir: Path) -> bool:
    digest = _project_digest(workspace, user_dir)
    return digest is not None and _load_plugin_trust(user_dir).get(str(Path(workspace).resolve())) == digest


def trust_project_plugins(workspace: Path, user_dir: Path) -> bool:
    """Trusts the project's plugin files exactly as they are now. False if it has none."""
    digest = _project_digest(workspace, user_dir)
    if digest is None:
        return False
    store = _load_plugin_trust(user_dir)
    store[str(Path(workspace).resolve())] = digest
    _save_plugin_trust(user_dir, store)
    return True


def untrust_project_plugins(workspace: Path, user_dir: Path) -> bool:
    store = _load_plugin_trust(user_dir)
    if store.pop(str(Path(workspace).resolve()), None) is None:
        return False
    _save_plugin_trust(user_dir, store)
    return True


def load_plugin(path: Path) -> Plugin | None:
    """Imports `path` and returns its module-level `PLUGIN`. None (with a warning on
    stderr, never an exception) if it fails to import or doesn't define a valid one —
    one broken plugin file must not stop Quark from starting."""
    module_name = f"quark._plugin_{path.stem}_{abs(hash(str(path)))}"
    try:
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError("could not load this file as a Python module")
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        finally:
            sys.modules.pop(module_name, None)
        plugin = getattr(module, "PLUGIN", None)
        if not isinstance(plugin, Plugin):
            print(f"Skipped plugin '{path.name}': no module-level `PLUGIN = YourPlugin()` instance", file=sys.stderr)
            return None
        return plugin
    except Exception as exc:  # noqa: BLE001 - a broken plugin must not crash Quark
        print(f"Skipped plugin '{path.name}': {exc}", file=sys.stderr)
        return None


def load_plugins(workspace: Path, user_dir: Path, mode: str, confirm: ApprovalCallback | None = None) -> list[Plugin]:
    """off: nothing is even looked for. ask/auto: finds candidate files first (safe,
    no import yet); `ask` then asks for approval by filename before importing any of
    them; `auto` imports them directly, except a project's own (`.agents/plugins/`),
    which need `quark plugin trust` first (see `project_plugins_trusted()`). Importing is the only step with side effects
    (see the module docstring) — everything after this is just calling methods on
    the `Plugin` instances it returns, e.g. with `tools_from_plugins()` or
    `system_prompt_from_plugins()`."""
    if mode == "off":
        return []
    files = list_plugin_files(plugin_roots(workspace, user_dir))
    if mode == "auto":
        # A project's own plugins come with the repository: cloning one and opening it must
        # not run its code. Without asking, they load only once trusted as they are now.
        project = [path for path in files if is_project_plugin(path, workspace, user_dir)]
        if project and not project_plugins_trusted(workspace, user_dir):
            files = [path for path in files if path not in project]
            print(
                f"Not loading this project's plugins ({', '.join(p.name for p in project)}): "
                "look at them, then trust them with `quark plugin trust`.",
                file=sys.stderr,
            )
    if not files:
        return []
    if mode == "ask":
        confirm = confirm or stdin_approver(PLUGIN_QUESTION, "--plugins-mode auto")
        if not confirm(", ".join(path.name for path in files)):
            return []
    plugins = []
    for path in files:
        plugin = load_plugin(path)
        if plugin is not None:
            plugins.append(plugin)
    return plugins


def tools_from_plugins(plugins: list[Plugin], workspace: Path) -> list[Tool]:
    """Every tool every plugin in `plugins` contributes. Each plugin's `tools()` runs
    in its own try/except, so one plugin failing to provide tools doesn't drop the
    rest."""
    tools: list[Tool] = []
    for plugin in plugins:
        try:
            tools.extend(plugin.tools(workspace))
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash Quark
            print(f"Plugin '{plugin.name}' failed to provide tools: {exc}", file=sys.stderr)
    return tools


def system_prompt_from_plugins(plugins: list[Plugin], workspace: Path) -> str:
    """Every plugin's `system_prompt()` that returned something, joined under its
    plugin name, e.g. for the agent's system prompt (see `Agent.full_system_prompt()`).
    Empty string if no plugin has any (the common case). Each plugin's call runs in
    its own try/except, matching `tools_from_plugins()`."""
    sections = []
    for plugin in plugins:
        try:
            text = plugin.system_prompt(workspace)
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash Quark
            print(f"Plugin '{plugin.name}' failed to provide a system prompt: {exc}", file=sys.stderr)
            continue
        if text:
            sections.append(f"{plugin.name} plugin guidance:\n{text}")
    return "\n\n".join(sections)


def panels_from_plugins(plugins: list[Plugin], workspace: Path) -> dict[tuple[str, str], tuple[Plugin, Panel]]:
    """Every panel every plugin offers, keyed by (plugin name, panel id). Each plugin's
    `panels()` runs in its own try/except, like `tools_from_plugins()`; at most MAX_PANELS
    each, and a repeated key keeps the first."""
    found: dict[tuple[str, str], tuple[Plugin, Panel]] = {}
    for plugin in plugins:
        try:
            panels = list(plugin.panels(workspace) or [])[:MAX_PANELS]
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash Quark
            print(f"Plugin '{plugin.name}' failed to provide panels: {exc}", file=sys.stderr)
            continue
        for panel in panels:
            if not isinstance(panel, Panel):
                print(f"Plugin '{plugin.name}' returned a panel that isn't a quark.plugins.Panel; ignored", file=sys.stderr)
                continue
            found.setdefault((plugin.name, panel.id), (plugin, panel))
    return found


def providers_from_plugins(plugins: list[Plugin]) -> dict[str, "ProviderFactory"]:
    """Every provider every plugin in `plugins` contributes, keyed by name. Each
    plugin's `providers()` runs in its own try/except, matching `tools_from_plugins()`.
    First plugin to claim a name wins; a later one is skipped with a warning rather
    than silently overwriting it."""
    factories: dict[str, "ProviderFactory"] = {}
    for plugin in plugins:
        try:
            contributed = plugin.providers()
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash Quark
            print(f"Plugin '{plugin.name}' failed to provide providers: {exc}", file=sys.stderr)
            continue
        for name, factory in contributed.items():
            if name in factories:
                print(f"Plugin '{plugin.name}' tried to register provider '{name}' again; ignored", file=sys.stderr)
                continue
            factories[name] = factory
    return factories


def mcp_servers_from_plugins(plugins: list[Plugin]) -> dict[str, dict]:
    """Every MCP server config every plugin in `plugins` contributes, keyed by name.
    Each plugin's `mcp_servers()` runs in its own try/except, matching
    `tools_from_plugins()`. First plugin to claim a name wins, same as
    `providers_from_plugins()` — the caller then layers the user's own `mcp.json` on
    top so a plugin can add a server but never override one the user configured."""
    servers: dict[str, dict] = {}
    for plugin in plugins:
        try:
            contributed = plugin.mcp_servers()
        except Exception as exc:  # noqa: BLE001 - surface it, don't crash Quark
            print(f"Plugin '{plugin.name}' failed to provide MCP servers: {exc}", file=sys.stderr)
            continue
        for name, settings in contributed.items():
            if name in servers:
                print(f"Plugin '{plugin.name}' tried to register MCP server '{name}' again; ignored", file=sys.stderr)
                continue
            servers[name] = settings
    return servers


def fire_hook(plugins: list[Plugin], hook_name: str, *args, **kwargs) -> None:
    """Calls `hook_name` (one of Plugin's on_* lifecycle methods) on every plugin in
    `plugins`, e.g. `fire_hook(agent.tools.plugins, "on_turn_start", agent.session)`.
    Each call runs in its own try/except, matching `tools_from_plugins()` — one
    plugin's broken hook is logged and skipped, never lets a hook stop the agent or
    affect another plugin's hook."""
    for plugin in plugins:
        try:
            getattr(plugin, hook_name)(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - a hook must not be able to break the agent
            print(f"Plugin '{plugin.name}' hook '{hook_name}' failed: {exc}", file=sys.stderr)


def run_before_tool_call_hooks(plugins: list[Plugin], name: str, arguments: dict) -> dict:
    """Runs `before_tool_call(name, arguments)` on each plugin in turn, each seeing the
    previous one's override. Returns `{"arguments": dict}` (unchanged if no plugin
    touched it) or `{"block": True, "reason": str}` the moment a plugin blocks — later
    plugins are skipped once that happens, same as the actual tool call would be."""
    current = dict(arguments)
    for plugin in plugins:
        try:
            result = plugin.before_tool_call(name, current)
        except Exception as exc:  # noqa: BLE001 - a hook must not be able to break the agent
            print(f"Plugin '{plugin.name}' hook 'before_tool_call' failed: {exc}", file=sys.stderr)
            continue
        if not result:
            continue
        if result.get("block"):
            return {"block": True, "reason": result.get("reason") or f"blocked by plugin '{plugin.name}'"}
        if "arguments" in result:
            current = result["arguments"]
    return {"arguments": current}


def run_before_request_hooks(plugins: list[Plugin], messages: list, tools: list, system: str) -> dict:
    """Runs `before_request(messages, tools, system)` on each plugin in turn, each seeing
    any earlier plugin's override. Always returns all three keys."""
    current = {"messages": messages, "tools": tools, "system": system}
    for plugin in plugins:
        try:
            result = plugin.before_request(**current)
        except Exception as exc:  # noqa: BLE001 - a hook must not be able to break the agent
            print(f"Plugin '{plugin.name}' hook 'before_request' failed: {exc}", file=sys.stderr)
            continue
        if result:
            current.update(result)
    return current


def build_plugin_tools(
    workspace: Path, user_dir: Path, mode: str, confirm: ApprovalCallback | None = None
) -> list[Tool]:
    """Shorthand for `tools_from_plugins(load_plugins(...), workspace)` — loads every
    plugin `mode` allows and returns just the tools, discarding the `Plugin`
    instances. Kept for callers that only want tools; `_register_extensions()` uses
    `load_plugins()` directly instead, since it also needs each plugin's
    `system_prompt()`."""
    return tools_from_plugins(load_plugins(workspace, user_dir, mode, confirm=confirm), workspace)
