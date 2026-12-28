from __future__ import annotations

import functools
import re
import threading
import time
from pathlib import Path

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.widget import Widget
from textual.events import Key
from textual.message import Message as TextualMessage
from textual.widgets import Button, Footer, Header, Input, Markdown, OptionList, Static, TextArea
from textual.widgets.option_list import Option

from .toolnames import describe_outcome, describe_step
from .i18n import model_name, momentum_line, provider_name, tr
from .momentum import GLYPH as MOMENTUM_GLYPH, MODE as MOMENTUM_MODE, NAME as MOMENTUM_NAME, mode_line, mode_name
from . import config, webclient
from .agent import Agent
from .attachments import index_workspace, rank_mentions
from .commands import (
    apply_model,
    format_status,
    format_tree,
    is_routed_message,
    parse_clone_argument,
    parse_fork_argument,
    read_dir_command,
    readable_command_output,
    resolve_model,
    run_builtin_command,
    run_user_shell,
    shell_context,
)
from .routing import MAIN_PROFILE
from .session import Session, validate_name
from .checkpoints import describe_rewind, rewind_command
from .compact import compact_now, estimate_tokens, summarize_abandoned_branch
from .init_project import InitError, generate_guide
from .tools.approval import approve_all
from .tools.base import deny_with
from .user_commands import render_command
from .message import as_people_see_it

HEADER_ICON = "⚡"
THINKING_TEXT = "_Quark is thinking…_"
WELCOME_TEXT = (
    "Ask Quark anything. @file attaches a file or image (↑/↓ pick a match, Enter or → "
    "accepts, Esc dismisses), Ctrl+J adds a line, ↑/↓ otherwise browse history, Tab switches "
    "Build/Plan/Momentum, Esc stops a reply and drops queued messages, Ctrl+C stops a reply or, pressed twice, quits. "
    "!command runs a command here and gives its output to Quark with your next message. "
    "Commands: /model, /provider, /profiles, /duo, /expert, /equipo, /context, /memory, /hooks, /compact, /new, /rename, /fork, /clone, /rewind, /undo, /diff, /tree, /resume, /export, /share, /mcp, /task, /tasks, /plan, /build, /momentum, /init, /panel, /read-dir, /exit."
)
MAX_MENTION_MATCHES = 8
ROLE_LABELS = {"user": "You", "assistant": "Quark", "system": "System"}
SLASH_COMMANDS = (
    "/model",
    "/compact",
    "/new",
    "/fork",
    "/clone",
    "/rewind",
    "/undo",
    "/diff",
    "/tree",
    "/resume",
    "/export",
    "/share",
    "/mcp",
    "/task",
    "/tasks",
    "/plan",
    "/build",
    f"/{MOMENTUM_MODE}",
    "/init",
    "/panel",
    "/read-dir",
    "/context",
    "/memory",
    "/hooks",
    "/rename",
    "/provider",
    "/profiles",
    "/duo",
    "/equipo",
    "/expert",
    "/worker",
    "/exit",
)
MAX_HISTORY = 200
STREAM_REFRESH_SECONDS = 0.08
MAX_PROMPT_LINES = 8
# Commands that are safe while a reply is running.
BUSY_COMMANDS = ("/plan", "/build", f"/{MOMENTUM_MODE}", "/read-dir", "/model", "/context", "/diff", "/mcp", "/exit", "/panel", "/task", "/tasks")
MODE_PLACEHOLDERS = {
    "build": "Build › ask Quark… (Tab: Plan mode)",
    "plan": f"Plan › read-only, Quark proposes changes… (Tab: {MOMENTUM_NAME} mode)",
    MOMENTUM_MODE: f"{MOMENTUM_GLYPH} {MOMENTUM_NAME} › Quark works until it's done and checked… (Tab: Build mode)",
}


_CODE_SPAN = re.compile(r"(`+)(.+?)\1")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def escape_html(text: str) -> str:
    """Markdown treats `<word>` as an HTML tag and Textual shows nothing for it, so a reply that
    says `Vec<String>` or a usage line such as `/rewind <messages-back>` lost those words.
    Escapes `<` outside code spans and fenced code blocks, where Markdown already keeps it."""
    if "<" not in text:
        return text
    out, fenced = [], False
    for line in text.split("\n"):
        if _FENCE.match(line):
            fenced = not fenced
            out.append(line)
            continue
        if fenced:
            out.append(line)
            continue
        parts, last = [], 0
        for match in _CODE_SPAN.finditer(line):
            parts.append(line[last : match.start()].replace("<", "&lt;"))
            parts.append(match.group(0))
            last = match.end()
        parts.append(line[last:].replace("<", "&lt;"))
        out.append("".join(parts))
    return "\n".join(out)


class SafeMarkdown(Markdown):
    """Markdown that shows `<...>` as written (see escape_html)."""

    def __init__(self, markdown: str | None = None, **kwargs):
        super().__init__(escape_html(markdown) if markdown else markdown, **kwargs)

    def update(self, markdown: str):
        return super().update(escape_html(markdown))


