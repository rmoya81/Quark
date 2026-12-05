"""Write latest.json, the update manifest the desktop app's updater reads.

Usage: python updater_manifest.py DIR VERSION BASE_URL [NOTES_FILE] > latest.json

DIR holds the release's installers as desktop.yml names them (Quark-<version>-<slug>...) next to
the `.sig` files `tauri build` wrote for them. Each signed installer becomes one platform entry;
the plugin looks for `{os}-{arch}-{installer}` first, then `{os}-{arch}`, so an app installed
from the .deb updates with the .deb, and so on.
"""

import datetime
import json
import sys
from pathlib import Path

# (file name suffix after the version, platform keys it serves)
PLATFORMS = [
    ("windows-x64-setup.exe", ["windows-x86_64-nsis", "windows-x86_64"]),
    ("windows-x64.msi", ["windows-x86_64-msi"]),
    ("macos-arm64.app.tar.gz", ["darwin-aarch64-app", "darwin-aarch64"]),
    ("macos-x64.app.tar.gz", ["darwin-x86_64-app", "darwin-x86_64"]),
    ("linux-x86_64.AppImage", ["linux-x86_64-appimage", "linux-x86_64"]),
    ("linux-x86_64.deb", ["linux-x86_64-deb"]),
    ("linux-x86_64.rpm", ["linux-x86_64-rpm"]),
]


def main() -> int:
    folder, version, base_url = Path(sys.argv[1]), sys.argv[2], sys.argv[3].rstrip("/")
    notes = Path(sys.argv[4]).read_text(encoding="utf-8").strip() if len(sys.argv) > 4 else ""
    platforms = {}
    for suffix, keys in PLATFORMS:
        name = f"Quark-{version}-{suffix}"
        sig = folder / f"{name}.sig"
        if not (folder / name).is_file() or not sig.is_file():
            print(f"warning: no signed {name}, skipping {keys[0]}", file=sys.stderr)
            continue
        entry = {"signature": sig.read_text(encoding="utf-8").strip(), "url": f"{base_url}/{name}"}
        for key in keys:
            platforms[key] = entry
    if not platforms:
        print("error: no signed installers found", file=sys.stderr)
        return 1
    manifest = {
        "version": version,
        "notes": notes,
        "pub_date": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }
    json.dump(manifest, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
