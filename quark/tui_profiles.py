"""The TUI's model profiles screen (/profiles): add, test, edit, delete and use profiles, and pick
the duo's worker and expert, without editing ~/.quark/config.json by hand."""

from __future__ import annotations

from typing import Callable

from textual import work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, OptionList, Select, Static
from textual.widgets.option_list import Option

from . import profile_setup
from .i18n import tr
from .commands import _profiles, apply_saved_duo, provider_command
from .routing import MAIN_PROFILE, ProfileError, load_duo_settings, load_profiles

PROFILES_HELP = (
    "Enter / u use · a add · e edit · t test · d delete · w worker · x expert · o duo off · Esc close"
)


class ProfilesScreen(ModalScreen[None]):
    """Lists `main` and the saved profiles with their role; keys act on the highlighted one."""

    CSS = """
    ProfilesScreen { align: center middle; }
    #box { width: 90%; max-width: 110; height: auto; max-height: 90%; border: round $primary;
           background: $surface; padding: 1 2; }
    #title { text-style: bold; }
    #profiles { height: auto; max-height: 16; margin: 1 0; }
    #status { color: $text-muted; }
    #help { color: $text-muted; margin-top: 1; }
    """

    BINDINGS = [
        ("escape", "close", tr("Close")),
        ("a", "add", tr("Add")),
        ("e", "edit", tr("Edit")),
        ("t", "test", tr("Test")),
        ("d", "delete", tr("Delete")),
        ("u", "use", tr("Use")),
        ("w", "worker", tr("Worker")),
        ("x", "expert", tr("Expert")),
        ("o", "duo_off", tr("Duo off")),
    ]

    def __init__(self, agent, report: Callable[[str], None]):
        super().__init__()
        self.agent = agent
        self.report = report  # posts a line in the chat and refreshes the header
        self._confirm_delete: str | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="box"):
            yield Static(tr("Model profiles"), id="title")
            yield OptionList(id="profiles")
            yield Static("", id="status")
            yield Static(tr(PROFILES_HELP), id="help")

    def on_mount(self) -> None:
        self.refresh_list()
        self.query_one(OptionList).focus()

    # -- list ------------------------------------------------------------------------------

    def refresh_list(self, keep: str | None = None) -> None:
        agent = self.agent
        duo = load_duo_settings()
        active = agent.duo_active()
        current = getattr(agent.provider, "profile", None)
        main = agent.profiles.get(MAIN_PROFILE) if getattr(agent, "profiles", None) else agent.provider
        rows = [(MAIN_PROFILE, f"{getattr(main, 'name', '')} · {main.model}  " + tr("(how Quark was started)"))]
        for name, spec in load_profiles().items():
            details = f"{spec.get('provider')} · {spec.get('model') or tr('default model')}"
            if spec.get("base_url"):
                details += f" · {spec['base_url']}"
            if spec.get("context_window"):
                details += f" · {int(spec['context_window']):,} tokens"
            rows.append((name, details))
        options = []
        for name, details in rows:
            tags = []
            if duo.get("worker") == name:
                tags.append(tr("worker"))
            if (duo.get("expert") or (MAIN_PROFILE if duo.get("worker") else None)) == name:
                tags.append(tr("expert"))
            if name == current and not active:
                tags.append(tr("in use"))
            label = f"{name:<14} {details}" + (f"   [{', '.join(tags)}]" if tags else "")
            options.append(Option(label, id=name))
        options.append(Option(tr("+ Add a profile…"), id="__add__"))
        picker = self.query_one(OptionList)
        picker.clear_options()
        picker.add_options(options)
        ids = [o.id for o in options]
        target = keep if keep in ids else (current if current in ids else None)
        if target:
            picker.highlighted = ids.index(target)
        state = tr("Duo on" if active else "Duo off")
        if duo.get("worker"):
            state += tr(f" · worker {duo['worker']} · expert {duo.get('expert') or MAIN_PROFILE}")
        self.set_status(state)

    def set_status(self, text: str) -> None:
        self.query_one("#status", Static).update(text)

    def highlighted(self) -> str | None:
        picker = self.query_one(OptionList)
        if picker.highlighted is None:
            return None
        option_id = picker.get_option_at_index(picker.highlighted).id
        return None if option_id == "__add__" else option_id

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id == "__add__":
            self.action_add()
        else:
            self.action_use()

    # -- actions ---------------------------------------------------------------------------

    def action_close(self) -> None:
        self.dismiss(None)

    def action_add(self) -> None:
        self.app.push_screen(ProfileForm(None, {}), self._after_form)

    def action_edit(self) -> None:
        name = self.highlighted()
        if not name or name == MAIN_PROFILE:
            self.set_status(tr("'main' comes from how Quark was started; add a profile instead (a)."))
            return
        self.app.push_screen(ProfileForm(name, load_profiles().get(name, {})), self._after_form)

    def _after_form(self, saved: str | None) -> None:
        if saved:
            _profiles(self.agent).reload()
            if self.agent.duo is not None:
                apply_saved_duo(self.agent)
            self.report(tr(f"Profile {saved} saved."))
            self.refresh_list(keep=saved)

    def action_use(self) -> None:
        name = self.highlighted()
        if not name:
            return
        text = provider_command(self.agent, name)
        self.report(text)
        self.refresh_list(keep=name)
        if not text.startswith("Error"):
            self.dismiss(None)

    @work(thread=True, exclusive=True)
    def action_test(self) -> None:
        name = self.highlighted()
        if not name or name == MAIN_PROFILE:
            return
        self.app.call_from_thread(self.set_status, f"Testing {name}…")
        result = profile_setup.probe(load_profiles()[name])
        from .commands import _describe_probe

        self.app.call_from_thread(self.set_status, _describe_probe(name, result))

    def action_delete(self) -> None:
        name = self.highlighted()
        if not name or name == MAIN_PROFILE:
            return
        if self._confirm_delete != name:
            self._confirm_delete = name
            self.set_status(tr(f"Press d again to delete {name}."))
            return
        self._confirm_delete = None
        if getattr(self.agent.provider, "profile", None) == name and not self.agent.duo_active():
            self.set_status(tr(f"{name} is in use; switch to another profile first."))
            return
        try:
            profile_setup.remove_profile(name)
        except ProfileError as exc:
            self.set_status(tr(f"Error: {exc}"))
            return
        _profiles(self.agent).reload()
        self.report(tr(f"Profile {name} removed."))
        self.refresh_list()

    def _set_role(self, role: str) -> None:
        name = self.highlighted()
        if not name:
            return
        duo = load_duo_settings()
        worker = name if role == "worker" else duo.get("worker")
        expert = name if role == "expert" else (duo.get("expert") or MAIN_PROFILE)
        if not worker:
            self.set_status(tr("Choose the worker first (w on a local profile)."))
            return
        try:
            profile_setup.save_duo(worker, expert, True)
            summary = apply_saved_duo(self.agent)
        except (ProfileError, ValueError, RuntimeError) as exc:
            self.set_status(tr(f"Error: {exc}"))
            return
        self.report(summary)
        self.refresh_list(keep=name)

    def action_worker(self) -> None:
        self._set_role("worker")

    def action_expert(self) -> None:
        self._set_role("expert")

    def action_duo_off(self) -> None:
        duo = load_duo_settings()
        if not duo.get("worker"):
            return
        profile_setup.save_duo(duo["worker"], duo.get("expert"), False)
        self.report(apply_saved_duo(self.agent))
        self.refresh_list()