class ApprovalScreen(ModalScreen["bool | str"]):
    CSS = """
    ApprovalScreen {
        align: center middle;
    }
    #dialog {
        width: 80%;
        height: auto;
        border: round $warning;
        background: $surface;
        padding: 1 2;
    }
    #buttons {
        /* Three to a row: in one row the last ones fell off the dialog (more so in Spanish). */
        layout: grid;
        grid-size: 3;
        grid-gutter: 0 1;
        grid-rows: auto;
        height: auto;
        margin: 1 0 0 0;
    }
    #buttons Button {
        width: 100%;
    }
    #detail {
        height: auto;
        max-height: 20;
    }
    """

    BINDINGS = [
        ("y", "approve", tr("Run")), ("a", "always", tr("Always")), ("p", "remember", tr("In this project")),
        ("t", "tell", tr("Tell it")), ("n,escape", "reject", tr("Reject")),
    ]

    def __init__(self, question: str, detail: str, rule: str | None = None):
        super().__init__()
        self.question = question
        self.detail = detail
        # A permission rule that would allow this and requests like it (quark/permissions.py):
        # "Always in this project" shows it, editable, and saves it.
        self.rule = rule

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(tr(self.question), classes="label")
            with VerticalScroll(id="detail"):
                yield Static(self.detail, markup=False)
            with Horizontal(id="buttons"):
                yield Button(tr("Allow (y)"), id="approve", variant="warning")
                yield Button(tr("Always, until Quark closes (a)"), id="always")
                if self.rule:
                    yield Button(tr("Always in this project (p)"), id="remember")
                yield Button(tr("Tell it what to do (t)"), id="tell")
                yield Button(tr("Reject (n)"), id="reject")
            yield Input(placeholder=tr("What should it do instead? Enter refuses and tells it, Esc goes back"), id="instead")
            yield Static(
                tr("Allow without asking, in this project, everything that matches (* matches anything; "
                   "Enter allows and saves, Esc goes back; `quark permissions` lists and removes them):"),
                id="rule-help", markup=False,
            )
            yield Input(value=self.rule or "", id="rule")

    def on_mount(self) -> None:
        for name in ("#instead", "#rule", "#rule-help"):
            self.query_one(name).display = False

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "tell":
            self.action_tell()
            return
        if event.button.id == "remember":
            self.action_remember()
            return
        self.dismiss({"approve": True, "always": "always"}.get(event.button.id, False))

    def action_remember(self) -> None:
        if not self.rule:
            return
        self.query_one("#instead", Input).display = False
        self.query_one("#rule-help").display = True
        box = self.query_one("#rule", Input)
        box.display = True
        box.focus()
        # After the focus lands (it would put the cursor back at the start): ready to edit the end.
        self.call_after_refresh(box.action_end)

    def action_tell(self) -> None:
        box = self.query_one("#instead", Input)
        box.display = True
        box.focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if event.input.id == "rule":
            from .permissions import parse_rule

            if text and parse_rule(text) is not None:
                self.dismiss(("rule", text))
            else:
                self.query_one("#rule-help", Static).update(tr("Not a rule: write it as TOOL(PATTERN), e.g. run_shell(pytest *)."))
            return
        if text:
            self.dismiss(("tell", text))

    def on_key(self, event) -> None:
        for name in ("#instead", "#rule"):
            box = self.query_one(name, Input)
            if box.has_focus and event.key == "escape":  # back to the buttons, not a refusal
                event.stop()
                event.prevent_default()
                box.display = False
                self.query_one("#rule-help").display = False
                self.query_one("#approve", Button).focus()

    def check_action(self, action: str, parameters) -> bool:
        # While typing the note or the rule, y/a/p/t/n are letters, not answers.
        return not (self.query_one("#instead", Input).has_focus or self.query_one("#rule", Input).has_focus)

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_always(self) -> None:
        self.dismiss("always")

    def action_reject(self) -> None:
        self.dismiss(False)


class ModelPicker(ModalScreen["str | None"]):
    """↑/↓ to choose a model from the provider's catalog, Enter to switch, Esc to close."""

    CSS = """
    ModelPicker {
        align: center middle;
    }
    #models {
        width: 80%;
        max-height: 80%;
        border: round $primary;
        background: $surface;
    }
    """

    BINDINGS = [("escape", "close", tr("Close"))]

    def __init__(self, models: list[dict], current: str):
        super().__init__()
        self.models = models
        self.current = current

    def compose(self) -> ComposeResult:
        options = []
        for model in self.models:
            extra = f"  ({model['context_window']:,} tokens)" if model.get("context_window") else ""
            mark = tr("  ← current") if model["id"] == self.current else ""
            name = model_name(model["id"])
            shown = name if name.lower() == model["id"].lower() else f"{name}  ·  {model['id']}"
            options.append(Option(f"{shown}{extra}{mark}", id=model["id"]))
        yield OptionList(*options, id="models")

    def on_mount(self) -> None:
        picker = self.query_one(OptionList)
        ids = [m["id"] for m in self.models]
        if self.current in ids:
            picker.highlighted = ids.index(self.current)
        picker.focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_close(self) -> None:
        self.dismiss(None)


class SessionPicker(ModalScreen["str | None"]):
    """/resume: this folder's conversations, newest first. Type to filter by name or first
    words, ↑/↓ to choose, Enter to open, Esc to close."""

    CSS = """
    SessionPicker {
        align: center middle;
    }
    #picker {
        width: 90%;
        height: auto;
        max-height: 85%;
        border: round $primary;
        background: $surface;
        padding: 0 1;
    }
    #filter {
        margin: 0 0 1 0;
    }
    #sessions {
        height: auto;
        max-height: 24;
    }
    """

    BINDINGS = [("escape", "close", tr("Close"))]

    def __init__(self, nodes: list[dict], current: str):
        super().__init__()
        archived = lambda node: node.get("mark") == "archived"  # noqa: E731
        pinned = lambda node: node.get("mark") == "pinned"  # noqa: E731
        self.nodes = sorted(nodes, key=lambda n: (archived(n), not pinned(n), -(n.get("mtime") or 0)))
        self.current = current

    @staticmethod
    def label(node: dict, current: str) -> str:
        when = time.strftime("%d %b %H:%M", time.localtime(node["mtime"])) if node.get("mtime") else "?"
        marks = {"pinned": tr(" · pinned"), "archived": tr(" · archived")}.get(node.get("mark") or "", "")
        here = tr("  ← open") if node["name"] == current else ""
        title = node.get("title") or tr("(empty)")
        return f"{node['name']}  ·  {when}  ·  {node.get('messages', 0)} msg{marks}\n   {title}{here}"

    def compose(self) -> ComposeResult:
        with Vertical(id="picker"):
            yield Static(tr("Open a conversation (Enter), filter by typing, Esc to close."), classes="label")
            yield Input(placeholder=tr("Filter…"), id="filter")
            yield OptionList(id="sessions")

    def on_mount(self) -> None:
        self._fill("")
        self.query_one("#filter", Input).focus()

    def _fill(self, query: str) -> None:
        words = query.lower().split()
        options = self.query_one("#sessions", OptionList)
        options.clear_options()
        for node in self.nodes:
            haystack = f"{node['name']} {node.get('title') or ''}".lower()
            if all(word in haystack for word in words):
                options.add_option(Option(self.label(node, self.current), id=node["name"]))
        if options.option_count:
            options.highlighted = 0

    def on_input_changed(self, event: Input.Changed) -> None:
        self._fill(event.value)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        options = self.query_one("#sessions", OptionList)
        if options.highlighted is not None and options.option_count:
            self.dismiss(options.get_option_at_index(options.highlighted).id)

    def on_key(self, event: Key) -> None:
        options = self.query_one("#sessions", OptionList)
        if event.key in ("down", "up") and self.focused is self.query_one("#filter", Input):
            if options.option_count:
                current = options.highlighted or 0
                step = 1 if event.key == "down" else -1
                options.highlighted = max(0, min(options.option_count - 1, current + step))
            event.stop()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(event.option.id)

    def action_close(self) -> None:
        self.dismiss(None)


