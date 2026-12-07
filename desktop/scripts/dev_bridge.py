"""Runs the web UI's core bridge without a token, so the desktop UI can be developed in a browser.

    python desktop/scripts/dev_bridge.py [quark global options]   # then: cd desktop && npm run dev
    open http://localhost:1420/?workspace=/path/to/project

It is `quark web` (quark/webui.py) minus the access token and the static files, with CORS open
so the Vite dev server's page (another port) can reach it: POST /api/start, /api/send and
/api/stop, GET /api/events (Server-Sent Events), each with ?client=<page id>. Never expose it.
QUARK_BRIDGE_PORT picks the port (default 8765); QUARK_CORE_COMMAND the command that runs Quark.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from quark.cli import build_parser  # noqa: E402
from quark.webui import WebServer  # noqa: E402

PORT = int(os.environ.get("QUARK_BRIDGE_PORT", "8765"))

if __name__ == "__main__":
    args = build_parser().parse_args([*sys.argv[1:], "web"])
    server = WebServer(("127.0.0.1", PORT), args, None, os.getcwd())
    print(f"Quark dev bridge on http://127.0.0.1:{PORT}", file=sys.stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.cores.stop_all()
