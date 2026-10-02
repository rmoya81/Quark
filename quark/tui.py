from __future__ import annotations

import functools
import threading

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.suggester import Suggester
from textual.widget import Widget
from textual.widgets import Button, Footer, Header, Input, Markdown, Static

from .agent import Agent
from .attachments import complete_mention, index_workspace
from .commands import read_dir_command
from .compact import compact_now, estimate_tokens
from .init_project import InitError, generate_guide
from .tools.approval import approve_all

HEADER_ICON = "⚡"
THINKING_TEXT = "_Quark is thinking…_"
WELCOME_TEXT = (
    "Ask Quark anything. @file attaches a file (→ accepts the suggestion), Tab switches "
    "Build/Plan, Esc stops a reply, Ctrl+C quits. "
    "Commands: /model, /compact, /new, /plan, /build, /init, /read-dir."
)
ROLE_LABELS = {"user": "You", "assistant": "Quark", "system": "System"}
SLASH_COMMANDS = ("/model", "/compact", "/new", "/plan", "/build", "/init", "/read-dir")
MODE_PLACEHOLDERS = {
    "build": "Build › ask Quark… (Tab: Plan mode)",
    "plan": "Plan › read-only, Quark proposes changes… (Tab: Build mode)",
}


class ApprovalScreen(ModalScreen[bool]):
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
        height: auto;
        margin: 1 0 0 0;
    }
    """

    BINDINGS = [("y", "approve", "Run"), ("n,escape", "reject", "Reject")]

    def __init__(self, question: str, detail: str):
        super().__init__()
        self.question = question
        self.detail = detail

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static(self.question, classes="label")
            yield Static(self.detail, markup=False)
            with Horizontal(id="buttons"):
                yield Button("Allow (y)", id="approve", variant="warning")
                yield Button("Reject (n)", id="reject")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "approve")

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_reject(self) -> None:
        self.dismiss(False)


class MentionSuggester(Suggester):
    """Completes a trailing @fragment to a workspace file path. The index is built on
    first use and stays local."""

    def __init__(self, workspace):
        super().__init__(use_cache=False, case_sensitive=True)
        self.workspace = workspace
        self._paths: list[str] | None = None

    async def get_suggestion(self, value: str) -> str | None:
        head, _, token = value.rpartition(" ")
        if not token.startswith("@") or len(token) < 2:
            return None
        if self._paths is None:
            self._paths = index_workspace(self.workspace)
        match = complete_mention(token[1:], self._paths)
        if match is None:
            return None
        return f"{head} @{match}" if head else f"@{match}"


def describe_call(name: str, arguments: dict) -> str:
    args = ", ".join(f"{k}={v!r}" for k, v in arguments.items())
    if len(args) > 80:
        args = args[:77] + "..."
    return f"{name}({args})"


def describe_result(output: str) -> str:
    first = output.strip().splitlines()[0] if output.strip() else ""
    if output.startswith("Error"):
        return f"✗ {first[:120]}"
    return f"✓ {len(output):,} chars"


class QuarkTUI(App):
    """Minimal chat TUI for Quark. A view layer only — all request, tool, and
    session logic stays in Agent; this just renders it and streams updates."""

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
    #prompt {
        dock: bottom;
    }
    """

    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        ("escape", "cancel", "Stop"),
        Binding("tab", "toggle_mode", "Build/Plan", priority=True),
    ]

    def __init__(self, agent: Agent, provider_label: str):
        super().__init__()
        self.agent = agent
        self.provider_label = provider_label
        self._cancel: threading.Event | None = None
        # The default stdin prompts can't work while Textual owns the terminal.
        for tool in agent.tools.all():
            question = getattr(tool, "approval_question", None)
            if question and tool.confirm is not approve_all:
                tool.confirm = functools.partial(self._confirm, question)

    def _confirm(self, question: str, detail: str) -> bool:
        """Called from the agent's worker thread; blocks it until the user answers."""
        answered = threading.Event()
        result: list[bool] = []

        def on_answer(approved: bool | None) -> None:
            result.append(bool(approved))
            answered.set()

        self.call_from_thread(self.push_screen, ApprovalScreen(question, detail), on_answer)
        answered.wait()
        return result[0]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon=HEADER_ICON)
        yield VerticalScroll(id="log")
        read_file = self.agent.tools.get("read_file")
        suggester = MentionSuggester(read_file.workspace) if read_file is not None else None
        yield Input(placeholder=MODE_PLACEHOLDERS[self.agent.mode], id="prompt", suggester=suggester)
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Quark"
        self._refresh_mode()
        self.query_one("#log", VerticalScroll).mount(Static(WELCOME_TEXT, classes="welcome"))
        self.query_one("#prompt", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        prompt = self.query_one("#prompt", Input)
        prompt.value = ""

        if text.startswith("/"):
            self._handle_command(text)
            return

        prompt.disabled = True
        self._add_message("user", text)
        self._run_step(text)

    def action_cancel(self) -> None:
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
        self.sub_title = (
            f"{self.agent.mode.capitalize()} · {self.provider_label} · "
            f"~{self.agent.context_tokens():,} tokens"
        )
        self.query_one("#prompt", Input).placeholder = MODE_PLACEHOLDERS[self.agent.mode]

    def _handle_command(self, text: str) -> None:
        command, _, argument = text.partition(" ")
        command = command.lower()
        argument = argument.strip()

        if command == "/model":
            self._cmd_model(argument)
        elif command == "/compact":
            self._cmd_compact(argument)
        elif command == "/new":
            self._cmd_new()
        elif command == "/read-dir":
            self._add_message("system", read_dir_command(self.agent.tools.read_roots, argument))
            self._refresh_mode()
        elif command == "/init":
            if self.agent.mode == "plan":
                self._add_message("system", "`/init` writes a file, so it's not available in Plan mode.")
            else:
                self.query_one("#prompt", Input).disabled = True
                self._cmd_init(argument)
        elif command in ("/plan", "/build"):
            self.agent.mode = command[1:]
            self._refresh_mode()
            self._add_message("system", f"{self.agent.mode.capitalize()} mode.")
        else:
            self._add_message(
                "system", f"Unknown command: `{command}`. Available: {', '.join(SLASH_COMMANDS)}."
            )

    def _cmd_model(self, argument: str) -> None:
        if not argument:
            self._add_message("system", f"Current model: `{self.agent.provider.model}`")
            return
        old_model = self.agent.provider.model
        self.agent.provider.model = argument
        provider_prefix = self.provider_label.split("/", 1)[0]
        self.provider_label = f"{provider_prefix}/{argument}"
        self._refresh_mode()
        self._add_message("system", f"Model changed: `{old_model}` → `{argument}`")

    def _cmd_new(self) -> None:
        self.agent.session.clear()
        self.agent.tools.evidence.clear()
        log = self.query_one("#log", VerticalScroll)
        log.remove_children()
        log.mount(Static(WELCOME_TEXT, classes="welcome"))
        self._refresh_mode()
        self._add_message("system", "Started a new session. Previous history cleared.")

    @work(thread=True)
    def _cmd_compact(self, focus: str = "") -> None:
        _, content = self.call_from_thread(self._add_message, "system", "_Compacting conversation…_")
        messages = self.agent.session.messages
        if not messages:
            self.call_from_thread(content.update, "Nothing to compact — the conversation is empty.")
            return
        try:
            before, before_total = estimate_tokens(messages), self.agent.context_tokens()
            self.agent.session.messages = compact_now(messages, self.agent.provider, focus)
            self.agent.session.save()
            after, after_total = estimate_tokens(self.agent.session.messages), self.agent.context_tokens()
            self.call_from_thread(
                content.update,
                f"Compacted conversation: history ~{before:,} → ~{after:,} tokens, "
                f"total context ~{before_total:,} → ~{after_total:,}.",
            )
            self.call_from_thread(self._refresh_mode)
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(content.update, f"Error compacting: {exc}")

    def _add_message(self, role: str, text: str) -> tuple[Widget, Widget]:
        """Mounts a chat bubble (label + content) and returns (bubble, content)
        so callers can restyle the bubble (e.g. on error) or update the
        content (e.g. as streamed text arrives) independently."""
        log = self.query_one("#log", VerticalScroll)
        bubble = Vertical(classes=f"bubble {role}")
        log.mount(bubble)
        bubble.mount(Static(ROLE_LABELS.get(role, role), classes="label"))

        content: Widget
        if role == "user":
            content = Static(text, classes="content", markup=False)
        else:
            content = Markdown(text, classes="content")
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
                self.call_from_thread(lines[-1].update, f"{label}  {describe_result(output)}")
            self.call_from_thread(self.query_one("#log", VerticalScroll).scroll_end, animate=False)

        return on_tool

    @work(thread=True)
    def _run_step(self, text: str) -> None:
        bubble, reply = self.call_from_thread(self._add_message, "assistant", THINKING_TEXT)
        buffer: list[str] = []
        report_tool = self._tool_reporter(bubble, reply)

        def on_delta(chunk: str) -> None:
            buffer.append(chunk)
            self.call_from_thread(reply.update, "".join(buffer))
            self.call_from_thread(self.query_one("#log", VerticalScroll).scroll_end, animate=False)

        def on_tool(name: str, arguments: dict, output: str | None) -> None:
            # Text streamed before a tool call was a preamble; the final answer replaces it.
            buffer.clear()
            self.call_from_thread(reply.update, THINKING_TEXT)
            report_tool(name, arguments, output)

        self._cancel = threading.Event()
        try:
            answer = self.agent.step(text, on_delta=on_delta, on_tool=on_tool, cancel=self._cancel)
            self.call_from_thread(reply.update, answer)
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(reply.update, f"Error: {exc}")
            self.call_from_thread(bubble.add_class, "error")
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
                content.update, f"Saved `{path.name}`. It's included in the context from the next message."
            )
        except InitError as exc:
            self.call_from_thread(content.update, str(exc))
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(content.update, f"Error: {exc}")
            self.call_from_thread(bubble.add_class, "error")
        finally:
            self._cancel = None
            self.call_from_thread(self._unlock_prompt)

    def _unlock_prompt(self) -> None:
        self._refresh_mode()
        prompt = self.query_one("#prompt", Input)
        prompt.disabled = False
        prompt.focus()
