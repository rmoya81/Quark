"""Point packaging/ (Homebrew formula and cask, winget manifests) at a published release.

    python scripts/update_packaging.py            # the version in pyproject.toml
    python scripts/update_packaging.py 0.11.1

Run it once the release is fully out: the PyPI sdist and the GitHub Release assets (the
desktop app's .dmg and setup.exe, and quark-windows-x64.exe) must all exist. It reads their
SHA-256 from PyPI and from the GitHub API (the "digest" of each asset), so nothing is
downloaded. It rewrites:

- homebrew/Formula/quark.rb: url and sha256 of the sdist (the resource blocks are left alone;
  it stops if pyproject.toml has a dependency the formula has no resource for)
- homebrew/Casks/quark-app.rb: version and the two .dmg hashes
- winget/manifests/r/rmoya81/Quark/<version>/ and .../Quark/Desktop/<version>/, removing the
  previous version's folders

Standard library only. Set GITHUB_TOKEN to avoid the API's anonymous rate limit.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import tomllib
import urllib.request
from pathlib import Path

REPO = "rmoya81/Quark"
ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"
FORMULA = PACKAGING / "homebrew" / "Formula" / "quark.rb"
CASK = PACKAGING / "homebrew" / "Casks" / "quark-app.rb"
WINGET = PACKAGING / "winget" / "manifests" / "r" / "rmoya81" / "Quark"
MANIFEST_VERSION = "1.28.0"  # what microsoft/winget-pkgs' own tools write (Tools/YamlCreate.ps1)

# Resources the formula leaves out on purpose (a Homebrew formula dependency instead).
EXCLUDED = {"certifi"}


def fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "quark-packaging"})
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        request.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def pypi_sdist(version: str) -> tuple[str, str]:
    data = fetch_json(f"https://pypi.org/pypi/quark-ai/{version}/json")
    for file in data["urls"]:
        if file["packagetype"] == "sdist":
            return file["url"], file["digests"]["sha256"]
    sys.exit(f"PyPI has no sdist for quark-ai {version} yet.")


def release_assets(version: str) -> tuple[dict[str, str], str]:
    data = fetch_json(f"https://api.github.com/repos/{REPO}/releases/tags/v{version}")
    digests = {}
    for asset in data["assets"]:
        digest = asset.get("digest") or ""
        if digest.startswith("sha256:"):
            digests[asset["name"]] = digest.removeprefix("sha256:")
    return digests, data["published_at"][:10]


def need(digests: dict[str, str], name: str) -> str:
    if name not in digests:
        sys.exit(f"The release has no {name} yet (is the desktop or Windows build still running?).")
    return digests[name]


def check_resources(formula: str) -> None:
    deps = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    names = {re.split(r"[<>=!~;\[ ]", dep, maxsplit=1)[0].lower().replace("_", "-") for dep in deps}
    resources = set(re.findall(r'^  resource "([^"]+)" do', formula, flags=re.M))
    missing = sorted(names - resources - EXCLUDED)
    if missing:
        sys.exit("The formula has no resource for " + ", ".join(missing) + ". Regenerate its resource blocks "
                 "first (packaging/README.md, Homebrew, New version).")


def update_formula(url: str, sha256: str) -> None:
    text = FORMULA.read_text(encoding="utf-8")
    check_resources(text)
    # Only the formula's own url/sha256 (two-space indent); resources are indented four.
    text = re.sub(r'^  url "[^"]+"$', f'  url "{url}"', text, count=1, flags=re.M)
    text = re.sub(r'^  sha256 "[0-9a-f]{64}"$', f'  sha256 "{sha256}"', text, count=1, flags=re.M)
    FORMULA.write_text(text, encoding="utf-8")


def update_cask(version: str, arm: str, intel: str) -> None:
    text = CASK.read_text(encoding="utf-8")
    text = re.sub(r'^  version "[^"]+"$', f'  version "{version}"', text, count=1, flags=re.M)
    text = re.sub(r'sha256 arm:   "[0-9a-f]{64}"', f'sha256 arm:   "{arm}"', text, count=1)
    text = re.sub(r'intel: "[0-9a-f]{64}"', f'intel: "{intel}"', text, count=1)
    CASK.write_text(text, encoding="utf-8")


def header(kind: str) -> str:
    return f"# yaml-language-server: $schema=https://aka.ms/winget-manifest.{kind}.{MANIFEST_VERSION}.schema.json\n\n"


def footer(kind: str) -> str:
    return f"ManifestType: {kind}\nManifestVersion: {MANIFEST_VERSION}\n"


def locale(identifier: str, version: str, name: str, short: str, description: str, tags: list[str],
           moniker: str | None) -> str:
    lines = [
        f"PackageIdentifier: {identifier}",
        f"PackageVersion: {version}",
        "PackageLocale: en-US",
        "Publisher: rmoya81",
        "PublisherUrl: https://github.com/rmoya81",
        f"PublisherSupportUrl: https://github.com/{REPO}/issues",
        "PrivacyUrl: https://rmoya81.github.io/Quark/privacy/",
        "Author: Rubén Moya Morata",
        f"PackageName: {name}",
        f"PackageUrl: https://github.com/{REPO}",
        "License: MIT",
        f"LicenseUrl: https://github.com/{REPO}/blob/main/LICENSE",
        "Copyright: Copyright (c) rmoya81",
        f"ShortDescription: {short}",
        "Description: |-",
        *("  " + line for line in description.strip().splitlines()),
    ]
    if moniker:
        lines.append(f"Moniker: {moniker}")
    lines += ["Tags:", *(f"- {tag}" for tag in tags)]
    lines += [
        f"ReleaseNotesUrl: https://github.com/{REPO}/releases/tag/v{version}",
        "Documentations:",
        "- DocumentLabel: Documentation",
        "  DocumentUrl: https://rmoya81.github.io/Quark/",
    ]
    return header("defaultLocale") + "\n".join(lines) + "\n" + footer("defaultLocale")


def version_manifest(identifier: str, version: str) -> str:
    return (header("version") + f"PackageIdentifier: {identifier}\nPackageVersion: {version}\n"
            "DefaultLocale: en-US\n" + footer("version"))


def write_winget(version: str, date: str, exe_sha: str, setup_sha: str) -> list[Path]:
    base = f"https://github.com/{REPO}/releases/download/v{version}"
    cli = WINGET / version
    desktop = WINGET / "Desktop" / version
    # Earlier versions go: winget-pkgs keeps its own history, this folder only the current one.
    for old in [p for p in WINGET.iterdir() if p.is_dir() and p.name not in ("Desktop", version)]:
        shutil.rmtree(old)
    for old in [p for p in (WINGET / "Desktop").iterdir() if p.is_dir() and p.name != version]:
        shutil.rmtree(old)
    cli.mkdir(parents=True, exist_ok=True)
    desktop.mkdir(parents=True, exist_ok=True)

    files = {
        cli / "rmoya81.Quark.yaml": version_manifest("rmoya81.Quark", version),
        cli / "rmoya81.Quark.installer.yaml": header("installer") + f"""PackageIdentifier: rmoya81.Quark
