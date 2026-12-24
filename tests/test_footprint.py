"""Quark stays quick to start: heavy packages load when first used, not at import.

scripts/footprint.py measures time, memory and size (and CI checks them against a budget);
these are the parts that don't depend on the machine, so they run everywhere with the tests.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from pathlib import Path

from quark.lazy import lazy_import

ROOT = Path(__file__).resolve().parent.parent


def _loaded_after(statement: str, names: list[str]) -> list[str]:
    """Which of `names` are in sys.modules after running `statement` in a fresh interpreter."""
    code = f"import json, sys\n{statement}\nprint(json.dumps([n for n in {names!r} if n in sys.modules]))"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_command_line_loads_no_network_or_ui_package_at_start():
    # httpx alone was a third of the start; the web server and asyncio half as much again.
    heavy = ["httpx", "textual", "asyncio", "quark.webui", "quark.server", "urllib.request", "importlib.metadata"]
    assert _loaded_after("import quark.cli", heavy) == []


def test_the_terminal_ui_loads_neither_httpx_nor_the_web_server_before_its_first_message():
    assert _loaded_after("import quark.tui", ["httpx", "quark.webui", "quark.server", "urllib.request"]) == []


def test_building_the_parser_loads_none_of_the_optional_features():
    # `quark --help` and every other command read voice, schedule, relay and update for their
    # options: that mustn't cost their dependencies.
    assert _loaded_after("import quark.cli; quark.cli.build_parser()", ["httpx", "asyncio", "urllib.request"]) == []


def test_a_lazy_module_is_the_real_one_once_used():
    json_lazy = lazy_import("json")
    assert json_lazy.dumps({"a": 1}) == json.dumps({"a": 1})
    assert json_lazy.JSONDecodeError is json.JSONDecodeError
    assert "lazy module 'json'" in repr(json_lazy)


def test_a_lazy_module_imports_only_when_an_attribute_is_read():
    assert _loaded_after(
        "from quark.lazy import lazy_import\nmod = lazy_import('xml.dom.minidom')", ["xml.dom.minidom"]
    ) == []
    assert _loaded_after(
        "from quark.lazy import lazy_import\nmod = lazy_import('xml.dom.minidom')\nmod.parseString",
        ["xml.dom.minidom"],
    ) == ["xml.dom.minidom"]


def test_threads_reaching_a_lazy_module_at_once_all_get_it_whole():
    code = (
        "import threading\n"
        "from quark.lazy import lazy_import\n"
        "httpx = lazy_import('httpx')\n"
        "got, start = [], threading.Barrier(8)\n"
        "def use():\n"
        "    start.wait()\n"
        "    got.append(httpx.Client is not None and issubclass(httpx.ConnectError, httpx.HTTPError))\n"
        "threads = [threading.Thread(target=use) for _ in range(8)]\n"
        "[t.start() for t in threads]; [t.join() for t in threads]\n"
        "assert got == [True] * 8, got\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT, timeout=60)
    assert done.returncode == 0, done.stderr


def test_monkeypatching_a_lazy_module_reaches_the_code_that_uses_it(monkeypatch):
    from quark.tools import web

    monkeypatch.setattr(web.httpx, "get", lambda *a, **k: "patched")
    assert web.httpx.get("https://example.com") == "patched"


def test_the_web_core_variable_main_checks_is_the_one_quark_web_sets():
    from quark import cli, webui

    source = Path(cli.__file__).read_text(encoding="utf-8")
    assert f'"{webui.CHILD_ENV}" in os.environ' in source


def test_the_budget_covers_every_scenario_the_script_measures():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import footprint
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    budget = json.loads(footprint.BUDGET.read_text(encoding="utf-8"))
    assert set(budget["scenarios"]) == set(footprint.SCENARIOS) == set(footprint.FORBIDDEN)
    for limits in budget["scenarios"].values():
        assert {"ms", "rss_mb", "modules"} <= set(limits)
    assert {"kb", "python_lines"} <= set(budget["package"])


def test_the_budget_check_names_what_went_over():
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import footprint
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    budget = {"scenarios": {"chat": {"ms": 100, "rss_mb": 30, "modules": 300}}, "package": {"kb": 10, "python_lines": 5}}
    results = {
        "scenarios": {"chat": {"ms": 160, "rss_mb": 31.0, "modules": 301, "quark_modules": 50, "forbidden": ["textual"]}},
        "package": {"kb": 9, "python_lines": 6},
    }
    problems = footprint.check(results, budget, slack=1.5)
    assert any("imports textual" in p for p in problems)
    assert any("301 modules" in p for p in problems)
    assert any("160 ms" in p for p in problems)
    assert not any("MB" in p for p in problems)  # 31 MB is within 30 MB + 10%
    assert any("python_lines = 6" in p for p in problems)
    assert not any("kb" in p for p in problems)
