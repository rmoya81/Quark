"""`quark telegram`: talk to the agent from Telegram while it runs on your computer.

The bot is a front end for the same core as `quark serve` (see server.py): one agent, the
same session on disk as `quark tui` in that workspace, replies streamed into the chat,
tool calls shown as they happen and approvals (run_shell in `ask` mode, MCP tools, ...)
answered with inline buttons.

It uses long polling (`getUpdates`) over httpx, so it needs no public address, no open port
and no extra dependency. Only private chats with a paired Telegram user are served: anyone
else gets a one-line refusal, and a button pressed by someone else does nothing.

Configuration lives in ~/.quark/telegram.json (written by `quark telegram pair`, mode 600):

    {
      "token": "123456:ABC...",          # or QUARK_TELEGRAM_TOKEN
      "allowed_users": [111111111],       # numeric Telegram user ids
      "language": "es",                   # optional; default: the user's Telegram language
      "approval_timeout": 0,              # optional: seconds before an unanswered approval is
                                          # denied (default: it waits; see also approval_deny_after)
      "shell_command": true,              # allow /sh <command>
      "shell_timeout": 90,
      "notify_start": true,               # say hello when the bot comes online
      "mirror": false,                    # also send here the replies given in `quark tui`/`web`
      "voice_replies": "auto",            # answer a voice note with a voice note too; "always", "off"
      "web_url": "https://pc.example.net",  # where `quark web` is reached from the phone, for /web
      "web_local": "http://localhost:8765",  # and from this computer (this is the default)
      "web_start": "systemctl --user start quark-web",  # optional: /web turns it on with this
      "web_stop": "systemctl --user stop quark-web",    # optional: and /weboff turns it off
      "api_base": "https://api.telegram.org",  # or a self-hosted Bot API server
      "fallbacks": [                      # optional: tried in order when the model fails
        {"provider": "custom", "model": "qwen3", "base_url": "http://localhost:8082/v1"},
        "local"                           # or a profile name from ~/.quark/config.json
      ]
    }

Telegram doesn't encrypt chats with bots end to end: don't send anything through it you
wouldn't put in a cloud service.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urlsplit

from .i18n import momentum_line
from .momentum import EMOJI as MOMENTUM_EMOJI, MODE as MOMENTUM_MODE, NAME as MOMENTUM_NAME
from . import config
from .server import RequestError, Server
from .session import validate_name
from .team import team_task
from .telegram_profiles import ProfilesFlow, merge_strings
from .telegram_voice import VoiceNotes
from .telegram_voice import merge_strings as merge_voice_strings
from .tools.base import Tool
from .webclient import Follower, WebClient, WebError
from .message import said_by_user

TELEGRAM_CONFIG_PATH = config.CONFIG_DIR / "telegram.json"
STATE_PATH = config.CONFIG_DIR / "telegram-state.json"
LEGACY_TOKEN_PATH = config.CONFIG_DIR / "telegram.token"
WEB_LOCAL = "http://localhost:8765/"
WEB_SWITCH_SECONDS = 15.0  # how long /web and /weboff wait for the web to come up or go away
TOKEN_ENV = "QUARK_TELEGRAM_TOKEN"

MAX_MESSAGE = 4000  # Telegram's limit is 4096 characters; leave room for a prefix
EDIT_INTERVAL = 1.2  # seconds between edits of a streaming message (Telegram rate limits)
STALE_UPDATE_SECONDS = 600  # messages older than this when the bot starts are skipped
SESSION_BUTTONS = 12  # sessions offered by /sessions
SESSION_PREVIEW = 600  # characters of the last reply shown after switching sessions
FOLLOW_INTERVAL = 2.0  # seconds between looks at whether quark web has this conversation open
MIRROR_INTERVAL = 2.0  # seconds between looks at the session file for replies given elsewhere
RETRY_PRIMARY_AFTER = 1800  # seconds on a fallback model before trying the main one again
# Commands that /sh confirms with a button even when Quark runs commands without asking. A list
# can't catch everything: in `ask` mode every command is confirmed anyway.
DANGEROUS_SHELL = re.compile(
    r"\bmkfs|\bdd\s+if=|:\(\)\s*\{|\bshutdown\b|\breboot\b|\bpoweroff\b|>\s*/dev/sd|"
    r"\brm\s+(-\S*\s+)*-[a-zA-Z]*[rR]|\bfind\b.*\s-delete\b|\bshred\b|\bwipefs\b|"
    r"chmod\s+-R|chown\s+-R|\|\s*(sudo\s+)?(ba|z|da)?sh\b|\bgit\s+push\b.*(--force|\s-f\b)|"
    r"\bgit\s+(reset\s+--hard|clean\s+-\S*[fdx])|\bsudo\b"
)

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "online": "🟢 Quark is online — {model} · session {session} · {workspace}\n/help for commands.",
        "private": "🔒 This is a private bot.",
        "help": (
            "Write normally to talk to Quark (same session as `quark tui`).\n"
            "/stop — stop the current reply\n"
            "/status — model, session, context and cost\n"
            "/new [name] — start a new conversation (the current one is kept)\n"
            "/sessions — list your sessions and switch to one (the web's too)\n"
            "/web — open the current session in the browser\n"
            "/weboff — turn the web off\n"
            "/rename <name> — rename the current session\n"
            "/context [tokens] — see or change the context window\n"
            "/memory — what Quark remembers between sessions (add, forget P1)\n"
            "/hooks — the hooks that run; trust or untrust this project's own\n"
            "/provider [profile] — list the model profiles or switch to one\n"
            "/profiles — add, use and pair model profiles, with buttons\n"
            "/duo — local worker + cloud expert: status, on/off\n"
            "/equipo <task> — architect, senior, junior and reviewer work on it in turn (/equipo: roles)\n"
            "/expert <message> — send this message to the expert model\n"
            "/undo — undo the last turn, file changes included\n"
            "/rewind <n> — drop the last n messages and their file changes\n"
            "/diff — what the last turn changed in the files\n"
            "/share [only] — this conversation as a web page to send to someone, keys hidden (only: without the tools)\n"
            "/export [html|md|json] — get this conversation as a file\n"
            "/mcp — MCP servers and how they are doing\n"
            "/plan · /build — switch mode\n"
            f"/{MOMENTUM_MODE} — {MOMENTUM_EMOJI} {MOMENTUM_NAME} mode: works until the task is done and checked\n"
            f"/task <what> — {MOMENTUM_NAME} in the background on its own branch · /tasks — how they go, merge or discard\n"
            "/sh <command> — run a shell command directly\n"
            "/help — this message"
        ),
        "queued": "⏳ Queued ({position}).",
        "thinking": "…",
        "tools": "🔧 {count} tool calls",
        "no_text": "(no text in the reply)",
        "mirrored": "💻 From the terminal · {question}",
        "following": "🔗 This conversation is open in quark web: the bot follows it there, so the phone, the computer and this chat see the same agent.",
        "unfollowed": "🔗 quark web closed this conversation: the bot answers here on its own again.",
        "follow_lost": "The conversation's agent in quark web stopped before answering.",
        "sessions": "💬 Sessions in {workspace} (newest first). Now on: {current}",
        "archived": "\n🗄 {count} archived: they're in the web. /session <name> opens one.",
        "web_open": "🌐 Open {session}",
        "web_link": "Session {session} in the browser. If it asks for the access token, open the link "
        "in the browser where you already use Quark (in Telegram's own viewer: ⋮ → Open in…).",
        "web_down": "⚠️ Quark web isn't answering right now ({error}). The link will work when it's back on.\n\n",
        "web_unset": "I don't know the web's address. Set \"web_url\" in ~/.quark/telegram.json and restart the bot.",
        "cmd_web": "Open this session in the browser",
        "web_local": "\n\nOn the computer:\n{link}",
        "web_start_failed": "⚠️ I couldn't turn the web on: {error}",
        "web_off": "🌙 Web off. /web turns it on again.",
        "web_already_off": "The web was already off. /web turns it on.",
        "web_stop_failed": "⚠️ I couldn't turn the web off: {error}",
        "web_stop_unset": "I don't know how to turn the web off. Set \"web_stop\" in ~/.quark/telegram.json and restart the bot.",
        "web_busy": "⏳ The web is in the middle of a task. Turning it off now cuts it short.",
        "web_unsure": "I can't tell whether the web is in the middle of a task. Turning it off would cut it short.",
        "web_off_anyway": "🌙 Turn it off anyway",
        "web_keep": "Leave it on",
        "web_kept": "The web stays on.",
        "cmd_task": "Momentum in the background on its own branch",
        "cmd_tasks": "Background tasks: how they go, merge or discard",
        "task_usage": "Say what the task should do: /task make the parser accept tabs",
        "task_started_web": "🌿 Task {name} started on branch quark/{name}. quark web runs it: its permissions are asked there and on the phone app. /tasks shows how it goes.",
        "task_started_local": "🌿 Task {name} started on branch quark/{name}. /tasks shows how it goes. Nobody can approve its commands while it runs: those that run in the sandbox go ahead, the rest are refused.",
        "task_shell_off": "⚠️ Commands are off (shell_mode isn't set), so {name} can't run tests or builds and its check won't run. To let tasks run them in the sandbox, set \"shell_mode\": \"ask\" in ~/.quark/config.json on the computer and restart the bot.",
        "tasks_none": "No background tasks yet. Start one with /task <what>.",
        "tasks_head": "🌿 Background tasks:",
        "task_merge": "✅ Merge {name}",
        "task_discard": "🗑 Discard {name}",
        "task_diff": "📄 Changes of {name}",
        "task_discarded": "Discarded {name}.",
        "task_sure_merge": "Merge {name}? Its {count} changed files go into {folder}, on branch {branch}{how}. Nothing is pushed to GitHub.",
        "task_how_uncommitted": ", as uncommitted changes",
        "task_how_commit": ", with a merge commit",
        "task_no_branch": "(none: detached HEAD)",
        "task_nothing": "{name} changed no files, so there's nothing to merge. Discard it when you've read its answer.",
        "task_merge_short": "✅ Merge",
        "task_discard_short": "🗑 Discard",
        "task_diff_short": "📄 Changes",
        "task_files": "{n} files",
        "task_waiting_what": "🌿 Task {name} is waiting for your permission: {question}\nAnswer it in quark web or the phone app. In Momentum only sandboxed commands go ahead alone; other steps (side agents, MCP tools, edits when edits ask) still ask.",
        "task_sure_discard": "Discard {name}? Its branch and its changes are deleted, and that can't be undone.",
        "task_yes_merge": "✅ Yes, merge",
        "task_yes_discard": "🗑 Yes, discard",
        "task_cancel": "Cancel",
        "task_cancelled": "Nothing done with {name}.",
        "task_no_diff": "{name} changed no files.",
        "task_ended": "🌿 Task {name} is {status}.",
        "task_waiting": "🌿 Task {name} is waiting for your permission: answer it in quark web or the phone app.",
        "web_timeout": "it isn't answering at {address}",
        "web_still_on": "it's still answering at {address}",
        "cmd_weboff": "Turn the web off",
        "no_sessions": "No saved sessions yet in this workspace.",
        "session_opened": "💬 Now on session {session} ({count} messages).{last}",
        "session_last": "\n\nLast reply:\n{text}",
        "session_missing": "There's no session called {session}. /sessions lists them.",
        "ago_now": "now",
        "ago_min": "{n} min ago",
        "ago_hour": "{n} h ago",
        "ago_day": "{n} d ago",
        "cmd_sessions": "List sessions and switch",
        "new_session": "➕ New session",
        "new_named": "💬 New session {session}.",
        "renamed": "✏️ {text}",
        "cmd_rename": "Rename the current session",
        "cmd_context": "See or change the context window",
        "cmd_memory": "See or change what Quark remembers between sessions",
        "cmd_hooks": "The hooks that run; trust this project's own",
        "cmd_provider": "Model profiles / switch",
        "cmd_duo": "Local worker + cloud expert",
        "cmd_expert": "Send a message to the expert model",
        "cmd_equipo": "Team of roles works on a task (no task: list roles)",
        "error": "⚠️ {error}",
        "stopped": "⏹ Stopped.",
        "nothing_running": "Nothing is running.",
        "approve": "✅ Approve",
        "deny": "❌ Deny",
        "always": "♾️ Always in this chat",
        "remember": "📁 Always in this project: {rule}",
        "remembered": "✅ Approved · from now on in this project: {rule}",
        "tell": "✍️ Tell it what to do",
        "tell_ask": "✍️ Write what it should do instead: your next message goes with the refusal. /cancel to answer with the buttons.",
        "told": "❌ Denied · told it: {note}",
        "approved": "✅ Approved",
        "denied": "❌ Denied",
        "expired": "That request is no longer pending.",
        "not_ready": "⚠️ Quark isn't ready: {error}",
        "new": "🧹 Session {session} cleared.",
        "mode": "Mode: {mode}",
        "busy": "Wait for the current reply to finish (or /stop it) first.",
        "sh_disabled": "/sh is turned off (shell_command in ~/.quark/telegram.json).",
        "sh_usage": "Usage: /sh <command>",
        "sh_confirm": "🛑 This looks destructive:\n{command}\nRun it anyway?",
        "sh_off": "/sh is off because Quark's shell is off here (--shell-mode off).",
        "sh_ask": "Run this command?\n{command}",
        "sh_no_network": "Not run: the network is off for commands (--shell-network off) and there's no sandbox here to cut it.",
        "sh_no_domains": "Not run: commands may only reach some domains (--shell-allow-domain) and there's no sandbox here to enforce it.",
        "run": "▶️ Run",
        "cancel": "✖️ Cancel",
        "cancelled": "Cancelled.",
        "sh_timeout": "⏱️ Timed out after {seconds} s.",
        "fallback": "⚠️ {model} failed ({error}). Trying {next}…",
        "primary_back": "↩️ Back on {model}.",
        "unknown_command": "Unknown command. /help",
        "undone": "↩️ Last turn undone.",
        "rewound": "↩️ Rewound {count} message(s).",
        "files_restored": "📁 {count} file(s) restored: {names}",
        "files_failed": "⚠️ Files not restored: {error}",
        "rewind_usage": "Usage: /rewind <n> [--keep-files]",
        "unsupported": "I can read text, photos and files; not this kind of message.",
        "file_too_big": "⚠️ {name} is {size} MB; bots can only download files up to 20 MB.",
        "file_failed": "⚠️ Couldn't get {name} from Telegram: {error}",
        "file_saved": "📎 Saved to {path}",
        "cmd_stop": "Stop the current reply",
        "cmd_status": "Model, session, context and cost",
        "cmd_new": "New conversation (the current one is kept), or /new <name>",
        "cmd_undo": "Undo the last turn",
        "cmd_diff": "What the last turn changed in the files",
        "cmd_export": "This conversation as a file (html, md or json)",
        "cmd_share": "This conversation as a web page to share, keys hidden",
        "share_hidden": "🔒 Hid {count} key(s), token(s) or private address(es). Opens in any browser; review it before sharing.",
        "share_clean": "Opens in any browser. No keys or tokens found to hide; review it before sharing.",
        "share_json": "⚠️ The JSON keeps everything, keys included: it is for you, to import it elsewhere. To share, use /share.",
        "cmd_mcp": "MCP servers and their state",
        "cmd_plan": "Plan mode (read-only)",
        "cmd_build": "Build mode",
        f"cmd_{MOMENTUM_MODE}": f"{MOMENTUM_NAME} mode (works until done and checked)",
        "mode_momentum": f"{MOMENTUM_EMOJI} {MOMENTUM_NAME} mode: Quark works on its own until the task is done and the check passes. /stop stops it.",
        "cmd_sh": "Run a shell command",
        "cmd_help": "Help",
    },
    "es": {
        "online": "🟢 Quark en línea — {model} · sesión {session} · {workspace}\n/help para ver los comandos.",
        "private": "🔒 Este bot es privado.",
        "help": (
            "Escribe normal para hablar con Quark (misma sesión que `quark tui`).\n"
            "/stop — parar la respuesta en curso\n"
            "/status — modelo, sesión, contexto y coste\n"
            "/new [nombre] — empezar una conversación nueva (la actual se guarda)\n"
            "/sessions — ver tus sesiones y pasar a otra (la de la web también)\n"
            "/web — abrir la sesión actual en el navegador\n"
            "/weboff — apagar la web\n"
            "/rename <nombre> — renombrar la sesión actual\n"
            "/context [tokens] — ver o cambiar la ventana de contexto\n"
            "/memory — lo que Quark recuerda entre sesiones (add, forget P1)\n"
            "/hooks — los hooks que se ejecutan; aprobar o retirar los de este proyecto\n"
            "/provider [perfil] — ver los perfiles de modelo o cambiar a uno\n"
            "/profiles — añadir, usar y emparejar perfiles de modelo, con botones\n"
            "/duo — currante local + experto en la nube: estado, on/off\n"
            "/equipo <tarea> — arquitecto, senior, junior y reviewer la trabajan por turnos (/equipo: roles)\n"
            "/expert <mensaje> — mandar este mensaje al modelo experto\n"
            "/undo — deshacer el último turno, cambios en ficheros incluidos\n"
            "/rewind <n> — quitar los últimos n mensajes y sus cambios en ficheros\n"
            "/diff — qué cambió el último turno en los ficheros\n"
            "/share [solo] — esta conversación como página web para mandarla a alguien, claves ocultas (solo: sin las herramientas)\n"
            "/export [html|md|json] — recibir esta conversación como archivo\n"
            "/mcp — servidores MCP y cómo van\n"
            "/plan · /build — cambiar de modo\n"
            f"/{MOMENTUM_MODE} — {MOMENTUM_EMOJI} modo {MOMENTUM_NAME}: trabaja hasta terminar y comprobar la tarea\n"
            f"/task <qué> — {MOMENTUM_NAME} en segundo plano, en su propia rama · /tasks — cómo van, fusionar o descartar\n"
            "/sh <comando> — ejecutar un comando de shell directamente\n"
            "/help — este mensaje"
        ),
        "queued": "⏳ En cola ({position}).",
        "thinking": "…",
        "tools": "🔧 {count} herramientas",
        "no_text": "(la respuesta no trae texto)",
        "mirrored": "💻 Desde la terminal · {question}",
        "following": "🔗 Esta conversación está abierta en quark web: el bot la sigue allí, así el móvil, el ordenador y este chat ven el mismo agente.",
        "unfollowed": "🔗 quark web ha cerrado esta conversación: el bot vuelve a responder aquí por su cuenta.",
        "follow_lost": "El agente de esta conversación en quark web se paró antes de responder.",
        "sessions": "💬 Sesiones en {workspace} (las más recientes primero). Ahora en: {current}",
        "archived": "\n🗄 {count} archivadas: están en la web. /session <nombre> abre una.",
        "web_open": "🌐 Abrir {session}",
        "web_link": "Sesión {session} en el navegador. Si te pide el token de acceso, abre el enlace "
        "en el navegador donde ya usas Quark (en el visor de Telegram: ⋮ → Abrir en…).",
        "web_down": "⚠️ La web de Quark no responde ahora mismo ({error}). El enlace servirá cuando vuelva.\n\n",
        "web_unset": "No sé la dirección de la web. Pon \"web_url\" en ~/.quark/telegram.json y reinicia el bot.",
        "cmd_web": "Abrir esta sesión en el navegador",
        "web_local": "\n\nEn el ordenador:\n{link}",
        "web_start_failed": "⚠️ No he podido encender la web: {error}",
        "web_off": "🌙 Web apagada. /web la vuelve a encender.",
        "web_already_off": "La web ya estaba apagada. /web la enciende.",
        "web_stop_failed": "⚠️ No he podido apagar la web: {error}",
        "web_stop_unset": "No sé cómo apagar la web. Pon \"web_stop\" en ~/.quark/telegram.json y reinicia el bot.",
        "web_busy": "⏳ La web está a mitad de una tarea. Si la apagas ahora, se corta.",
        "web_unsure": "No puedo saber si la web está a mitad de una tarea. Si la apagas, se cortaría.",
        "web_off_anyway": "🌙 Apagarla igualmente",
        "web_keep": "Dejarla encendida",
        "web_kept": "La web sigue encendida.",
        "cmd_task": "Momentum en segundo plano, en su propia rama",
        "cmd_tasks": "Tareas en segundo plano: cómo van, fusionar o descartar",
        "task_usage": "Di qué debe hacer la tarea: /task haz que el parser acepte tabuladores",
        "task_started_web": "🌿 Tarea {name} en marcha en la rama quark/{name}. La ejecuta quark web: sus permisos se piden allí y en la app del móvil. /tasks para ver cómo va.",
        "task_started_local": "🌿 Tarea {name} en marcha en la rama quark/{name}. /tasks para ver cómo va. Nadie puede aprobar sus comandos mientras trabaja: los que van en el entorno aislado siguen, el resto se rechaza.",
        "task_shell_off": "⚠️ Los comandos están desactivados (shell_mode sin configurar), así que {name} no puede ejecutar pruebas ni compilar, y su comprobación no se hará. Para que las tareas los ejecuten en el entorno aislado, pon \"shell_mode\": \"ask\" en ~/.quark/config.json del ordenador y reinicia el bot.",
        "tasks_none": "Aún no hay tareas en segundo plano. Empieza una con /task <qué>.",
        "tasks_head": "🌿 Tareas en segundo plano:",
        "task_merge": "✅ Fusionar {name}",
        "task_discard": "🗑 Descartar {name}",
        "task_diff": "📄 Cambios de {name}",
        "task_discarded": "Descartada {name}.",
        "task_sure_merge": "¿Fusionar {name}? Sus {count} archivos cambiados pasan a {folder}, rama {branch}{how}. No se sube nada a GitHub.",
        "task_how_uncommitted": ", como cambios sin confirmar",
        "task_how_commit": ", con un commit de fusión",
        "task_no_branch": "(ninguna: HEAD suelto)",
        "task_nothing": "{name} no cambió ningún archivo, así que no hay nada que fusionar. Descártala cuando hayas leído su respuesta.",
        "task_merge_short": "✅ Fusionar",
        "task_discard_short": "🗑 Descartar",
        "task_diff_short": "📄 Cambios",
        "task_files": "{n} archivos",
        "task_waiting_what": "🌿 La tarea {name} espera tu permiso: {question}\nContéstalo en quark web o en la app del móvil. En Momentum solo los comandos del entorno aislado siguen solos; otros pasos (agentes laterales, herramientas MCP, ediciones si las ediciones piden permiso) siguen preguntando.",
        "task_sure_discard": "¿Descartar {name}? Se borran su rama y sus cambios, y no se puede deshacer.",
        "task_yes_merge": "✅ Sí, fusionar",
        "task_yes_discard": "🗑 Sí, descartar",
        "task_cancel": "Cancelar",
        "task_cancelled": "No se ha hecho nada con {name}.",
        "task_no_diff": "{name} no cambió ningún archivo.",
        "task_ended": "🌿 La tarea {name} está {status}.",
        "task_waiting": "🌿 La tarea {name} espera tu permiso: contéstalo en quark web o en la app del móvil.",
        "web_timeout": "no responde en {address}",
        "web_still_on": "sigue respondiendo en {address}",
        "cmd_weboff": "Apagar la web",
        "no_sessions": "Todavía no hay sesiones guardadas en este workspace.",
        "session_opened": "💬 Ahora en la sesión {session} ({count} mensajes).{last}",
        "session_last": "\n\nÚltima respuesta:\n{text}",
        "session_missing": "No hay ninguna sesión llamada {session}. /sessions las lista.",
        "ago_now": "ahora",
        "ago_min": "hace {n} min",
        "ago_hour": "hace {n} h",
        "ago_day": "hace {n} d",
        "cmd_sessions": "Ver sesiones y cambiar",
        "new_session": "➕ Nueva sesión",
        "new_named": "💬 Sesión nueva {session}.",
        "renamed": "✏️ {text}",
        "cmd_rename": "Renombrar la sesión actual",
        "cmd_context": "Ver o cambiar la ventana de contexto",
        "cmd_memory": "Ver o cambiar lo que Quark recuerda entre sesiones",
        "cmd_hooks": "Los hooks que se ejecutan; aprobar los del proyecto",
        "cmd_provider": "Perfiles de modelo / cambiar",
        "cmd_duo": "Currante local + experto en la nube",
        "cmd_expert": "Mandar un mensaje al modelo experto",
        "cmd_equipo": "Equipo de roles trabaja una tarea (sin tarea: ver roles)",
        "error": "⚠️ {error}",
        "stopped": "⏹ Parado.",
        "nothing_running": "No hay nada en marcha.",
        "approve": "✅ Aprobar",
        "deny": "❌ Rechazar",
        "always": "♾️ Siempre en esta conversación",
        "remember": "📁 Siempre en este proyecto: {rule}",
        "remembered": "✅ Aprobado · a partir de ahora en este proyecto: {rule}",
        "tell": "✍️ Dile qué hacer",
        "tell_ask": "✍️ Escribe qué debe hacer en su lugar: tu próximo mensaje va con el rechazo. /cancel para contestar con los botones.",
        "told": "❌ Rechazado · le has dicho: {note}",
        "approved": "✅ Aprobado",
        "denied": "❌ Rechazado",
        "expired": "Esa petición ya no está pendiente.",
        "not_ready": "⚠️ Quark no está listo: {error}",
        "new": "🧹 Sesión {session} vaciada.",
        "mode": "Modo: {mode}",
        "busy": "Espera a que termine la respuesta (o páralo con /stop).",
        "sh_disabled": "/sh está desactivado (shell_command en ~/.quark/telegram.json).",
        "sh_usage": "Uso: /sh <comando>",
        "sh_confirm": "🛑 Esto parece destructivo:\n{command}\n¿Lo ejecuto igualmente?",
        "sh_off": "/sh está desactivado porque la shell de Quark está apagada aquí (--shell-mode off).",
        "sh_ask": "¿Ejecuto este comando?\n{command}",
        "sh_no_network": "No ejecutado: la red está cortada para los comandos (--shell-network off) y aquí no hay sandbox para cortarla.",
        "sh_no_domains": "No ejecutado: los comandos solo pueden llegar a algunos dominios (--shell-allow-domain) y aquí no hay sandbox para hacerlo cumplir.",
        "run": "▶️ Ejecutar",
        "cancel": "✖️ Cancelar",
        "cancelled": "Cancelado.",
        "sh_timeout": "⏱️ Cortado a los {seconds} s.",
        "fallback": "⚠️ {model} ha fallado ({error}). Pruebo con {next}…",
        "primary_back": "↩️ De vuelta a {model}.",
        "unknown_command": "Comando desconocido. /help",
        "undone": "↩️ Último turno deshecho.",
        "rewound": "↩️ Quitados {count} mensaje(s).",
        "files_restored": "📁 {count} fichero(s) restaurado(s): {names}",
        "files_failed": "⚠️ No se han restaurado los ficheros: {error}",
        "rewind_usage": "Uso: /rewind <n> [--keep-files]",
        "unsupported": "Leo texto, fotos y archivos; este tipo de mensaje no.",
        "file_too_big": "⚠️ {name} ocupa {size} MB; los bots solo pueden descargar archivos de hasta 20 MB.",
        "file_failed": "⚠️ No he podido bajar {name} de Telegram: {error}",
        "file_saved": "📎 Guardado en {path}",
        "cmd_stop": "Parar la respuesta en curso",
        "cmd_status": "Modelo, sesión, contexto y coste",
        "cmd_new": "Conversación nueva (la actual se guarda), o /new <nombre>",
        "cmd_undo": "Deshacer el último turno",
        "cmd_diff": "Qué cambió el último turno en los ficheros",
        "cmd_export": "Esta conversación como archivo (html, md o json)",
        "cmd_share": "Esta conversación como página web para compartir, claves ocultas",
        "share_hidden": "🔒 Oculté {count} clave(s), token(s) o dirección(es) privada(s). Se abre en cualquier navegador; revísala antes de compartirla.",
        "share_clean": "Se abre en cualquier navegador. No encontré claves ni tokens que ocultar; revísala antes de compartirla.",
        "share_json": "⚠️ El JSON lo guarda todo, claves incluidas: es para ti, para importarlo en otro sitio. Para compartir, usa /share.",
        "cmd_mcp": "Servidores MCP y su estado",
        "cmd_plan": "Modo plan (solo lectura)",
        "cmd_build": "Modo build",
        f"cmd_{MOMENTUM_MODE}": f"Modo {MOMENTUM_NAME} (trabaja hasta terminar y comprobar)",
        "mode_momentum": f"{MOMENTUM_EMOJI} Modo {MOMENTUM_NAME}: Quark trabaja solo hasta que la tarea está hecha y pasa la comprobación. /stop lo para.",
        "cmd_sh": "Ejecutar un comando de shell",
        "cmd_help": "Ayuda",
    },
}


merge_strings(STRINGS)
merge_voice_strings(STRINGS)


# -- configuration ------------------------------------------------------------------------


def load_telegram_config(path: Path | None = None) -> dict:
    path = path or TELEGRAM_CONFIG_PATH
    data: dict = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"{path} isn't valid JSON: {exc}") from exc
    return data


def save_telegram_config(data: dict, path: Path | None = None) -> None:
    path = path or TELEGRAM_CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass


def resolve_token(settings: dict) -> str:
    token = os.environ.get(TOKEN_ENV) or settings.get("token") or ""
    if not token and LEGACY_TOKEN_PATH.is_file():
        token = LEGACY_TOKEN_PATH.read_text(encoding="utf-8").strip()
    return token.strip()


def split_text(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Splits `text` into Telegram-sized pieces, preferring line breaks."""
    text = text.strip()
    pieces: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", limit // 2, limit)
        if cut <= 0:
            cut = limit
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip("\n")
    if text:
        pieces.append(text)
    return pieces


