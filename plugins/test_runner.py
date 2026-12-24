"""Test runner: run the project's tests and get back only what failed.

Gives the model a `run_tests` tool that finds how this project runs its tests (pytest, npm/pnpm/yarn,
cargo, go, Gradle, Maven, make), runs them like `run_shell` does (same approval, same sandbox, same
timeout), and returns a short summary: how many passed and failed, and each failure with its own
error, instead of hundreds of lines of output. A small local model keeps its context for the fix.

In quark web and the desktop app it adds a "Tests" panel with the last run, a button to run them
again, and "Ask Quark to fix" on each failure.

    quark plugin install test-runner
    quark --plugins-mode auto web          # or "plugins_mode": "auto" in ~/.quark/config.json

Running tests runs the project's code, so the tool is treated as a shell command: it's there only
when run_shell is, asks the same question (not with --shell-mode auto), and runs in the same sandbox
with the same network settings. Pressing "Run tests" in the panel is your own approval.
To pick the command yourself, write it in .agents/test-command (one line).
"""

from __future__ import annotations

import json
import re
import shutil
import threading
import time
from pathlib import Path

from quark import config
from quark.plugins import Panel, Plugin
from quark.tools.approval import approve_all, stdin_approver
from quark.tools.base import Tool
from quark.tools.shell import SHELL_QUESTION, RunShellTool

DEFAULT_TIMEOUT = 600
MAX_FAILURES = 15
MAX_DETAIL = 1200
MAX_SUMMARY = 6000
EXIT = re.compile(r"\n?\[exit code (-?\d+)\]\s*$")


def _venv_python(root: Path) -> str:
    for candidate in (".venv/bin/python", "venv/bin/python", ".venv/Scripts/python.exe", "venv/Scripts/python.exe"):
        if (root / candidate).is_file():
            return candidate
    return "python3" if shutil.which("python3") else "python"


def detect_command(root: Path) -> tuple[str, str] | None:
    """(command, kind) for this project, or None when it doesn't look like it has tests."""
    custom = root / ".agents" / "test-command"
    if custom.is_file():
        line = custom.read_text(encoding="utf-8").strip().splitlines()
        if line and line[0].strip():
            command = line[0].strip()
            return command, "pytest" if "pytest" in command else "generic"
    pyproject = root / "pyproject.toml"
    py_markers = ("pytest.ini", "conftest.py", "tox.ini", "setup.cfg")
    if any((root / m).is_file() for m in py_markers) or (
        pyproject.is_file() and "pytest" in pyproject.read_text(encoding="utf-8", errors="replace")
    ) or ((root / "tests").is_dir() and any((root / "tests").glob("test_*.py"))):
        return f"{_venv_python(root)} -m pytest -q --tb=short -rfE --no-header -p no:cacheprovider", "pytest"
    package = root / "package.json"
    if package.is_file():
        try:
            scripts = json.loads(package.read_text(encoding="utf-8")).get("scripts") or {}
        except (ValueError, OSError):
            scripts = {}
        if "test" in scripts and "no test specified" not in str(scripts["test"]):
            if (root / "pnpm-lock.yaml").is_file():
                return "pnpm test", "node"
            if (root / "yarn.lock").is_file():
                return "yarn test", "node"
            if (root / "bun.lockb").is_file() or (root / "bun.lock").is_file():
                return "bun run test", "node"
            return "npm test --silent", "node"
    if (root / "Cargo.toml").is_file():
        return "cargo test --quiet", "cargo"
    if (root / "go.mod").is_file():
        return "go test ./...", "go"
    if (root / "gradlew").is_file():
        return "./gradlew test --console=plain -q", "generic"
    if (root / "pom.xml").is_file():
        return "mvn -q test", "generic"
    makefile = root / "Makefile"
    if makefile.is_file() and re.search(r"^test\s*:", makefile.read_text(encoding="utf-8", errors="replace"), re.M):
        return "make test", "generic"
    return None


def _cut(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 20].rstrip() + "\n[… cut]"