class ProfileForm(ModalScreen["str | None"]):
    """Add or edit one profile: provider, URL, key, model (listed after a test), context, name."""

    CSS = """
    ProfileForm { align: center middle; }
    #form { width: 90%; max-width: 100; height: auto; max-height: 95%; border: round $accent;
            background: $surface; padding: 1 2; }
    #form Label { margin-top: 1; color: $text-muted; }
    #result { margin-top: 1; }
    #buttons { height: auto; margin-top: 1; }
    #buttons Button { margin-right: 1; }
    """

    BINDINGS = [("escape", "cancel", tr("Cancel"))]

    def __init__(self, previous: str | None, spec: dict):
        super().__init__()
        self.previous = previous
        self.spec = spec
        self.models: list[dict] = []

    def compose(self) -> ComposeResult:
        spec = self.spec
        provider = spec.get("provider") or profile_setup.PRESETS[0]["provider"]
        choices = [(p["label"], p["provider"]) for p in profile_setup.PRESETS]
        if provider not in profile_setup.PRESET_BY_PROVIDER:
            choices.append((provider, provider))
        with VerticalScroll(id="form"):
            yield Static(tr(f"Edit profile {self.previous}" if self.previous else "New model profile"), id="ftitle")
            yield Label(tr("Provider"))
            yield Select(choices, value=provider, allow_blank=False, id="provider")
            yield Label(tr("Server URL (local servers, Ollama, or a proxy)"))
            yield Input(value=spec.get("base_url") or (profile_setup.PRESET_BY_PROVIDER.get(provider, {}).get("base_url") or ""), id="url")
            yield Label(tr("API key (kept in ~/.quark/.env; leave empty if it doesn't need one or to keep the saved one)"))
            yield Input(password=True, id="key")
            yield Label(tr("Model (Test lists the server's models)"))
            yield Input(value=spec.get("model") or "", placeholder="e.g. qwen3 or glm-5.3-flash:cloud", id="model")
            yield Select([], prompt=tr("Models found…"), id="models")
            yield Label(tr("Context window in tokens (e.g. 32768, 128000)"))
            yield Input(value=str(spec.get("context_window") or ""), restrict=r"[0-9]*", id="context")
            yield Label(tr("Name"))
            yield Input(value=self.previous or "", placeholder="e.g. strata", id="name")
            yield Static("", id="result")
            with Horizontal(id="buttons"):
                yield Button(tr("Test connection"), id="test")
                yield Button(tr("Save"), variant="primary", id="save")
                yield Button(tr("Cancel"), id="cancel")

    def on_mount(self) -> None:
        self.query_one("#models", Select).display = False
        self.query_one("#provider", Select).focus()

    def on_select_changed(self, event: Select.Changed) -> None:
        if event.select.id == "provider" and event.value != self.spec.get("provider"):
            preset = profile_setup.PRESET_BY_PROVIDER.get(str(event.value), {})
            self.query_one("#url", Input).value = preset.get("base_url") or ""
        elif event.select.id == "models" and event.value not in (Select.BLANK, None):
            self.query_one("#model", Input).value = str(event.value)
            info = next((m for m in self.models if m["id"] == event.value), {})
            context = self.query_one("#context", Input)
            if info.get("context_window") and not context.value:
                context.value = str(info["context_window"])

    def current_spec(self) -> dict:
        context = self.query_one("#context", Input).value.strip()
        return {
            "provider": str(self.query_one("#provider", Select).value),
            "base_url": self.query_one("#url", Input).value.strip() or None,
            "model": self.query_one("#model", Input).value.strip() or None,
            "context_window": int(context) if context else None,
            "api_key_env": self.spec.get("api_key_env"),
        }

    def show(self, text: str) -> None:
        self.query_one("#result", Static).update(text)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.dismiss(None)
        elif event.button.id == "test":
            self.show(tr("Testing…"))
            self.run_test(self.current_spec(), self.query_one("#key", Input).value.strip() or None)
        elif event.button.id == "save":
            self.save()

    @work(thread=True, exclusive=True)
    def run_test(self, spec: dict, key: str | None) -> None:
        result = profile_setup.probe(spec, key)
        self.app.call_from_thread(self._tested, spec, result)

    def _tested(self, spec: dict, result: dict) -> None:
        self.models = result["models"]
        if not result["ok"]:
            self.show(tr(f"[red]✗ {result['error']}[/red]"))
            return
        if result.get("base_url"):
            self.query_one("#url", Input).value = result["base_url"]
        picker = self.query_one("#models", Select)
        if self.models:
            picker.set_options([(m["id"], m["id"]) for m in self.models[:100]])
            picker.display = True
            if len(self.models) == 1 and not self.query_one("#model", Input).value:
                picker.value = self.models[0]["id"]
        name = self.query_one("#name", Input)
        if not name.value:
            name.value = profile_setup.suggest_name({**spec, "model": self.query_one("#model", Input).value or spec.get("model")})
        found = f"{len(self.models)} model(s)" if self.models else "it doesn't list its models"
        note = f"\n{result['note']}" if result.get("note") else ""
        self.show(tr(f"[green]✓ Working · {found}[/green]{note}"))

    def save(self) -> None:
        spec = self.current_spec()
        key = self.query_one("#key", Input).value.strip() or None
        name = self.query_one("#name", Input).value.strip() or profile_setup.suggest_name(spec)
        try:
            profile_setup.save_profile(name, spec, key)
            if self.previous and self.previous != name:
                duo = load_duo_settings()
                if self.previous in (duo.get("worker"), duo.get("expert")):
                    profile_setup.save_duo(
                        name if duo.get("worker") == self.previous else duo.get("worker"),
                        name if duo.get("expert") == self.previous else duo.get("expert"),
                        duo.get("enabled", True) is not False,
                    )
                profile_setup.remove_profile(self.previous)
        except (ProfileError, ValueError) as exc:
            self.show(tr(f"[red]✗ {exc}[/red]"))
            return
        self.dismiss(name)

    def action_cancel(self) -> None:
        self.dismiss(None)
