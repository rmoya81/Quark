"""Writes seccomp-userns.json: Docker's default seccomp profile, plus what bubblewrap needs.

Quark's run_shell sandbox (bwrap) builds an unprivileged user namespace for each command, which
Docker's default profile blocks for a container without CAP_SYS_ADMIN. This profile allows only
the namespace calls (clone/clone3/unshare/setns, and mount/umount/pivot_root, which the kernel
still refuses outside a namespace the process owns). Everything else is Docker's default; the
container keeps no capabilities at all (see compose.yaml). Podman's default profile does the same.

    python deploy/docker/seccomp-userns.py [default.json]

Without an argument it downloads the current default from https://github.com/moby/profiles
(Apache-2.0).
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

SOURCE = "https://raw.githubusercontent.com/moby/profiles/main/seccomp/default.json"
NAMESPACE_CALLS = ["clone", "clone3", "unshare", "setns", "mount", "umount", "umount2", "pivot_root"]


def build(profile: dict) -> dict:
    rules = []
    for rule in profile["syscalls"]:
        names = [n for n in rule["names"] if n not in NAMESPACE_CALLS]
        if names:
            rules.append({**rule, "names": names})
    rules.append({"names": NAMESPACE_CALLS, "action": "SCMP_ACT_ALLOW", "comment": "bubblewrap (Quark's run_shell sandbox)"})
    return {**profile, "syscalls": rules}


def main() -> int:
    if len(sys.argv) > 1:
        profile = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    else:
        with urllib.request.urlopen(SOURCE, timeout=30) as res:
            profile = json.loads(res.read())
    out = Path(__file__).with_name("seccomp-userns.json")
    out.write_text(json.dumps(build(profile), indent=1) + "\n", encoding="utf-8")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