PackageVersion: {version}
InstallerType: portable
# winget links quark-windows-x64.exe under the first command's name.
Commands:
- quark
ReleaseDate: {date}
Installers:
- Architecture: x64
  InstallerUrl: {base}/quark-windows-x64.exe
  InstallerSha256: {exe_sha.upper()}
""" + footer("installer"),
        cli / "rmoya81.Quark.locale.en-US.yaml": locale(
            "rmoya81.Quark", version, "Quark", "Lightweight AI coding agent for the terminal.",
            """
Quark is a small, fast AI coding agent for the terminal. It works with Anthropic, OpenAI,
Gemini, OpenRouter, Bedrock, Vertex and local models through Ollama or any OpenAI-compatible
server. It edits files, runs commands with approval, delegates to subagents and supports
MCP servers, skills, hooks and plugins. `quark web` serves the same agent to a browser or phone.
""", ["ai", "agent", "coding-assistant", "cli", "llm", "ollama", "mcp"], "quark"),
        desktop / "rmoya81.Quark.Desktop.yaml": version_manifest("rmoya81.Quark.Desktop", version),
        desktop / "rmoya81.Quark.Desktop.installer.yaml": header("installer") + f"""PackageIdentifier: rmoya81.Quark.Desktop
PackageVersion: {version}
InstallerType: nullsoft
Scope: user
InstallModes:
- interactive
- silent
UpgradeBehavior: install
ReleaseDate: {date}
AppsAndFeaturesEntries:
- DisplayName: Quark
  Publisher: rmoya81
  ProductCode: Quark
Installers:
- Architecture: x64
  InstallerUrl: {base}/Quark-{version}-windows-x64-setup.exe
  InstallerSha256: {setup_sha.upper()}
""" + footer("installer"),
        desktop / "rmoya81.Quark.Desktop.locale.en-US.yaml": locale(
            "rmoya81.Quark.Desktop", version, "Quark Desktop", "Desktop app for the Quark AI coding agent.",
            """
Native desktop app (Tauri) for Quark, a lightweight AI coding agent. It bundles the Quark core,
so no Python install is needed. Works with cloud providers and local models through Ollama.
""", ["ai", "agent", "coding-assistant", "llm", "ollama"], None),
    }
    for path, text in files.items():
        path.write_text(text, encoding="utf-8", newline="\n")
    return list(files)


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = sys.argv[1] if len(sys.argv) > 1 else project["version"]
    url, sdist_sha = pypi_sdist(version)
    digests, date = release_assets(version)
    exe_sha = need(digests, "quark-windows-x64.exe")
    setup_sha = need(digests, f"Quark-{version}-windows-x64-setup.exe")
    arm_sha = need(digests, f"Quark-{version}-macos-arm64.dmg")
    intel_sha = need(digests, f"Quark-{version}-macos-x64.dmg")

    update_formula(url, sdist_sha)
    update_cask(version, arm_sha, intel_sha)
    written = write_winget(version, date, exe_sha, setup_sha)
    print(f"packaging/ now points at {version} (released {date}):")
    for path in [FORMULA, CASK, *written]:
        print("  " + str(path.relative_to(ROOT)))


if __name__ == "__main__":
    main()
