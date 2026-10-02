from __future__ import annotations

import threading

from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Footer, Header, Input, Markdown, Static

from .agent import Agent
from .compact import compact_now, estimate_tokens
from .tools.shell import approve_all

HEADER_ICON = "⚡"
THINKING_TEXT = "_Quark is thinking…_"
WELCOME_TEXT = (
    "Ask Quark anything. Tab switches Build/Plan, Ctrl+C quits. "
    "Commands: /model, /compact, /new, /plan, /build."
)
ROLE_LABELS = {"user": "You", "assistant": "Quark", "system": "System"}
SLASH_COMMANDS = ("/model", "/compact", "/new", "/plan", "/build")
MODE_PLACEHOLDERS = {
    "build": "Build › ask Quark… (Tab: Plan mode)",
    "plan": "Plan › read-only, Quark proposes changes… (Tab: Build mode)",
}


class ShellApprovalScreen(ModalScreen[bool]):
    CSS = """
    ShellApprovalScreen {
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

    def __init__(self, command: str):
        super().__init__()
        self.command = command

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("Run shell command?", classes="label")
            yield Static(self.command, markup=False)
            with Horizontal(id="buttons"):
                yield Button("Run (y)", id="approve", variant="warning")
                yield Button("Reject (n)", id="reject")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "approve")

    def action_approve(self) -> None:
        self.dismiss(True)

    def action_reject(self) -> None:
        self.dismiss(False)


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
    #prompt {
        dock: bottom;
    }
    """

    BINDINGS = [
        ("ctrl+c", "quit", "Quit"),
        Binding("tab", "toggle_mode", "Build/Plan", priority=True),
    ]

    def __init__(self, agent: Agent, provider_label: str):
        super().__init__()
        self.agent = agent
        self.provider_label = provider_label
        shell = agent.tools.get("run_shell")
        # The default stdin prompt can't work while Textual owns the terminal.
        if shell is not None and shell.confirm is not approve_all:
            shell.confirm = self._confirm_shell

    def _confirm_shell(self, command: str) -> bool:
        """Called from the agent's worker thread; blocks it until the user answers."""
        answered = threading.Event()
        result: list[bool] = []

        def on_answer(approved: bool | None) -> None:
            result.append(bool(approved))
            answered.set()

        self.call_from_thread(self.push_screen, ShellApprovalScreen(command), on_answer)
        answered.wait()
        return result[0]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon=HEADER_ICON)
        yield VerticalScroll(id="log")
        yield Input(placeholder=MODE_PLACEHOLDERS[self.agent.mode], id="prompt")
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

    @work(thread=True)
    def _run_step(self, text: str) -> None:
        bubble, reply = self.call_from_thread(self._add_message, "assistant", THINKING_TEXT)
        buffer: list[str] = []
        started = False

        def on_delta(chunk: str) -> None:
            nonlocal started
            if not started:
                buffer.clear()
                started = True
            buffer.append(chunk)
            self.call_from_thread(reply.update, "".join(buffer))
            self.call_from_thread(self.query_one("#log", VerticalScroll).scroll_end, animate=False)

        try:
            self.agent.step(text, on_delta=on_delta)
        except Exception as exc:  # noqa: BLE001 - surface any failure in the UI instead of crashing it
            self.call_from_thread(reply.update, f"Error: {exc}")
            self.call_from_thread(bubble.add_class, "error")
        finally:
            self.call_from_thread(self._unlock_prompt)

    def _unlock_prompt(self) -> None:
        self._refresh_mode()
        prompt = self.query_one("#prompt", Input)
        prompt.disabled = False
        prompt.focus()
