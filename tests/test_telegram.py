import argparse
import itertools
import os
import threading
import time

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
        return True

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
    run_until(bridge, api, lambda: any("written" in e for e in api.edits()))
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