_FENCE = re.compile(r"```[^\n`]*\n?(.*?)(?:```|\Z)", re.S)
_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*(?=\S)(.+?)(?<=\S)\*\*")
_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^)\s]+)\)")
_HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*$", re.M)
_BULLET = re.compile(r"^(\s*)[-*]\s+", re.M)


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def markdown_to_html(text: str) -> str:
    """The Markdown models usually write, as the small HTML subset Telegram renders: code
    blocks, inline code, bold, links, headings (as bold) and bullets. Anything else stays as
    plain text, escaped."""
    out: list[str] = []
    position = 0
    for fence in _FENCE.finditer(text):
        out.append(_inline_to_html(text[position:fence.start()]))
        out.append(f"<pre>{_escape(fence.group(1).rstrip())}</pre>")
        position = fence.end()
    out.append(_inline_to_html(text[position:]))
    return "".join(out)


def _inline_to_html(text: str) -> str:
    codes: list[str] = []

    def keep_code(match: re.Match) -> str:
        codes.append(f"<code>{_escape(match.group(1))}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = _INLINE_CODE.sub(keep_code, text)
    text = _escape(text)
    text = _HEADING.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _BOLD.sub(lambda m: f"<b>{m.group(1)}</b>", text)
    text = _LINK.sub(lambda m: f'<a href="{m.group(2).replace(chr(34), "%22")}">{m.group(1)}</a>', text)
    text = _BULLET.sub(lambda m: f"{m.group(1)}• ", text)
    return re.sub("\x00(\\d+)\x00", lambda m: codes[int(m.group(1))], text)


# -- Bot API ------------------------------------------------------------------------------


class TelegramError(RuntimeError):
    def __init__(self, message: str, code: int | None = None):
        super().__init__(message)
        self.code = code


class BotAPI:
    """The few Bot API methods the bridge uses, over httpx."""

    BASE = "https://api.telegram.org"

    def __init__(self, token: str, base: str = BASE):
        import httpx

        self._url = f"{base.rstrip('/')}/bot{token}"
        self._file_url = f"{base.rstrip('/')}/file/bot{token}"
        self._client = httpx.Client(timeout=httpx.Timeout(15.0, read=60.0))

    def call(self, method: str, **params: Any) -> Any:
        import httpx

        payload = {k: v for k, v in params.items() if v is not None}
        timeout = None
        if method == "getUpdates":
            timeout = httpx.Timeout(15.0, read=float(payload.get("timeout", 0)) + 15.0)
        uploads = {k: v for k, v in payload.items() if isinstance(v, Path)}
        if uploads:  # sendDocument & co.: multipart, other fields as form values
            timeout = httpx.Timeout(15.0, write=300.0, read=120.0)
        for attempt in range(3):
            try:
                if uploads:
                    fields = {
                        k: v if isinstance(v, str) else json.dumps(v)
                        for k, v in payload.items()
                        if k not in uploads
                    }
                    handles = {k: (p.name, p.open("rb")) for k, p in uploads.items()}
                    try:
                        response = self._client.post(f"{self._url}/{method}", data=fields, files=handles, timeout=timeout)
                    finally:
                        for _, handle in handles.values():
                            handle.close()
                else:
                    response = self._client.post(
                        f"{self._url}/{method}", json=payload, timeout=timeout or httpx.USE_CLIENT_DEFAULT
                    )
                data = response.json()
            except (httpx.HTTPError, ValueError) as exc:
                if attempt == 2:
                    # Never put the URL (it holds the token) in the message.
                    raise TelegramError(f"{method}: {exc.__class__.__name__}") from None
                time.sleep(2 * (attempt + 1))
                continue
            if data.get("ok"):
                return data.get("result")
            retry = (data.get("parameters") or {}).get("retry_after")
            if retry and attempt < 2:
                time.sleep(min(float(retry), 30.0))
                continue
            raise TelegramError(f"{method}: {data.get('description', 'error')}", data.get("error_code"))
        raise TelegramError(method)

    def download(self, file_path: str, destination: Path) -> None:
        """Saves a file that getFile pointed to."""
        import httpx

        try:
            with self._client.stream("GET", f"{self._file_url}/{file_path}") as response:
                response.raise_for_status()
                with destination.open("wb") as out:
                    for chunk in response.iter_bytes():
                        out.write(chunk)
        except httpx.HTTPError as exc:
            destination.unlink(missing_ok=True)
            raise TelegramError(f"download: {exc.__class__.__name__}") from None


# -- send_file ----------------------------------------------------------------------------

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # the Bot API's limit for files a bot sends
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024  # ... and for files it downloads (getFile)

TELEGRAM_PROMPT = (
    "You are talking to the user through Telegram, on their phone. They can't open paths or "
    "localhost links on this computer. When they ask for a file (a page, a game, a script, a "
    "document, an image...), write it in the workspace and then call send_file with its path "
    "so it arrives in the chat as an attachment; don't paste a whole file into the reply. Keep "
    "replies short. Only simple Markdown is shown: **bold**, `code`, code blocks, lists and links "
    "(no tables). Files and photos the user sends are saved in the workspace and named in "
    "their message."
)


class SendFileTool(Tool):
    """Sends a workspace file to the Telegram chat as a document. Only exists in `quark telegram`."""

    name = "send_file"
    description = (
        "Send a file to the user's Telegram chat as an attachment (they're on their phone and "
        "can't open local paths). Use it whenever they ask for a file or to see one."
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path (in the workspace)."},
            "caption": {"type": "string", "description": "Optional short caption."},
        },
        "required": ["path"],
    }

    def __init__(self, bridge: "TelegramBridge", workspace: Path, read_roots: Any = None):
        self.bridge = bridge
        self.workspace = workspace
        self.read_roots = read_roots

    def run(self, path: str, caption: str = "") -> str:
        from .tools.workspace import resolve_readable

        target = resolve_readable(self.workspace, self.read_roots, path)
        if not target.is_file():
            return f"Error: {path} is not a file"
        size = target.stat().st_size
        if size == 0:
            return f"Error: {path} is empty; Telegram doesn't accept empty files"
        if size > MAX_UPLOAD_BYTES:
            return f"Error: {path} is {size // (1024 * 1024)} MiB; bots can send at most 50 MiB"
        chat = self.bridge.chat
        if chat is None:
            return "Error: no Telegram chat to send it to yet"
        try:
            self.bridge.api.call("sendDocument", chat_id=chat, document=target, caption=caption[:1024] or None)
        except TelegramError as exc:
            return f"Error: Telegram didn't take the file: {exc}"
        return f"Sent {target.name} ({size:,} bytes) to the user's Telegram chat."