def summarize_pytest(output: str) -> dict:
    failures: list[dict] = []
    sections = re.split(r"^_{3,} (.+?) _{3,}$", output, flags=re.M)
    # sections = [before, name1, body1, name2, body2, ...]
    for name, body in zip(sections[1::2], sections[2::2]):
        body = re.split(r"^(?:={3,}|-{3,} Captured)", body, maxsplit=1, flags=re.M)[0]
        errors = [line for line in body.splitlines() if line.startswith("E ")]
        where = re.findall(r"^(\S+\.py):(\d+): ", body, flags=re.M)
        own = [w for w in where if not Path(w[0]).is_absolute()]  # the project's, not the library's
        where = own or where
        detail = "\n".join(errors) or body.strip()[-MAX_DETAIL:]
        failures.append({
            "name": name.strip(),
            "where": f"{where[-1][0]}:{where[-1][1]}" if where else "",
            "detail": _cut(detail, MAX_DETAIL),
        })
    if not failures:  # collection errors, or -rfE lines only
        for line in output.splitlines():
            m = re.match(r"^(FAILED|ERROR) (\S+)(?: - (.*))?", line)
            if m:
                failures.append({"name": m.group(2), "where": "", "detail": _cut(m.group(3) or m.group(1), MAX_DETAIL)})
    counts = {}
    # The summary line ("1 failed, 2 passed in 0.4s"), the last one: warnings a plugin of pytest
    # writes on stderr can come after it.
    summary = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed)\b.* in [\d.]+s")
    tail = [line for line in output.splitlines() if line.strip()]
    final = next((line for line in reversed(tail) if summary.search(line)), tail[-1] if tail else "")
    for number, word in re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed)", final):
        counts["error" if word.startswith("error") else word] = int(number)
    return {"failures": failures, "counts": counts, "final": final.strip("= ")}


def summarize_generic(output: str) -> dict:
    lines = output.splitlines()
    marks = re.compile(r"(?i)(\bfail(ed|ure|s)?\b|\berror\b|panicked|assert|✗|✕|×|not ok\b|--- FAIL)")
    failures: list[dict] = []
    for i, line in enumerate(lines):
        if marks.search(line) and not re.search(r"(?i)\b0 (failed|failures|errors?)\b", line):
            block = "\n".join(lines[i : i + 6])
            if not failures or block not in failures[-1]["detail"]:
                failures.append({"name": line.strip()[:160], "where": "", "detail": _cut(block, MAX_DETAIL)})
    counts = {}
    for number, word in re.findall(r"(\d+) (passed|passing|failed|failing|ok|skipped|ignored)", output):
        key = {"passing": "passed", "ok": "passed", "failing": "failed", "ignored": "skipped"}.get(word, word)
        counts[key] = max(counts.get(key, 0), int(number))
    return {"failures": failures, "counts": counts, "final": next((l.strip() for l in reversed(lines) if l.strip()), "")}


def summarize(output: str, kind: str, exit_code: int | None) -> dict:
    found = summarize_pytest(output) if kind == "pytest" else summarize_generic(output)
    passed = exit_code == 0
    if kind == "pytest" and exit_code == 5:
        found["final"] = found["final"] or "no tests ran"
    if passed:
        found["failures"] = []  # a word like "error" in a passing run is not a failure
    found["passed"] = passed
    found["exit_code"] = exit_code
    found["failures"] = found["failures"][:MAX_FAILURES]
    return found


def as_text(result: dict) -> str:
    if result.get("error"):
        return result["error"]
    head = "PASSED" if result["passed"] else "FAILED"
    counts = ", ".join(f"{n} {k}" for k, n in result["counts"].items())
    lines = [f"{head}: {result['command']} ({result['seconds']}s, exit code {result['exit_code']})"]
    if counts:
        lines.append(counts)
    elif result.get("final"):
        lines.append(result["final"])
    for f in result["failures"]:
        lines.append(f"\n✗ {f['name']}" + (f"  ({f['where']})" if f["where"] else ""))
        lines.append(f["detail"])
    if not result["passed"] and not result["failures"]:
        lines.append("\nNo single failure could be picked out; the end of the output:\n" + result["tail"])
    return _cut("\n".join(lines), MAX_SUMMARY)


def make_panel(*args, text=None, **kwargs) -> Panel:
    """A Panel with a terminal version (`/panel` in quark tui) where this Quark has them."""
    try:
        return Panel(*args, text=text, **kwargs)
    except TypeError:  # Quark before terminal panels
        return Panel(*args, **kwargs)


