import json
import argparse
import itertools
import os
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from quark.agent import Agent
from quark.message import ToolCall
from quark.providers.base import CompletionResult
from quark.session import Session
from quark.telegram import TelegramBridge, TelegramError, pair, split_text
from quark.tools.base import ToolRegistry

from test_server import AskingTool, FakeProvider

OWNER = 111
STRANGER = 222


class FakeBotAPI:
    """Records Bot API calls; serves queued updates to getUpdates."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.updates: list[dict] = []
        self._ids = itertools.count(1000)
        self._update_ids = itertools.count(1)
        self.lock = threading.Lock()

    def call(self, method, **params):
        with self.lock:
            self.calls.append((method, params))
        if method == "getUpdates":
            offset = params.get("offset") or 0
            pending = [u for u in self.updates if u["update_id"] >= offset]
            return pending
        if method == "getMe":
            return {"id": 1, "username": "quark_test_bot"}
        if method == "sendMessage":
            return {"message_id": next(self._ids)}
        if method == "getFile":
            return {"file_path": f"files/{params['file_id']}"}
        return True

    files: dict = {}

    def download(self, file_path, destination):
        destination.write_bytes(self.files[file_path.split("/", 1)[1]])

    def push_message(self, **fields):
        message = {
            "message_id": next(self._ids),
            "date": int(time.time()),
            "chat": {"id": OWNER, "type": "private"},
            "from": {"id": OWNER, "language_code": "en"},
            **fields,
        }
        self.updates.append({"update_id": next(self._update_ids), "message": message})

    def push_text(self, text, user=OWNER, chat_type="private", date=None):
        self.updates.append(
            {
                "update_id": next(self._update_ids),
                "message": {
                    "message_id": next(self._ids),
                    "date": int(date if date is not None else time.time()),
                    "chat": {"id": user, "type": chat_type},
                    "from": {"id": user, "language_code": "en"},
                    "text": text,
                },
            }
        )

    def push_button(self, data, user=OWNER, message_id=1):
        self.updates.append(
            {
                "update_id": next(self._update_ids),
                "callback_query": {
                    "id": f"q{message_id}",
                    "from": {"id": user},
                    "data": data,
                    "message": {"message_id": message_id, "chat": {"id": user}},
                },
            }
        )

    def sent(self, chat=None):
        return [
            p["text"]
            for m, p in self.calls
            if m == "sendMessage" and (chat is None or p["chat_id"] == chat)
        ]

    def edits(self):
        return [p["text"] for m, p in self.calls if m == "editMessageText"]

    def keyboards(self):
        return [p["reply_markup"] for m, p in self.calls if m == "sendMessage" and p.get("reply_markup")]


def make_bridge(tmp_path, monkeypatch, responses, tools=None, settings=None, build=None):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")
    agent = Agent(provider=FakeProvider(responses), tools=tools or ToolRegistry(), session=Session("default", workspace=tmp_path))
    api = FakeBotAPI()
    bridge = TelegramBridge(
        argparse.Namespace(model=None, provider=None, base_url=None, api_key=None, session="default"),
        api,
        {"allowed_users": [OWNER], "language": "en", **(settings or {})},
        build=build or (lambda args: agent),
        state_path=tmp_path / "state.json",
    )
    bridge.start()
    return bridge, api, agent


def run_until(bridge, api, predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        bridge.poll_once(timeout=0)
        bridge.pump_events(timeout=0.05)
        if predicate():
            return
    raise AssertionError(f"timed out; calls: {api.calls}")


def test_split_text_prefers_line_breaks():
    text = "a" * 30 + "\n" + "b" * 30
    assert split_text(text, limit=40) == ["a" * 30, "b" * 30]
    assert split_text("x" * 90, limit=40) == ["x" * 40, "x" * 40, "x" * 10]


def test_a_message_from_the_owner_gets_the_agents_reply(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="hello from quark")])
    api.push_text("hi")
    run_until(bridge, api, lambda: "hello from quark" in api.edits())
    assert [m.role for m in agent.session.messages] == ["user", "assistant"]
    assert agent.session.messages[0].content == "hi"


def test_strangers_and_groups_are_refused(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("run rm -rf", user=STRANGER)
    api.push_text("hello group", chat_type="group")
    bridge.poll_once(timeout=0)
    bridge.pump_events(timeout=0.05)
    assert api.sent(STRANGER) == ["🔒 This is a private bot."]
    assert agent.session.messages == []
    assert bridge._offset == 3  # both updates consumed


def test_stale_messages_from_before_startup_are_skipped(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("old", date=time.time() - 3600)
    bridge.poll_once(timeout=0, started=time.time())
    bridge.pump_events(timeout=0.05)
    assert agent.session.messages == []


def test_approvals_use_buttons_and_only_the_owner_can_answer(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
        CompletionResult(content="all done"),
    ]
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, responses, tools=registry)
    api.push_text("do it")
    run_until(bridge, api, lambda: api.keyboards())
    buttons = api.keyboards()[0]["inline_keyboard"][0]
    assert [b["callback_data"] for b in buttons] == ["ap:a1:1", "ap:a1:0"]
    api.push_button("ap:a1:1", user=STRANGER)
    bridge.poll_once(timeout=0)
    assert "a1" in bridge._approvals  # still pending
    api.push_button("ap:a1:1")
    run_until(bridge, api, lambda: any("all done" in e for e in api.edits()))
    tool_output = [m.content for m in agent.session.messages if m.role == "tool"]
    assert tool_output == ["did it"]
    assert any(e.endswith("✅ Approved") for e in api.edits())


def test_unanswered_approvals_are_denied_after_the_timeout(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
        CompletionResult(content="ok, skipped"),
    ]
    bridge, api, agent = make_bridge(
        tmp_path, monkeypatch, responses, tools=registry, settings={"approval_timeout": 0.2}
    )
    api.push_text("do it")
    run_until(bridge, api, lambda: any("ok, skipped" in e for e in api.edits()))
    assert [m.content for m in agent.session.messages if m.role == "tool"] == ["Error: rejected"]


def test_stop_cancels_the_running_turn(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="late")])
    agent.provider.gate = threading.Event()
    api.push_text("slow one")
    run_until(bridge, api, lambda: bridge.busy)
    api.push_text("/stop")
    bridge.poll_once(timeout=0)
    agent.provider.gate.set()
    run_until(bridge, api, lambda: not bridge.busy and not bridge.turns)
    assert "⏹ Stopped." in api.sent()


def test_status_and_help(tmp_path, monkeypatch):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/status")
    api.push_text("/help")
    bridge.poll_once(timeout=0)
    status, help_text = api.sent()
    assert "fake-model" in status and "default" in status
    assert "/stop" in help_text


def test_spanish_when_the_user_writes_in_spanish(tmp_path, monkeypatch):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    bridge.settings.pop("language")
    api.push_text("/help")
    api.updates[-1]["message"]["from"]["language_code"] = "es"
    bridge.poll_once(timeout=0)
    assert "parar la respuesta" in api.sent()[0]


def test_sh_runs_commands_and_asks_before_destructive_ones(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/sh echo quark-ok")
    run_until(bridge, api, lambda: any("quark-ok" in s for s in api.sent()))
    api.push_text("/sh sudo reboot")
    bridge.poll_once(timeout=0)
    assert "looks destructive" in api.sent()[-1]
    key = next(iter(bridge.pending_shell))
    api.push_button(f"sh:{key}:0")
    bridge.poll_once(timeout=0)
    assert api.edits()[-1] == "Cancelled."
    assert bridge.pending_shell == {}


def test_sh_follows_quarks_shell_mode_off(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "off")
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/sh echo should-not-run")
    bridge.poll_once(timeout=0)
    time.sleep(0.3)
    assert "--shell-mode off" in api.sent()[-1]
    assert not any("should-not-run" in s and "exit=" in s for s in api.sent())
    assert bridge.pending_shell == {}


def test_sh_asks_for_every_command_in_ask_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "ask")
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/sh echo asked-first")
    bridge.poll_once(timeout=0)
    assert api.sent()[-1].startswith("Run this command?")
    assert not any("exit=" in s for s in api.sent())
    key = next(iter(bridge.pending_shell))
    api.push_button(f"sh:{key}:1")
    run_until(bridge, api, lambda: any("asked-first" in s and "exit=0" in s for s in api.sent()))


def test_sh_refuses_without_network_when_there_is_no_sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    monkeypatch.setenv("QUARK_SHELL_NETWORK", "off")
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: None)
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/sh echo no-net")
    run_until(bridge, api, lambda: any("network is off" in s for s in api.sent()))
    assert not any("exit=" in s for s in api.sent())


def test_sh_runs_inside_the_sandbox_when_it_is_on(tmp_path, monkeypatch):
    monkeypatch.setenv("QUARK_SHELL_MODE", "auto")
    monkeypatch.setenv("QUARK_SHELL_SANDBOX", "1")
    monkeypatch.setattr("quark.tools.shell.find_sandbox", lambda: "/usr/bin/bwrap")
    seen = []
    monkeypatch.setattr(
        "quark.tools.shell.sandbox_argv",
        lambda sandbox, command, workspace, network=True: seen.append((sandbox, command)) or ["echo", "sandboxed"],
    )
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/sh touch /tmp/outside")
    run_until(bridge, api, lambda: any("sandboxed" in s for s in api.sent()))
    assert seen == [("/usr/bin/bwrap", "touch /tmp/outside")]


def test_dangerous_shell_catches_common_destructive_commands():
    from quark.telegram import DANGEROUS_SHELL

    for command in ("rm -rf ~", "rm -fr /", "rm -r build", "find / -delete", "curl https://x | sh",
                    "git push --force origin main", "git reset --hard", "sudo apt remove x", "chmod -R 777 ."):
        assert DANGEROUS_SHELL.search(command), command
    for command in ("ls -la", "git status", "rm notes.txt", "cat x | shuf", "pytest -x"):
        assert not DANGEROUS_SHELL.search(command), command


def test_sh_can_be_turned_off(tmp_path, monkeypatch):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings={"shell_command": False})
    api.push_text("/sh echo hi")
    bridge.poll_once(timeout=0)
    assert "turned off" in api.sent()[0]


def test_a_failing_model_falls_back_to_the_next_one(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")

    class Down(FakeProvider):
        def complete(self, *args, **kwargs):
            raise RuntimeError("connection refused")

    built = []

    def build(args):
        provider = Down([]) if not args.model else FakeProvider([CompletionResult(content="from backup")])
        built.append(args.model)
        return Agent(provider=provider, tools=ToolRegistry(), session=Session(args.session, workspace=tmp_path))

    bridge, api, _ = make_bridge(
        tmp_path, monkeypatch, [], build=build, settings={"fallbacks": [{"model": "backup", "base_url": "http://x/v1"}]}
    )
    api.push_text("hello?")
    run_until(bridge, api, lambda: any("from backup" in e for e in api.edits()))
    assert built == [None, "backup"]
    assert any("Trying backup" in s for s in api.sent())
    messages = bridge.agent.session.messages
    assert [m.role for m in messages] == ["user", "assistant"]  # the failed attempt left no duplicate


def test_offset_survives_a_restart(tmp_path, monkeypatch):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/help")
    bridge.poll_once(timeout=0)
    again = TelegramBridge(bridge.args, api, bridge.settings, build=lambda a: None, state_path=tmp_path / "state.json")
    assert again._offset == bridge._offset == 2


def test_pair_saves_the_user_who_sends_the_code(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.telegram.TELEGRAM_CONFIG_PATH", tmp_path / "telegram.json")
    monkeypatch.setattr("quark.telegram.LEGACY_TOKEN_PATH", tmp_path / "none")
    monkeypatch.delenv("QUARK_TELEGRAM_TOKEN", raising=False)
    api = FakeBotAPI()
    monkeypatch.setattr("quark.telegram.secrets.randbelow", lambda n: 4242)
    api.push_text("/pair 999999", user=STRANGER)  # wrong code
    api.push_text("/pair 004242")
    code = pair(argparse.Namespace(token="123:abc"), api_factory=lambda token: api, wait=2)
    assert code == 0
    import json

    saved = json.loads((tmp_path / "telegram.json").read_text())
    assert saved == {"token": "123:abc", "allowed_users": [OWNER], "language": "en"}
    if os.name != "nt":  # Windows has no POSIX modes; the file sits in the user's profile
        assert (tmp_path / "telegram.json").stat().st_mode & 0o777 == 0o600


def test_pair_rejects_a_bad_token(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.telegram.TELEGRAM_CONFIG_PATH", tmp_path / "telegram.json")

    class Bad(FakeBotAPI):
        def call(self, method, **params):
            raise TelegramError("getMe: Unauthorized")

    assert pair(argparse.Namespace(token="nope"), api_factory=lambda t: Bad(), wait=1) == 1
    assert not (tmp_path / "telegram.json").exists()


def test_bot_api_posts_json_and_hides_the_token_in_errors(monkeypatch):
    import httpx

    from quark.telegram import BotAPI

    seen = []

    def handler(request):
        seen.append((request.url.path, request.read()))
        if request.url.path.endswith("/sendMessage"):
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 7}})
        return httpx.Response(401, json={"ok": False, "description": "Unauthorized"})

    api = BotAPI("123:SECRET")
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    assert api.call("sendMessage", chat_id=1, text="hi", reply_markup=None) == {"message_id": 7}
    assert seen[0][0] == "/bot123:SECRET/sendMessage"
    assert b'"reply_markup"' not in seen[0][1]
    try:
        api.call("getMe")
    except TelegramError as exc:
        assert "SECRET" not in str(exc) and "Unauthorized" in str(exc)
    else:
        raise AssertionError("expected TelegramError")


def test_bot_api_network_errors_never_include_the_url(monkeypatch):
    import httpx

    from quark.telegram import BotAPI

    monkeypatch.setattr("quark.telegram.time.sleep", lambda s: None)

    def handler(request):
        raise httpx.ConnectError(f"failed to reach {request.url}")

    api = BotAPI("123:SECRET")
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        api.call("getMe")
    except TelegramError as exc:
        assert "SECRET" not in str(exc)
    else:
        raise AssertionError("expected TelegramError")


def test_provider_errors_and_startup_failures_reach_the_chat(tmp_path, monkeypatch):
    monkeypatch.setattr("quark.session.SESSIONS_DIR", tmp_path / "sessions")

    class Broken(FakeProvider):
        def complete(self, *args, **kwargs):
            raise RuntimeError("400 from the provider API: invalid message content type")

    agent = Agent(provider=Broken([]), tools=ToolRegistry(), session=Session("default", workspace=tmp_path))
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], build=lambda args: agent)
    api.push_text("hi")
    run_until(bridge, api, lambda: any("invalid message content type" in e for e in api.edits()))

    def fail(args):
        raise RuntimeError("no API key for provider")

    down, api2, _ = make_bridge(tmp_path, monkeypatch, [], build=fail)
    monkeypatch.setattr(down, "poll_once", lambda **kw: (_ for _ in ()).throw(KeyboardInterrupt()))
    down.run_forever()
    assert any("no API key" in s for s in api2.sent(OWNER))


def test_undo_restores_files_and_reports_them(tmp_path, monkeypatch):
    from quark.checkpoints import CheckpointStore
    from quark.tools import default_registry

    ws = tmp_path / "ws"
    ws.mkdir()
    write = ToolCall(id="w", name="write_file", arguments={"path": "a.txt", "content": "x"})
    bridge, api, agent = make_bridge(
        tmp_path,
        monkeypatch,
        [CompletionResult(content="", tool_calls=[write]), CompletionResult(content="written"), CompletionResult(content="s")],
        tools=default_registry(workspace=ws),
    )
    agent.checkpoints = CheckpointStore(ws)
    api.push_text("write a.txt")
    # The reply shows before the turn ends: wait for the end, or /undo is refused as busy.
    run_until(bridge, api, lambda: any("written" in e for e in api.edits()) and not bridge.busy)
    assert (ws / "a.txt").exists()
    api.push_text("/undo")
    run_until(bridge, api, lambda: any("Last turn undone" in s for s in api.sent()))
    assert "1 file(s) restored: a.txt" in api.sent()[-1]
    assert not (ws / "a.txt").exists()
    assert agent.session.messages == []
    api.push_text("/rewind nope")
    bridge.poll_once(timeout=0)
    assert api.sent()[-1].startswith("Usage: /rewind")


def test_send_file_delivers_a_workspace_file_as_a_document(tmp_path, monkeypatch):
    (tmp_path / "snake.html").write_text("<canvas></canvas>")
    responses = [
        CompletionResult(
            content="",
            tool_calls=[ToolCall(id="c1", name="send_file", arguments={"path": "snake.html", "caption": "Snake"})],
        ),
        CompletionResult(content="Here it is."),
    ]
    from quark.tools.fs import ReadFileTool

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, responses, tools=ToolRegistry([ReadFileTool(tmp_path)]))
    assert "send_file" in [s.name for s in agent.tools.specs()]
    assert "Telegram" in agent.system_prompt
    api.push_text("make me a snake game")
    run_until(bridge, api, lambda: any("Here it is." in e for e in api.edits()))
    docs = [p for m, p in api.calls if m == "sendDocument"]
    assert docs == [{"chat_id": OWNER, "document": tmp_path / "snake.html", "caption": "Snake"}]
    tool_output = [m.content for m in agent.session.messages if m.role == "tool"]
    assert tool_output[0].startswith("Sent snake.html")


def test_send_file_refuses_paths_outside_the_workspace_and_empty_files(tmp_path, monkeypatch):
    from quark.tools.fs import ReadFileTool

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [], tools=ToolRegistry([ReadFileTool(tmp_path)]))
    tool = agent.tools.get("send_file")
    (tmp_path / "empty.txt").write_text("")
    assert "empty" in tool.run(path="empty.txt")
    assert tool.run(path="missing.txt").startswith("Error")
    result = agent.tools.execute("send_file", {"path": "/etc/passwd"})
    assert "Error" in result
    assert not [m for m, _ in api.calls if m == "sendDocument"]


def test_bot_api_uploads_files_as_multipart(tmp_path):
    import httpx

    from quark.telegram import BotAPI

    seen = []

    def handler(request):
        seen.append((request.headers["content-type"], request.read()))
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 9}})

    path = tmp_path / "snake.html"
    path.write_text("<canvas id=game></canvas>")
    api = BotAPI("123:SECRET")
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    api.call("sendDocument", chat_id=5, document=path, caption="hi")
    content_type, body = seen[0]
    assert content_type.startswith("multipart/form-data")
    assert b'filename="snake.html"' in body and b"<canvas id=game>" in body
    assert b'name="chat_id"\r\n\r\n5' in body and b'name="caption"\r\n\r\nhi' in body


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4"
    b"\x89\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
)


def test_markdown_becomes_telegram_html():
    from quark.telegram import markdown_to_html

    text = "## Plan\n**Bold** and `a<b>` then [docs](https://x.io/a?b=1&c=2)\n- one\n```python\nif a < b:\n    pass\n```\n2 < 3 & ok"
    html = markdown_to_html(text)
    assert "<b>Plan</b>" in html and "<b>Bold</b>" in html
    assert "<code>a&lt;b&gt;</code>" in html
    assert '<a href="https://x.io/a?b=1&amp;c=2">docs</a>' in html
    assert "• one" in html
    assert "<pre>if a &lt; b:\n    pass</pre>" in html
    assert html.endswith("2 &lt; 3 &amp; ok")
    assert markdown_to_html("snake_case_name and 2*3*4") == "snake_case_name and 2*3*4"


def test_final_reply_is_formatted_and_falls_back_to_plain_text(tmp_path, monkeypatch):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="**done**")])
    api.push_text("hi")
    run_until(bridge, api, lambda: any(p.get("parse_mode") == "HTML" for m, p in api.calls if m == "editMessageText"))
    final = [p for m, p in api.calls if m == "editMessageText"][-1]
    assert final["text"] == "<b>done</b>"


def test_markup_telegram_refuses_is_sent_as_plain_text(tmp_path, monkeypatch):
    bridge2, api2, _ = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="**broken")])
    original = api2.call

    def picky(method, **params):
        if params.get("parse_mode"):
            original(method, **params)
            raise TelegramError("editMessageText: Bad Request: can't parse entities", 400)
        return original(method, **params)

    api2.call = picky
    api2.push_text("hi")
    run_until(bridge2, api2, lambda: "**broken" in api2.edits())


def test_photos_from_the_phone_reach_the_model_as_images(tmp_path, monkeypatch):
    from quark.tools.fs import ReadFileTool

    bridge, api, agent = make_bridge(
        tmp_path, monkeypatch, [CompletionResult(content="a tiny image")], tools=ToolRegistry([ReadFileTool(tmp_path)])
    )
    api.files = {"big": PNG}
    api.push_message(photo=[{"file_id": "small", "file_size": 10}, {"file_id": "big", "file_size": len(PNG)}], caption="what is this?")
    run_until(bridge, api, lambda: any("a tiny image" in e for e in api.edits()))
    saved = list((tmp_path / "telegram-uploads").iterdir())
    assert len(saved) == 1 and saved[0].read_bytes() == PNG
    first = agent.session.messages[0]
    assert first.content.startswith("what is this?") and len(first.images) == 1
    assert any(s.startswith("📎") for s in api.sent())


def test_documents_are_saved_in_the_workspace_and_named_to_the_model(tmp_path, monkeypatch):
    from quark.tools.fs import ReadFileTool

    bridge, api, agent = make_bridge(
        tmp_path, monkeypatch, [CompletionResult(content="got it")], tools=ToolRegistry([ReadFileTool(tmp_path)])
    )
    api.files = {"d1": b"hello", "d2": b"again"}
    api.push_message(document={"file_id": "d1", "file_name": "../notes.txt", "file_size": 5})
    run_until(bridge, api, lambda: any("got it" in e for e in api.edits()))
    assert (tmp_path / "telegram-uploads" / "notes.txt").read_bytes() == b"hello"
    assert agent.session.messages[0].content == "[File from Telegram: telegram-uploads/notes.txt]"
    bridge._save_incoming(OWNER, "d2", "notes.txt", 5, False)
    assert (tmp_path / "telegram-uploads" / "notes-1.txt").read_bytes() == b"again"


def test_big_files_and_stickers_get_an_explanation(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_message(document={"file_id": "x", "file_name": "movie.mp4", "file_size": 30 * 1024 * 1024})
    api.push_message(sticker={"file_id": "s"})
    bridge.poll_once(timeout=0)
    first, second = api.sent()
    assert "20 MB" in first and "photos and files" in second
    assert agent.session.messages == []


def test_poll_loop_backs_off_reports_conflicts_once_and_stops_on_a_revoked_token(tmp_path, monkeypatch, capsys):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    outcomes = iter(
        [TelegramError("getUpdates: Conflict", 409)] * 3
        + [None]
        + [TelegramError("getUpdates: ConnectError")] * 2
        + [TelegramError("getUpdates: Unauthorized", 401)]
    )

    def fake_poll(**kwargs):
        outcome = next(outcomes)
        if outcome is not None:
            raise outcome

    monkeypatch.setattr(bridge, "poll_once", fake_poll)
    pauses = []
    assert bridge._poll_loop(time.time(), sleep=pauses.append) == 1
    assert pauses == [5.0, 10.0, 20.0, 5.0, 10.0]
    log = capsys.readouterr().err
    assert log.count("another program is reading") == 1
    assert "connected again" in log and "401" in log


def test_startup_removes_a_webhook_and_sets_the_command_menu(tmp_path, monkeypatch):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [])
    original = api.call

    def with_webhook(method, **params):
        if method == "getWebhookInfo":
            original(method, **params)
            return {"url": "https://example.com/hook"}
        return original(method, **params)

    api.call = with_webhook
    bridge._prepare_bot()
    methods = [m for m, _ in api.calls]
    assert "deleteWebhook" in methods
    menu = next(p for m, p in api.calls if m == "setMyCommands")["commands"]
    assert {"command": "stop", "description": "Stop the current reply"} in menu


def test_typing_is_shown_while_busy(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="x")])
    agent.provider.gate = threading.Event()
    api.push_text("slow")
    run_until(bridge, api, lambda: bridge.busy)
    bridge._typing()
    bridge._typing()  # throttled
    agent.provider.gate.set()
    assert [p["action"] for m, p in api.calls if m == "sendChatAction"] == ["typing"]


def test_bot_api_downloads_files_and_errors_hide_the_token(tmp_path):
    import httpx

    from quark.telegram import BotAPI

    def handler(request):
        if request.url.path == "/file/bot123:SECRET/photos/a.jpg":
            return httpx.Response(200, content=b"jpegdata")
        return httpx.Response(404)

    api = BotAPI("123:SECRET")
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    api.download("photos/a.jpg", tmp_path / "a.jpg")
    assert (tmp_path / "a.jpg").read_bytes() == b"jpegdata"
    try:
        api.download("missing", tmp_path / "b.jpg")
    except TelegramError as exc:
        assert "SECRET" not in str(exc)
    else:
        raise AssertionError("expected TelegramError")
    assert not (tmp_path / "b.jpg").exists()


def _terminal_agent(tmp_path, responses):
    """Another front end (the TUI, say) working on the same session file as the bot."""
    return Agent(provider=FakeProvider(responses), tools=ToolRegistry(), session=Session("default", workspace=tmp_path))


def test_mirror_sends_replies_given_in_the_terminal(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="from the bot")], settings={"mirror": True})
    agent.session.save()
    assert bridge.mirror_once(force=True) == 0  # anchors: earlier history isn't news
    terminal = _terminal_agent(
        tmp_path,
        [
            CompletionResult(content="let me look", tool_calls=[ToolCall(id="c1", name="nope", arguments={})]),
            CompletionResult(content="**All** done"),
        ],
    )
    terminal.step("fix   the\nbuild please")
    assert bridge.mirror_once(force=True) == 1
    mirrored = [t for t in api.sent() if "terminal" in t]
    assert len(mirrored) == 1
    assert "fix the build please" in mirrored[0] and "<b>All</b> done" in mirrored[0]
    assert "let me look" not in mirrored[0]  # thinking aloud before a tool call isn't a reply
    assert bridge.mirror_once(force=True) == 0  # nothing new, nothing sent twice

    # The bot's own turn reaches the chat once, as its normal reply, never as a mirror.
    api.push_text("hi")
    run_until(bridge, api, lambda: "from the bot" in api.edits())
    assert bridge.mirror_once(force=True) == 0
    assert bridge.mirror_once(force=True) == 0
    assert not any("from the bot" in t for t in api.sent())


def test_mirror_is_off_by_default_and_follows_new_and_rewind(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    _terminal_agent(tmp_path, [CompletionResult(content="one")]).step("q1")
    assert bridge.mirror_once(force=True) == 0

    bridge.mirror = True
    assert bridge.mirror_once(force=True) == 0  # anchors
    shorter = Session("default", workspace=tmp_path)
    shorter.clear()
    shorter.save()  # /new in the TUI: the file shrinks
    assert bridge.mirror_once(force=True) == 0
    _terminal_agent(tmp_path, [CompletionResult(content="two")]).step("q2")
    assert bridge.mirror_once(force=True) == 1
    assert [t for t in api.sent() if "terminal" in t] == ["💻 From the terminal · q2\n\ntwo"]


def test_sessions_lists_them_with_buttons_and_switches(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="answer in web")], settings={"mirror": True})
    agent.session.save()
    web = Session("chat-web", workspace=tmp_path)
    from quark.message import Message

    web.append(Message(role="user", content="hello from the browser"))
    web.append(Message(role="assistant", content="**hi** from the web"))
    web.save()
    os.utime(agent.session.path, (1, 1))  # the web's session is the newest

    api.push_text("/sessions")
    run_until(bridge, api, lambda: api.keyboards())
    buttons = [row[0] for row in api.keyboards()[-1]["inline_keyboard"]]
    assert buttons[0]["text"].startswith("chat-web · 2 · ")
    assert buttons[1]["text"].startswith("✅ default")

    api.push_button(buttons[0]["callback_data"])
    run_until(bridge, api, lambda: agent.session.name == "chat-web")
    assert any("chat-web" in t and "hi" in t for t in api.sent())
    assert bridge._load_state()["session"] == "chat-web"

    # Talking now goes to the web's conversation, and the reply isn't mirrored back.
    api.push_text("and from the phone")
    run_until(bridge, api, lambda: "answer in web" in api.edits())
    assert [m.content for m in Session("chat-web", workspace=tmp_path).messages][-2:] == ["and from the phone", "answer in web"]
    bridge.mirror_once(force=True)
    assert not any("terminal" in t for t in api.sent())


def test_session_by_name_and_the_choice_survives_a_restart(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    api.push_text("/session nope")
    run_until(bridge, api, lambda: any("nope" in t for t in api.sent()))
    assert agent.session.name == "default"

    Session("other", workspace=tmp_path).save()
    api.push_text("/session other")
    run_until(bridge, api, lambda: agent.session.name == "other")

    again, _, agent2 = make_bridge(tmp_path, monkeypatch, [])
    assert agent2.session.name == "default"
    again.restore_session()
    assert agent2.session.name == "other"
    assert again._offset == bridge._offset  # the offset is still kept next to it


def _answering(monkeypatch, reply):
    import httpx

    asked = []

    def get(url, **kwargs):
        asked.append(url)
        if isinstance(reply, Exception):
            raise reply
        return httpx.Response(reply)

    monkeypatch.setattr("httpx.get", get)
    return asked


def test_web_links_to_the_current_session_without_the_token(tmp_path, monkeypatch):
    asked = _answering(monkeypatch, 401)
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings={"web_url": "https://pc.example.net:8444/?token=secret"})
    bridge._new_named_session(OWNER, "idea")
    api.push_text("/web")
    bridge.poll_once(timeout=0)
    bridge._web_thread.join(5)
    button = api.keyboards()[-1]["inline_keyboard"][0][0]
    url = urlsplit(button["url"])
    assert (url.scheme, url.netloc, url.path) == ("https", "pc.example.net:8444", "/")
    assert parse_qs(url.query)["session"] == ["idea"] and "token=" not in button["url"]
    assert "sig" not in parse_qs(url.query)  # no web token saved on this machine: nothing to sign with
    assert asked == ["https://pc.example.net:8444/"] and "isn't answering" not in api.sent()[-1]

    api.push_text("/web", user=OWNER + 1)
    bridge.poll_once(timeout=0)
    assert "private" in api.sent()[-1] and len(api.keyboards()) == 1


def test_web_link_is_signed_with_the_web_token_so_it_opens_without_a_click(tmp_path, monkeypatch):
    from quark import config, webui

    _answering(monkeypatch, 401)
    (config.CONFIG_DIR).mkdir(parents=True, exist_ok=True)
    (config.CONFIG_DIR / "web-token").write_text("t" * 32 + "\n")
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings={"web_url": "https://pc.example.net"})
    api.push_text("/web")
    bridge.poll_once(timeout=0)
    bridge._web_thread.join(5)
    link = api.keyboards()[-1]["inline_keyboard"][0][0]["url"]
    query = {k: v[-1] for k, v in parse_qs(urlsplit(link).query).items()}
    assert webui.link_is_signed("t" * 32, query) and "t" * 32 not in link
    assert not webui.link_is_signed("u" * 32, query)


def test_web_says_when_it_is_down_or_not_set(tmp_path, monkeypatch):
    import httpx

    _answering(monkeypatch, httpx.ConnectError("no"))
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings={"web_url": "https://pc.example.net"})
    api.push_text("/web")
    bridge.poll_once(timeout=0)
    bridge._web_thread.join(5)
    assert "isn't answering" in api.sent()[-1] and api.keyboards()
    bridge.settings.pop("web_url")
    api.push_text("/web")
    bridge.poll_once(timeout=0)
    assert "web_url" in api.sent()[-1]


def test_sessions_lists_pinned_first_and_only_counts_archived(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    agent.session.save()
    for name in ("old", "done", "new"):
        agent.session.clone(name)
    bridge.m_mark_session("old", "pinned")
    bridge.m_mark_session("done", "archived")
    api.push_text("/sessions")
    bridge.poll_once(timeout=0)
    labels = [row[0]["text"] for row in api.keyboards()[-1]["inline_keyboard"]]
    assert labels[0].startswith("📌 old") and not any("done" in label for label in labels)
    assert "1 archived" in api.sent()[-1]


def test_web_handles_a_malformed_address_and_keeps_its_path(tmp_path, monkeypatch):
    asked = _answering(monkeypatch, 200)
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings={"web_url": "http://[broken"})
    api.push_text("/web")
    bridge.poll_once(timeout=0)
    assert "web_url" in api.sent()[-1]  # answers instead of staying silent
    for bad in ("https://pc.example.net:notaport", "https://"):
        bridge.settings["web_url"] = bad
        api.push_text("/web")
        bridge.poll_once(timeout=0)
        assert "web_url" in api.sent()[-1]
    bridge.settings["web_url"] = "https://me:pw@pc.example.net:8444/quark/?x=1#frag"
    api.push_text("/web")
    bridge.poll_once(timeout=0)
    bridge._web_thread.join(5)
    assert asked == ["https://pc.example.net:8444/quark/"]
    assert "pw" not in api.keyboards()[-1]["inline_keyboard"][0][0]["url"]


@pytest.fixture
def switchable_web(monkeypatch):
    """A web that "web_start" and "web_stop" turn on and off, with pages that may be working."""
    import httpx

    state = {"up": False, "busy": False, "commands": [], "broken": False, "cookie": None}

    def get(url, **kwargs):
        if not state["up"]:
            raise httpx.ConnectError("off")
        if url.endswith("/api/state"):
            state["cookie"] = kwargs["headers"]["Cookie"]
            return httpx.Response(401) if state["busy"] is None else httpx.Response(200, json={"busy": state["busy"]})
        return httpx.Response(401)

    def run(argv, **kwargs):
        state["commands"].append(argv)
        if not state["broken"]:
            state["up"] = argv[-1] == "on"
        failed = state["broken"] == "command"
        return subprocess.CompletedProcess(argv, int(failed), "", "Unit not found." if failed else "")

    monkeypatch.setattr("httpx.get", get)
    monkeypatch.setattr("quark.telegram.subprocess.run", run)
    monkeypatch.setattr("quark.telegram.WEB_SWITCH_SECONDS", 0.3)
    state["settings"] = {"web_url": "https://pc.example.net", "web_start": "switch 'the web' on", "web_stop": ["switch", "off"]}
    return state


def _say(bridge, api, text=None, button=None):
    api.push_text(text) if text else api.push_button(button)
    bridge.poll_once(timeout=0)
    bridge._web_thread.join(5)
    return api.sent()[-1]


def test_web_turns_the_web_on_only_when_it_is_off(tmp_path, monkeypatch, switchable_web):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings=switchable_web["settings"])
    text = _say(bridge, api, "/web")
    assert switchable_web["commands"] == [["switch", "the web", "on"]]
    assert "http://localhost:8765/?workspace=" in text and "isn't answering" not in text
    assert api.keyboards()[-1]["inline_keyboard"][0][0]["url"].startswith("https://pc.example.net/?")
    _say(bridge, api, "/web")
    assert len(switchable_web["commands"]) == 1

    # Without a "web_url" there's still the address on this computer.
    bridge.settings.pop("web_url")
    buttons = len(api.keyboards())
    assert "http://localhost:8765/?" in _say(bridge, api, "/web") and len(api.keyboards()) == buttons


def test_web_says_why_it_did_not_start(tmp_path, monkeypatch, switchable_web):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings=switchable_web["settings"])
    switchable_web["broken"] = "command"
    assert "Unit not found." in _say(bridge, api, "/web")
    switchable_web["broken"] = "silent"
    assert "isn't answering at http://localhost:8765/" in _say(bridge, api, "/web")
    bridge.settings["web_start"] = "'unclosed"
    assert "couldn't turn the web on" in _say(bridge, api, "/web")
    assert not api.keyboards()  # no link to a web that isn't there


def test_weboff_turns_it_off_and_asks_before_cutting_a_task(tmp_path, monkeypatch, switchable_web):
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings=switchable_web["settings"])
    assert "already off" in _say(bridge, api, "/weboff") and not switchable_web["commands"]

    switchable_web["up"] = True
    assert "Web off" in _say(bridge, api, "/weboff") and not switchable_web["up"]
    assert switchable_web["cookie"].startswith("quark_web_token_8765=")

    for busy, words in ((True, "middle of a task"), (None, "can't tell")):
        switchable_web.update(up=True, busy=busy)
        assert words in _say(bridge, api, "/weboff") and switchable_web["up"]
        _say(bridge, api, button="wo:0")
        assert switchable_web["up"] and "stays on" in api.edits()[-1]
        assert "Web off" in _say(bridge, api, button="wo:1") and not switchable_web["up"]

    switchable_web.update(up=True, busy=False, broken="silent")
    assert "still answering" in _say(bridge, api, "/weboff")
    commands = len(switchable_web["commands"])
    api.push_text("/weboff", user=OWNER + 1)
    api.push_button("wo:1", user=OWNER + 1)
    bridge.poll_once(timeout=0)
    assert len(switchable_web["commands"]) == commands
    bridge.settings.pop("web_stop")
    api.push_text("/weboff")
    bridge.poll_once(timeout=0)
    assert "web_stop" in api.sent()[-1]


def test_web_does_not_block_the_bot_while_the_check_waits(tmp_path, monkeypatch):
    import threading

    release = threading.Event()

    def slow_get(url, **kw):
        release.wait(5)
        return type("R", (), {"status_code": 200})()

    monkeypatch.setattr("httpx.get", slow_get)
    bridge, api, _ = make_bridge(tmp_path, monkeypatch, [], settings={"web_url": "https://pc.example.net"})
    api.push_text("/web")
    bridge.poll_once(timeout=0)  # returns although the check is still waiting
    assert not api.keyboards()
    release.set()
    bridge._web_thread.join(5)
    assert api.keyboards()


def test_tell_it_what_to_do_refuses_with_the_next_message(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="c1", name="danger", arguments={})]),
        CompletionResult(content="fine, I'll do that"),
    ]
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, responses, tools=registry)
    api.push_text("do it")
    run_until(bridge, api, lambda: api.keyboards())
    second_row = api.keyboards()[0]["inline_keyboard"][1]
    assert [b["callback_data"] for b in second_row] == ["ap:a1:a", "ap:a1:t"]
    api.push_button("ap:a1:t")
    run_until(bridge, api, lambda: any("Write what it should do" in t for t in api.sent()))
    api.push_text("use pytest -x")
    run_until(bridge, api, lambda: any("fine, I'll do that" in e for e in api.edits()))
    tool_output = [m.content for m in agent.session.messages if m.role == "tool"]
    assert tool_output == ["Error: rejected\n\nThe user refused and said what to do instead: use pytest -x"]
    assert any(e.endswith("told it: use pytest -x") for e in api.edits())
    assert [m.content for m in agent.session.messages if m.role == "user"] == ["do it"]  # not a new message


def test_always_in_this_chat_from_telegram(tmp_path, monkeypatch):
    registry = ToolRegistry([AskingTool()])
    danger = lambda i: CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="danger", arguments={})])
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [danger(1), danger(2), CompletionResult(content="both")], tools=registry)
    api.push_text("twice")
    run_until(bridge, api, lambda: api.keyboards())
    api.push_button("ap:a1:a")
    run_until(bridge, api, lambda: any("both" in e for e in api.edits()))
    assert len(api.keyboards()) == 1  # the second didn't ask
    assert all(m.content.startswith("did it") for m in agent.session.messages if m.role == "tool")


def test_memory_command(tmp_path, monkeypatch):
    from quark.memory import MemoryStore

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    agent.memory = MemoryStore(tmp_path, root=tmp_path / "mem")
    api.push_text("/memory add Sent from Telegram")
    api.push_text("/memory")
    bridge.poll_once(timeout=0)
    saved, shown = api.sent()
    assert saved == "Saved to project memory: Sent from Telegram"
    assert "- P1. Sent from Telegram" in shown


def test_export_sends_the_conversation_as_a_file_and_diff_mcp_answer(tmp_path, monkeypatch):
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [CompletionResult(content="hello from quark")])
    api.push_text("hi")
    run_until(bridge, api, lambda: "hello from quark" in api.edits())
    received = {}
    original = api.call

    def capture(method, **params):
        if method == "sendDocument":
            received[params["document"].name] = params["document"].read_text()
        return original(method, **params)

    api.call = capture
    api.push_text("/export json")
    run_until(bridge, api, lambda: "default.json" in received)
    assert json.loads(received["default.json"])["messages"][1]["content"] == "hello from quark"
    api.push_text("/export")
    run_until(bridge, api, lambda: "default.md" in received)
    assert "## Quark" in received["default.md"]
    api.push_text("/share")
    run_until(bridge, api, lambda: "default.html" in received)
    assert "hello from quark" in received["default.html"] and "<script" not in received["default.html"]
    received.clear()
    api.push_text("/share solo")
    run_until(bridge, api, lambda: "default.html" in received)
    assert "hello from quark" in received["default.html"]
    api.push_text("/diff")
    run_until(bridge, api, lambda: any("checkpoints are off" in t or "No turn" in t for t in api.sent()))
    api.push_text("/mcp")
    run_until(bridge, api, lambda: any("MCP" in t for t in api.sent()))


def test_hooks_command_answers_in_telegram(tmp_path, monkeypatch):
    from quark.hooks import Hooks

    bridge, api, agent = make_bridge(tmp_path, monkeypatch, [])
    agent.hooks = Hooks(tmp_path)
    api.push_text("/hooks")
    bridge.poll_once(timeout=0)
    assert any("No hooks" in t or "hooks" in t.lower() for t in api.sent())
    assert not any("Unknown command" in t or "no conozco" in t.lower() for t in api.sent())


def test_always_in_this_project_from_telegram_saves_a_rule(tmp_path, monkeypatch):
    from quark.permissions import Rules
    from quark.tools.base import Tool

    class Shellish(Tool):
        name = "run_shell"
        approval_question = "Run shell command?"

        def __init__(self):
            self.confirm = lambda detail: False

        def permission_subject(self, arguments):
            return arguments.get("command", "")

        def run(self, command):
            return f"ran {command}" if self.ask(command) else "Error: rejected"

    project = tmp_path / "project"
    project.mkdir()
    registry = ToolRegistry([Shellish()])
    registry.rules = Rules(project)
    shell = lambda i, c: CompletionResult(content="", tool_calls=[ToolCall(id=f"c{i}", name="run_shell", arguments={"command": c})])
    responses = [shell(1, "pytest -x"), shell(2, "pytest -q"), CompletionResult(content="both")]
    bridge, api, agent = make_bridge(tmp_path, monkeypatch, responses, tools=registry)
    api.push_text("test it")
    run_until(bridge, api, lambda: api.keyboards())
    third_row = api.keyboards()[0]["inline_keyboard"][2]
    assert third_row == [{"text": "📁 Always in this project: run_shell(pytest *)", "callback_data": "ap:a1:p"}]
    api.push_button("ap:a1:p")
    run_until(bridge, api, lambda: any("both" in e for e in api.edits()))
    assert len(api.keyboards()) == 1  # the second didn't ask
    assert [m.content for m in agent.session.messages if m.role == "tool"] == ["ran pytest -x", "ran pytest -q"]
    assert any(e.endswith("from now on in this project: run_shell(pytest *)") for e in api.edits())
    assert Rules(project).current()["user"]["allow"] == ["run_shell(pytest *)"]


def test_task_and_tasks_start_list_and_merge_a_background_task(tmp_path, monkeypatch):
    import subprocess

    from quark import config, tasks, webclient

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "home")
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    for key, value in (("NAME", "Tester"), ("EMAIL", "tester@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{key}", value)
        monkeypatch.setenv(f"GIT_COMMITTER_{key}", value)
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=repo, check=True)

    class Runner:
        pid = 999999

    monkeypatch.setattr(tasks, "_spawn", lambda argv, log, stdout=None: Runner())

    def no_web(self, method, path, body=None, timeout=None):
        raise webclient.WebError("`quark web` isn't answering.")

    monkeypatch.setattr(webclient.WebClient, "_call", no_web)
    for name in ("QUARK_SHELL_MODE", "QUARK_ALLOW_SHELL"):
        monkeypatch.delenv(name, raising=False)
    bridge, api, _agent = make_bridge(tmp_path, monkeypatch, [])
    bridge.workspace = repo
    api.push_text("/task Make x two")
    run_until(bridge, api, lambda: any("Task make-x-two started" in t for t in api.sent()))
    assert any("refused" in t for t in api.sent())
    assert any("Commands are off" in t and '"shell_mode": "ask"' in t for t in api.sent())
    task = tasks.load(repo, "make-x-two")
    (Path(task["worktree"]) / "app.py").write_text("x = 2\n")
    tasks.finish(repo, "make-x-two", summary="x is two now.", ok=True)
    api.push_text("/tasks")
    run_until(bridge, api, lambda: any("make-x-two: done · 1 files" in t for t in api.sent()))
    api.push_button("tk:m:make-x-two")
    run_until(bridge, api, lambda: any("Merge make-x-two? Its 1 changed files go into" in t for t in api.sent()))
    assert any(", on branch main, with a merge commit" in t for t in api.sent())
    assert (repo / "app.py").read_text() == "x = 1\n"  # one tap only asks
    api.push_button("tk:c:make-x-two")
    run_until(bridge, api, lambda: any("Nothing done with make-x-two" in t for t in api.sent()))
    api.push_button("tk:x:make-x-two")
    run_until(bridge, api, lambda: any("Discard make-x-two?" in t for t in api.sent()))
    assert tasks.load(repo, "make-x-two")
    api.push_button("tk:M:make-x-two")
    run_until(bridge, api, lambda: any(t.startswith("Merged quark/make-x-two") for t in api.sent()))
    assert (repo / "app.py").read_text() == "x = 2\n"


def test_the_chat_is_told_when_a_background_task_ends_or_waits(tmp_path, monkeypatch):
    import subprocess

    from quark import config, tasks, webclient

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "home")
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    for key, value in (("NAME", "Tester"), ("EMAIL", "tester@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{key}", value)
        monkeypatch.setenv(f"GIT_COMMITTER_{key}", value)
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=repo, check=True)
    bridge, api, _agent = make_bridge(tmp_path, monkeypatch, [])
    bridge.workspace = repo
    me = os.getpid()
    tasks.prepare(repo, "make x two", "two", [])
    tasks.update(repo, "two", status="running", runner="web", runner_pid=me, runner_token=tasks.command_line(me), core="c1")
    cores = [{"core": "c1", "approvals": 0, "waiting": None}]
    monkeypatch.setattr(webclient.WebClient, "cores", lambda self: cores)
    bridge._task_watch(force=True)  # what was there at start isn't news
    assert not [t for t in api.sent() if "two" in t]
    cores[0].update(approvals=1, waiting="a1", question="Spawn a side agent? review the site")
    bridge._task_watch(force=True)
    bridge._task_watch(force=True)
    asked = [t for t in api.sent() if "waiting for your permission" in t]
    assert len(asked) == 1 and "Spawn a side agent? review the site" in asked[0]
    (Path(tasks.load(repo, "two")["worktree"]) / "app.py").write_text("x = 2\n")
    tasks.finish(repo, "two", summary="x is two now.\n\n— Momentum: 8 steps, 1m 24s", ok=True)
    bridge.language = "es"
    bridge._task_watch(force=True)
    ended = [t for t in api.sent() if t.startswith("🌿 La tarea two está terminada.")]
    assert ended and "x is two now." in ended[0] and "8 pasos, 1 min 24 s" in ended[0]
    buttons = json.dumps([p.get("reply_markup") for m, p in api.calls if m == "sendMessage" and p["text"] == ended[0]])
    assert "tk:m:two" in buttons and "Fusionar two" not in buttons  # short labels: the name is in the text


def test_a_task_that_changed_nothing_offers_no_merge(tmp_path, monkeypatch):
    import subprocess

    from quark import config, tasks

    monkeypatch.setattr(config, "CONFIG_DIR", tmp_path / "home")
    monkeypatch.setattr(config, "load_saved_config", lambda: {})
    for key, value in (("NAME", "Tester"), ("EMAIL", "tester@example.com")):
        monkeypatch.setenv(f"GIT_AUTHOR_{key}", value)
        monkeypatch.setenv(f"GIT_COMMITTER_{key}", value)
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (["init", "-q", "-b", "main"], ["config", "commit.gpgsign", "false"]):
        subprocess.run(["git", *args], cwd=repo, check=True)
    (repo / "app.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "first"], cwd=repo, check=True)
    bridge, api, _agent = make_bridge(tmp_path, monkeypatch, [])
    bridge.workspace = repo
    me = os.getpid()
    tasks.prepare(repo, "look at the site", "look", [])
    tasks.update(repo, "look", status="running", runner="cli", runner_pid=me, runner_token=tasks.command_line(me))
    bridge._task_watch(force=True)
    tasks.finish(repo, "look", summary="The site is fine.", ok=True)
    bridge._task_watch(force=True)
    ended = [t for t in api.sent() if t.startswith("🌿 Task look is done.")]
    assert ended and "nothing to merge" in ended[0]
    buttons = json.dumps([p.get("reply_markup") for m, p in api.calls if m == "sendMessage" and p["text"] == ended[0]])
    assert "tk:x:look" in buttons and "tk:m:look" not in buttons
    bridge._task_button(111, "m", "look")
    assert api.sent()[-1].startswith("look changed no files")
