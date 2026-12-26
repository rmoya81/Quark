"""Builds a standalone `quark` executable with PyInstaller (dist/quark.exe on Windows).

    pip install -e . pyinstaller
    python scripts/build_exe.py

One file that needs no Python installed. Textual loads its widgets and Rich its
Unicode tables lazily, which PyInstaller's import analysis can't see, so both
packages are collected whole. Also writes dist/THIRD-PARTY-LICENSES.txt, the
licenses of everything bundled, which is published next to the .exe."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import PyInstaller.__main__

import third_party_licenses

ROOT = Path(__file__).resolve().parent.parent


def main() -> None:
    build = ROOT / "build" / "exe"
    build.mkdir(parents=True, exist_ok=True)
    entry = build / "quark_entry.py"
    entry.write_text("import sys\nfrom quark.cli import main\n\nsys.exit(main())\n")
    PyInstaller.__main__.run(
        [
            str(entry),
            "--name=quark",
            "--onefile",
            "--console",
            "--noconfirm",
            "--clean",
            f"--distpath={ROOT / 'dist'}",
            f"--workpath={build / 'work'}",
            f"--specpath={build}",
            "--collect-submodules=quark",
            "--collect-data=quark",  # quark/web_ui/ for `quark web`, quark/locale/ for the terminal
            # The core's texts in Spanish and Catalan (quark/i18n.py), shared with the web page.
            f"--add-data={ROOT / 'desktop' / 'src' / 'i18n' / 'server.json'}{os.pathsep}quark/locale",
            "--collect-all=textual",
            "--collect-submodules=rich",
            "--exclude-module=tkinter",
            *sys.argv[1:],
        ]
    )
    third_party_licenses.main([str(ROOT / "dist" / "THIRD-PARTY-LICENSES.txt")])


if __name__ == "__main__":
    main()
