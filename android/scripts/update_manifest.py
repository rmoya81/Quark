"""Writes quark-android.json, the file Quark for Android reads to learn there's a newer version
(android/app/src/main/java/io/github/rmoya81/quark/Update.kt).

    python android/scripts/update_manifest.py quark-android.apk --version 0.11.0 \
        --url https://github.com/rmoya81/Quark/releases/download/v0.11.0/quark-android.apk \
        --notes release-notes.md > quark-android.json

The signing certificate's SHA-256 is read from the APK with apksigner (build-tools), so the
manifest can't name a key other than the one that really signed it. The app still checks the
APK's signature against its own before installing: the manifest alone can't make it install
anything.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys


def version_code(version: str) -> int:
    parts = [int(re.match(r"\d*", p).group() or 0) for p in version.split(".")]
    major, minor, patch = (parts + [0, 0, 0])[:3]
    return major * 10000 + minor * 100 + patch


def apksigner() -> str:
    found = shutil.which("apksigner")
    if found:
        return found
    home = os.environ.get("ANDROID_HOME") or os.environ.get("ANDROID_SDK_ROOT") or ""
    tools = sorted(glob.glob(os.path.join(home, "build-tools", "*", "apksigner")))
    if not tools:
        sys.exit("apksigner not found: set ANDROID_HOME or put build-tools on PATH.")
    return tools[-1]


def signer_sha256(apk: str) -> str:
    out = subprocess.run([apksigner(), "verify", "--print-certs", apk], capture_output=True, text=True, check=True).stdout
    # apksigner prints "Signer #1 certificate SHA-256 digest: …" (older build-tools) or
    # "V2 Signer: certificate SHA-256 digest: …" (newer ones, one line per signing scheme).
    digests = set(re.findall(r"^(?:Signer #\d+|V\d+(?:\.\d+)? Signer):? certificate SHA-256 digest: ([0-9a-f]{64})$", out, re.M))
    if len(digests) != 1:
        sys.exit(f"Expected one signer in {apk}:\n{out}")
    return digests.pop()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("apk")
    parser.add_argument("--version", required=True)
    parser.add_argument("--url", required=True, help="Where the release serves the APK.")
    parser.add_argument("--notes", help="A Markdown file; its first 1,500 characters go in.")
    parser.add_argument("--min-sdk", type=int, default=28)
    args = parser.parse_args()

    with open(args.apk, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    notes = ""
    if args.notes and os.path.exists(args.notes):
        with open(args.notes, encoding="utf-8") as f:
            notes = f.read().strip()[:1500]
    manifest = {
        "version": args.version,
        "versionCode": version_code(args.version),
        "apk": args.url,
        "sha256": digest,
        "cert": signer_sha256(args.apk),
        "notes": notes,
        "minSdk": args.min_sdk,
    }
    json.dump(manifest, sys.stdout, indent=2)
    print()


if __name__ == "__main__":
    main()
