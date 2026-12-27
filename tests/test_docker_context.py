"""The Docker image (deploy/docker/Dockerfile) builds the wheel from what .dockerignore lets
into the build context: every file pyproject.toml puts in the wheel must get through.
0.16.0 shipped with desktop/ ignored while the wheel force-included a file from it, and
`docker compose ... up -d --build` failed ("Forced include not found")."""

import fnmatch
import re
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")  # Python 3.11+; the other versions run the same check

ROOT = Path(__file__).resolve().parent.parent


def _rules() -> list[tuple[bool, str]]:
    rules = []
    for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        keep = line.startswith("!")
        rules.append((keep, line.lstrip("!").strip("/")))
    return rules


def _ignored(path: str, rules) -> bool:
    """Docker's rule: the last pattern that matches the path or one of its parent folders wins."""
    parts = path.split("/")
    candidates = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    ignored = False
    for keep, pattern in rules:
        regex = fnmatch.translate(pattern).replace(".*", "[^/]*")
        regex = regex.replace("[^/]*[^/]*", ".*")  # "**" crosses folders
        if pattern.startswith("**/"):
            regex = r"(?:.*/)?" + fnmatch.translate(pattern[3:])
        if any(re.fullmatch(regex, c) for c in candidates):
            ignored = not keep
    return ignored


def test_the_matcher_follows_docker_s_rules():
    rules = [(False, "desktop"), (True, "desktop/src/i18n/server.json"), (False, "**/*.pyc")]
    assert _ignored("desktop/src/App.svelte", rules)
    assert not _ignored("desktop/src/i18n/server.json", rules)
    assert _ignored("quark/__pycache__/x.pyc", rules)
    assert not _ignored("quark/cli.py", rules)


def test_what_the_wheel_takes_reaches_the_docker_build():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    wheel = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]
    needed = [*wheel.get("packages", []), *wheel.get("force-include", {}), "pyproject.toml", "README.md"]
    rules = _rules()
    for path in needed:
        assert (ROOT / path).exists(), path
        assert not _ignored(path, rules), f"{path} is in the wheel but .dockerignore leaves it out"
