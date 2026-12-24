"""A minimal language server over stdio, for tests.

Every line containing BAD gets an error, every line containing WARN a warning. Modes (first
argument): push (default), pull (textDocument/diagnostic), slow (reports progress and
publishes an empty, stale result first), crash (exits on initialize).
"""
import json
import re
import sys
import threading
import time

MODE = sys.argv[1] if len(sys.argv) > 1 else "push"
documents: dict[str, str] = {}
out_lock = threading.Lock()


def send(message):
    body = json.dumps(message).encode()
    with out_lock:
        sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        sys.stdout.buffer.flush()


def read():
    length = None
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        name, _, value = line.decode().partition(":")
        if name.lower() == "content-length":
            length = int(value)
    return json.loads(sys.stdin.buffer.read(length))


def diagnostics(text):
    found = []
    for number, line in enumerate(text.splitlines()):
        for word, severity in (("BAD", 1), ("WARN", 2), ("HINT", 4)):
            column = line.find(word)
            if column >= 0:
                found.append({
                    "range": {"start": {"line": number, "character": column}, "end": {"line": number, "character": column + len(word)}},
                    "severity": severity,
                    "message": f"found {word}",
                    "code": "X1",
                })
    return found


def publish(uri, version):
    if MODE == "slow":
        send({"jsonrpc": "2.0", "method": "$/progress", "params": {"token": "load", "value": {"kind": "begin", "title": "loading"}}})
        send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"uri": uri, "diagnostics": []}})
        time.sleep(1.0)
        send({"jsonrpc": "2.0", "method": "$/progress", "params": {"token": "load", "value": {"kind": "end"}}})
        time.sleep(0.15)  # the answer comes a moment after the work ends, as on a busy machine
    send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics", "params": {"uri": uri, "version": version, "diagnostics": diagnostics(documents[uri])}})


def word_at(uri, position):
    line = documents[uri].splitlines()[position["line"]]
    start = position["character"]
    match = re.match(r"\w+", line[start:])
    return match.group(0) if match else ""


def locations(uri, word, definitions_only):
    found = []
    for number, line in enumerate(documents[uri].splitlines()):
        for match in re.finditer(rf"\b{re.escape(word)}\b", line):
            if definitions_only and not line[: match.start()].rstrip().endswith("def"):
                continue
            found.append({"uri": uri, "range": {"start": {"line": number, "character": match.start()}, "end": {"line": number, "character": match.end()}}})
    return found


while True:
    message = read()
    if message is None:
        break
    method, message_id, params = message.get("method"), message.get("id"), message.get("params") or {}
    if method == "initialize":
        if MODE == "crash":
            sys.exit(3)
        capabilities = {"textDocumentSync": 1, "definitionProvider": True, "referencesProvider": True}
        if MODE == "pull":
            capabilities["diagnosticProvider"] = {"interFileDependencies": False, "workspaceDiagnostics": False}
        send({"jsonrpc": "2.0", "id": message_id, "result": {"capabilities": capabilities}})
    elif method == "initialized":
        # A server-to-client request, which the client must answer.
        send({"jsonrpc": "2.0", "id": "cfg-1", "method": "workspace/configuration", "params": {"items": [{"section": "fake"}]}})
    elif method in ("textDocument/didOpen", "textDocument/didChange"):
        document = params["textDocument"]
        uri = document["uri"]
        documents[uri] = document["text"] if method == "textDocument/didOpen" else params["contentChanges"][-1]["text"]
        if MODE != "pull":
            threading.Thread(target=publish, args=(uri, document.get("version")), daemon=True).start()
    elif method == "textDocument/diagnostic":
        uri = params["textDocument"]["uri"]
        send({"jsonrpc": "2.0", "id": message_id, "result": {"kind": "full", "items": diagnostics(documents[uri])}})
    elif method in ("textDocument/definition", "textDocument/references"):
        uri = params["textDocument"]["uri"]
        word = word_at(uri, params["position"])
        send({"jsonrpc": "2.0", "id": message_id, "result": locations(uri, word, method.endswith("definition"))})
    elif method == "shutdown":
        send({"jsonrpc": "2.0", "id": message_id, "result": None})
    elif method == "exit":
        break
    elif message_id is not None and method is not None:
        send({"jsonrpc": "2.0", "id": message_id, "error": {"code": -32601, "message": "unknown"}})