class PromptArea(TextArea):
    """Chat input: Enter sends, Ctrl+J adds a line (pasted text keeps its lines), ↑/↓ on the
    first/last line browse the history, → at the end accepts an @file suggestion. While the
    @mention dropdown is open (`mention_active`), ↑/↓/Enter/Esc act on it instead."""

    class Submitted(TextualMessage):
        def __init__(self, value: str):
            super().__init__()
            self.value = value

    class MentionNav(TextualMessage):
        def __init__(self, delta: int):
            super().__init__()
            self.delta = delta

    class MentionAccept(TextualMessage):
        pass

    class MentionDismiss(TextualMessage):
        pass

    def __init__(self, suggester: "MentionSuggester | None" = None, **kwargs):
        super().__init__(show_line_numbers=False, soft_wrap=True, tab_behavior="focus", **kwargs)
        self.suggester = suggester
        self.mention: str | None = None
        self.mention_active = False
        self.sent: list[str] = []
        self._history_pos: int | None = None
        self._draft = ""

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, text: str) -> None:
        self.load_text(text)
        self.move_cursor(self.document.end)

    def remember(self, text: str) -> None:
        if text and (not self.sent or self.sent[-1] != text):
            self.sent.append(text)
            del self.sent[:-MAX_HISTORY]
        self._history_pos = None

    def _show_history(self, position: int | None) -> None:
        self._history_pos = position
        self.value = self._draft if position is None else self.sent[position]

    async def _on_key(self, event: Key) -> None:
        row, col = self.cursor_location
        last_row = self.document.line_count - 1
        if self.mention_active and event.key in ("up", "down"):
            event.stop()
            event.prevent_default()
            self.post_message(self.MentionNav(-1 if event.key == "up" else 1))
            return
        if self.mention_active and event.key == "escape":
            event.stop()
            event.prevent_default()
            self.post_message(self.MentionDismiss())
            return
        if self.mention_active and (
            event.key == "enter" or (event.key == "right" and (row, col) == self.document.end)
        ):
            event.stop()
            event.prevent_default()
            self.post_message(self.MentionAccept())
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self.text))
            return
        if event.key in ("ctrl+j", "shift+enter"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        if event.key == "up" and row == 0 and self.sent and not self.selected_text:
            event.stop()
            event.prevent_default()
            if self._history_pos is None:
                self._draft = self.text
                self._show_history(len(self.sent) - 1)
            elif self._history_pos > 0:
                self._show_history(self._history_pos - 1)
            return
        if event.key == "down" and row == last_row and self._history_pos is not None:
            event.stop()
            event.prevent_default()
            self._show_history(self._history_pos + 1 if self._history_pos + 1 < len(self.sent) else None)
            return
        await super()._on_key(event)


class MentionSuggester(Suggester):
    """Completes a trailing @fragment to a workspace file path. The index is built on
    first use and stays local."""

    def __init__(self, workspace):
        super().__init__(use_cache=False, case_sensitive=True)
        self.workspace = workspace
        self._paths: list[str] | None = None

    def _index(self) -> list[str]:
        if self._paths is None:
            self._paths = index_workspace(self.workspace)
        return self._paths

    def matches(self, fragment: str, limit: int = MAX_MENTION_MATCHES) -> list[str]:
        return rank_mentions(fragment, self._index(), limit=limit)

    async def get_suggestion(self, value: str) -> str | None:
        if value.startswith("/") and " " not in value and len(value) > 1:
            return next((c for c in SLASH_COMMANDS if c.startswith(value.lower()) and c != value), None)
        head, _, token = value.rpartition(" ")
        if not token.startswith("@") or len(token) < 2:
            return None
        match = next(iter(self.matches(token[1:], limit=1)), None)
        if match is None:
            return None
        return f"{head} @{match}" if head else f"@{match}"


def describe_call(name: str, arguments: dict) -> str:
    """'Read a file: README.md', as the page and the phone say it."""
    return describe_step(name, arguments, width=80, translate=True)


def describe_result(output: str) -> str:
    return describe_outcome(output)


# What each slash command does, for the command palette (Ctrl+P).
COMMAND_HELP = {
    "/model": "Show or change the model",
    "/provider": "Change the provider",
    "/profiles": "Model profiles",
    "/duo": "Local worker + cloud expert",
    "/expert": "Ask the expert model",
    "/worker": "Back to the worker model",
    "/equipo": "Work with the team of role agents",
    "/compact": "Summarise the conversation to free memory",
    "/context": "What fills the model's memory",
    "/memory": "What Quark remembers about this project",
    "/hooks": "Hooks that run around tools",
    "/new": "Start a new conversation",
    "/rename": "Rename this conversation",
    "/fork": "Continue in a copy from an earlier message",
    "/clone": "Copy this conversation",
    "/rewind": "Go back to an earlier message, files included",
    "/undo": "Undo the last change to files",
    "/diff": "What changed in the files",
    "/tree": "The conversations and their forks, as a tree",
    "/resume": "Open a saved conversation",
    "/export": "Save this conversation as Markdown",
    "/share": "Save this conversation as a web page",
    "/task": "Run Momentum in the background on its own branch",
    "/tasks": "Background tasks and how they are going",
    "/mcp": "MCP servers and their tools",
    "/plan": "Plan mode: read only, Quark proposes",
    "/build": "Build mode: Quark changes files",
    f"/{MOMENTUM_MODE}": f"{MOMENTUM_NAME}: work until it's done and checked",
    "/init": "Write the project guide (QUARK.md) for this project",
    "/panel": "Show or hide the side panel",
    "/read-dir": "Let Quark read another folder",
    "/exit": "Quit",
}


class QuarkCommands(Provider):
    """Quark's own commands in the palette, beside Textual's: picking one writes it into
    the message box (some take an argument), Enter runs it."""

    def _write(self, command: str) -> None:
        prompt = self.app.query_one("#prompt", PromptArea)
        prompt.value = command + " "
        prompt.move_cursor(prompt.document.end)
        prompt.focus()

    async def discover(self) -> Hits:
        for command in SLASH_COMMANDS:
            yield DiscoveryHit(command, functools.partial(self._write, command), help=tr(COMMAND_HELP.get(command, "")))

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for command in SLASH_COMMANDS:
            help_text = tr(COMMAND_HELP.get(command, ""))
            score = max(matcher.match(command), matcher.match(help_text) * 0.8)
            if score > 0:
                yield Hit(score, matcher.highlight(command), functools.partial(self._write, command), help=help_text)


class QuarkTUI(App):
    """Minimal chat TUI for Quark. A view layer only — all request, tool, and
    session logic stays in Agent; this just renders it and streams updates."""

    COMMANDS = App.COMMANDS | {QuarkCommands}
    CSS = """
    #log {
        padding: 1 2;
    }
    .welcome {
        color: $text-muted;
        text-style: italic;
        margin: 0 0 1 0;
    }
    .bubble {
        width: 100%;
        height: auto;
        margin: 0 0 1 0;
        padding: 0 1;
    }
    .bubble.user {
        border: round $primary;
        background: $primary 10%;
    }
    .bubble.assistant {
        border: round $secondary;
        background: $surface;
    }
    .bubble.error {
        border: round $error;
        background: $error 20%;
    }
    .bubble.system {
        border: round $warning;
        background: $surface;
    }
    .label {
        color: $text-muted;
        text-style: bold;
    }
    .tool {
        color: $text-muted;
    }
    .reasoning {
        color: $text-disabled;
        text-style: italic;
    }
    #prompt {
        height: auto;
        min-height: 3;
        max-height: 12;
    }
    #hint {
        height: auto;
        color: $text-muted;
        padding: 0 1;
    }
    #bottom {
        dock: bottom;
        height: auto;
        margin-bottom: 1; /* the Footer docks at the bottom too: without this it covers the box's lower edge */
    }
    #mentions {
        height: auto;
        max-height: 8;
        border: round $primary;
        background: $surface;
        margin: 0 0 1 0;
    }
    #panel {
        dock: right;
        width: 42%;
        border-left: tall $secondary;
        padding: 0 1;
    }
    #panel-title {
        text-style: bold;
        color: $secondary;
    }
    """

    BINDINGS = [
        Binding("ctrl+c", "interrupt", tr("Stop/Quit"), priority=True),
        ("escape", "cancel", tr("Stop")),
        Binding("tab", "toggle_mode", tr("Build/Plan/Momentum"), priority=True),
    ]

    def __init__(self, agent: Agent, provider_label: str):
        super().__init__()
        self.agent = agent
        self._main_prefix = provider_label.split("/", 1)[0]
        self._cancel: threading.Event | None = None
        self._busy = False
        # `!command` outputs waiting to go to Quark in front of the next message.
        self._shell_context: list[str] = []
        self._queue: list[tuple[str, str]] = []  # (text, mode it was sent in)
        self._panels: list | None = None  # the plugins' panels, read on first /panel
        self._open_panel = None  # the one shown beside the conversation
        self._models: list[dict] = []
        self._running_mode: str | None = None
        # The default stdin prompts can't work while Textual owns the terminal.
        registry = agent.tools
        for tool in registry.all():
            self._route_approval(tool)
        if getattr(agent, "hooks", None) is not None:
            from .hooks import HOOK_QUESTION

            agent.hooks.approver = functools.partial(self._confirm, HOOK_QUESTION)
        # Tools a progressive topic unlocks later are registered then; route theirs too.
        original_register = registry.register

        def register(tool):
            self._route_approval(tool)
            original_register(tool)

        registry.register = register
        self._always: set[str] = set()  # questions answered "always" in this run

    def _route_approval(self, tool) -> None:
        question = getattr(tool, "approval_question", None)
        if question and getattr(tool, "confirm", approve_all) is not approve_all:
            tool.confirm = functools.partial(self._confirm, question)
        if hasattr(tool, "path_approver"):
            # A path outside the workspace for one command: asked even with --shell-mode auto,
            # one question per path, so "always" covers that path only.
            tool.path_approver = self._confirm

    @property
    def provider_label(self) -> str:
        """"profile/model" of the provider in use right now (a duo or /provider switches it);
        the main provider, which has no name of its own, shows its type instead."""
        provider = self.agent.provider
        profile = getattr(provider, "profile", None)
        prefix = profile if profile and profile != MAIN_PROFILE else self._main_prefix
        return f"{prefix}/{provider.model}"

    @property
    def model_label(self) -> str:
        """The model in use as people say it, for the header: 'GLM 5.3 Flash · nube (Ollama)'."""
        provider = self.agent.provider
        profile = getattr(provider, "profile", None)
        prefix = profile if profile and profile != MAIN_PROFILE else self._main_prefix
        return f"{model_name(provider.model)} ({provider_name(prefix)})"

    def _confirm(self, question: str, detail: str) -> bool:
        """Called from the agent's worker thread; blocks it until the user answers. "Always"
        allows the same kind of request (every command, every file change...) without asking
        again until Quark closes."""
        if question in self._always:
            return True
        answered = threading.Event()
        result: list[bool] = []
        notes: list[str] = []

        rules = getattr(self.agent.tools, "rules", None)
        rule = None
        if rules is not None:
            from .permissions import suggest
            from .tools.base import active_call

            call = active_call()
            # Following quark web, the tool runs there and its request came with the offer.
            rule = suggest(*call, workspace=rules.workspace) if call is not None else webclient.offered_rule()

        def on_answer(approved: "bool | str | tuple | None") -> None:
            if approved == "always":
                self._always.add(question)
            if isinstance(approved, tuple) and approved[0] == "rule":  # allowed, and saved as a rule
                try:
                    rules.add("allow", approved[1])
                    self.notify(tr(f"Saved for this project: allow {approved[1]}"))
                except (OSError, ValueError) as exc:
                    self.notify(tr(f"The rule wasn't saved: {exc}"), severity="error")
                approved = True
            elif isinstance(approved, tuple):  # ("tell", what to do instead): a refusal with it
                notes.append(approved[1])
                approved = False
            result.append(bool(approved))
            answered.set()

        screen = ApprovalScreen(question, detail, rule)
        self.call_from_thread(self.push_screen, screen, on_answer)
        cancel = self._cancel
        deny_after = config.approval_deny_after()
        started = time.monotonic()
        while not answered.wait(0.2):
            if cancel is not None and cancel.is_set():  # Ctrl+C while the question is open
                self.call_from_thread(screen.dismiss, False)
                answered.wait(2)
                return False
            if deny_after and time.monotonic() - started >= deny_after:
                self.call_from_thread(screen.dismiss, False)
                answered.wait(2)
                deny_with(f"Nobody answered within {deny_after / 60:g} minutes; it was refused. Don't retry it.")
                return False
        if notes:
            deny_with(notes[0])  # this thread runs the tool: its result carries it to the model
        return result[0]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon=HEADER_ICON)
        with VerticalScroll(id="panel"):
            yield Static("", id="panel-title", markup=False)
            yield Markdown("", id="panel-body")
        yield VerticalScroll(id="log")
        read_file = self.agent.tools.get("read_file")
        suggester = MentionSuggester(read_file.workspace) if read_file is not None else None
        with Vertical(id="bottom"):
            yield Static("", id="hint", markup=False)
            yield OptionList(id="mentions")
            yield PromptArea(suggester=suggester, placeholder=tr(MODE_PLACEHOLDERS[self.agent.mode]), id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Quark"
        self._refresh_mode()
        self.query_one("#mentions", OptionList).display = False
        self.query_one("#panel", VerticalScroll).display = False
        self.query_one("#log", VerticalScroll).mount(Static(self._welcome_text(), classes="welcome"))
        self._mount_history()
        self.query_one("#prompt", PromptArea).focus()
        self._check_for_updates()

    def _check_for_updates(self) -> None:
        """A newer Quark is out: a notice in the corner, without delaying the start (see quark/updates.py)."""
        from .updates import check_in_background, notice

        def found(result) -> None:
            text = notice(result)
            if text:
                self.call_from_thread(self.notify, tr(text), title=tr("Update available"), timeout=15)

        check_in_background(found)

    def _welcome_text(self) -> str:
        if not self.agent.user_commands:
            return tr(WELCOME_TEXT)
        names = ", ".join(f"/{name}" for name in sorted(self.agent.user_commands))
        return tr(WELCOME_TEXT) + tr(f" Also: {names}.")

    def _mount_history(self) -> None:
        """Render messages already stored in the session (e.g. written from
        Telegram) as read-only bubbles, so the TUI opens showing recent history."""
        for m in as_people_see_it(list(self.agent.session.messages))[-15:]:
            if m.role in ("user", "assistant") and m.content.strip():
                self._add_message(m.role, readable_command_output(m.content) if m.role == "user" else momentum_line(m.content))

    async def on_text_area_changed(self, event: TextArea.Changed) -> None:
        prompt = self.query_one("#prompt", PromptArea)
        if event.text_area is not prompt:
            return
        prompt.styles.height = min(prompt.document.line_count, MAX_PROMPT_LINES) + 2
        last_line = prompt.text.rsplit("\n", 1)[-1]
        prompt.mention = None
        prompt.suggestion = ""
        matches: list[str] = []
        if prompt.suggester is not None:
            prompt.mention = await prompt.suggester.get_suggestion(last_line)
            if prompt.mention and prompt.mention.startswith(last_line):
                prompt.suggestion = prompt.mention[len(last_line) :]
            token = last_line.rpartition(" ")[-1]
            if token.startswith("@") and len(token) > 1:
                fragment = token[1:]
                found = prompt.suggester.matches(fragment)
                # Already a complete, existing path (e.g. just accepted from the dropdown):
                # nothing left to narrow down, so don't reopen it on its own text.
                matches = [] if fragment in found else found
        self._show_mentions(matches)
        self._refresh_hint()

    def _show_mentions(self, matches: list[str]) -> None:
        options = self.query_one("#mentions", OptionList)
        self.query_one("#prompt", PromptArea).mention_active = bool(matches)
        if not matches:
            options.display = False
            return
        options.clear_options()
        options.add_options(Option(path, id=path) for path in matches)
        options.highlighted = 0
        options.display = True

    def _accept_mention(self) -> None:
        options = self.query_one("#mentions", OptionList)
        if options.highlighted is None or options.option_count == 0:
            return
        path = options.get_option_at_index(options.highlighted).id
        prompt = self.query_one("#prompt", PromptArea)
        lines = prompt.text.split("\n")
        head = "\n".join(lines[:-1]) + "\n" if len(lines) > 1 else ""
        prefix = lines[-1].rsplit(" ", 1)[0] + " " if " " in lines[-1] else ""
        prompt.value = f"{head}{prefix}@{path}"
        self._show_mentions([])

    def on_prompt_area_mention_nav(self, event: PromptArea.MentionNav) -> None:
        options = self.query_one("#mentions", OptionList)
        if options.option_count:
            options.highlighted = ((options.highlighted or 0) + event.delta) % options.option_count

    def on_prompt_area_mention_accept(self, event: PromptArea.MentionAccept) -> None:
        self._accept_mention()

    def on_prompt_area_mention_dismiss(self, event: PromptArea.MentionDismiss) -> None:
        self._show_mentions([])

    def _refresh_hint(self) -> None:
        prompt = self.query_one("#prompt", PromptArea)
        parts = []
        if prompt.mention_active:
            count = self.query_one("#mentions", OptionList).option_count
            matches = f"({count} match)" if count == 1 else f"({count} matches)"
            parts.append(tr(f"↑↓ pick · Enter/→ accept · Esc close {matches}"))
        elif prompt.mention:
            parts.append(f"→ {prompt.mention.rsplit(' ', 1)[-1]}")
        if self._queue:
            parts.append(tr(f"{len(self._queue)} message(s) queued (Esc drops them)"))
        if self._shell_context:
            parts.append(tr(f"{len(self._shell_context)} command output(s) go with your next message"))
        self.query_one("#hint", Static).update("   ".join(parts))

    def on_prompt_area_submitted(self, event: PromptArea.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        prompt = self.query_one("#prompt", PromptArea)
        prompt.remember(text)
        prompt.value = ""

        if text.startswith("!") and len(text) > 1:
            if self._busy:
                self._add_message("system", "Wait for the current reply to finish (or press Esc) to run a command.")
                return
            self._busy = True
            self._run_shell(text[1:].strip())
            return

        if text.startswith("/") and not is_routed_message(text):
            if self._busy and text.split()[0].lower() not in BUSY_COMMANDS:
                self._add_message("system", "Wait for the current reply to finish (or press Esc) to use that command.")
                return
            self._handle_command(text)
            return

        if self._busy:
            self._queue.append((text, self.agent.mode))
            self._refresh_hint()
            return
        self._start_message(text, self.agent.mode)

    def _start_message(self, text: str, mode: str, send_text: str | None = None) -> None:
        self._busy = True
        self._running_mode = mode
        bubble, _ = self._add_message("user", text)
        if mode != self.agent.mode:
            bubble.query_one(".label", Static).update(f"{tr('You')} · {tr(mode_name(mode))}")
        self._refresh_mode()
        send = send_text if send_text is not None else text
        if self._shell_context:
            send = "".join(self._shell_context) + send
            self._shell_context.clear()
        self._run_step(send, mode)

    QUIT_WINDOW = 2.0  # seconds within which a second Ctrl+C quits

    def action_interrupt(self) -> None:
        """Ctrl+C: stops the reply in progress (like Esc) instead of quitting in the middle of it;
        with nothing running, a second Ctrl+C within two seconds quits."""
        import time as _time

        now = _time.monotonic()
        if self._busy:
            self.action_cancel()
            self._last_interrupt = 0.0
            self.notify(tr("Stopped. Ctrl+C again, with nothing running, quits."), timeout=3)
            return
        if now - getattr(self, "_last_interrupt", 0.0) <= self.QUIT_WINDOW:
            self.exit()
            return
        self._last_interrupt = now
        self.notify(tr("Press Ctrl+C again to quit."), timeout=self.QUIT_WINDOW)

    def action_cancel(self) -> None:
        self._queue.clear()
        self._refresh_hint()
        if self._cancel is not None:
            self._cancel.set()

    def action_toggle_mode(self) -> None:
        if isinstance(self.screen, ModalScreen):
            self.screen.focus_next()
            return
        # The running step keeps its mode; the switch applies to the next message.
        self.agent.toggle_mode()
        self._refresh_mode()

    def _refresh_mode(self) -> None:
        running = ""
        if self._running_mode and self._running_mode != self.agent.mode:
            running = tr(f" (Running: {mode_name(self._running_mode)})")
        self.sub_title = (
            f"{tr(mode_name(self.agent.mode))}{running} · {self.model_label} · {format_status(self.agent)}"
        )
        self.query_one("#prompt", PromptArea).placeholder = tr(MODE_PLACEHOLDERS[self.agent.mode])

    def _handle_command(self, text: str) -> None:
        command, _, argument = text.partition(" ")
        command = command.lower()
        argument = argument.strip()

        if command == "/exit":
            self.exit()
        elif command == "/model":
            self._cmd_model(argument)
        elif command == "/compact":
            self._cmd_compact(argument)
        elif command == "/new":
            self._cmd_new(argument)
        elif command == "/profiles":
            from .tui_profiles import ProfilesScreen

            def report(text: str) -> None:
                self._add_message("system", text)
                self._refresh_mode()

            self.push_screen(ProfilesScreen(self.agent, report))
        elif command in ("/context", "/hooks", "/rename", "/provider", "/duo", "/equipo", "/team", "/memory", "/diff", "/export", "/share", "/mcp", "/task", "/tasks"):
            self._add_message("system", run_builtin_command(self.agent, text))
            self._refresh_mode()
        elif command == "/panel":
            self._cmd_panel(argument)
        elif command == "/fork":
            self._cmd_fork(argument)
        elif command == "/clone":
            self._cmd_clone(argument)
        elif command == "/rewind":
            self._cmd_rewind(argument)
        elif command == "/undo":
            self._cmd_rewind(argument, undo=True)
        elif command == "/tree":
            self._cmd_tree()
        elif command == "/resume":
            self._cmd_resume(argument)
        elif command == "/read-dir":
            self._add_message("system", read_dir_command(self.agent.tools.read_roots, argument))
            self._refresh_mode()
        elif command == "/init":
            if self.agent.mode == "plan":
                self._add_message("system", "`/init` writes a file, so it's not available in Plan mode.")
            else:
                self._busy = True
                self._cmd_init(argument)
        elif command in ("/plan", "/build", f"/{MOMENTUM_MODE}"):
            self.agent.mode = command[1:]
            self._refresh_mode()
            self._add_message("system", mode_line(self.agent.mode))
        else:
            custom = self.agent.user_commands.get(command[1:])
            if custom is not None:
                self._start_message(text, self.agent.mode, send_text=render_command(custom, argument))
            else:
                self._add_message(
                    "system", f"Unknown command: `{command}`. Available: {', '.join(SLASH_COMMANDS)}."
                )

    # -- plugin panels (quark.plugins.Panel): their terminal version, beside the conversation

    def _terminal_panels(self) -> list:
        from .plugins import panels_from_plugins

        if self._panels is None:
            plugins = getattr(self.agent.tools, "plugins", None) or []
            read_file = self.agent.tools.get("read_file")
            workspace = getattr(read_file, "workspace", None) or Path.cwd()
            self._panels = [panel for _, panel in panels_from_plugins(plugins, workspace).values()] if plugins else []
            for panel in self._panels:
                panel._listeners.append(lambda _data, panel=panel: self._panel_pushed(panel))
        return self._panels

    def _cmd_panel(self, argument: str) -> None:
        """/panel lists the plugins' panels; /panel <id or title> shows one; /panel off hides it."""
        panels = self._terminal_panels()
        if argument.lower() in ("off", "close", "hide"):
            self._open_panel = None
            self.query_one("#panel", VerticalScroll).display = False
            return
        if not argument:
            if not panels:
                self._add_message("system", "No plugin has a panel (see `--plugins-mode` and Plugin.panels()).")
                return
            lines = [
                f"- `{p.id}`: {p.title}" + ("" if p.text else " (only in quark web and the desktop app)")
                for p in panels
            ]
            self._add_message("system", "Plugin panels:\n" + "\n".join(lines) + "\n\n`/panel <id>` shows one, `/panel off` hides it.")
            return
        wanted = argument.lower()
        panel = next((p for p in panels if wanted in (p.id.lower(), p.title.lower())), None)
        if panel is None:
            self._add_message("system", f"No panel `{argument}`. `/panel` lists them.")
            return
        if panel.text is None:
            self._add_message("system", f"“{panel.title}” only shows in quark web and the desktop app.")
            return
        self._open_panel = panel
        self.query_one("#panel-title", Static).update(panel.title)
        self.query_one("#panel", VerticalScroll).display = True
        self._refresh_panel()

    def _panel_pushed(self, panel) -> None:
        if panel is self._open_panel:
            try:
                self.call_from_thread(self._refresh_panel)
            except RuntimeError:  # pushed from the UI thread itself
                self._refresh_panel()

    @work(thread=True, exclusive=True, group="panel")
    def _refresh_panel(self) -> None:
        """Reads the open panel's text away from the UI (a plugin may scan files for it)."""
        panel = self._open_panel
        if panel is None or panel.text is None:
            return
        try:
            text = str(panel.text())
        except Exception as exc:  # noqa: BLE001 - the plugin's fault: shown, not raised
            text = tr(f"_The panel failed: {exc}_")
        if panel is self._open_panel:
            self.call_from_thread(self.query_one("#panel-body", Markdown).update, text[:200_000])

    def _cmd_model(self, argument: str) -> None:
        if not argument or argument == "list":
            self._list_models()
            return
        try:
            model = resolve_model(self._models, argument)
        except ValueError as exc:
            self._add_message("system", str(exc))
            return
        try:
            message = apply_model(self.agent, self._models, model)
        except ValueError as exc:
            self._add_message("system", str(exc))
            return
        self._refresh_mode()
        self._add_message("system", message)

    @work(thread=True)
    def _list_models(self) -> None:
        current = self.agent.provider.model
        try:
            models = self.agent.provider.list_models()
        except Exception as exc:  # noqa: BLE001 - offline or no /models endpoint
            self.call_from_thread(
                self._add_message,
                "system",
                f"Current model: `{current}`. Couldn't list models ({exc}); use `/model <name>`.",
            )
            return
        self._models = models
        if not models:
            self.call_from_thread(self._add_message, "system", f"Current model: `{current}`. The catalog is empty.")
            return

        def on_pick(model: str | None) -> None:
            if model and model != current:
                self._cmd_model(model)

        self.call_from_thread(self.push_screen, ModelPicker(models, current), on_pick)

    def _cmd_new(self, name: str = "") -> None:
        """/new [NAME]: a new, empty conversation. The current one is kept as it is (see /tree),
        so nothing is lost; without a name the new one gets a dated one."""
        directory = self.agent.session.directory
        try:
            name = validate_name(name.split()[0]) if name.strip() else Session.unused_name(directory)
            if (directory / f"{name}.json").is_file():
                raise FileExistsError(f"session '{name}' already exists")
        except (ValueError, FileExistsError) as exc:
            self._add_message("system", f"Error: {exc}")
            return
        session = Session.__new__(Session)
        session.name = name
        session.directory = directory
        session.path = directory / f"{name}.json"
        session.messages, session.usage, session.parent = [], {}, None
        previous = self.agent.session.name
        self.agent.tools.evidence.clear()
        self._switch_to_branch(session, f"New session '{name}'", kept=previous)

    def _cmd_fork(self, argument: str) -> None:
        try:
            name, keep = parse_fork_argument(self.agent.session, argument)
        except ValueError as exc:
            self._add_message("system", str(exc))
            return
        try:
            forked = self.agent.session.fork(name, keep=keep)
        except (ValueError, FileExistsError) as exc:
            self._add_message("system", f"Error: {exc}")
            return
        self._switch_to_branch(forked, f"Forked into session '{name}' ({len(forked.messages)} message(s))")

    def _cmd_clone(self, argument: str) -> None:
        try:
            name = parse_clone_argument(argument)
        except ValueError as exc:
            self._add_message("system", str(exc))
            return
        try:
            cloned = self.agent.session.clone(name)
        except (ValueError, FileExistsError) as exc:
            self._add_message("system", f"Error: {exc}")
            return
        self._switch_to_branch(cloned, f"Cloned into session '{name}' ({len(cloned.messages)} message(s))")

    def _switch_to_branch(self, branch: Session, summary: str, kept: str | None = None) -> None:
        self.agent.session = branch
        self.agent.invalidate_usage()
        log = self.query_one("#log", VerticalScroll)
        log.remove_children()
        log.mount(Static(self._welcome_text(), classes="welcome"))
        self._mount_history()
        self._refresh_mode()
        if kept is not None and (branch.directory / f"{kept}.json").is_file():
            self._add_message("system", f"{summary}. The previous one, '{kept}', is kept: `/resume {kept}` opens it again.")
        else:
            self._add_message("system", f"{summary} — now continuing there." + ("" if kept else " The original session is unchanged."))

    def _cmd_resume(self, argument: str) -> None:
        """/resume lists this workspace's conversations; /resume NAME opens one (the current one
        stays as it is)."""
        directory = self.agent.session.directory
        name = argument.split()[0] if argument.strip() else ""
        if not name:
            nodes = [node for node in Session.tree(directory) if node.get("messages")]
            if not nodes:
                self._add_message("system", "No saved conversations in this folder yet.")
                return

            def on_pick(picked: str | None) -> None:
                if picked:
                    self._cmd_resume(picked)

            self.push_screen(SessionPicker(nodes, self.agent.session.name), on_pick)
            return
        if name == self.agent.session.name:
            self._add_message("system", f"'{name}' is already open.")
            return
        try:
            validate_name(name)
        except ValueError as exc:
            self._add_message("system", f"Error: {exc}")
            return
        if not (directory / f"{name}.json").is_file():
            self._add_message("system", f"No saved session '{name}'. `/resume` lists them.")
            return
        session = Session.__new__(Session)
        session.name, session.directory, session.path = name, directory, directory / f"{name}.json"
        session.messages, session.usage, session.parent = [], {}, None
        session.load()
        previous = self.agent.session.name
        self.agent.tools.evidence.clear()
        self._switch_to_branch(session, f"Opened '{name}' ({len(session.messages)} message(s))", kept=previous)

    def _cmd_tree(self) -> None:
        nodes = Session.tree(self.agent.session.directory)
        text = format_tree(nodes, current=self.agent.session.name)
        self._add_message("system", f"```\n{text}\n```")

    @work(thread=True)
    def _cmd_rewind(self, argument: str, undo: bool = False) -> None:
        try:
            result = rewind_command(self.agent, argument, undo=undo)
        except ValueError as exc:
            self.call_from_thread(self._add_message, "system", str(exc))
            return
        abandoned = result.abandoned
        headline = tr(describe_rewind(result, undo=undo)).replace("/tree)", "`/tree`)")
        log = self.query_one("#log", VerticalScroll)
        self.call_from_thread(log.remove_children)
        self.call_from_thread(log.mount, Static(self._welcome_text(), classes="welcome"))
        self.call_from_thread(self._mount_history)
        self.call_from_thread(self._refresh_mode)
        if abandoned is None:
            self.call_from_thread(self._add_message, "system", headline)
            return
        _, content = self.call_from_thread(
            self._add_message, "system", f"{headline} {tr('_Summarizing what was abandoned…_')}"
        )
        tail = abandoned.messages[len(abandoned.messages) - result.back :]
        try:
            summary = summarize_abandoned_branch(tail, self.agent.provider)
            self.call_from_thread(content.update, f"{headline} {summary}" if summary else headline)
            if summary:
                abandoned.set_abandoned_summary(summary)
        except Exception:  # noqa: BLE001 - the rewind itself already succeeded; a failed summary isn't fatal
            self.call_from_thread(content.update, f"{headline} {tr('(Couldn' + chr(39) + 't summarize it.)')}")

    @work(thread=True)
    def _cmd_compact(self, focus: str = "") -> None:
        _, content = self.call_from_thread(self._add_message, "system", "_Compacting conversation…_")
        messages = self.agent.session.messages
        if not messages:
            self.call_from_thread(content.update, tr("Nothing to compact — the conversation is empty."))
            return
        try:
            before, before_total = estimate_tokens(messages), self.agent.context_tokens()
            self.agent.session.messages = compact_now(messages, self.agent.provider, focus)
            self.agent.session.save()
            self.agent.invalidate_usage()
            after, after_total = estimate_tokens(self.agent.session.messages), self.agent.context_tokens()
            self.call_from_thread(
                content.update,
                tr(f"Compacted conversation: history ~{before:,} → ~{after:,} tokens, "
                   f"total context ~{before_total:,} → ~{after_total:,}."),
            )
            self.call_from_thread(self._refresh_mode)
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(content.update, tr(f"Error compacting: {exc}"))

    def _add_message(self, role: str, text: str) -> tuple[Widget, Widget]:
        """Mounts a chat bubble (label + content) and returns (bubble, content)
        so callers can restyle the bubble (e.g. on error) or update the
        content (e.g. as streamed text arrives) independently."""
        log = self.query_one("#log", VerticalScroll)
        bubble = Vertical(classes=f"bubble {role}")
        log.mount(bubble)
        bubble.mount(Static(tr(ROLE_LABELS.get(role, role)), classes="label"))
        if role == "system":
            text = tr(text)

        content: Widget
        if role == "user":
            content = Static(text, classes="content", markup=False)
        else:
            content = SafeMarkdown(text, classes="content")
        bubble.mount(content)

        log.scroll_end(animate=False)
        return bubble, content

    def _tool_reporter(self, bubble: Widget, before: Widget):
        """Shows each tool call as a line in `bubble`, updated with its outcome."""
        lines: list[Static] = []

        def on_tool(name: str, arguments: dict, output: str | None) -> None:
            label = describe_call(name, arguments)
            if output is None:
                line = Static(f"▸ {label}", classes="tool", markup=False)
                lines.append(line)
                self.call_from_thread(bubble.mount, line, before=before)
            else:
                self.call_from_thread(lines[-1].update, f"{label}  {tr(describe_result(output), lines=False)}")
            self.call_from_thread(self.query_one("#log", VerticalScroll).scroll_end, animate=False)

        return on_tool

    @work(thread=True)
    def _run_step(self, text: str, mode: str) -> None:
        bubble, reply = self.call_from_thread(self._add_message, "assistant", tr(THINKING_TEXT))
        buffer: list[str] = []
        report_tool = self._tool_reporter(bubble, reply)

        log = self.query_one("#log", VerticalScroll)
        last_paint = [0.0]

        def due() -> bool:
            # Re-rendering the whole Markdown on every chunk is O(n^2) and stalls the stream.
            now = time.monotonic()
            if now - last_paint[0] < STREAM_REFRESH_SECONDS:
                return False
            last_paint[0] = now
            return True

        def paint(widget: Widget, text: str) -> None:
            widget.update(text)
            log.scroll_end(animate=False)

        shown = [self.agent.provider]

        def sync_label() -> None:
            # A duo picks (or changes) the model inside the turn.
            if self.agent.provider is not shown[0]:
                shown[0] = self.agent.provider
                self.call_from_thread(self._refresh_mode)

        def on_delta(chunk: str) -> None:
            sync_label()
            if chunk.startswith("\n\n— "):  # Momentum's closing line, sent on its own
                chunk = momentum_line(chunk)
            buffer.append(chunk)
            if due():
                self.call_from_thread(paint, reply, "".join(buffer))

        reasoning: list[str] = []
        thought: list[Static] = []

        def on_reasoning(chunk: str) -> None:
            sync_label()
            reasoning.append(chunk)
            if not thought:
                widget = Static("", classes="reasoning", markup=False)
                thought.append(widget)
                self.call_from_thread(bubble.mount, widget, before=reply)
            if due():
                self.call_from_thread(paint, thought[0], "".join(reasoning))

        kept_last = [""]

        def on_tool(name: str, arguments: dict, output: str | None) -> None:
            # Text streamed before a tool call stays in place, above the tool line, in order.
            if buffer:
                kept_last[0] = "".join(buffer)
                kept = SafeMarkdown(kept_last[0], classes="content")
                self.call_from_thread(bubble.mount, kept, before=reply)
            buffer.clear()
            if thought and reasoning:
                self.call_from_thread(thought[0].update, "".join(reasoning))
            reasoning.clear()
            thought.clear()
            self.call_from_thread(reply.update, tr(THINKING_TEXT))
            report_tool(name, arguments, output)
            self.call_from_thread(self._refresh_mode)

        self._cancel = threading.Event()
        self.agent.on_notice = lambda notice: self.call_from_thread(self._add_message, "system", notice)
        try:
            # The conversation open in `quark web` (a page on the computer or the phone): the turn
            # runs in that agent, so two agents never write the same session.
            web = webclient.owner_of(self.agent)
            if web is not None:
                answer = webclient.run_turn(
                    *web, text, mode=mode, on_delta=on_delta, on_reasoning=on_reasoning, on_tool=on_tool,
                    confirm=self._confirm, cancel=self._cancel, on_notice=self.agent.on_notice,
                )
            else:
                answer = self.agent.step(
                    text, on_delta=on_delta, on_tool=on_tool, cancel=self._cancel, on_reasoning=on_reasoning, mode=mode
                )
            # The answer can come before a last tool call (Momentum's check, then its report):
            # that text is already shown above the call, so show only what follows it.
            said = kept_last[0].rstrip()
            if said and answer.startswith(said):
                answer = answer[len(said):].strip() or answer
            self.call_from_thread(reply.update, momentum_line(answer))
            for notice in self.agent.pop_notices():
                self.call_from_thread(self._add_message, "system", notice)
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(reply.update, tr(f"Error: {exc}"))
            self.call_from_thread(bubble.add_class, "error")
        finally:
            if thought and reasoning:
                self.call_from_thread(thought[0].update, "".join(reasoning))
            self._cancel = None
            self.agent.on_notice = None
            self.call_from_thread(self._unlock_prompt)

    @work(thread=True)
    def _run_shell(self, command: str) -> None:
        """`!command`: runs it here and keeps the output for Quark to see with the next message."""
        _, content = self.call_from_thread(self._add_message, "system", f"`$ {command}` " + tr("_running… (Esc stops it)_"))
        self._cancel = threading.Event()
        try:
            output = run_user_shell(self.agent, command, cancel=self._cancel)
            shown = output if len(output) <= 4000 else output[:4000] + "\n[…]"
            fence = "~~~~" if "```" in shown else "```"
            self.call_from_thread(
                content.update,
                f"`$ {command}`\n{fence}\n{shown}\n{fence}\n" + tr("Quark sees this with your next message."),
            )
            self._shell_context.append(shell_context(command, output))
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(content.update, f"`$ {command}`: " + tr(f"Error: {exc}"))
        finally:
            self._cancel = None
            self.call_from_thread(self._unlock_prompt)

    @work(thread=True)
    def _cmd_init(self, focus: str) -> None:
        bubble, content = self.call_from_thread(
            self._add_message, "system", "_Investigating the project to write its guide…_"
        )
        self._cancel = threading.Event()
        try:
            path = generate_guide(
                self.agent, focus, on_tool=self._tool_reporter(bubble, content), cancel=self._cancel
            )
            self.call_from_thread(
                content.update, tr(f"Saved `{path.name}`. It's included in the context from the next message.")
            )
        except InitError as exc:
            self.call_from_thread(content.update, tr(str(exc)))
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(content.update, tr(f"Error: {exc}"))
            self.call_from_thread(bubble.add_class, "error")
        finally:
            self._cancel = None
            self.call_from_thread(self._unlock_prompt)

    def _unlock_prompt(self) -> None:
        self._refresh_mode()
        if self._open_panel is not None:  # an answer may have changed what it shows
            self._refresh_panel()
        self._busy = False
        self._running_mode = None
        if self._queue:
            text, mode = self._queue.pop(0)
            self._refresh_hint()
            self._start_message(text, mode)
            return
        self._refresh_hint()
        self.query_one("#prompt", PromptArea).focus()