class Runner:
    """Runs the tests for one workspace and keeps the last result for the panel."""

    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.last: dict | None = None
        self.running = False
        self.lock = threading.Lock()
        self.listeners: list = []
        self.settings: dict | None = None  # run_shell's sandbox settings, once Quark gives them

    def shell(self, confirm) -> RunShellTool:
        settings = self.settings
        if settings is None:  # a Quark before 0.14 doesn't hand them over: read the saved ones
            settings = {
                "sandbox": config.resolve_shell_sandbox(),
                "network": config.resolve_shell_network(),
                "allow_domains": config.resolve_shell_allow_domains(),
                "allow_paths": config.resolve_shell_allow_paths(),
            }
        return RunShellTool(self.workspace, confirm=confirm, **settings)

    def run(self, confirm, command: str | None = None, only: str | None = None, timeout: int | None = None) -> dict:
        kind = "generic"
        if not command:
            found = detect_command(self.workspace)
            if found is None:
                return {"error": "Couldn't tell how this project runs its tests (no pytest, package.json test "
                        "script, Cargo.toml, go.mod, Gradle, Maven or `make test`). Pass the command, or "
                        "write it in .agents/test-command."}
            command, kind = found
        elif "pytest" in command:
            kind = "pytest"
        if only:
            command = f"{command} {only}"
        if not self.lock.acquire(blocking=False):
            return {"error": "The tests are already running; wait for that run to finish."}
        self.running = "asking"
        self._notify()
        started = [time.monotonic()]

        def asked(detail: str) -> bool:
            answer = confirm(detail)
            started[0] = time.monotonic()  # the time it took, not the time you took to answer
            if answer:
                self.running = "running"
                self._notify()
            return answer

        try:
            raw = self.shell(asked).run(command, timeout=int(timeout or DEFAULT_TIMEOUT))
            seconds = round(time.monotonic() - started[0], 1)
        finally:
            self.running = False
            self.lock.release()
        match = EXIT.search(raw)
        if match is None:  # refused, timed out, sandbox unavailable…
            result = {"error": raw.strip() or "The command didn't run.", "command": command, "when": time.time()}
        else:
            output = raw[: match.start()]
            result = summarize(output, kind, int(match.group(1)))
            tail = "\n".join(output.strip().splitlines()[-25:])
            result.update(command=command, seconds=seconds, when=time.time(), tail=_cut(tail, 2500))
        self.last = result
        self._notify()
        return result

    def state(self) -> dict:
        found = detect_command(self.workspace)
        return {"last": self.last, "running": self.running, "command": found[0] if found else None}

    def _notify(self) -> None:
        for push in list(self.listeners):
            push(self.state())


class RunTests(Tool):
    name = "run_tests"
    approval_question = SHELL_QUESTION
    # Quark 0.14+: offered only when run_shell is, with its approval mode and sandbox settings.
    runs_commands = True
    description = (
        "Run the project's tests and get a short summary: counts, and each failing test with its "
        "error and location. Finds the test command itself (pytest, npm, cargo, go, gradle, maven, "
        "make). Use `only` to run one file or test (e.g. tests/test_x.py::test_y). Prefer this to "
        "run_shell for tests: the output is much shorter."
    )
    parameters = {
        "type": "object",
        "properties": {
            "only": {"type": "string", "description": "Optional: a test file, test id or filter appended to the command."},
            "command": {"type": "string", "description": "Optional: the exact test command, if the detected one is wrong."},
            "timeout": {"type": "integer", "description": f"Seconds (default {DEFAULT_TIMEOUT})."},
        },
    }

    def __init__(self, runner: Runner):
        self.runner = runner
        mode = "ask"
        try:
            mode = config.resolve_shell_mode()
        except ValueError:
            pass
        self.confirm = approve_all if mode == "auto" else stdin_approver(SHELL_QUESTION, "--shell-mode auto")

    @property
    def shell_settings(self) -> dict | None:
        return self.runner.settings

    @shell_settings.setter
    def shell_settings(self, value: dict) -> None:
        self.runner.settings = dict(value)

    def permission_subject(self, arguments):
        command = str(arguments.get("command") or "")
        if not command:
            found = detect_command(self.runner.workspace)
            command = found[0] if found else ""
        only = arguments.get("only")
        if command and only:
            command = f"{command} {only}"  # what runs, `only` included: rules must see all of it
        return command or None

    def run(self, only: str | None = None, command: str | None = None, timeout: int | None = None) -> str:
        # Through self.ask (not self.confirm) so a permission rule that allows the call is honoured.
        return as_text(self.runner.run(self.ask, command=command, only=only, timeout=timeout))


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<style>
  body { padding: 12px 14px 24px; }
  .top { display: flex; gap: 10px; align-items: center; margin-bottom: 8px; }
  .status { font-weight: 600; font-size: 15px; flex: 1; }
  .status.ok { color: var(--ok); } .status.bad { color: var(--danger); }
  button.run { border: 1px solid var(--accent); background: var(--accent); color: var(--accent-text, #fff);
               border-radius: var(--radius); padding: 7px 14px; font: 600 13px var(--font); cursor: pointer; }
  button.run[disabled] { opacity: .5; cursor: default; }
  .meta { color: var(--faint); font: 12px var(--mono); margin-bottom: 12px; overflow-wrap: anywhere; }
  .fail { border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; margin: 8px 0; background: var(--surface); }
  .name { font: 600 12px var(--mono); overflow-wrap: anywhere; }
  .where { color: var(--faint); font: 11px var(--mono); }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; font: 11.5px/1.45 var(--mono); background: var(--code-bg);
        padding: 6px 8px; border-radius: 6px; margin: 6px 0; max-height: 220px; overflow: auto; }
  button.ask { border: 0; background: none; color: var(--accent); cursor: pointer; font: 12px var(--font); padding: 0; }
  .empty { color: var(--muted); text-align: center; margin-top: 40px; }
