from __future__ import annotations

from textual import work
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widget import Widget
from textual.widgets import Footer, Header, Input, Markdown, Static

from .agent import Agent

THINKING_PLACEHOLDER = "…"


class QuarkTUI(App):
    """Minimal chat TUI for Quark. A view layer only — all request, tool, and
    session logic stays in Agent; this just renders it and streams updates."""

    CSS = """
    #log {
        padding: 1 2;
    }
    .user {
        background: $primary 10%;
        border: round $primary;
        margin: 0 0 1 0;
        padding: 0 1;
    }
    .assistant {
        background: $surface;
        border: round $secondary;
        margin: 0 0 1 0;
        padding: 0 1;
    }
    .error {
        background: $error 20%;
        border: round $error;
        margin: 0 0 1 0;
        padding: 0 1;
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
        yield Header(show_clock=True)
        yield VerticalScroll(id="log")
        yield Input(placeholder="Ask Quark… (Ctrl+C to quit)", id="prompt")
        yield Footer()

    def on_mount(self) -> None:
        self.title = "Quark"
        self.sub_title = self.provider_label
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

    def _add_message(self, role: str, text: str) -> Widget:
        log = self.query_one("#log", VerticalScroll)
        widget: Widget
        if role == "user":
            widget = Static(text, classes=role, markup=False)
        else:
            widget = Markdown(text, classes=role)
        log.mount(widget)
        log.scroll_end(animate=False)
        return widget

    @work(thread=True)
    def _run_step(self, text: str) -> None:
        reply = self.call_from_thread(self._add_message, "assistant", THINKING_PLACEHOLDER)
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
            self.call_from_thread(reply.add_class, "error")
        finally:
            self.call_from_thread(self._unlock_prompt)

    def _unlock_prompt(self) -> None:
        prompt = self.query_one("#prompt", Input)
        prompt.disabled = False
        prompt.focus()
