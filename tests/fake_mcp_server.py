"""A minimal MCP server over stdio, for tests."""
import json
import sys

# A 2x2 red PNG.
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAIAAAD91JpzAAAAEElEQVR4nGP4z8AARAwQCgAf7gP9i18U1AAAAABJRU5ErkJggg=="

TOOLS = [
    {"name": "echo", "description": "Echo text.", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "fail", "description": "Always fails.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "picture", "description": "Returns an image.", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "speak", "description": "Returns a sound.", "inputSchema": {"type": "object", "properties": {}}},
]


def reply(message_id, result):
    print(json.dumps({"jsonrpc": "2.0", "id": message_id, "result": result}), flush=True)


for line in sys.stdin:
    message = json.loads(line)
    method, message_id = message.get("method"), message.get("id")
    if method == "initialize":
        # A server-initiated ping first, which the client must answer.
        print(json.dumps({"jsonrpc": "2.0", "id": "srv-1", "method": "ping"}), flush=True)
        reply(message_id, {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "instructions": "Use echo for testing."})
    elif method == "tools/list":
        reply(message_id, {"tools": TOOLS})
    elif method == "tools/call":
        name, args = message["params"]["name"], message["params"]["arguments"]
        if name == "echo":
            reply(message_id, {"content": [{"type": "text", "text": "echo: " + args.get("text", "")}]})
        elif name == "fail":
            reply(message_id, {"content": [{"type": "text", "text": "it broke"}], "isError": True})
        elif name == "speak":
            reply(message_id, {"content": [{"type": "text", "text": "a greeting"}, {"type": "audio", "data": "UklGRiQAAABXQVZF", "mimeType": "audio/wav"}]})
        else:
            reply(message_id, {"content": [{"type": "text", "text": "a red square"}, {"type": "image", "data": PNG, "mimeType": "image/png"}]})
