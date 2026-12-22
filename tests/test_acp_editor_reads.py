"""quark acp reads through the editor (fs/read_text_file), so unsaved changes in an open
buffer are what the model sees and what its edits build on (front F, I-16)."""

import json
import threading

from test_acp import make, new_session

from quark.message import ToolCall
from quark.providers.base import CompletionResult
from quark.tools.base import ToolRegistry
from quark.tools.evidence import FileEvidence
from quark.tools.fs import UNSAVED_NOTE, EditFileTool, ReadFileTool, WriteFileTool


def _tools(workspace):
    evidence = FileEvidence()
    return ToolRegistry(
        [ReadFileTool(workspace, evidence), EditFileTool(workspace, evidence), WriteFileTool(workspace, evidence)],
        evidence=evidence,
    )


class Editor:
    """Answers the agent's fs/* requests from open buffers, like Zed: a write updates the
    buffer and saves it."""

    def __init__(self, server, wire, buffers):
        self.server, self.wire, self.buffers = server, wire, buffers
        self.reads: list[str] = []
        self.writes: list[tuple[str, str]] = []
        self.done = threading.Event()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        answered = set()
        while not self.done.is_set():
            with self.wire.cond:
                self.wire.cond.wait(0.05)
                pending = [
                    m for m in self.wire.messages
                    if str(m.get("method", "")).startswith("fs/") and m["id"] not in answered
                ]
            for request in pending:
                answered.add(request["id"])
                path = request["params"]["path"]
                if request["method"] == "fs/read_text_file":
                    self.reads.append(path)
                    if path in self.buffers:
                        content = self.buffers[path]
                    else:
                        with open(path, encoding="utf-8") as handle:
                            content = handle.read()
                    result = {"content": content}
                else:
                    content = request["params"]["content"]
                    self.writes.append((path, content))
                    self.buffers[path] = content
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(content)
                    result = {}
                self.server.handle_line(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}))


def _prompt(server, wire, session_id, request_id=2):
    server.handle_line(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "session/prompt",
                "params": {"sessionId": session_id, "prompt": [{"type": "text", "text": "go"}]},
            }
        )
    )
    return wire.reply(request_id)


def test_reads_and_edits_use_the_editors_unsaved_buffer(tmp_path, monkeypatch):
    calc = tmp_path / "calc.py"
    calc.write_text("x = 1\n", encoding="utf-8")
    path = str(tmp_path.resolve() / "calc.py")
    responses = [
        CompletionResult(content="", tool_calls=[ToolCall(id="r", name="read_file", arguments={"path": "calc.py"})]),
        CompletionResult(
            content="",
            tool_calls=[ToolCall(id="e", name="edit_file", arguments={"path": "calc.py", "old_text": "y = 2", "new_text": "y = 3"})],
        ),
        CompletionResult(content="done"),
    ]
    server, wire, provider, _ = make(
        tmp_path, monkeypatch, responses, tools=_tools, capabilities={"fs": {"readTextFile": True, "writeTextFile": True}}
    )
    session_id, _ = new_session(server, wire, tmp_path)
    editor = Editor(server, wire, {path: "x = 1\ny = 2\n"})  # typed in the editor, not saved
    try:
        assert _prompt(server, wire, session_id)["result"]["stopReason"] == "end_turn"
    finally:
        editor.done.set()
    session = server.sessions[session_id].agent.session
    outputs = {m.tool_call_id: m.content for m in session.messages if m.role == "tool"}
    # The model saw the buffer, and was told it isn't saved yet.
    assert outputs["r"] == f"x = 1\ny = 2\n[{UNSAVED_NOTE}]"
    # The edit was made on the buffer (the user's unsaved line kept), not on the disk text.
    assert outputs["e"] == "Edited calc.py"
    assert editor.writes == [(path, "x = 1\ny = 3\n")]
    assert calc.read_text(encoding="utf-8") == "x = 1\ny = 3\n"
    assert editor.reads.count(path) >= 2
    # The editor's review shows the change against the buffer it was made on.
    diff = [c for u in wire.updates("tool_call_update") for c in u.get("content") or [] if c.get("type") == "diff"]
    assert diff[0]["oldText"] == "x = 1\ny = 2\n" and diff[0]["newText"] == "x = 1\ny = 3\n"


def test_without_unsaved_changes_reads_stay_as_on_disk(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one\r\ntwo\r\n")
    tools = _tools(tmp_path)
    read, edit = tools.get("read_file"), tools.get("edit_file")
    asked: list = []
    read.client_read = edit.client_read = lambda target: asked.append(target) or "one\ntwo\n"
    assert read.run(path="a.txt") == "one\r\ntwo\r\n"
    assert edit.run(path="a.txt", old_text="two", new_text="three") == "Edited a.txt"
    assert (tmp_path / "a.txt").read_bytes().replace(b"\r\n", b"\n") == b"one\nthree\n"
    assert len(asked) == 2

    # An editor that can't answer (None or an exception) leaves the disk in charge.
    read.client_read = lambda target: None
    assert read.run(path="a.txt").replace("\r\n", "\n") == "one\nthree\n"
    read.client_read = lambda target: (_ for _ in ()).throw(RuntimeError("gone"))
    assert read.run(path="a.txt").replace("\r\n", "\n") == "one\nthree\n"


def test_an_edit_is_refused_when_the_buffer_changed_after_the_read(tmp_path):
    (tmp_path / "a.txt").write_text("a\n", encoding="utf-8")
    tools = _tools(tmp_path)
    buffer = {"text": "a\nb\n"}
    for name in ("read_file", "edit_file"):
        tools.get(name).client_read = lambda target: buffer["text"]
    tools.get("read_file").run(path="a.txt")
    buffer["text"] = "a\nb\nc\n"  # the user kept typing
    result = tools.get("edit_file").run(path="a.txt", old_text="b", new_text="B")
    assert result.startswith("Error") and "changed" in result
