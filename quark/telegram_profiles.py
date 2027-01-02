"""`/profiles` in Telegram: model profiles with buttons, and a guided "add a profile" flow
(type → server URL → model from the server's list → context window → name). Mixed into
TelegramBridge; uses its send/edit/t helpers and its agent."""

from __future__ import annotations

import os
import threading
from typing import Any

from . import config, profile_setup
from .commands import _profiles
from .routing import MAIN_PROFILE, ProfileError, load_duo_settings, load_profiles

MAX_MODEL_BUTTONS = 12

PROFILE_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "pf_title": "🧩 Model profiles. Now: {state}\n\n{rows}\n\nTap a name to use it; 🛠 makes it the worker, 🧠 the expert.",
        "pf_none": "(no saved profiles yet)",
        "pf_duo_on": "duo · worker {worker} · expert {expert}",
        "pf_single": "{model}",
        "pf_add": "➕ Add profile",
        "pf_duo_off": "🤝 Duo off",
        "pf_confirm_delete": "Delete profile {name}?",
        "pf_yes_delete": "🗑 Yes, delete",
        "pf_cancel": "✖️ Cancel",
        "pf_deleted": "🗑 Profile {name} deleted.",
        "pf_kind": "What kind of model is it?",
        "pf_url": "Send me the server's URL{example}.",
        "pf_url_default": "Use {url}",
        "pf_needs_key": "🔑 {provider} needs an API key. Keys aren't sent through Telegram: put {var}=… in ~/.quark/.env on the computer (or add the profile from the web or the TUI), then try again.",
        "pf_testing": "⏳ Connecting to {url}…",
        "pf_failed": "⚠️ Couldn't connect: {error}",
        "pf_retry": "🔁 Try again",
        "pf_change_url": "✏️ Change URL",
        "pf_pick_model": "✅ Connected. Which model?",
        "pf_type_model": "✅ Connected. Send me the model's name.",
        "pf_context": "Context window for {model}? Pick one or send a number (like 300k).",
        "pf_skip": "Skip",
        "pf_name": "Name for this profile? Send one or use the suggestion.",
        "pf_use_name": "Use \"{name}\"",
        "pf_saved": "✅ Profile {name} saved: {details}.",
        "pf_use_now": "▶️ Use now",
        "pf_as_worker": "🛠 As worker",
        "pf_as_expert": "🧠 As expert",
        "pf_cancelled": "Profile setup cancelled.",
        "pf_bad_url": "That doesn't look like a URL (http://…). Send it again or /cancel.",
        "pf_role_set": "🤝 {text}",
        "cmd_profiles": "Model profiles: add, use, worker/expert",
    },
    "es": {
        "pf_title": "🧩 Perfiles de modelo. Ahora: {state}\n\n{rows}\n\nToca un nombre para usarlo; 🛠 lo pone de currante y 🧠 de experto.",
        "pf_none": "(todavía no hay perfiles guardados)",
        "pf_duo_on": "duo · currante {worker} · experto {expert}",
        "pf_single": "{model}",
        "pf_add": "➕ Añadir perfil",
        "pf_duo_off": "🤝 Apagar duo",
        "pf_confirm_delete": "¿Borro el perfil {name}?",
        "pf_yes_delete": "🗑 Sí, borrar",
        "pf_cancel": "✖️ Cancelar",
        "pf_deleted": "🗑 Perfil {name} borrado.",
        "pf_kind": "¿Qué tipo de modelo es?",
        "pf_url": "Mándame la URL del servidor{example}.",
        "pf_url_default": "Usar {url}",
        "pf_needs_key": "🔑 {provider} necesita una clave de API. Las claves no se mandan por Telegram: pon {var}=… en ~/.quark/.env en el ordenador (o añade el perfil desde la web o la TUI) y vuelve a probar.",
        "pf_testing": "⏳ Conectando con {url}…",
        "pf_failed": "⚠️ No he podido conectar: {error}",
        "pf_retry": "🔁 Reintentar",
        "pf_change_url": "✏️ Cambiar URL",
        "pf_pick_model": "✅ Conectado. ¿Qué modelo?",
        "pf_type_model": "✅ Conectado. Mándame el nombre del modelo.",
        "pf_context": "¿Ventana de contexto para {model}? Elige una o mándame un número (como 300k).",
        "pf_skip": "Saltar",
        "pf_name": "¿Nombre para este perfil? Mándame uno o usa la sugerencia.",
        "pf_use_name": "Usar «{name}»",
        "pf_saved": "✅ Perfil {name} guardado: {details}.",
        "pf_use_now": "▶️ Usar ahora",
        "pf_as_worker": "🛠 De currante",
        "pf_as_expert": "🧠 De experto",
        "pf_cancelled": "Alta de perfil cancelada.",
        "pf_bad_url": "Eso no parece una URL (http://…). Mándamela otra vez o /cancel.",
        "pf_role_set": "🤝 {text}",
        "cmd_profiles": "Perfiles de modelo: añadir, usar, currante/experto",
    },
}


