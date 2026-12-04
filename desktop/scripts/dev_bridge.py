"""Runs `quark serve` behind HTTP so the desktop UI can be developed in a plain browser.

    python desktop/scripts/dev_bridge.py          # then: cd desktop && npm run dev
    open http://localhost:1420/?workspace=/path/to/project

POST /start {"workspace": ...} spawns the core, GET /events streams its stdout lines as
Server-Sent Events, POST /send writes one line to its stdin, POST /stop ends it. This is the
same job the Rust shell does in the real app (src-tauri/src/core.rs). Standard library only.
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(os.environ.get("QUARK_BRIDGE_PORT", "8765"))
COMMAND = os.environ.get("QUARK_CORE_COMMAND")  # e.g. "/path/python -m quark"


class Core:
    def __init__(self):
        self.process: subprocess.Popen | None = None
        self.listeners: list[queue.Queue] = []
        self.lock = threading.Lock()

    def start(self, workspace: str) -> None:
        self.stop()
        command = COMMAND.split() if COMMAND else [sys.executable, "-m", "quark"]
        self.process = subprocess.Popen(
            [*command, "--workspace", workspace, "serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=sys.stderr,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        threading.Thread(target=self._pump, args=(self.process,), daemon=True).start()

    def _pump(self, process: subprocess.Popen) -> None:
        for line in process.stdout:
            self._broadcast("line", line.rstrip("\n"))
        process.wait()
        if process is self.process:
            self._broadcast("exit", json.dumps({"code": process.returncode}))

    def _broadcast(self, kind: str, data: str) -> None:
        with self.lock:
            for listener in self.listeners:
                listener.put((kind, data))

    def send(self, line: str) -> None:
        if self.process and self.process.poll() is None:
            self.process.stdin.write(line.rstrip("\n") + "\n")
            self.process.stdin.flush()

    def stop(self) -> None:
        process, self.process = self.process, None
        if process and process.poll() is None:
            process.terminate()


CORE = Core()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _body(self) -> str:
        return self.rfile.read(int(self.headers.get("Content-Length", 0))).decode("utf-8")

    def do_POST(self):
        body = self._body()
        if self.path == "/start":
            CORE.start(json.loads(body)["workspace"])
        elif self.path == "/send":
            CORE.send(body)
        elif self.path == "/stop":
            CORE.stop()
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(204)
        self._cors()
        self.end_headers()

    def do_GET(self):
        if self.path != "/events":
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        listener: queue.Queue = queue.Queue()
        with CORE.lock:
            CORE.listeners.append(listener)
        try:
            while True:
                kind, data = listener.get()
                self.wfile.write(f"event: {kind}\ndata: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with CORE.lock:
                CORE.listeners.remove(listener)


if __name__ == "__main__":
    print(f"Quark dev bridge on http://127.0.0.1:{PORT}", file=sys.stderr)
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
