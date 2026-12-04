"""Writes THIRD-PARTY-LICENSES.txt: the license of every package bundled into quark.exe.

    python scripts/third_party_licenses.py [OUTPUT]

The MIT/BSD licenses of Quark's dependencies require their copyright notices to
travel with binary copies too, and the standalone .exe bundles them (plus the
Python runtime itself). This collects, for quark-ai's runtime dependency tree as
installed in the current environment, each package's name, version, declared
license and the full text of the license files it ships, then Python's own
license (whose Windows LICENSE.txt also covers OpenSSL, libffi, etc.)."""

from __future__ import annotations

import importlib.metadata as metadata
import sys
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT_DIST = "quark-ai"
RULE = "=" * 78


def runtime_dependencies(root: str = ROOT_DIST) -> list[metadata.Distribution]:
    """quark-ai's installed runtime dependency tree (no extras), sorted by name."""
    found: dict[str, metadata.Distribution] = {}
    pending = [canonicalize_name(root)]
    while pending:
        name = pending.pop()
        if name in found:
            continue
        try:
            dist = metadata.distribution(name)
        except metadata.PackageNotFoundError:
            continue  # a dependency for another platform / Python version
        found[name] = dist
        for spec in dist.requires or []:
            req = Requirement(spec)
            if req.marker is not None and not req.marker.evaluate({"extra": ""}):
                continue
            pending.append(canonicalize_name(req.name))
    found.pop(canonicalize_name(root), None)
    return sorted(found.values(), key=lambda d: canonicalize_name(d.metadata["Name"]))


def declared_license(dist: metadata.Distribution) -> str:
    md = dist.metadata
    expression = md.get("License-Expression")
    if expression:
        return expression
    classifiers = [
        c.split("::")[-1].strip()
        for c in md.get_all("Classifier") or []
        if c.startswith("License ::")
    ]
    if classifiers:
        return ", ".join(classifiers)
    text = (md.get("License") or "").strip()
    return text.splitlines()[0] if text else "unknown"


def license_texts(dist: metadata.Distribution) -> list[tuple[str, str]]:
    texts = []
    for file in dist.files or []:
        parts = Path(str(file)).parts
        if not parts or not parts[0].endswith(".dist-info"):
            continue
        stem = Path(str(file)).name.upper()
        if not stem.startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE", "AUTHORS")):
            continue
        try:
            texts.append((str(file), dist.locate_file(file).read_text(encoding="utf-8")))
        except (OSError, UnicodeDecodeError):
            continue
    return texts


def python_license() -> str:
    for candidate in ("LICENSE.txt", "LICENSE"):
        path = Path(sys.base_prefix) / candidate
        if path.is_file():
            return path.read_text(encoding="utf-8", errors="replace")
    return "Python Software Foundation License Version 2: https://docs.python.org/3/license.html\n"


def render() -> str:
    out = [
        "Third-party software bundled in quark.exe",
        "",
        "Quark itself is MIT-licensed (see LICENSE). The standalone executable also",
        "contains the following packages and the Python runtime, each under its own",
        "license, reproduced below. It is built with PyInstaller, whose bootloader is",
        "GPL-2.0 with an exception that allows distributing the resulting executable",
        "under any license.",
        "",
    ]
    for dist in runtime_dependencies():
        name, version = dist.metadata["Name"], dist.version
        out += [RULE, f"{name} {version}  ({declared_license(dist)})", RULE, ""]
        texts = license_texts(dist)
        if not texts:
            out += ["(no license file shipped with this package)", ""]
        for path, text in texts:
            out += [f"--- {path}", "", text.rstrip(), ""]
    out += [RULE, f"Python {sys.version.split()[0]}  (PSF-2.0)", RULE, "", python_license().rstrip(), ""]
    return "\n".join(out)


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    target = Path(argv[0]) if argv else Path("THIRD-PARTY-LICENSES.txt")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(render(), encoding="utf-8", newline="\n")
    print(f"wrote {target}")


if __name__ == "__main__":
    main()