# -- the bridge ---------------------------------------------------------------------------


class Turn:
    """What one agent turn looks like in the chat: a single message, edited as it grows."""

    def __init__(self, turn_id: str, chat: int):
        self.id = turn_id
        self.chat = chat
        self.text = ""
        self.tools: list[str] = []
        self.message_id: int | None = None
        self.shown = ""
        self.last_edit = 0.0
        self.user_text = ""


class TelegramBridge(ProfilesFlow, Server):
    """A Server whose client is a Telegram chat instead of a stdin/stdout pipe."""

    def __init__(
        self,
        args: argparse.Namespace,
        api: Any,
        settings: dict,
        build: Callable[[argparse.Namespace], Any] | None = None,
        state_path: Path | None = None,
    ):
        super().__init__(args, out=None, build=build)  # type: ignore[arg-type]
        self.api = api
        self.settings = settings
        self.allowed = {int(u) for u in settings.get("allowed_users", [])}
        self.state_path = state_path or STATE_PATH
        self.chat: int | None = next(iter(sorted(self.allowed)), None)
        self.language = settings.get("language")
        self.turns: dict[str, Turn] = {}
        self.approvals: dict[str, tuple[int, int, str]] = {}  # approval id -> (chat, message id, text)
        self.pending_shell: dict[str, str] = {}
        self._approval_rules: dict[str, str] = {}  # approval id -> rule its 📁 button saves
        self._telling: str | None = None  # approval waiting for its "tell it what to do" text
        self.voice_notes = VoiceNotes(self)
        self._events: list[tuple[str, dict]] = []
        self._events_cond = threading.Condition()
        self._send_lock = threading.RLock()
        self._primary_args = argparse.Namespace(**vars(args)) if args is not None else None
        self._fallbacks: list[dict] = list(settings.get("fallbacks") or [])
        self._fallback_index = 0  # 0 = the main model
        self._fallback_since = 0.0
        self._offset = self._load_offset()
        self._web_lock = threading.Lock()
        self._last_typing = 0.0
        self.mirror = bool(settings.get("mirror", False))
        # Mirror state: which session file, how many of its messages are already accounted
        # for (None = re-anchor at the next look), and when it was last read.
        self._mirror_path: Path | None = None
        self._mirror_seen: int | None = None
        self._mirror_stamp: tuple[int, int] | None = None
        self._mirror_checked = 0.0
        self._session_choices: list[str] = []  # names behind the /sessions buttons, by index
        # Following `quark web`: when the conversation is open in one of its cores, the bot
        # sends its requests there and shows that core's events (see _follow_check).
        self.follow_web = bool(settings.get("web_follow", True))
        self.follower: Follower | None = None
        self._follow_checked = 0.0
        self._follow_lock = threading.Lock()
        self._pending_send: str | None = None  # text the bot just sent to the followed core
        self._remote_turn: str | None = None  # the followed core's turn in progress
        self._foreign: dict[str, str] = {}  # turns other screens started there -> their text

    # -- Server hooks ---------------------------------------------------------------------

    def _attach(self, agent: Any) -> None:
        super()._attach(agent)
        read_roots = getattr(agent.tools, "read_roots", None)
        agent.tools.register(SendFileTool(self, self.workspace or Path.cwd(), read_roots))
        if TELEGRAM_PROMPT not in agent.system_prompt:
            agent.system_prompt += "\n\n" + TELEGRAM_PROMPT

    def _write(self, payload: dict) -> None:  # replies to requests aren't needed here
        pass

    def emit(self, event: str, **data: Any) -> None:
        with self._events_cond:
            self._events.append((event, data))
            self._events_cond.notify()

    # -- following quark web ---------------------------------------------------------------

    def _agent_call(self, method: str, /, **params: Any) -> Any:
        """A request for the agent: to the core of `quark web` the bot follows, or to its own."""
        follower = self.follower
        if follower is not None and follower.alive:
            try:
                return follower.request(method, **params)
            except WebError as exc:
                raise RequestError(str(exc)) from None
        return getattr(self, f"m_{method}")(**params)

    def _web_port(self) -> int:
        try:
            return urlsplit(self._web_local()).port or 80
        except ValueError:
            return 8765

    def _follow_check(self, force: bool = False) -> None:
        """Attaches to the core of `quark web` that has this conversation open, if one does,
        so two agents never write the same session; lets go of it once no page shows it."""
        if not self.follow_web or self.agent is None:
            return
        now = time.monotonic()
        if not force and now - self._follow_checked < FOLLOW_INTERVAL:
            return
        self._follow_checked = now
        with self._follow_lock:  # the poll loop and the events loop both look
            self._follow_check_locked()

    def _follow_check_locked(self) -> None:
        follower = self.follower
        web = WebClient(self._web_port())
        if follower is not None:
            if not follower.alive:
                return
            if follower.busy or self.turns or self.approvals:
                return
            for core in web.cores():
                if core.get("core") == follower.core_id and core.get("pages", 0) > 1:
                    return  # a page still shows it
            self._unfollow(quiet=False)
            return
        if self.busy or self.turns or not web.token:
            return
        owner = web.owner(self.workspace or Path.cwd(), self.agent.session.name)
        if owner is None:
            return
        try:
            self.follower = Follower(web, owner, self._remote_event, self._remote_gone).start()
        except WebError:
            self.follower = None
            return
        if self.chat:
            self.send(self.chat, self.t("following"))

    def _unfollow(self, quiet: bool = True) -> None:
        follower, self.follower = self.follower, None
        if follower is not None:
            follower.close()
            self._mirror_seen = None
            if not quiet and self.chat:
                self.send(self.chat, self.t("unfollowed"))

    def _remote_gone(self) -> None:
        """The followed core stopped: the bot's turns there end, and it answers on its own."""
        self.follower = None
        self._mirror_seen = None
        for turn_id in list(self.turns):
            self.emit("turn_end", turn=turn_id, error=self.t("follow_lost"))
        if self.chat:
            self.emit("notice", text=self.t("unfollowed").removeprefix("🔗 "))

    def _remote_event(self, event: str, data: dict) -> None:
        """An event of the followed core. The bot shows its own turns as usual; replies that
        other screens asked for reach the chat only with "mirror" on, as a final answer."""
        turn = data.get("turn") if isinstance(data.get("turn"), str) else None
        if event == "turn_start" and turn:
            self._remote_turn = turn
            pending = self._pending_send
            if pending is not None and (data.get("text") or "").strip() == pending.strip():
                self._pending_send = None
            elif turn not in self.turns:
                self._foreign[turn] = data.get("text") or ""
                return
        elif event == "queued" and turn:
            if self._pending_send is None and turn not in self.turns:
                self._foreign[turn] = ""
                return
            self._pending_send = None
        elif event == "turn_end" and turn in self._foreign:
            question = " ".join(self._foreign.pop(turn).split())[:80] or "…"
            answer = (data.get("text") or "").strip()
            if self.mirror and self.chat and answer and not data.get("error"):
                with self._send_lock:
                    self.send(self.chat, self.t("mirrored", question=question) + "\n\n" + answer, html=True)
            return
        elif event == "approval_request":
            if self._remote_turn in self._foreign and not self.mirror:
                return
        elif event in ("notice", "delta", "tool_start", "tool_end", "reasoning"):
            if turn in self._foreign or (turn is None and self._remote_turn in self._foreign):
                return
        if event in ("turn_end", "job_end") and turn == self._remote_turn:
            self._remote_turn = None
        self.emit(event, **data)

    # -- strings / sending ----------------------------------------------------------------

    def t(self, key: str, **values: Any) -> str:
        table = STRINGS.get((self.language or "en")[:2], STRINGS["en"])
        return table.get(key, STRINGS["en"][key]).format(**values)

    def _call_formatted(self, method: str, text: str, html: bool, **params: Any) -> Any:
        """Sends `text` as Telegram HTML when `html`, falling back to plain text if Telegram
        refuses the markup (a model's Markdown can be unbalanced)."""
        if html:
            try:
                return self.api.call(method, text=markdown_to_html(text), parse_mode="HTML", **params)
            except TelegramError as exc:
                if exc.code != 400 or "not modified" in str(exc):
                    raise
        return self.api.call(method, text=text, **params)

    def send(self, chat: int, text: str, keyboard: list | None = None, html: bool = False) -> int | None:
        message_id = None
        pieces = split_text(text) or [text or "…"]
        for i, piece in enumerate(pieces):
            markup = {"inline_keyboard": keyboard} if keyboard and i == len(pieces) - 1 else None
            try:
                result = self._call_formatted("sendMessage", piece, html, chat_id=chat, reply_markup=markup)
                message_id = result.get("message_id") if isinstance(result, dict) else None
            except TelegramError as exc:
                print(f"telegram: {exc}", file=sys.stderr)
        return message_id

    def edit(
        self, chat: int, message_id: int, text: str, keyboard: list | None = None, html: bool = False
    ) -> bool:
        markup = {"inline_keyboard": keyboard} if keyboard else {"inline_keyboard": []}
        try:
            self._call_formatted(
                "editMessageText", text, html, chat_id=chat, message_id=message_id, reply_markup=markup
            )
            return True
        except TelegramError as exc:
            if "not modified" in str(exc):
                return True
            print(f"telegram: {exc}", file=sys.stderr)
            return False

    # -- offsets --------------------------------------------------------------------------

    def _load_state(self) -> dict:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else {}
        except (OSError, ValueError):
            return {}

    def _load_offset(self) -> int:
        try:
            return int(self._load_state().get("offset", 0))
        except (TypeError, ValueError):
            return 0

    def _save_state(self, **changes: Any) -> None:
        state = self._load_state()
        state.update(changes)
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            self.state_path.write_text(json.dumps(state), encoding="utf-8")
        except OSError:
            pass

    def _save_offset(self) -> None:
        self._save_state(offset=self._offset)

    # -- incoming updates -----------------------------------------------------------------

    def poll_once(self, timeout: int = 30, started: float | None = None) -> None:
        updates = self.api.call(
            "getUpdates",
            offset=self._offset or None,
            timeout=timeout,
            allowed_updates=["message", "callback_query"],
        )
        for update in updates or []:
            self._offset = int(update["update_id"]) + 1
            self._save_offset()
            try:
                self.handle_update(update, started)
            except Exception as exc:  # noqa: BLE001 - one bad update mustn't stop the bot
                print(f"telegram: update failed: {exc}", file=sys.stderr)

    def handle_update(self, update: dict, started: float | None = None) -> None:
        if "callback_query" in update:
            self._handle_button(update["callback_query"])
            return
        message = update.get("message") or {}
        chat = message.get("chat") or {}
        sender = message.get("from") or {}
        if not chat:
            return
        if chat.get("type") != "private" or sender.get("id") not in self.allowed:
            if chat.get("type") == "private":
                self.send(chat["id"], self.t("private"))
            return
        if started is not None and message.get("date", started) < started - STALE_UPDATE_SECONDS:
            return
        if not self.settings.get("language") and sender.get("language_code"):
            self.language = sender["language_code"]
        self.chat = chat["id"]
        text = (message.get("text") or message.get("caption") or "").strip()
        if self.voice_notes.handles(message):  # transcribed in the background, then sent on
            self.voice_notes.receive(chat["id"], message, text)
            return
        attachment = self._incoming_file(message)
        if attachment is not None:
            saved = self._save_incoming(chat["id"], *attachment)
            if saved is None:
                return
            text = f"{text}\n\n{saved}".strip()
            self._send_to_agent(chat["id"], text)
            return
        if not text:
            if any(key in message for key in ("sticker", "location", "contact", "poll", "venue", "dice")):
                self.send(chat["id"], self.t("unsupported"))
            return
        if self._telling is not None and text.startswith("/cancel"):
            self._telling = None
            self.send(chat["id"], self.t("cancelled"))
        elif text.startswith("/"):
            self._handle_command(chat["id"], text)
        elif self._telling is not None:
            self._tell_instead(chat["id"], text)
        elif not self._wizard_text(chat["id"], text):
            self._send_to_agent(chat["id"], text)

    def _tell_instead(self, chat: int, note: str) -> None:
        """The answer to "Tell it what to do": refuses the permission with this note."""
        approval_id, self._telling = self._telling, None
        try:
            self._agent_call("approve", id=approval_id, approved=False, note=note)
        except RequestError:
            self.send(chat, self.t("expired"))

    # -- files from the user --------------------------------------------------------------

    @staticmethod
    def _incoming_file(message: dict) -> tuple[str, str, int, bool] | None:
        """(file_id, file name, size, is_image) of a photo or file in the message, if any."""
        if message.get("photo"):
            photo = max(message["photo"], key=lambda p: p.get("file_size", 0) or p.get("width", 0))
            return photo["file_id"], f"photo-{message.get('message_id', 0)}.jpg", photo.get("file_size", 0), True
        for kind in ("document", "audio", "voice", "video", "video_note", "animation"):
            item = message.get(kind)
            if item:
                default = {"voice": "voice.ogg", "video_note": "video.mp4"}.get(kind, kind)
                name = Path(item.get("file_name") or default).name
                image = (item.get("mime_type") or "").startswith("image/")
                return item["file_id"], name, item.get("file_size", 0), image
        return None

    def _save_incoming(self, chat: int, file_id: str, name: str, size: int, image: bool) -> str | None:
        """Downloads it into the workspace and returns how to mention it to the agent."""
        target = self._download_incoming(chat, file_id, name, size)
        if target is None:
            return None
        shown = self._shown_path(target)
        self.send(chat, self.t("file_saved", path=shown))
        # @path attaches an image for the model to see; other files it can open itself.
        return f"@{shown}" if image else f"[File from Telegram: {shown}]"

    def _shown_path(self, target: Path) -> str:
        """How the agent sees a saved file: relative to the workspace when it is inside."""
        try:
            return target.relative_to((self.workspace or Path.cwd()).resolve()).as_posix()
        except ValueError:
            return str(target)

    def _download_incoming(self, chat: int, file_id: str, name: str, size: int) -> Path | None:
        """Saves a file from the chat into the workspace's uploads folder (None if it failed)."""
        if size and size > MAX_DOWNLOAD_BYTES:
            self.send(chat, self.t("file_too_big", name=name, size=size // (1024 * 1024)))
            return None
        folder_name = self.settings.get("uploads_dir") or "telegram-uploads"
        workspace = self.workspace or Path.cwd()
        folder = (workspace / folder_name).resolve()
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".") or "file"
        target = folder / safe
        counter = 1
        while target.exists():
            target = folder / f"{Path(safe).stem}-{counter}{Path(safe).suffix}"
            counter += 1
        try:
            folder.mkdir(parents=True, exist_ok=True)
            info = self.api.call("getFile", file_id=file_id)
            self.api.download(info["file_path"], target)
        except (TelegramError, OSError, KeyError, TypeError) as exc:
            self.send(chat, self.t("file_failed", name=name, error=exc))
            return None
        return target

    def _handle_command(self, chat: int, text: str) -> None:
        name, _, argument = text[1:].partition(" ")
        name = name.split("@", 1)[0].lower()
        argument = argument.strip()
        if name in ("start", "help"):
            self.send(chat, self.t("help"))
        elif name == "stop":
            running = self.busy or bool(self.follower and self.follower.busy)
            self._agent_call("cancel")
            self.send(chat, self.t("stopped" if running else "nothing_running"))
        elif name == "status":
            if self.agent is None:
                self.send(chat, self.t("not_ready", error=self.build_error or "?"))
                return
            status = self.status()
            lines = [
                f"🤖 {status['provider']} · {status['model']}"
                + (" (fallback)" if self._fallback_index else ""),
                f"💬 {status['session']} · {status['mode']}",
                f"📁 {self.workspace}",
                f"📊 {status['text']}",
            ]
            if status.get("duo"):
                duo = status["duo"]
                lines.insert(1, f"🤝 duo · worker {duo['worker_model']} · expert {duo['expert_model']}")
            if self.busy:
                lines.append(f"⏳ busy · {status['queued']} queued")
            self.send(chat, "\n".join(lines))
        elif name == "new":
            if argument:
                self._new_named_session(chat, argument.split()[0])
                return
            self._unfollow()
            try:
                self.m_new_session()
            except RequestError:
                self.send(chat, self.t("busy"))
                return
            self.send(chat, self.t("new", session=self.agent.session.name))
        elif name in ("equipo", "team") and self.agent is not None and team_task(f"/equipo {argument}") is not None:
            self._send_to_agent(chat, f"/equipo {argument}")
        elif name == "task":
            self._task_start(chat, argument)
        elif name == "tasks":
            self._task_list(chat)
        elif name == "export":
            self._send_export(chat, argument)
        elif name == "share":
            self._send_export(chat, argument, default="html")
        elif name in ("context", "rename", "provider", "duo", "equipo", "team", "memory", "hooks", "diff", "mcp"):
            if self.agent is None:
                self.send(chat, self.t("not_ready", error=self.build_error or "?"))
                return
            try:
                result = self._agent_call("builtin", name=name, argument=argument)
            except RequestError as exc:
                self.send(chat, self.t("error", error=exc))
                return
            if name == "rename" and not result["text"].startswith(("Error", "Usage")):
                self._mirror_seen = None
                self._save_state(session=self.agent.session.name)
            self.send(chat, result["text"])
        elif name == "profiles":
            self._profiles_menu(chat)
        elif name == "cancel":
            if self._wizard is not None:
                self._wizard = None
                self.send(chat, self.t("pf_cancelled"))
            else:
                self.send(chat, self.t("nothing_running"))
        elif name in ("expert", "worker"):
            if not argument:
                self.send(chat, self.t("error", error=f"/{name} <message>"))
                return
            self._send_to_agent(chat, f"/{name} {argument}")
        elif name in ("sessions", "session"):
            if argument:
                self._open_session(chat, argument)
            else:
                self._list_sessions(chat)
        elif name == "web":
            self._web_link(chat)
        elif name == "weboff":
            self._web_off(chat)
        elif name in ("plan", "build", MOMENTUM_MODE):
            try:
                self._agent_call("set_mode", mode=name)
            except RequestError as exc:
                self.send(chat, self.t("error", error=exc))
                return
            self.send(chat, self.t("mode_momentum") if name == MOMENTUM_MODE else self.t("mode", mode=name))
        elif name in ("undo", "rewind"):
            self._rewind_command(chat, name, argument)
        elif name == "sh":
            self._shell_command(chat, argument)
        elif self.agent is not None and name in self.agent.user_commands:
            try:
                result = self._agent_call("command", name=name, argument=argument)
            except RequestError as exc:
                self.send(chat, self.t("error", error=exc))
                return
            self._register_turn(result, chat, text)
        else:
            self.send(chat, self.t("unknown_command"))

    def _rewind_command(self, chat: int, name: str, argument: str) -> None:
        if self.agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return
        words = argument.split()
        keep_files = "--keep-files" in words
        words = [w for w in words if w != "--keep-files"]
        try:
            if name == "undo":
                result = self._agent_call("undo", keep_files=keep_files)
                lines = [self.t("undone")]
            else:
                try:
                    back = int(words[0]) if len(words) == 1 else 0
                except ValueError:
                    back = 0
                if back <= 0:
                    self.send(chat, self.t("rewind_usage"))
                    return
                result = self._agent_call("rewind", back=back, keep_files=keep_files)
                lines = [self.t("rewound", count=back)]
        except RequestError as exc:
            self.send(chat, self.t("error", error=exc))
            return
        restored = result.get("restored") or []
        if restored:
            names = ", ".join(restored[:5]) + (f" (+{len(restored) - 5})" if len(restored) > 5 else "")
            lines.append(self.t("files_restored", count=len(restored), names=names))
        if result.get("files_error"):
            lines.append(self.t("files_failed", error=result["files_error"]))
        self.send(chat, "\n".join(lines))

    def _send_to_agent(self, chat: int, text: str) -> None:
        self._maybe_back_to_primary(chat)
        if self.agent is None:
            self._try_build()
            if self.agent is None:
                self.send(chat, self.t("not_ready", error=self.build_error or "?"))
                return
        self._follow_check(force=True)
        try:
            if self.follower is not None:
                self._pending_send = text
            result = self._agent_call("send", text=text)
        except RequestError as exc:
            self._pending_send = None
            self.send(chat, self.t("error", error=exc))
            return
        self._register_turn(result, chat, text)

    def _register_turn(self, result: dict, chat: int, text: str) -> None:
        with self._send_lock:
            # The turn may already be over (and gone) by the time we get here.
            turn = self.turns.get(result["turn"])
            if turn is not None:
                turn.chat = chat
                turn.user_text = text

    # -- background tasks (quark/tasks.py): through quark web when it serves this folder, so its
    # permissions are asked there and on the phone; otherwise a process of their own.

    def _tasks_web(self) -> WebClient | None:
        web = WebClient(self._web_port())
        try:
            listing = web._call("GET", "/api/tasks", timeout=3)
        except WebError:
            return None
        if not isinstance(listing, dict) or not listing.get("available") or not listing.get("workspace"):
            return None
        from .tasks import TaskError, repo_top

        try:
            mine = repo_top(self.workspace or Path.cwd())
        except TaskError:
            return None
        return web if Path(listing["workspace"]).resolve() == mine else None

    @staticmethod
    def _web_error(exc: WebError) -> str:
        try:
            return json.loads(str(exc)).get("error") or str(exc)
        except (ValueError, AttributeError):
            return str(exc)

    def _task_start(self, chat: int, text: str) -> None:
        from . import tasks

        if not text:
            self.send(chat, self.t("task_usage"))
            return
        web = self._tasks_web()
        try:
            if web is not None:
                reply = web._call("POST", "/api/tasks/start", {"text": text}, timeout=30)
                name = reply["task"]
                self.send(chat, self.t("task_started_web", name=name))
                if reply.get("note"):
                    self.send(chat, self.t("task_shell_off", name=name))
                return
            name = tasks.start(self.workspace or Path.cwd(), text, None, [])["name"]
        except WebError as exc:
            self.send(chat, self.t("error", error=self._web_error(exc)))
            return
        except tasks.TaskError as exc:
            self.send(chat, self.t("error", error=exc))
            return
        self.send(chat, self.t("task_started_local", name=name))
        if tasks._shell_mode([]) == "off":
            self.send(chat, self.t("task_shell_off", name=name))

    TASK_WATCH_SECONDS = 10.0
    TASK_ENDED_WORDS = {
        "es": {
            "done": "terminada", "failed": "fallida", "stopped": "parada", "interrupted": "interrumpida",
            "running": "trabajando", "queued": "en cola",
        },
    }

    def _task_watch(self, force: bool = False) -> None:
        """Tells the chat when a background task of this folder ends or starts waiting for a
        permission (one quark web runs). Tasks already over when the bot starts aren't told."""
        from . import tasks

        now = time.monotonic()
        if not force and now - getattr(self, "_task_watched", 0.0) < self.TASK_WATCH_SECONDS:
            return
        self._task_watched = now
        chat = self.chat
        try:
            top = tasks.repo_top(self.workspace or Path.cwd())
        except tasks.TaskError:
            return
        found = [t for t in tasks.all_tasks(top) if t.get("status") != "merged"][:20]
        seen = getattr(self, "_task_seen", None)
        first = seen is None
        if first:
            seen = self._task_seen = {}
        waiting: dict[str, str] = {}
        asked: dict[str, str] = {}
        if any(t.get("core") and t.get("status") in tasks.ACTIVE for t in found):
            try:
                cores = {c.get("core"): c for c in WebClient(self._web_port()).cores()}
            except Exception:  # noqa: BLE001 - quark web restarting: next round
                cores = {}
            for task in found:
                core = cores.get(task.get("core"))
                if core and core.get("approvals"):
                    waiting[task["name"]] = str(core.get("waiting") or "")
                    asked[task["name"]] = str(core.get("question") or "")
        for task in found:
            name, status = task["name"], tasks.status_of(task)
            before = seen.get(name)
            seen[name] = (status, waiting.get(name))
            if first or chat is None or before == seen[name]:
                continue
            if status in ("done", "failed", "stopped", "interrupted") and (before is None or before[0] in tasks.ACTIVE):
                shown = self.TASK_ENDED_WORDS.get((self.language or "en")[:2], {}).get(status, status)
                lines = [self.t("task_ended", name=name, status=shown)]
                summary = (task.get("summary") or task.get("error") or "").strip()
                if summary:
                    lines.append(momentum_line(summary[:1500], (self.language or "en")[:2]))
                keyboard = None
                if status == "done" and task.get("files"):
                    keyboard = [
                        [{"text": self.t("task_merge_short"), "callback_data": f"tk:m:{name}"},
                         {"text": self.t("task_discard_short"), "callback_data": f"tk:x:{name}"}],
                        [{"text": self.t("task_diff_short"), "callback_data": f"tk:d:{name}"}],
                    ]
                elif status == "done":
                    lines.append(self.t("task_nothing", name=name))
                    keyboard = [[{"text": self.t("task_discard_short"), "callback_data": f"tk:x:{name}"}]]
                self.send(chat, "\n\n".join(lines), keyboard=keyboard)
            elif waiting.get(name) and (before is None or before[1] != waiting[name]):
                if asked.get(name):
                    self.send(chat, self.t("task_waiting_what", name=name, question=asked[name]))
                else:
                    self.send(chat, self.t("task_waiting", name=name))

    def _task_list(self, chat: int) -> None:
        from . import tasks

        try:
            top = tasks.repo_top(self.workspace or Path.cwd())
            found = [t for t in tasks.all_tasks(top) if t.get("status") != "merged"][:10]
        except tasks.TaskError as exc:
            self.send(chat, self.t("error", error=exc))
            return
        if not found:
            self.send(chat, self.t("tasks_none"))
            return
        lines, keyboard = [self.t("tasks_head")], []
        for task in found:
            status = tasks.status_of(task)
            files = " · " + self.t("task_files", n=len(task.get("files") or [])) if status == "done" else ""
            shown = self.TASK_ENDED_WORDS.get((self.language or "en")[:2], {}).get(status, status)
            lines.append(f"• {task['name']}: {shown}{files}\n  {task['prompt'][:120]}")
            if status == "done" and not task.get("files"):
                keyboard.append([{"text": self.t("task_discard", name=task["name"]), "callback_data": f"tk:x:{task['name']}"}])
            elif status == "done":
                lines.append("  " + (task.get("summary") or "").strip().splitlines()[0][:200] if task.get("summary") else "")
                keyboard.append([
                    {"text": self.t("task_merge", name=task["name"]), "callback_data": f"tk:m:{task['name']}"},
                    {"text": self.t("task_discard", name=task["name"]), "callback_data": f"tk:x:{task['name']}"},
                ])
                keyboard.append([{"text": self.t("task_diff", name=task["name"]), "callback_data": f"tk:d:{task['name']}"}])
            elif status in ("stopped", "failed", "interrupted"):
                keyboard.append([{"text": self.t("task_discard", name=task["name"]), "callback_data": f"tk:x:{task['name']}"}])
        self.send(chat, "\n".join(line for line in lines if line), keyboard=keyboard or None)

    def _task_button(self, chat: int, action: str, name: str) -> None:
        from . import tasks

        web = self._tasks_web()
        try:
            top = tasks.repo_top(self.workspace or Path.cwd())
            if action == "d":
                shown = tasks.diff(tasks.load(top, name))
                if not shown.strip():
                    self.send(chat, self.t("task_no_diff", name=name))
                    return
                import tempfile

                with tempfile.TemporaryDirectory() as folder:
                    path = Path(folder) / f"{name}.diff"
                    path.write_text(shown, encoding="utf-8")
                    self.api.call("sendDocument", chat_id=chat, document=path, caption=f"quark/{name}")
                return
            if action in ("m", "x"):
                # One tap only asks: merging changes the working copy and discarding deletes the
                # task's work, so a stray tap on a list must not do either.
                task = tasks.load(top, name)
                merge = action == "m"
                if merge:
                    files = tasks.changed_files(task)
                    if not files:
                        self.send(chat, self.t("task_nothing", name=name))
                        return
                    target = tasks.merge_target(top)
                    asked = self.t(
                        "task_sure_merge", name=name, count=len(files), folder=target["folder"],
                        branch=target["branch"] or self.t("task_no_branch"),
                        how=self.t("task_how_uncommitted" if task.get("snapshot") else "task_how_commit"),
                    )
                else:
                    asked = self.t("task_sure_discard", name=name)
                self.send(chat, asked, keyboard=[[
                    {"text": self.t("task_yes_merge" if merge else "task_yes_discard"), "callback_data": f"tk:{action.upper()}:{name}"},
                    {"text": self.t("task_cancel"), "callback_data": f"tk:c:{name}"},
                ]])
                return
            if action == "c":
                self.send(chat, self.t("task_cancelled", name=name))
                return
            if action == "M":
                if web is not None:
                    self.send(chat, web._call("POST", "/api/tasks/merge", {"name": name}, timeout=60)["message"])
                else:
                    self.send(chat, tasks.merge(top, name))
            elif action == "X":
                if web is not None:
                    web._call("POST", "/api/tasks/discard", {"name": name}, timeout=60)
                else:
                    tasks.discard(top, name)
                self.send(chat, self.t("task_discarded", name=name))
        except WebError as exc:
            self.send(chat, self.t("error", error=self._web_error(exc)))
        except (tasks.TaskError, TelegramError) as exc:
            self.send(chat, self.t("error", error=exc))

    def _handle_button(self, query: dict) -> None:
        sender = (query.get("from") or {}).get("id")
        data = query.get("data") or ""
        message = query.get("message") or {}
        if sender not in self.allowed:
            self._answer(query, self.t("private"))
            return
        kind, _, rest = data.partition(":")
        if kind == "ap":
            approval_id, _, verdict = rest.partition(":")
            if verdict == "t":  # "Tell it what to do": the next message is the note
                if approval_id not in self.approvals:
                    self._answer(query, self.t("expired"))
                    return
                self._telling = approval_id
                self._answer(query)
                self.send((message.get("chat") or {}).get("id", sender), self.t("tell_ask"))
                return
            approved = verdict in ("1", "a", "p")
            extra = {}
            if verdict == "p":
                rule = self._approval_rules.get(approval_id)
                if rule is None:
                    self._answer(query, self.t("expired"))
                    return
                extra["rule"] = rule
            try:
                self._agent_call("approve", id=approval_id, approved=approved, always=verdict == "a", **extra)
            except RequestError:
                self._answer(query, self.t("expired"))
                return
            self._answer(query, self.t("approved" if approved else "denied"))
        elif kind == "sh":
            key, _, verdict = rest.partition(":")
            command = self.pending_shell.pop(key, None)
            chat = (message.get("chat") or {}).get("id", sender)
            if command is None:
                self._answer(query, self.t("expired"))
                return
            self._answer(query)
            if verdict == "1":
                self.edit(chat, message["message_id"], f"$ {command}")
                self._run_shell_async(chat, command)
            else:
                self.edit(chat, message["message_id"], self.t("cancelled"))
        elif kind == "pf":
            self._answer(query)
            chat = (message.get("chat") or {}).get("id", sender)
            self._profile_button(chat, message.get("message_id"), rest)
        elif kind == "wo":
            self._answer(query)
            chat = (message.get("chat") or {}).get("id", sender)
            if rest == "1":
                self.edit(chat, message["message_id"], "🌙 …")
                self._web_off(chat, force=True)
            else:
                self.edit(chat, message["message_id"], self.t("web_kept"))
        elif kind == "tk":
            self._answer(query)
            action, _, task_name = rest.partition(":")
            self._task_button((message.get("chat") or {}).get("id", sender), action, task_name)
        elif kind == "sn":
            self._answer(query)
            chat = (message.get("chat") or {}).get("id", sender)
            self._new_named_session(chat, self._free_name(time.strftime("chat-%Y%m%d%H%M")))
        elif kind == "ss":
            names = self._session_choices
            index = int(rest) if rest.isdigit() else -1
            if not 0 <= index < len(names):
                self._answer(query, self.t("expired"))
                return
            self._answer(query)
            chat = (message.get("chat") or {}).get("id", sender)
            self._open_session(chat, names[index])
        else:
            self._answer(query)

    # -- sessions -------------------------------------------------------------------------

    def _ago(self, mtime: float) -> str:
        seconds = max(0, time.time() - mtime)
        if seconds < 60:
            return self.t("ago_now")
        if seconds < 3600:
            return self.t("ago_min", n=int(seconds // 60))
        if seconds < 86400:
            return self.t("ago_hour", n=int(seconds // 3600))
        return self.t("ago_day", n=int(seconds // 86400))

    def _list_sessions(self, chat: int) -> None:
        """/sessions: this workspace's sessions, one button each: the pinned ones, then the rest,
        newest first. Archived ones are only counted.
        The one `quark web` or the TUI is using is the one that changed last."""
        if self.agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return
        current = self.agent.session.name
        saved = self.m_sessions()["nodes"]
        nodes = [n for n in saved if n["mark"] != "archived" or n["name"] == current]
        archived = len(saved) - len(nodes)
        nodes = sorted(nodes, key=lambda n: (n["mark"] == "pinned", n["mtime"]), reverse=True)[:SESSION_BUTTONS]
        if not saved:
            self.send(chat, self.t("no_sessions"), keyboard=[[{"text": self.t("new_session"), "callback_data": "sn"}]])
            return
        self._session_choices = [n["name"] for n in nodes]
        keyboard = [
            [
                {
                    "text": f"{'✅ ' if n['name'] == current else ''}{'📌 ' if n['mark'] == 'pinned' else ''}{n['name']} · {n['messages']} · {self._ago(n['mtime'])}",
                    "callback_data": f"ss:{i}",
                }
            ]
            for i, n in enumerate(nodes)
        ]
        keyboard.append([{"text": self.t("new_session"), "callback_data": "sn"}])
        text = self.t("sessions", workspace=self.workspace, current=current)
        if archived:
            text += self.t("archived", count=archived)
        self.send(chat, text, keyboard=keyboard)

    def _web_root(self, setting: str, default: str = "") -> str | None:
        """The address in that setting, ending in "/", or None if it isn't a usable one. Keeps a
        path (quark web behind a proxy under /quark/); drops credentials, query and fragment."""
        try:
            base = urlsplit(str(self.settings.get(setting) or default).strip())
            host, port = base.hostname, base.port  # either can raise on a malformed address
        except ValueError:
            return None
        if base.scheme not in ("http", "https") or not host:
            return None
        netloc = f"[{host}]" if ":" in host else host
        return f"{base.scheme}://{netloc}{f':{port}' if port else ''}{base.path.rstrip('/')}/"

    def _web_local(self) -> str:
        return self._web_root("web_local") or WEB_LOCAL

    def _web_is_up(self) -> bool:
        import httpx

        try:  # 401: it's there, and wants the token
            return httpx.get(self._web_local(), timeout=3, trust_env=False).status_code in (200, 401)
        except (httpx.HTTPError, ValueError):
            return False

    def _web_wait(self, up: bool) -> bool:
        deadline = time.monotonic() + WEB_SWITCH_SECONDS
        while self._web_is_up() is not up:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.2)
        return True

    def _web_command(self, setting: str) -> str | None:
        """Runs "web_start" or "web_stop" (no shell); what went wrong, or None."""
        command = self.settings[setting]
        try:
            argv = shlex.split(command) if isinstance(command, str) else [str(part) for part in command]
            done = subprocess.run(
                argv, capture_output=True, text=True, errors="replace", timeout=30,
                stdin=subprocess.DEVNULL, env=config.subprocess_env(),
            )
        except (OSError, ValueError, TypeError, IndexError, subprocess.SubprocessError) as exc:
            return str(exc) or type(exc).__name__
        if done.returncode:
            return (done.stderr or done.stdout or "").strip()[-500:] or f"exit {done.returncode}"
        return None

    def _web_job(self, job: Callable[[], None]) -> None:
        """Off the polling thread (turning the web on or asking it can take seconds), one at a time."""

        def run() -> None:
            with self._web_lock:
                job()

        self._web_thread = threading.Thread(target=run, daemon=True)
        self._web_thread.start()

    def _web_link(self, chat: int) -> None:
        """/web: a button that opens the bot's session in `quark web`, at the address in "web_url",
        and its address on this computer. With "web_start", it turns the web on first if it's off.
        The links never carry the access token: the browser needs to have signed in before. They're
        signed with it, though (when the web's token is saved here), so the web opens them at once."""
        import httpx

        from . import webui

        starts = bool(self.settings.get("web_start"))
        local = self._web_local() if starts or self.settings.get("web_local") else None
        root = self._web_root("web_url")
        if root is None and (local is None or self.settings.get("web_url")):
            self.send(chat, self.t("web_unset"))
            return
        if self.agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return
        session = self.agent.session.name
        params = {"workspace": str(self.workspace or Path.cwd()), "session": session}

        def check_and_send() -> None:
            if starts and not self._web_is_up():
                problem = self._web_command("web_start")
                if problem is None and not self._web_wait(up=True):
                    problem = self.t("web_timeout", address=local)
                if problem:
                    self.send(chat, self.t("web_start_failed", error=problem))
                    return
            token = webui.read_token()  # after starting it: its first run is what creates the token
            query = urlencode(webui.sign_link(token, params) if token else params)
            text = self.t("web_link", session=session)
            if local:
                text += self.t("web_local", link=f"{local}?{query}")
            if root is None:
                self.send(chat, text)
                return
            link = f"{root}?{query}"
            try:
                status = httpx.get(root, timeout=5).status_code  # 401: it's there, and wants the token
                problem = "" if status in (200, 401) else f"HTTP {status}"
            except (httpx.HTTPError, ValueError) as exc:
                problem = type(exc).__name__
            if problem:
                text = self.t("web_down", error=problem) + text
            button = [[{"text": self.t("web_open", session=session), "url": link}]]
            if self.send(chat, text, keyboard=button) is None:  # Telegram refuses buttons to some addresses
                self.send(chat, f"{text}\n\n{link}")

        self._web_job(check_and_send)

    def _web_busy(self) -> bool | None:
        """Whether a page of `quark web` is in the middle of a task; None if it doesn't say."""
        import httpx

        from . import webui

        local = self._web_local()
        port = urlsplit(local).port
        cookie = f"{webui.COOKIE}{f'_{port}' if port else ''}={webui.read_token() or ''}"
        try:
            reply = httpx.get(f"{local}api/state", timeout=5, trust_env=False, headers={"Cookie": cookie})
            return bool(reply.json()["busy"]) if reply.status_code == 200 else None
        except (httpx.HTTPError, ValueError, KeyError, TypeError):
            return None

    def _web_off(self, chat: int, force: bool = False) -> None:
        """/weboff: turns `quark web` off with "web_stop"; asks first if that would cut a task short."""
        if not self.settings.get("web_stop"):
            self.send(chat, self.t("web_stop_unset"))
            return

        def stop() -> None:
            if not self._web_is_up():
                self.send(chat, self.t("web_already_off"))
                return
            busy = False if force else self._web_busy()
            if busy is not False:
                keyboard = [[{"text": self.t("web_off_anyway"), "callback_data": "wo:1"},
                             {"text": self.t("web_keep"), "callback_data": "wo:0"}]]
                self.send(chat, self.t("web_busy" if busy else "web_unsure"), keyboard=keyboard)
                return
            problem = self._web_command("web_stop")
            if problem is None and not self._web_wait(up=False):
                problem = self.t("web_still_on", address=self._web_local())
            self.send(chat, self.t("web_stop_failed", error=problem) if problem else self.t("web_off"))

        self._web_job(stop)

    def _send_export(self, chat: int, argument: str, default: str = "md") -> None:
        """/export [html|md|json]: the conversation as a file in the chat (Markdown by
        default); /share: the web page. html and md hide keys and tokens, and the caption says
        how many."""
        import tempfile

        from .export import FORMATS, export_filename, export_text, split_share_options
        from .secrets import ShareRedactor

        if self.agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return
        words, tools, lang = split_share_options(argument)
        fmt = (words or [default])[0].lower().lstrip(".")
        if fmt not in FORMATS:
            self.send(chat, self.t("error", error="/export [html|md|json]"))
            return
        session = self.agent.session
        if not session.messages:
            self.send(chat, self.t("error", error="empty conversation"))
            return
        with tempfile.TemporaryDirectory(prefix="quark-export-") as folder:
            target = Path(folder) / export_filename(session, fmt)
            redactor = ShareRedactor.for_machine(getattr(self.agent, "workspace", None))
            target.write_text(export_text(session, fmt, redactor, lang or self.language, tools), encoding="utf-8")
            if fmt == "json":
                caption = self.t("share_json")
            elif redactor.hidden:
                caption = self.t("share_hidden", count=redactor.hidden)
            else:
                caption = self.t("share_clean")
            try:
                self.api.call("sendDocument", chat_id=chat, document=target, caption=caption)
            except TelegramError as exc:
                self.send(chat, self.t("error", error=exc))

    def _new_named_session(self, chat: int, name: str) -> None:
        """/new <name> and the ➕ button: an empty session under that name, which the bot stays
        on (also after a restart)."""
        if self.agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return
        self._unfollow()
        try:
            self.m_new_session(name)
        except RequestError as exc:
            self.send(chat, self.t("busy") if self.busy else self.t("error", error=exc))
            return
        self._mirror_seen = None
        self._save_state(session=self.agent.session.name)
        self.send(chat, self.t("new_named", session=self.agent.session.name))

    def _open_session(self, chat: int, name: str, quiet: bool = False) -> bool:
        """Switches the bot to another saved session of the workspace and remembers it, so the
        bot comes back to it after a restart. The mirror follows the new session."""
        if self.agent is None:
            self.send(chat, self.t("not_ready", error=self.build_error or "?"))
            return False
        try:
            validate_name(name)
            exists = (self.agent.session.directory / f"{name}.json").is_file()
        except ValueError:
            exists = False
        if not exists:
            if not quiet:
                self.send(chat, self.t("session_missing", session=name))
            return False
        if name != self.agent.session.name:
            self._unfollow()
        try:
            self.m_open_session(name)
        except RequestError:
            if not quiet:
                self.send(chat, self.t("busy"))
            return False
        self._mirror_seen = None
        self._save_state(session=name)
        if not quiet:
            messages = self.agent.session.messages
            last = next(
                (m.content.strip() for m in reversed(messages) if m.role == "assistant" and m.content.strip() and not m.tool_calls),
                "",
            )
            if len(last) > SESSION_PREVIEW:
                last = "…" + last[-(SESSION_PREVIEW - 1):]
            self.send(
                chat,
                self.t("session_opened", session=name, count=len(messages), last=self.t("session_last", text=last) if last else ""),
                html=True,
            )
        return True

    def _answer(self, query: dict, text: str | None = None) -> None:
        try:
            self.api.call("answerCallbackQuery", callback_query_id=query.get("id"), text=text)
        except TelegramError:
            pass

    # -- /sh ------------------------------------------------------------------------------

    def _shell_mode(self) -> str:
        """Quark's own shell mode (--shell-mode, its env var or config): /sh follows it."""
        return config.resolve_shell_mode(getattr(self.args, "shell_mode", None), getattr(self.args, "allow_shell", None))

    def _shell_command(self, chat: int, command: str) -> None:
        if not self.settings.get("shell_command", True):
            self.send(chat, self.t("sh_disabled"))
            return
        mode = self._shell_mode()
        if mode == "off":
            self.send(chat, self.t("sh_off"))
            return
        if not command:
            self.send(chat, self.t("sh_usage"))
            return
        dangerous = bool(DANGEROUS_SHELL.search(command))
        if dangerous or mode != "auto":
            key = secrets.token_hex(4)
            self.pending_shell[key] = command
            keyboard = [[{"text": self.t("run"), "callback_data": f"sh:{key}:1"},
                         {"text": self.t("cancel"), "callback_data": f"sh:{key}:0"}]]
            self.send(chat, self.t("sh_confirm" if dangerous else "sh_ask", command=command), keyboard)
            return
        self._run_shell_async(chat, command)

    def _run_shell_async(self, chat: int, command: str) -> None:
        threading.Thread(target=self._run_shell, args=(chat, command), daemon=True).start()

    def _shell_tool(self):
        """A run_shell with the agent's sandbox and network rules (--shell-sandbox,
        --shell-network, --shell-allow-domain), used to build /sh commands."""
        from .tools.approval import approve_all
        from .tools.shell import RunShellTool

        return RunShellTool(
            self.workspace or Path.cwd(),
            confirm=approve_all,
            sandbox=config.resolve_shell_sandbox(getattr(self.args, "shell_sandbox", None)),
            network=config.resolve_shell_network(getattr(self.args, "shell_network", None)),
            allow_domains=config.resolve_shell_allow_domains(getattr(self.args, "shell_allow_domain", None)),
            allow_paths=config.resolve_shell_allow_paths(getattr(self.args, "shell_allow_path", None)),
        )

    def _shell_target(self, command: str, tool=None, proxy=None, grants=None) -> tuple[Any, bool] | None:
        """How to run a /sh command: inside the same sandbox, and with the same network rule, as
        the agent's run_shell. None if the network must be cut (or limited to some domains)
        and there's no sandbox to enforce it."""
        tool = tool or self._shell_tool()
        if not tool.sandbox and os.name != "nt":
            return ["bash", "-lc", command], False  # a login shell, as /sh always ran
        return tool._argv(command, proxy, grants)

    def _run_shell(self, chat: int, command: str) -> None:
        try:
            tool = self._shell_tool()
        except Exception as exc:  # e.g. a bad shell_network in the config: say so, never go quiet
            self.send(chat, self.t("error", error=exc))
            return
        with tool.network_filter() as proxy:
            self._run_shell_with(chat, command, tool, proxy)

    def _run_shell_with(self, chat: int, command: str, tool, proxy) -> None:
        # The paths opened in the settings (--shell-allow-path) apply to /sh too, pinned the
        # same way; /sh never asks for others (the user typed the command, outside the agent).
        from .tools import pathgrants
        from .tools.sandbox import find_sandbox

        grants = tool.trusted_grants() if tool.sandbox else []
        try:
            sandbox = find_sandbox()
            pathgrants.pin(grants, keep_fds=bool(sandbox and sandbox[0] == "bwrap"))
        except (pathgrants.PathChanged, OSError) as exc:
            pathgrants.release(grants)
            self.send(chat, self.t("error", error=exc))
            return
        try:
            self._run_shell_pinned(chat, command, tool, proxy, grants)
        finally:
            pathgrants.release(grants)

    def _run_shell_pinned(self, chat: int, command: str, tool, proxy, grants) -> None:
        seconds = int(self.settings.get("shell_timeout", 90))
        fds = [fd for grant in grants for fd in grant.fds]
        try:
            target = self._shell_target(command, tool, proxy, grants)
        except Exception as exc:
            self.send(chat, self.t("error", error=exc))
            return
        if target is None:
            self.send(chat, self.t("sh_no_network" if not tool.network else "sh_no_domains"))
            return
        argv, use_shell = target
        try:
            completed = subprocess.run(
                argv,
                shell=use_shell,
                cwd=str(self.workspace or Path.cwd()),
                env=config.subprocess_env(),
                capture_output=True,
                text=True,
                errors="replace",
                timeout=seconds,
                stdin=subprocess.DEVNULL,
                **({"pass_fds": fds} if fds else {}),
            )
        except subprocess.TimeoutExpired:
            self.send(chat, self.t("sh_timeout", seconds=seconds))
            return
        except OSError as exc:
            self.send(chat, self.t("error", error=exc))
            return
        output = (completed.stdout or "") + (f"\n[stderr]\n{completed.stderr}" if completed.stderr.strip() else "")
        output = output.strip() or "(no output)"
        if len(output) > 3 * MAX_MESSAGE:
            output = "…\n" + output[-3 * MAX_MESSAGE:]
        note = proxy.blocked_note() if proxy is not None else ""
        if note:
            output += "\n" + note
        self.send(chat, f"$ {command}\nexit={completed.returncode}\n{output}")

    # -- fallback models ------------------------------------------------------------------

    def _switch_to(self, index: int) -> bool:
        """Rebuilds the agent on the main model (0) or fallback `index` (1-based)."""
        args = argparse.Namespace(**vars(self._primary_args))
        if index:
            spec = self._fallbacks[index - 1]
            if isinstance(spec, str):
                # A profile from ~/.quark/config.json, by name.
                args.profile = spec
                args.duo = "off"
            else:
                for key in ("provider", "model", "base_url", "api_key"):
                    if spec.get(key):
                        setattr(args, key, spec[key])
                if spec.get("provider") and not spec.get("base_url"):
                    args.base_url = None
        session_name = self.agent.session.name if self.agent else None
        mode = self.agent.mode if self.agent else None
        if session_name:
            args.session = session_name
        self.args = args
        self._try_build()
        if self.agent is None:
            return False
        if mode:
            self.agent.mode = mode
        self._fallback_index = index
        self._fallback_since = time.monotonic()
        return True

    def _label(self, index: int) -> str:
        if index == 0:
            return getattr(self._primary_args, "model", None) or "main model"
        spec = self._fallbacks[index - 1]
        if isinstance(spec, str):
            return spec
        return spec.get("model") or spec.get("provider") or f"fallback {index}"

    def _maybe_back_to_primary(self, chat: int) -> None:
        if not self._fallback_index or self.busy:
            return
        if time.monotonic() - self._fallback_since < RETRY_PRIMARY_AFTER:
            return
        if self._switch_to(0):
            self.send(chat, self.t("primary_back", model=self.agent.provider.model))

    def _try_fallback(self, turn: Turn, error: str) -> bool:
        """After a turn failed before producing anything, retries it on the next model."""
        if self._primary_args is None or self._fallback_index >= len(self._fallbacks) or self.follower is not None:
            return False
        if turn.text or turn.tools or not turn.user_text or self.busy or self.queue:
            return False
        agent = self.agent
        if agent is not None:
            messages = agent.session.messages
            if messages and messages[-1].role == "user":
                messages.pop()
                agent.session.save()
        current = self._label(self._fallback_index) if agent is None else agent.provider.model
        while self._fallback_index < len(self._fallbacks):
            target = self._fallback_index + 1
            self.send(turn.chat, self.t("fallback", model=current, error=error[:200], next=self._label(target)))
            if self._switch_to(target):
                try:
                    result = self.m_send(turn.user_text)
                except RequestError:
                    return False
                self._register_turn(result, turn.chat, turn.user_text)
                return True
            self._fallback_index = target
            current = self._label(target)
            error = self.build_error or "?"
        return False

    # -- outgoing events ------------------------------------------------------------------

    def _next_event(self, timeout: float) -> tuple[str, dict] | None:
        with self._events_cond:
            if not self._events:
                self._events_cond.wait(timeout)
            return self._events.pop(0) if self._events else None

    def pump_events(self, timeout: float = 0.5) -> None:
        """Handles queued events, and flushes streaming turns whose edit is due."""
        event = self._next_event(timeout)
        while event is not None:
            self.handle_event(*event)
            event = self._next_event(0)
        for turn in list(self.turns.values()):
            self._flush(turn)

    def handle_event(self, event: str, data: dict) -> None:
        with self._send_lock:
            if event == "turn_start":
                turn = self.turns.setdefault(data["turn"], Turn(data["turn"], self.chat or 0))
                turn.user_text = turn.user_text or data.get("text", "")
                turn.message_id = self.send(turn.chat, self.t("thinking"))
                turn.shown = self.t("thinking")
                turn.last_edit = time.monotonic()
            elif event == "queued":
                turn = self.turns.setdefault(data["turn"], Turn(data["turn"], self.chat or 0))
                self.send(turn.chat, self.t("queued", position=data.get("position", 1)))
            elif event == "delta":
                turn = self.turns.get(data["turn"])
                if turn is not None:
                    turn.text += data.get("text", "")
            elif event == "tool_start":
                turn = self.turns.get(data["turn"])
                if turn is not None:
                    turn.tools.append(data.get("label") or data.get("name", "tool"))
                    # Text before a tool call was the model thinking aloud; start fresh.
                    turn.text = ""
            elif event == "approval_request":
                self._show_approval(data)
            elif event == "approval_done":
                self._close_approval(data)
            elif event == "turn_end":
                self._finish_turn(data)
            elif event == "notice":
                if self.chat:
                    self.send(self.chat, f"ℹ️ {data.get('text', '')}")

    def _draft(self, turn: Turn) -> str:
        lines = [f"🔧 {label}" for label in turn.tools[-4:]]
        if len(turn.tools) > 4:
            lines.insert(0, f"🔧 … +{len(turn.tools) - 4}")
        body = turn.text.strip()
        if body:
            lines.append(("\n" if lines else "") + body)
        draft = "\n".join(lines) or self.t("thinking")
        if len(draft) > MAX_MESSAGE:
            draft = "…" + draft[-(MAX_MESSAGE - 1):]
        return draft

    def _flush(self, turn: Turn, force: bool = False) -> None:
        if turn.message_id is None:
            return
        if not force and time.monotonic() - turn.last_edit < EDIT_INTERVAL:
            return
        draft = self._draft(turn)
        if draft != turn.shown:
            turn.shown = draft
            turn.last_edit = time.monotonic()
            self.edit(turn.chat, turn.message_id, draft)

    def _finish_turn(self, data: dict) -> None:
        turn = self.turns.pop(data["turn"], None)
        self._mirror_seen = None  # what this turn wrote to the session is ours, not news
        if turn is None:
            return
        error = data.get("error")
        if error and self._try_fallback(turn, error):
            if turn.message_id is not None:
                self.edit(turn.chat, turn.message_id, self.t("error", error=error[:500]))
            return
        if error:
            print(f"telegram: turn failed: {error}", file=sys.stderr)  # for the service log
            text = self.t("error", error=error)
        else:
            text = (data.get("text") or "").strip() or self.t("no_text")
        if turn.tools:
            text = self.t("tools", count=len(turn.tools)) + "\n\n" + text
        html = not error
        pieces = split_text(text) or [text]
        if turn.message_id is None or not self.edit(turn.chat, turn.message_id, pieces[0], html=html):
            self.send(turn.chat, pieces[0], html=html)
        for piece in pieces[1:]:
            self.send(turn.chat, piece, html=html)
        if not error:
            self.voice_notes.reply_aloud(turn.chat, turn.user_text, data.get("text") or "")

    # -- mirror: replies given in the TUI / web UI ----------------------------------------

    def mirror_once(self, force: bool = False) -> int:
        """With "mirror" on, sends the chat the replies that other Quark front ends (`quark tui`,
        `quark web`, `quark serve`) add to the shared session on disk, so the phone sees the
        whole conversation. Only final answers are sent (an assistant message without tool
        calls), each headed by the question it answers. The bot's own turns are never mirrored:
        while one runs, the file belongs to it, and the count is re-anchored once it ends.
        Returns how many replies were sent."""
        if not self.mirror or self.agent is None or not self.chat or self.follower is not None:
            return 0
        now = time.monotonic()
        if not force and now - self._mirror_checked < MIRROR_INTERVAL:
            return 0
        self._mirror_checked = now
        if self.busy or self.turns:
            self._mirror_seen = None
            return 0
        path = self.agent.session.path
        try:
            stat = path.stat()
        except OSError:
            return 0
        stamp = (stat.st_mtime_ns, stat.st_size)
        if path == self._mirror_path and stamp == self._mirror_stamp and self._mirror_seen is not None:
            return 0
        try:
            messages = json.loads(path.read_text(encoding="utf-8")).get("messages") or []
        except (OSError, ValueError, AttributeError):
            return 0  # half-written or damaged: look again later
        if path != self._mirror_path or self._mirror_seen is None or len(messages) < self._mirror_seen:
            # Started, finished one of our turns, switched session, /new or /rewind:
            # only what is written from now on is news.
            self._mirror_path, self._mirror_stamp, self._mirror_seen = path, stamp, len(messages)
            return 0
        start, self._mirror_seen, self._mirror_stamp = self._mirror_seen, len(messages), stamp
        sent = 0
        for index in range(start, len(messages)):
            message = messages[index]
            if not isinstance(message, dict) or message.get("role") != "assistant" or message.get("tool_calls"):
                continue
            answer = str(message.get("content") or "").strip()
            if not answer:
                continue
            question = _question_before(messages, index)
            with self._send_lock:
                self.send(self.chat, self.t("mirrored", question=question) + "\n\n" + answer, html=True)
            sent += 1
        return sent

    def _show_approval(self, data: dict) -> None:
        chat = self.chat
        if chat is None:
            return
        approval_id = data["id"]
        text = f"{data.get('question', '?')}\n\n{data.get('detail', '')}".strip()
        if len(text) > MAX_MESSAGE:
            text = text[: MAX_MESSAGE - 1] + "…"
        keyboard = [[{"text": self.t("approve"), "callback_data": f"ap:{approval_id}:1"},
                     {"text": self.t("deny"), "callback_data": f"ap:{approval_id}:0"}],
                    [{"text": self.t("always"), "callback_data": f"ap:{approval_id}:a"},
                     {"text": self.t("tell"), "callback_data": f"ap:{approval_id}:t"}]]
        rule = data.get("rule")
        if rule:
            # A permission rule for this and requests like it (quark/permissions.py); the button
            # shows it whole, so it's clear what else it will allow.
            self._approval_rules[approval_id] = rule
            keyboard.append([{"text": self.t("remember", rule=rule), "callback_data": f"ap:{approval_id}:p"}])
        message_id = self.send(chat, text, keyboard)
        if message_id is not None:
            self.approvals[approval_id] = (chat, message_id, text)
        timeout = float(self.settings.get("approval_timeout") or 0)
        if timeout > 0:
            timer = threading.Timer(timeout, self._expire_approval, args=(approval_id,))
            timer.daemon = True
            timer.start()

    def _expire_approval(self, approval_id: str) -> None:
        try:
            self._agent_call("approve", id=approval_id, approved=False)
        except RequestError:
            pass  # already answered

    def _close_approval(self, data: dict) -> None:
        self._approval_rules.pop(data["id"], None)
        where = self.approvals.pop(data["id"], None)
        if where is None:
            return
        chat, message_id, text = where
        if self._telling == data["id"]:
            self._telling = None  # answered elsewhere meanwhile
        if not data.get("approved") and data.get("note"):
            verdict = self.t("told", note=data["note"])
        elif data.get("approved") and data.get("rule"):
            verdict = self.t("remembered", rule=data["rule"])
        else:
            verdict = self.t("approved" if data.get("approved") else "denied")
        # Keep the question, replace the buttons with the outcome.
        self.edit(chat, message_id, f"{text}\n\n{verdict}")

    # -- main loop ------------------------------------------------------------------------

    def _prepare_bot(self) -> None:
        """Best effort: a webhook would make every getUpdates fail with 409, and the command
        menu makes the commands discoverable from the "/" button."""
        try:
            info = self.api.call("getWebhookInfo")
            if isinstance(info, dict) and info.get("url"):
                print("telegram: removing the bot's webhook so long polling can work", file=sys.stderr)
                self.api.call("deleteWebhook")
        except TelegramError as exc:
            if exc.code == 401:
                raise
        commands = [
            "stop", "status", "sessions", "web", "weboff", "new", "rename", "undo", "diff", "share", "export", "plan", "build", MOMENTUM_MODE,
            "expert", "equipo", "duo", "profiles", "provider", "context", "memory", "hooks", "mcp", "sh", "task", "tasks", "help",
        ]
        try:
            self.api.call(
                "setMyCommands",
                commands=[{"command": c, "description": self.t(f"cmd_{c}")} for c in commands],
            )
        except TelegramError:
            pass

    def restore_session(self) -> None:
        """Goes back to the session last chosen with /sessions, if it still exists."""
        name = self._load_state().get("session")
        if isinstance(name, str) and self.agent is not None and name != self.agent.session.name:
            if self._open_session(self.chat or 0, name, quiet=True):
                print(f"telegram: back on session {name} (chosen with /sessions)", file=sys.stderr)

    def _typing(self) -> None:
        """Keeps "typing…" under the bot's name while a reply is being worked on."""
        now = time.monotonic()
        working = self.busy or bool(self.follower is not None and self.turns)
        if working and self.chat and now - self._last_typing > 4.5:
            self._last_typing = now
            try:
                self.api.call("sendChatAction", chat_id=self.chat, action="typing")
            except TelegramError:
                pass

    def run_forever(self) -> int:
        started = time.time()
        try:
            self._prepare_bot()
        except TelegramError:
            print(
                "Error: Telegram rejected the bot token (401). Check it with @BotFather and run "
                "`quark telegram pair` again.",
                file=sys.stderr,
            )
            return 1
        self.start()
        if self.agent is None:
            print(f"Quark couldn't start: {self.build_error}", file=sys.stderr)
        else:
            self.restore_session()
        stop = threading.Event()

        def events_loop() -> None:
            while not stop.is_set():
                try:
                    self.pump_events()
                    self._typing()
                    self.mirror_once()
                    self._follow_check()
                    self._task_watch()
                except Exception as exc:  # noqa: BLE001
                    print(f"telegram: {exc}", file=sys.stderr)

        threading.Thread(target=events_loop, daemon=True).start()
        if self.agent is None:
            # Tell the phone too: from there, a silent bot looks the same as one that's off.
            for user in sorted(self.allowed):
                self.send(user, self.t("not_ready", error=self.build_error or "?"))
        elif self.settings.get("notify_start", True):
            for user in sorted(self.allowed):
                self.send(
                    user,
                    self.t("online", model=self.agent.provider.model, session=self.agent.session.name, workspace=self.workspace),
                )
        print(f"Quark is listening on Telegram (workspace {self.workspace}). Ctrl+C to stop.", file=sys.stderr)
        try:
            return self._poll_loop(started)
        except KeyboardInterrupt:
            return 0
        finally:
            stop.set()
            self._unfollow()
            self.shutdown()

    def _poll_loop(self, started: float, sleep: Callable[[float], None] = time.sleep) -> int:
        """Polls until interrupted. Network trouble (the computer slept, Wi-Fi dropped) is
        retried with a growing pause and logged once, not every few seconds; a revoked token
        stops the bot; another program polling the same bot is reported clearly."""
        delay = 0.0
        failing: str | None = None
        while True:
            try:
                self.poll_once(timeout=30, started=started)
            except TelegramError as exc:
                if exc.code == 401:
                    print("Error: Telegram no longer accepts the bot token (401); stopping.", file=sys.stderr)
                    return 1
                if exc.code == 409:
                    reason = (
                        "another program is reading this bot's messages (an old quark-bridge "
                        "service, or a second `quark telegram`?); waiting for it to stop"
                    )
                else:
                    reason = str(exc)
                if reason != failing:
                    print(f"telegram: {reason}", file=sys.stderr)
                    failing = reason
                delay = min(max(delay * 2, 5.0), 60.0)
                sleep(delay)
                continue
            if failing is not None:
                print("telegram: connected again", file=sys.stderr)
                failing = None
            delay = 0.0

def _question_before(messages: list, index: int, limit: int = 80) -> str:
    """The user message that led to messages[index], shortened to one line."""
    for message in reversed(messages[:index]):
        if isinstance(message, dict) and said_by_user(message):
            text = str(message.get("content") or "").strip()
            if not text:
                continue
            line = " ".join(text.split())
            return line if len(line) <= limit else line[: limit - 1] + "…"
    return "…"


# -- commands -----------------------------------------------------------------------------


def pair(args: argparse.Namespace, api_factory: Callable[[str], Any] = BotAPI, wait: float = 600.0) -> int:
    """`quark telegram pair`: saves the bot token and adds your Telegram user to the allowlist
    by having you send the bot a one-time code."""
    settings = load_telegram_config()
    token = getattr(args, "token", None) or resolve_token(settings)
    if not token:
        if not sys.stdin.isatty():
            print("Error: no bot token. Pass --token or set QUARK_TELEGRAM_TOKEN.", file=sys.stderr)
            return 1
        print("Create a bot with @BotFather in Telegram (/newbot) and paste its token here.")
        import getpass

        token = getpass.getpass("Bot token: ").strip()
    if api_factory is BotAPI:
        api = BotAPI(token, settings.get("api_base") or BotAPI.BASE)
    else:
        api = api_factory(token)
    try:
        bot = api.call("getMe")
    except TelegramError as exc:
        print(f"Error: Telegram rejected the token ({exc}).", file=sys.stderr)
        return 1
    code = f"{secrets.randbelow(10**6):06d}"
    print(f"Send this message to @{bot.get('username')} from your own Telegram account:\n\n    /pair {code}\n")
    print(f"Waiting up to {int(wait // 60)} minutes…")
    deadline = time.monotonic() + wait
    offset = None
    while time.monotonic() < deadline:
        try:
            updates = api.call("getUpdates", offset=offset, timeout=20, allowed_updates=["message"])
        except TelegramError as exc:
            print(f"telegram: {exc}", file=sys.stderr)
            time.sleep(3)
            continue
        for update in updates or []:
            offset = int(update["update_id"]) + 1
            message = update.get("message") or {}
            chat = message.get("chat") or {}
            text = (message.get("text") or "").strip()
            if chat.get("type") != "private":
                continue
            if text.split()[-1:] == [code] and text.startswith("/pair"):
                user = message["from"]["id"]
                allowed = [u for u in settings.get("allowed_users", []) if u != user] + [user]
                if token != os.environ.get(TOKEN_ENV):
                    settings["token"] = token
                settings["allowed_users"] = allowed
                language = (message["from"].get("language_code") or "")[:2]
                if language in STRINGS and not settings.get("language"):
                    settings["language"] = language
                save_telegram_config(settings)
                api.call("getUpdates", offset=offset, timeout=0)  # mark it read
                try:
                    api.call("sendMessage", chat_id=chat["id"], text="✅ Paired. Start it with: quark telegram")
                except TelegramError:
                    pass
                name = message["from"].get("username") or message["from"].get("first_name", "")
                print(f"Paired with {name} (id {user}). Saved to {TELEGRAM_CONFIG_PATH}.")
                print("Start the bot with: quark telegram")
                return 0
    print("Error: no code received in time; run `quark telegram pair` again.", file=sys.stderr)
    return 1


def run(args: argparse.Namespace) -> int:
    config.load_environment()
    if getattr(args, "telegram_command", None) == "pair":
        return pair(args)
    settings = load_telegram_config()
    token = resolve_token(settings)
    if not token:
        print("Error: no Telegram bot token. Run `quark telegram pair` first.", file=sys.stderr)
        return 1
    if not settings.get("allowed_users"):
        print("Error: no Telegram user is allowed yet. Run `quark telegram pair` first.", file=sys.stderr)
        return 1
    bridge = TelegramBridge(args, BotAPI(token, settings.get("api_base") or BotAPI.BASE), settings)
    return bridge.run_forever()
