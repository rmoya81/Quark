"""Notify when done: a notification when Quark finishes a long answer.

Leave Quark working on something long, go do something else, and get told when it's done: on the
computer's own notifications (Linux, macOS, Windows, and Windows from WSL), on your phone through
ntfy, or on any webhook. Only answers that took longer than a minute notify (you choose).

It also gives the model a `notify_me` tool, so you can say "let me know when the tests pass" and it
sends a notification at that moment.

Settings go in ~/.quark/notify-done.json (all optional):

    {
      "after_seconds": 60,                     # only answers that took at least this long
      "desktop": true,                         # the computer's own notifications
      "ntfy": "https://ntfy.sh/your-topic",    # phone: install the ntfy app, subscribe to the topic
      "webhook": "https://example.com/hook",   # POSTs {"title": ..., "message": ...} as JSON
      "include_reply": false                   # put the start of the answer in the notification
    }

QUARK_NOTIFY_NTFY and QUARK_NOTIFY_WEBHOOK work too. A topic on ntfy.sh is public to whoever knows its
name: pick a long random one. By default notifications only say that Quark finished, where and how
long it took; the answer itself is sent only with "include_reply": true.

    quark plugin install notify-done
    quark --plugins-mode auto chat         # or "plugins_mode": "auto" in ~/.quark/config.json
"""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from quark import config
from quark.plugins import Plugin
from quark.tools.base import Tool

SETTINGS = "notify-done.json"
DEFAULTS = {"after_seconds": 60, "desktop": True, "ntfy": "", "webhook": "", "include_reply": False}


def settings() -> dict:
    found = dict(DEFAULTS)
    path = config.CONFIG_DIR / SETTINGS
    try:
        found.update(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as exc:
        print(f"notify-done: can't read {path}: {exc}", file=sys.stderr)
    found["ntfy"] = os.environ.get("QUARK_NOTIFY_NTFY", "").strip() or found.get("ntfy") or ""
    found["webhook"] = os.environ.get("QUARK_NOTIFY_WEBHOOK", "").strip() or found.get("webhook") or ""
    return found


def _in_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def desktop_command(title: str, message: str) -> list[str] | None:
    """The command that shows a notification on this computer, or None when there's no way."""
    system = platform.system()
    if system == "Darwin" and shutil.which("osascript"):
        script = f"display notification {json.dumps(message)} with title {json.dumps(title)}"
        return ["osascript", "-e", script]
    powershell = shutil.which("powershell.exe") or (shutil.which("powershell") if system == "Windows" else None)
    if system == "Windows" or (_in_wsl() and powershell):
        if not powershell:
            return None
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; $n.Icon = [System.Drawing.SystemIcons]::Information; "
            f"$n.BalloonTipTitle = {_ps_quote(title)}; $n.BalloonTipText = {_ps_quote(message)}; "
            "$n.Visible = $true; $n.ShowBalloonTip(8000); Start-Sleep -Seconds 9; $n.Dispose()"
        )
        return [powershell, "-NoProfile", "-NonInteractive", "-Command", script]
    if shutil.which("notify-send"):
        return ["notify-send", "--app-name=Quark", title, message]
    return None


def _post(url: str, data: bytes, headers: dict) -> None:
    if not url.startswith(("https://", "http://")):
        raise ValueError(f"'{url}' isn't an http(s) address")
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=15) as response:  # noqa: S310 - the user's own setting
        response.read(1024)


def send(title: str, message: str, found: dict | None = None) -> list[str]:
    """Sends on every channel that's set up; returns where it went (and what failed)."""
    found = found or settings()
    sent = []
    if found.get("desktop"):
        command = desktop_command(title, message)
        if command:
            try:
                subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 start_new_session=True)
                sent.append("this computer")
            except OSError as exc:
                sent.append(f"this computer failed ({exc})")
    if found.get("ntfy"):
        try:
            url = found["ntfy"] + ("&" if "?" in found["ntfy"] else "?") + urllib.parse.urlencode(
                {"title": title, "tags": "white_check_mark"})  # a header can't carry UTF-8 text
            _post(url, message.encode("utf-8"), {})
            sent.append("ntfy")
        except Exception as exc:  # noqa: BLE001 - a notification must never break a turn
            sent.append(f"ntfy failed ({exc})")
    if found.get("webhook"):
        try:
            body = json.dumps({"title": title, "message": message}).encode("utf-8")
            _post(found["webhook"], body, {"Content-Type": "application/json"})
            sent.append("webhook")
        except Exception as exc:  # noqa: BLE001
            sent.append(f"webhook failed ({exc})")
    return sent


def _duration(seconds: float) -> str:
    seconds = int(seconds)
    return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"


class NotifyMe(Tool):
    name = "notify_me"
    description = (
        "Send the user a notification now (their computer, and their phone if they set it up). Use it "
        "when they asked to be told when something happens, e.g. 'let me know when the tests pass'. Keep it short."
    )
    parameters = {
        "type": "object",
        "properties": {"message": {"type": "string", "description": "One or two short sentences."}},
        "required": ["message"],
    }

    def __init__(self, workspace: Path):
        self.workspace = workspace

    def run(self, message: str) -> str:
        sent = send(f"Quark · {self.workspace.name}", str(message)[:500])
        if not sent:
            return "No notification channel is available (no desktop notifications here and no ntfy/webhook set up in ~/.quark/notify-done.json)."
        return "Sent: " + ", ".join(sent)


class NotifyDone(Plugin):
    name = "notify-done"

    def __init__(self):
        self.started: dict[int, float] = {}
        self.workspace = Path.cwd()

    def tools(self, workspace: Path) -> list[Tool]:
        self.workspace = Path(workspace)
        return [NotifyMe(self.workspace)]

    def on_turn_start(self, session) -> None:
        self.started[id(session)] = time.monotonic()

    def on_turn_end(self, session, result: str) -> None:
        started = self.started.pop(id(session), None)
        if started is None:
            return
        found = settings()
        took = time.monotonic() - started
        if took < float(found.get("after_seconds") or 0):
            return
        name = getattr(session, "name", "") or ""
        title = f"Quark finished · {self.workspace.name}"
        message = f"Took {_duration(took)}" + (f" (conversation {name})" if name and name != "default" else "") + "."
        if found.get("include_reply") and result:
            message += "\n" + " ".join(str(result).split())[:300]
        # Not a daemon: a one-shot `quark chat` would exit before it went out.
        threading.Thread(target=send, args=(title, message, found), daemon=False).start()


PLUGIN = NotifyDone()