</style></head>
<body>
  <div class="top"><div class="status" id="status">Tests</div><button class="run" id="run">Run tests</button></div>
  <div class="meta" id="meta"></div>
  <div id="list"></div>
<script>
  const $ = (id) => document.getElementById(id);
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  function show(s) {
    const last = s.last, list = $("list");
    $("run").disabled = s.running || !s.command;
    $("run").textContent = s.running === "asking" ? "Waiting for your OK…" : s.running ? "Running…" : "Run tests";
    list.replaceChildren();
    if (!last) {
      $("status").className = "status"; $("status").textContent = s.running ? "Running the tests…" : "Not run yet";
      $("meta").textContent = s.command || "No test command found. Write one in .agents/test-command.";
      return;
    }
    if (last.error) {
      $("status").className = "status bad"; $("status").textContent = "Didn't run";
      $("meta").textContent = last.command || ""; list.append(el("pre", null, last.error)); return;
    }
    const counts = Object.entries(last.counts || {}).map(([k, n]) => `${n} ${k}`).join(" · ");
    $("status").className = "status " + (last.passed ? "ok" : "bad");
    $("status").textContent = (last.passed ? "✓ Passed" : "✗ Failed") + (counts ? " — " + counts : "");
    $("meta").textContent = `${last.command}  ·  ${last.seconds}s  ·  ${new Date(last.when * 1000).toLocaleTimeString()}`;
    if (last.passed) { list.append(el("p", "empty", "All green.")); return; }
    if (!last.failures.length) list.append(el("pre", null, last.tail || last.final || ""));
    for (const f of last.failures) {
      const box = el("div", "fail");
      box.append(el("div", "name", f.name));
      if (f.where) box.append(el("div", "where", f.where));
      box.append(el("pre", null, f.detail));
      const ask = el("button", "ask", "Ask Quark to fix");
      ask.onclick = () => quark.suggest(`The test ${f.name}${f.where ? " (" + f.where + ")" : ""} fails:\n${f.detail}\nFind the cause and fix it, then run it again with run_tests.`);
      box.append(ask);
      list.append(box);
    }
  }
  async function refresh() { try { show(await quark.call("state")); } catch (e) { $("meta").textContent = e.message; } }
  $("run").onclick = async () => { $("run").disabled = true; try { show(await quark.call("run")); } catch (e) { $("meta").textContent = e.message; } };
  quark.on("push", show);
  quark.on("turn_end", refresh);
  refresh();
</script>
</body></html>"""


class TestRunnerPlugin(Plugin):
    name = "test-runner"

    def __init__(self):
        self.runners: dict[Path, Runner] = {}

    def runner(self, workspace: Path) -> Runner:
        key = Path(workspace).resolve()
        if key not in self.runners:
            self.runners[key] = Runner(key)
        return self.runners[key]

    def tools(self, workspace: Path) -> list[Tool]:
        return [RunTests(self.runner(workspace))]

    def system_prompt(self, workspace: Path) -> str | None:
        return "To run the project's tests, use run_tests (short summary of failures) rather than run_shell."

    def panels(self, workspace: Path) -> list[Panel]:
        runner = self.runner(workspace)

        def run(args):
            runner.run(approve_all)  # the user pressed the button
            return runner.state()

        def as_text() -> str:
            last = runner.last
            if runner.running:
                return "Running the tests…"
            if last is None:
                found = detect_command(runner.workspace)
                return f"Not run yet. Command: `{found[0]}`" if found else "No test command found (.agents/test-command)."
            return "```\n" + as_text(last) + "\n```"

        panel = make_panel("tests", "Tests", PAGE, actions={"state": lambda args: runner.state(), "run": run},
                           icon="check", text=as_text)
        runner.listeners.append(panel.push)
        return [panel]


PLUGIN = TestRunnerPlugin()
