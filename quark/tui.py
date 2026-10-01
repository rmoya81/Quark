from __future__ import annotations

from textual import work
from textual.app import App, ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widget import Widget
from textual.widgets import Footer, Header, Input, Markdown, Static

from .agent import Agent

HEADER_ICON = "⚡"
THINKING_TEXT = "_Quark is thinking…_"
WELCOME_TEXT = "Ask Quark anything. Ctrl+C to quit."
ROLE_LABELS = {"user": "You", "assistant": "Quark"}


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
    .label {
        color: $text-muted;
        text-style: bold;
    }
    #prompt {
        dock: bottom;
    }
    """

    BINDINGS = [("ctrl+c", "quit", "Quit")]

    def __init__(self, agent: Agent, provider_label: str):
        super().__init__()
        self.agent = agent
        self.provider_label = provider_label

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True, icon=HEADER_ICON)
        yield VerticalScroll(id="log")
        yield Input(placeholder="Ask Quark… (Ctrl+C to quit)", id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Quark"
        self.sub_title = self.provider_label
        self.query_one("#log", VerticalScroll).mount(Static(WELCOME_TEXT, classes="welcome"))
        self.query_one("#prompt", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        text = event.value.strip()
        if not text:
            return
        prompt = self.query_one("#prompt", Input)
        prompt.value = ""
        prompt.disabled = True
        self._add_message("user", text)
        self._run_step(text)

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
        prompt = self.query_one("#prompt", Input)
        prompt.disabled = False
        prompt.focus()