class ProfilesFlow:
    """Expects the TelegramBridge attributes: agent, send, edit, t, _answer, busy."""

    _wizard: dict | None = None
    _profile_choices: list[str] = []

    # -- list ------------------------------------------------------------------------------

    def _profiles_menu(self, chat: int) -> None:
        agent = self.agent
        if agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return
        _profiles(agent).reload()
        duo = load_duo_settings()
        specs = load_profiles()
        names = [MAIN_PROFILE, *specs]
        self._profile_choices = names
        current = getattr(agent.provider, "profile", None)
        rows = []
        for name in names:
            if name == MAIN_PROFILE:
                details = f"{getattr(agent.profiles.get(MAIN_PROFILE), 'model', agent.provider.model)}"
            else:
                spec = specs[name]
                details = f"{spec.get('provider')} · {spec.get('model') or '?'}"
            tags = []
            if duo.get("worker") == name and agent.duo_active():
                tags.append("🛠")
            if (duo.get("expert") or MAIN_PROFILE) == name and agent.duo_active():
                tags.append("🧠")
            if name == current and not agent.duo_active():
                tags.append("✅")
            rows.append(f"{' '.join(tags) + ' ' if tags else ''}{name}: {details}")
        if len(names) == 1:
            rows.append(self.t("pf_none"))
        if agent.duo_active():
            state = self.t("pf_duo_on", worker=agent.duo.worker_name, expert=agent.duo.expert_name)
        else:
            state = self.t("pf_single", model=agent.provider.model)
        keyboard = []
        for i, name in enumerate(names):
            row = [{"text": f"▶️ {name}", "callback_data": f"pf:use:{i}"},
                   {"text": "🛠", "callback_data": f"pf:w:{i}"},
                   {"text": "🧠", "callback_data": f"pf:x:{i}"}]
            if name != MAIN_PROFILE:
                row.append({"text": "🗑", "callback_data": f"pf:del:{i}"})
            keyboard.append(row)
        last = [{"text": self.t("pf_add"), "callback_data": "pf:add"}]
        if agent.duo_active():
            last.append({"text": self.t("pf_duo_off"), "callback_data": "pf:off"})
        keyboard.append(last)
        self.send(chat, self.t("pf_title", state=state, rows="\n".join(rows)), keyboard=keyboard)

    def _profile_button(self, chat: int, message_id: int | None, rest: str) -> None:
        action, _, arg = rest.partition(":")
        names = self._profile_choices
        name = names[int(arg)] if arg.isdigit() and int(arg) < len(names) else None
        if action == "add":
            self._wizard_start(chat)
        elif action == "use" and name:
            self._profile_command(chat, "provider", name)
        elif action in ("w", "x") and name:
            self._set_role(chat, "worker" if action == "w" else "expert", name)
        elif action == "off":
            duo = load_duo_settings()
            if duo.get("worker"):
                profile_setup.save_duo(duo["worker"], duo.get("expert"), False)
            from .commands import apply_saved_duo

            self.send(chat, self.t("pf_role_set", text=apply_saved_duo(self.agent)))
        elif action == "del" and name:
            self.send(chat, self.t("pf_confirm_delete", name=name), keyboard=[[
                {"text": self.t("pf_yes_delete"), "callback_data": f"pf:delok:{arg}"},
                {"text": self.t("pf_cancel"), "callback_data": "pf:none"},
            ]])
        elif action == "delok" and name:
            try:
                if self.agent.duo_active() and name in (self.agent.duo.worker_name, self.agent.duo.expert_name):
                    raise ProfileError(f"'{name}' is in use by the duo")
                profile_setup.remove_profile(name)
            except ProfileError as exc:
                self.send(chat, self.t("error", error=exc))
                return
            _profiles(self.agent).reload()
            if message_id:
                self.edit(chat, message_id, self.t("pf_deleted", name=name))
        elif action in ("wcancel", "t", "url", "retry", "chgurl", "m", "c", "n"):
            self._wizard_button(chat, action, arg)

    def _profile_command(self, chat: int, command: str, argument: str) -> None:
        try:
            result = self.m_builtin(command, argument)
        except Exception as exc:  # noqa: BLE001 - RequestError (busy) or a profile problem
            self.send(chat, self.t("error", error=exc))
            return
        self.send(chat, result["text"])

    def _set_role(self, chat: int, role: str, name: str) -> None:
        from .commands import apply_saved_duo

        duo = load_duo_settings()
        worker = name if role == "worker" else duo.get("worker")
        expert = name if role == "expert" else (duo.get("expert") or MAIN_PROFILE)
        if not worker:
            self.send(chat, self.t("error", error="choose the worker first (🛠)"))
            return
        if self.busy:
            self.send(chat, self.t("busy"))
            return
        try:
            profile_setup.save_duo(worker, expert, True)
            text = apply_saved_duo(self.agent)
        except (ProfileError, ValueError, RuntimeError) as exc:
            self.send(chat, self.t("error", error=exc))
            return
        self.send(chat, self.t("pf_role_set", text=text))

    # -- guided add ------------------------------------------------------------------------

    def _wizard_start(self, chat: int) -> None:
        self._wizard = {"chat": chat, "step": "kind", "spec": {}}
        keyboard = [[{"text": p["label"].split(" (")[0], "callback_data": f"pf:t:{i}"}] for i, p in enumerate(profile_setup.PRESETS)]
        keyboard.append([{"text": self.t("pf_cancel"), "callback_data": "pf:wcancel"}])
        self.send(chat, self.t("pf_kind"), keyboard=keyboard)

    def _wizard_button(self, chat: int, action: str, arg: str) -> None:
        wizard = self._wizard
        if action == "wcancel" or wizard is None:
            self._wizard = None
            self.send(chat, self.t("pf_cancelled") if action == "wcancel" else self.t("expired"))
            return
        spec = wizard["spec"]
        if action == "t" and arg.isdigit() and int(arg) < len(profile_setup.PRESETS):
            preset = profile_setup.PRESETS[int(arg)]
            spec.clear()
            spec["provider"] = preset["provider"]
            if preset["key"]:
                var = config.API_KEY_ENV_VARS.get(preset["provider"], "")
                if not os.environ.get(var):
                    self._wizard = None
                    self.send(chat, self.t("pf_needs_key", provider=preset["label"].split(" (")[0], var=var))
                    return
            if preset["provider"] in ("custom", "ollama"):
                self._ask_url(chat, preset["base_url"])
            else:
                self._wizard_probe(chat)
        elif action == "url" and wizard.get("default_url"):
            spec["base_url"] = wizard["default_url"]
            self._wizard_probe(chat)
        elif action == "retry":
            self._wizard_probe(chat)
        elif action == "chgurl":
            self._ask_url(chat, spec.get("base_url"))
        elif action == "m" and arg.isdigit() and int(arg) < len(wizard.get("models", [])):
            model = wizard["models"][int(arg)]
            spec["model"] = model["id"]
            if model.get("context_window"):
                spec["context_window"] = model["context_window"]
                self._ask_name(chat)
            else:
                self._ask_context(chat)
        elif action == "c":
            if arg.isdigit():
                spec["context_window"] = int(arg)
            self._ask_name(chat)
        elif action == "n" and wizard.get("suggested"):
            self._wizard_save(chat, wizard["suggested"])

    def _ask_url(self, chat: int, default: str | None) -> None:
        wizard = self._wizard
        wizard["step"] = "url"
        wizard["default_url"] = default
        example = f" (e.g. {default})" if default else ""
        keyboard = [[{"text": self.t("pf_url_default", url=default), "callback_data": "pf:url"}]] if default else None
        self.send(chat, self.t("pf_url", example=example), keyboard=keyboard)

    def _wizard_probe(self, chat: int) -> None:
        wizard = self._wizard
        wizard["step"] = "probing"
        spec = wizard["spec"]
        self.send(chat, self.t("pf_testing", url=spec.get("base_url") or spec["provider"]))

        def run() -> None:
            result = profile_setup.probe(spec)
            if self._wizard is not wizard:
                return
            if not result["ok"]:
                wizard["step"] = "failed"
                keyboard = [[{"text": self.t("pf_retry"), "callback_data": "pf:retry"}]]
                if spec["provider"] in ("custom", "ollama"):
                    keyboard[0].append({"text": self.t("pf_change_url"), "callback_data": "pf:chgurl"})
                keyboard.append([{"text": self.t("pf_cancel"), "callback_data": "pf:wcancel"}])
                self.send(chat, self.t("pf_failed", error=result["error"]), keyboard=keyboard)
                return
            if result.get("base_url"):
                spec["base_url"] = result["base_url"]
                self.send(chat, f"ℹ️ {result['note']}")
            models = result["models"]
            wizard["models"] = models[:MAX_MODEL_BUTTONS]
            if len(models) == 1:
                spec["model"] = models[0]["id"]
                if models[0].get("context_window"):
                    spec["context_window"] = models[0]["context_window"]
                    self._ask_name(chat)
                else:
                    self._ask_context(chat)
            elif models:
                wizard["step"] = "model"
                keyboard = [[{"text": m["id"], "callback_data": f"pf:m:{i}"}] for i, m in enumerate(wizard["models"])]
                self.send(chat, self.t("pf_pick_model"), keyboard=keyboard)
            else:
                wizard["step"] = "model"
                self.send(chat, self.t("pf_type_model"))

        threading.Thread(target=run, daemon=True).start()

    def _ask_context(self, chat: int) -> None:
        self._wizard["step"] = "context"
        row = [{"text": f"{c // 1000 if c % 1000 == 0 else round(c / 1024)}k", "callback_data": f"pf:c:{c}"} for c in profile_setup.CONTEXT_CHOICES]
        big = [{"text": "256k", "callback_data": "pf:c:262144"}, {"text": "1M", "callback_data": "pf:c:1048576"}]
        keyboard = [row, big, [{"text": self.t("pf_skip"), "callback_data": "pf:c:0"}]]
        self.send(chat, self.t("pf_context", model=self._wizard["spec"].get("model") or "?"), keyboard=keyboard)

    def _ask_name(self, chat: int) -> None:
        wizard = self._wizard
        wizard["step"] = "name"
        wizard["suggested"] = profile_setup.suggest_name(wizard["spec"])
        keyboard = [[{"text": self.t("pf_use_name", name=wizard["suggested"]), "callback_data": "pf:n"}]]
        self.send(chat, self.t("pf_name"), keyboard=keyboard)

    def _wizard_text(self, chat: int, text: str) -> bool:
        """Typed answers during the guided flow. Returns False when no flow is waiting for text."""
        wizard = self._wizard
        if wizard is None or wizard["chat"] != chat or wizard["step"] not in ("url", "model", "name", "context"):
            return False
        spec = wizard["spec"]
        text = text.strip()
        if wizard["step"] == "url":
            if not text.startswith(("http://", "https://")):
                self.send(chat, self.t("pf_bad_url"))
                return True
            spec["base_url"] = text.rstrip("/")
            self._wizard_probe(chat)
        elif wizard["step"] == "model":
            spec["model"] = text.split()[0]
            self._ask_context(chat)
        elif wizard["step"] == "context":
            from .commands import parse_tokens

            try:
                spec["context_window"] = parse_tokens(text)
            except ValueError as exc:
                self.send(chat, self.t("error", error=exc))
                return True
            self._ask_name(chat)
        else:
            self._wizard_save(chat, text.split()[0])
        return True

    def _wizard_save(self, chat: int, name: str) -> None:
        spec = self._wizard["spec"]
        try:
            saved = profile_setup.save_profile(name, spec)
        except (ProfileError, ValueError) as exc:
            self.send(chat, self.t("error", error=exc))
            return
        self._wizard = None
        if self.agent is not None:
            _profiles(self.agent).reload()
        details = f"{saved['provider']} · {saved.get('model') or '?'}"
        if saved.get("context_window"):
            details += f" · {saved['context_window']:,} tokens"
        names = [MAIN_PROFILE, *load_profiles()]
        self._profile_choices = names
        i = names.index(name)
        self.send(chat, self.t("pf_saved", name=name, details=details), keyboard=[[
            {"text": self.t("pf_use_now"), "callback_data": f"pf:use:{i}"},
            {"text": self.t("pf_as_worker"), "callback_data": f"pf:w:{i}"},
            {"text": self.t("pf_as_expert"), "callback_data": f"pf:x:{i}"},
        ]])


def merge_strings(strings: dict[str, dict[str, Any]]) -> None:
    for language, table in PROFILE_STRINGS.items():
        strings.setdefault(language, {}).update(table)
