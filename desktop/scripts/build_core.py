"""Bundles Quark's Python core for the desktop app: desktop/core-dist/quark-core/.

    pip install -e . "pyinstaller>=6.10,<7"
    python desktop/scripts/build_core.py

A PyInstaller *folder* build (not --onefile): the app starts it for every window, and a
one-file build would unpack itself to a temporary folder on each start. The Tauri bundle
ships the folder as a resource (see src-tauri/tauri.conf.json) and runs
quark-core[.exe] --workspace <folder> serve. The terminal UI isn't needed, so Textual is
left out. THIRD-PARTY-LICENSES.txt is written next to it.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import PyInstaller.__main__

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "desktop"
sys.path.insert(0, str(ROOT / "scripts"))

import third_party_licenses  # noqa: E402


def main() -> None:
    dist = DESKTOP / "core-dist"
    build = DESKTOP / "build-core"
    target = dist / "quark-core"
    if target.exists():
        shutil.rmtree(target)
    build.mkdir(parents=True, exist_ok=True)
    entry = build / "quark_core.py"
    entry.write_text("import sys\nfrom quark.cli import main\n\nsys.exit(main())\n")
    PyInstaller.__main__.run(
        [
            str(entry),
            "--name=quark-core",
            "--onedir",
            "--console",
            "--noconfirm",
            "--clean",
            f"--distpath={dist}",
            f"--workpath={build / 'work'}",
            f"--specpath={build}",
            "--collect-submodules=quark",
            "--collect-data=quark",
            "--exclude-module=textual",
            "--exclude-module=tkinter",
            *sys.argv[1:],
        ]
    )
    third_party_licenses.main([str(target / "THIRD-PARTY-LICENSES.txt")])


if __name__ == "__main__":
    main()
