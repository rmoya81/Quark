#!/bin/sh
# Starts `quark web` in the Docker image (deploy/docker/Dockerfile). Settings come from the
# environment (deploy/.env); anything already in ~/.quark/config.json, such as a provider
# picked in the browser, is kept.
#
#   quark-server               quark web on 127.0.0.1:$QUARK_PORT (default 8765)
#   quark-server pair          a pairing link and its QR, from the running quark web
#   quark-server <args...>     any other quark command, e.g. `relay serve`
set -eu
umask 077  # ~/.quark holds tokens and keys

case "${1:-}" in
  pair) exec quark web --pair --port "${QUARK_PORT:-8765}" ;;
  "") ;;
  *) exec quark "$@" ;;
esac

# run_shell's sandbox: bubblewrap, if this container may make user namespaces (the seccomp
# profile in compose.yaml allows it). Without it the container is the only boundary.
if [ "${QUARK_SHELL_SANDBOX:-}" = "0" ]; then
  echo "Sandbox: off (QUARK_SHELL_SANDBOX=0). Commands can read ~/.quark (keys, tokens)." >&2
elif bwrap --ro-bind / / --dev /dev --proc /proc --unshare-pid --die-with-parent true 2>/dev/null; then
  export QUARK_SHELL_SANDBOX=1
  echo "Sandbox: on (bubblewrap). Commands write only in their project and can't read ~/.quark." >&2
else
  echo "WARNING: bubblewrap can't run here, so run_shell commands are NOT sandboxed: they can" >&2
  echo "read ~/.quark (keys, tokens). Start the container with the seccomp profile of" >&2
  echo "deploy/compose.yaml; on Ubuntu 24.04 hosts also see docs/server.md (AppArmor)." >&2
fi

# First start: safe defaults, written once (the browser's Settings can change them later).
python - <<'PY'
import os
from urllib.parse import urlsplit
from quark import config

saved = config.load_saved_config()
changed = False
if "shell_mode" not in saved and "allow_shell" not in saved:
    saved["shell_mode"] = "ask"  # commands need your OK (off by default elsewhere: no shell at all)
    changed = True
url = os.environ.get("QUARK_WEB_URL", "").strip()
if url:  # the address the phone uses (Tailscale), for the pairing QR
    host = urlsplit(url).hostname
    hosts = list(saved.get("web_allow_hosts") or [])
    if host and host not in hosts:
        hosts.append(host)
    if saved.get("web_url") != url or saved.get("web_allow_hosts") != hosts:
        saved["web_url"], saved["web_allow_hosts"] = url, hosts
        changed = True
if changed:
    config.save_config(saved)
PY

set -- web --host 127.0.0.1 --port "${QUARK_PORT:-8765}"
if [ -n "${QUARK_RELAY:-}" ]; then
  set -- "$@" --relay "$QUARK_RELAY"
fi
if [ -n "${QUARK_MODEL:-}" ]; then
  set -- --model "$QUARK_MODEL" "$@"
fi
exec quark --workspace "${QUARK_WORKSPACE:-/workspace}" "$@"
