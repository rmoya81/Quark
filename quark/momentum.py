"""Momentum: a mode that keeps working until the request is done and proven.

The model works exactly as in Build mode. What changes is when it may stop, and who decides:

- Quark splits the user's request (and any short spec file it names, such as docs/RULES.md)
  into numbered requirements: one per sentence or list item, in the user's own words. The
  model doesn't write its own criteria, because it lumps several conditions into one and ticks
  it while one of them is still wrong.
- When the model stops after changing files, each requirement needs proof that Quark can
  verify: a test that exists in the project (`tests/test_x.py::test_name`), a command the
  model ran that passed after its last change (`run: command`), or `n/a: why` for a sentence
  that isn't behaviour. A cited test must exist; a command must have passed since the last
  change; one test can't prove more than a few requirements. Unproven ones are listed back.
- The check (the model's or, if it set none, the project's test command) has to pass after the
  last change; Quark runs it itself through run_shell, so approvals and the sandbox apply.
- The proof and the check live in a file next to the session, so they survive compaction, a
  restart and a switch of front end.
- A loop gets one nudge to change approach, then the turn ends. A run of steps with no change
  gets one nudge, but never ends the turn: debugging without editing is work.
- A call the user or a deny rule refused is never retried in the same task: Quark answers it
  itself. Every tool still goes through the usual approvals, rules and sandbox.
- Limits on steps, minutes and (for priced models) dollars, set by the user, end the turn with
  a report; Esc / Stop ends it at once as in any mode.

The mode's name lives in NAME, so renaming it is a change here (and in the docs).
"""

from __future__ import annotations

import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tools.base import Tool, approval_seconds

NAME = "Momentum"
MODE = NAME.lower()
TOOL = "goal"
# The mode's icon where there's no SVG: the terminal prompt and Telegram. The web and desktop
# draw it (a ball with speed lines) in desktop/src/components/Icon.svelte, as "momentum".
GLYPH = "»"
EMOJI = "💨"

# Defaults for the limits; ~/.quark/config.json "momentum": {"steps", "minutes", "cost"}
# or the --momentum-* flags override them. 0 or null turns a limit off (steps can't be off).
# Steps counts model requests in a row without progress (a file changed, the goal moved on):
# a model still getting somewhere isn't stopped by it, only one going round in circles. The
# minutes (and cost) end the whole turn; STEPS_CEILING times the step limit is the last stop
# for a run with no time limit.
DEFAULT_STEPS = 120
STEPS_CEILING = 10
DEFAULT_MINUTES = 60.0
# Times Quark sends the model back to work in a row without anything getting done in between.
MAX_IDLE_NUDGES = 3
# Model requests in a row with no file changed and no proof given before the one nudge.
STALL_STEPS = 8
# Requirements Quark lists at most (longer requests get neighbouring sentences joined).
MAX_REQUIREMENTS = 40
# Requirements one test may prove: a test cited for more is a lumped criterion again.
MAX_PER_TEST = 3
# Spec files named in the request that Quark also splits into requirements, if this small.
SPEC_MAX_BYTES = 8000
SPEC_SUFFIXES = (".md", ".txt", ".rst")

# The mode works like Build, on its own until the task is finished (as GitHub Copilot's
# Autopilot does): it doesn't stop to ask whether to go on, and the model says when it's done.
PROMPT = (
    f"{NAME} mode: work on your own until the task is finished.\n"
    "- Don't stop to ask whether to go on, and don't stop at a plan, one edit or one passing "
    "command: decide and continue.\n"
    f"- When the task is complete, call {TOOL} with done=\"what you did\"; Quark then runs the check "
    f"({TOOL} check=, or the project's tests) and, if it passes, that is your final answer.\n"
    "- When something fails, read the error and try another way; never repeat an identical call.\n"
    "- A refused permission or deny rule is final: don't retry it or reach the same result another way.\n"
    f"- If you truly can't go on (information only the user has, a refusal), call {TOOL} with "
    "blocked=\"why\", then say what's done and what's missing.\n"
    "- For a question, explanation or review, just answer."
)
DONE_NUDGE = (
    f"[{NAME}] You stopped. If the task is complete, call {TOOL} with done=\"what you did\". If not, "
    "go on now with a tool call: don't ask whether to continue."
)

EMPTY_NUDGE = (
    f"[{NAME}] Your reply was empty. Go on with the task now with a tool call, or, if it is "
    f"complete, call {TOOL} with done=\"what you did\"."
)
NO_CHANGE_DONE = (
    f"[{NAME}] You said the task is done, but no file has changed. If the request asks for "
    f"changes, make them now. If nothing needed changing, call {TOOL} with done again and say why."
)

# With "proof" on (--momentum-proof, or "momentum": {"proof": true}), the model must back each
# requirement of the request with a test before it finishes. Measured with glm-5.3-flash it
# solved fewer tasks than Build at more requests (17/40 against 27/38 on query-engine), so it's
# off by default.
PROOF_PROMPT = (
    f"{NAME} mode: carry the request through to a finished, proven result.\n"
    "- Work as usual. A plan, one edit or one passing command is a step, not the end. Don't ask "
    "whether to go on.\n"
    "- Before you finish, Quark lists the request's requirements as R1, R2…, one per sentence. Each needs "
    "proof: a test in the project that exercises it (cite it as file::test_name), a command you "
    "ran that passed after your last change (run: command), or n/a: why it isn't behaviour. "
    "So write a test for each rule as you go.\n"
    f"- Set {TOOL} check= to the command that runs all the tests; Quark runs it after your last change.\n"
    "- When something fails, read the error and try another way; never repeat an identical call.\n"
    "- A refused permission or deny rule is final: don't retry it or reach the same result another way.\n"
    f"- If you truly can't go on (information only the user has, a refusal), call {TOOL} with "
    "blocked=\"why\", then say what's done and what's missing.\n"
    "- For a question, explanation or review, just answer."
)


REASSESS = (
    f"[{NAME}] The last steps repeat themselves. Stop and rethink: what does the evidence say, "
    f"which assumption is wrong? Take a different approach, or if only the user can unblock this, "
    f"call {TOOL} with blocked."
)
IDLE = (
    f"[{NAME}] {STALL_STEPS} steps without changing a file. If you're still narrowing down a "
    "cause, go on; if not, make the change now."
)
# Later reminders, every IDLE_AGAIN steps still without a change: a debugging run that writes
# one throwaway script after another (seen with a local model: 79 in a row) needs more than one.
IDLE_AGAIN = 3 * STALL_STEPS
IDLE_LONG = (
    f"[{NAME}] {{n}} steps without changing a file. Stop probing: write down in one or two "
    "sentences what the evidence so far shows, then change the code that it points to. Don't "
    f"write another throwaway script for the same question. If only the user can unblock this, call {TOOL} with blocked."
)
ALREADY_REFUSED = (
    "Error: this exact call was already refused in this task, so Quark didn't run or ask it again. "
    "Don't work around it: do something else or report it as blocked."
)
# How many times per turn Quark runs the check itself (only after something changed) before it
# lets the turn end.
MAX_CHECKS = 6
CHECK_OUTPUT_CHARS = 3000
# Where proof for a requirement is listed back to the model, how much of each to show.
REQUIREMENT_CHARS = 220


def refused(output: str) -> bool:
    """Whether a tool result is the user, a rule or a hook saying no (not the tool failing)."""
    return output.startswith(
        (
            "Error: refused by the permission rule",
            "Error: the user rejected",
            "Error: command rejected by user",
            "Error: a hook asked for the user's approval and it wasn't given",
            "Error: blocked by a hook",
            "Error: command not run: in Momentum only",  # outside the sandbox, nobody to ask
        )
    ) or "The user refused and said what to do instead:" in output


def call_key(name: str, arguments: Any) -> str:
    """A refused call, as remembered in the goal: same tool, same arguments."""
    try:
        text = json.dumps(arguments, sort_keys=True, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(arguments)
    return f"{name} {text}"[:400]


def check_passed(output: str) -> bool:
    """Whether a run_shell result is a command that ran and exited 0."""
    if output.startswith("Error"):
        return False
    found = re.findall(r"\[exit code (-?\d+)\]", output)
    return bool(found) and found[-1] == "0"


# -- requirements: the request, split by Quark --------------------------------------------

_FENCE = re.compile(r"^\s*(```|~~~)")
_ITEM = re.compile(r"^\s*(?:[-*+•]|\d+[.)]|[a-zA-Z][.)])\s+")
# A sentence ends at . ! ? followed by a space and something that starts a sentence. Digits
# don't ("e.g. 2027-W01", "1. 5"), so numbers and abbreviations before them stay whole. A
# semicolon ends one too: in a spec it separates conditions ("`IS NULL`; `IN (...)`; `LIKE`").
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-ZÁÉÍÓÚÑÜ¿¡\"'`(\[*\x00])|(?<=;)\s+")
_MIN_WORDS = 3


def _clean(text: str) -> str:
    text = re.sub(r"\*\*|__", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _sentences(text: str) -> list[str]:
    """Sentences of a paragraph; inline `code` (`SELECT a, ... FROM t`) and (asides; like
    this one) are never cut."""
    spans: list[str] = []

    def hide(match: re.Match) -> str:
        spans.append(match.group(0))
        return f"\x00{len(spans) - 1}\x00"

    hidden = re.sub(r"`[^`]*`", hide, text)
    while True:
        unbracketed = re.sub(r"\([^()]*\)", hide, hidden)
        if unbracketed == hidden:
            break
        hidden = unbracketed
    parts = [p for p in _SENTENCE_END.split(hidden) if p.strip()]
    def show(part: str) -> str:
        while "\x00" in part:
            part = re.sub(r"\x00(\d+)\x00", lambda m: spans[int(m.group(1))], part)
        return part

    return [show(p) for p in parts]


def _units(text: str) -> list[list[str]]:
    """Paragraphs and list items (each a list of its sentences); a code block is one unit."""
    units: list[list[str]] = []
    current: list[str] = []
    code: list[str] | None = None

    def flush() -> None:
        if current:
            joined = _clean(" ".join(current))
            if joined:
                units.append(_sentences(joined))
            current.clear()

    for line in text.splitlines():
        if code is not None:
            if _FENCE.match(line):
                body = _clean(" ".join(code))
                if body:
                    units.append([f"`{body}`"])
                code = None
            else:
                code.append(line.strip())
            continue
        if _FENCE.match(line):
            flush()
            code = []
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            flush()
            continue
        if _ITEM.match(line):
            flush()
            line = _ITEM.sub("", line, count=1)
        current.append(line.strip())
    flush()
    if code:
        units.append([f"`{_clean(' '.join(code))}`"])
    return units


def split_requirements(text: str, limit: int = MAX_REQUIREMENTS) -> list[str]:
    """The request as numbered requirements: one per sentence or list item, in its own words.
    A fragment too short to be a requirement joins the sentence before it; past `limit`, the
    sentences of a paragraph are joined in pairs (then paragraphs), so nothing is dropped."""
    units = []
    for unit in _units(text):
        merged: list[str] = []
        for sentence in unit:
            sentence = sentence.strip()
            if merged and len(sentence.split()) < _MIN_WORDS:
                merged[-1] = f"{merged[-1]} {sentence}"
            else:
                merged.append(sentence)
        if merged:
            units.append(merged)
    # A lead-in ("For each payment:", "Customers report two problems:") belongs to what follows.
    for i, unit in enumerate(units):
        j = 0
        while j < len(unit):
            if unit[j].endswith(":") and j + 1 < len(unit):
                unit[j : j + 2] = [f"{unit[j]} {unit[j + 1]}"]
            elif unit[j].endswith(":") and i + 1 < len(units):
                units[i + 1][0] = f"{unit.pop(j)} {units[i + 1][0]}"
            else:
                j += 1
    units = [u for u in units if u]

    def total() -> int:
        return sum(len(u) for u in units)

    while total() > limit and any(len(u) > 1 for u in units):
        longest = max(units, key=len)
        longest[:] = [" ".join(longest[i : i + 2]) for i in range(0, len(longest), 2)]
    flat = [s for u in units for s in u]
    while len(flat) > limit:
        flat = [" ".join(flat[i : i + 2]) for i in range(0, len(flat), 2)]
    return flat


def spec_files(text: str, root: Path | None) -> list[Path]:
    """Small text files in the project that the request names (`docs/RULES.md`): their rules are
    requirements too. Directories, code and big files aren't."""
    if root is None:
        return []
    found: list[Path] = []
    for name in re.findall(r"[\w./-]+\.(?:md|txt|rst)\b", text):
        path = (root / name.strip("./")).resolve()
        try:
            path.relative_to(root.resolve())
        except ValueError:
            continue
        if path.suffix in SPEC_SUFFIXES and path.is_file() and path not in found and path.stat().st_size <= SPEC_MAX_BYTES:
            found.append(path)
    return found


def request_requirements(text: str, root: Path | None) -> list[str]:
    """What the user asked for, as Quark lists it: the request's own sentences first, then
    those of the spec files it names, labelled with the file."""
    items = split_requirements(text)
    for path in spec_files(text, root):
        try:
            spec = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        room = MAX_REQUIREMENTS - len(items)
        if room <= 0:
            break
        label = path.relative_to(root.resolve()).as_posix() if root else path.name
        items += [f"({label}) {s}" for s in split_requirements(spec, limit=room)]
    return items


def detect_check(root: Path | None) -> str:
    """The project's own test command, for when the model set no check: what a person new to
    the project would run. Empty if there's no clear one."""
    if root is None or not root.is_dir():
        return ""
    names = {p.name for p in root.iterdir()}
    package = root / "package.json"
    if package.is_file():
        try:
            test = json.loads(package.read_text(encoding="utf-8")).get("scripts", {}).get("test", "")
        except (OSError, ValueError, AttributeError):
            test = ""
        if test and "no test specified" not in test:
            return "npm test"
    if "Cargo.toml" in names:
        return "cargo test"
    if "go.mod" in names:
        return "go test ./..."
    python_tests = any(root.glob("test_*.py")) or any(root.glob("tests/**/test_*.py")) or any(root.glob("tests/**/*_test.py"))
    if python_tests or ({"pytest.ini", "conftest.py"} & names):
        return "python -m pytest -q"
    return ""


# -- proof -----------------------------------------------------------------------------------

_TEST_FILE = re.compile(r"(^|[/_.-])(tests?|spec)([/_.-]|$)", re.IGNORECASE)


def _test_files(root: Path) -> list[Path]:
    files = []
    for directory, subdirs, names in os.walk(root):
        subdirs[:] = [d for d in subdirs if d not in _FINGERPRINT_SKIP]
        for name in names:
            path = Path(directory) / name
            if _TEST_FILE.search(path.relative_to(root).as_posix()) and path.stat().st_size < 2_000_000:
                files.append(path)
                if len(files) > FINGERPRINT_MAX_FILES:
                    return files
    return files


def find_test(reference: str, root: Path | None) -> str | None:
    """Where a cited test is: None if it exists, else why not. `file::name`, `file::Class::name`
    or a bare name; the name must appear as a whole word in that file, or in a test file."""
    if root is None:
        return None
    reference = reference.strip().strip("`")
    parts = [p for p in reference.split("::") if p]
    name = parts[-1].split("[")[0].split("(")[0].strip() if parts else ""
    if len(name) < 3:
        return "no test name"
    pattern = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
    if len(parts) > 1:
        path = (root / parts[0]).resolve()
        try:
            path.relative_to(root.resolve())
        except ValueError:
            return f"{parts[0]} is outside the project"
        if not path.is_file():
            return f"{parts[0]} doesn't exist"
        candidates = [path]
    else:
        candidates = _test_files(root)
    for path in candidates:
        try:
            if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                return None
        except OSError:
            continue
    where = parts[0] if len(parts) > 1 else "any test file"
    return f"{name} isn't in {where}"


# -- does a proof touch its requirement? ---------------------------------------------------

# What a requirement names in code (`SUM`, `IS NULL`, `QueryError`, "low"): the words a test
# for it would contain. Prose words aren't used: a test needn't repeat the request's wording.
_CODE_SPAN = re.compile(r"`([^`]+)`|\"([^\"\n]{1,40})\"")
_TERM = re.compile(r"--?[A-Za-z][\w-]*|[A-Za-z_][\w.]*[A-Za-z0-9_]|[A-Za-z_]|[!<>=%^*/+-]{2,}")
BODY_LINES = 200
MIN_TERMS = 2  # requirements naming fewer things as code aren't compared


# A span right after one of these words is what the test must leave out ("Without `GROUP BY`").
_NEGATION = re.compile(r"(?i)\b(without|no|not|never|sin|nunca|sense)\W*$")


def requirement_terms(text: str) -> list[str]:
    """The names, keywords and operators a requirement writes as code, in order, without
    repeats; empty for a requirement in plain prose (nothing to compare then). Paths
    (`calc/`, `tests/`) and what the requirement says to leave out aren't terms."""
    terms: list[str] = []
    for span in _CODE_SPAN.finditer(text):
        code = span.group(1) or span.group(2) or ""
        if "/" in code.strip("/ ") or code.rstrip().endswith("/") or _NEGATION.search(text[: span.start()]):
            continue
        for term in _TERM.findall(code):
            term = term.strip(".")
            if (len(term) >= 2 or not term.isalnum()) and term.lower() not in (t.lower() for t in terms):
                terms.append(term)
    return terms


def cited_source(reference: str, root: Path | None) -> str | None:
    """The source of a cited test: its definition, the decorators and data just above it, and
    its body (by indentation, up to BODY_LINES lines). None if it can't be found."""
    if root is None:
        return None
    parts = [p for p in reference.strip().strip("`").split("::") if p]
    name = parts[-1].split("[")[0].split("(")[0].strip() if parts else ""
    if len(name) < 3:
        return None
    word = re.compile(rf"(?<![\w]){re.escape(name)}(?![\w])")
    define = re.compile(rf"(def|function|fn|func|class)\s+{re.escape(name)}\b|\b(test|it|describe)\s*\(\s*['\"`][^'\"`]*{re.escape(name)}")
    paths = [(root / parts[0])] if len(parts) > 1 else _test_files(root)
    for path in paths:
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        hits = [i for i, line in enumerate(lines) if word.search(line)]
        if not hits:
            continue
        start = next((i for i in hits if define.search(lines[i])), hits[0])
        indent = len(lines[start]) - len(lines[start].lstrip())
        top = start
        while top > 0 and lines[top - 1].strip():  # decorators, parametrize data
            top -= 1
        end = start + 1
        while end < len(lines) and end - start < BODY_LINES:
            line = lines[end]
            if line.strip() and len(line) - len(line.lstrip()) <= indent:
                if line.strip()[0] in ")]}":  # the closing of a JS/Rust/Go body
                    end += 1
                break
            end += 1
        return "\n".join(lines[top:end])
    return None


def misses_requirement(requirement: str, proof: str, root: Path | None) -> list[str]:
    """The terms of a requirement when its proof mentions none of them (a broad test cited for
    a narrow rule), else []. Only a warning: a test can reach a rule through a helper."""
    terms = requirement_terms(requirement)
    if len(terms) < MIN_TERMS:
        # One name alone is often a parameter or module the test reaches without writing it
        # (`variables`, passed by position): too weak to doubt a proof on.
        return []
    kind = proof_kind(proof)
    if kind == "na":
        return []
    source = run_command(proof) if kind == "run" else cited_source(proof, root)
    if source is None:
        return []
    lowered = source.lower()
    # Test names spell terms with underscores: test_plain_column_needs_group_by names GROUP BY.
    spaced = lowered.replace("_", " ")
    for term in terms:
        if re.fullmatch(r"[\w.-]+", term) and term[0] != "-" or term.isidentifier():
            word = rf"(?<![\w]){re.escape(term.lower())}(?![\w])"
            if re.search(word, lowered) or ("_" not in term and re.search(word, spaced)):
                return []
        elif re.search(rf"{re.escape(term)}(?![\w-])", source):
            return []
    return terms


def proof_kind(text: str) -> str:
    """"na", "run" or "test"."""
    lowered = text.strip().lower()
    if lowered.startswith(("n/a", "na:", "na ")):
        return "na"
    if lowered.startswith(("run:", "run ", "cmd:", "$ ")):
        return "run"
    return "test"


def run_command(text: str) -> str:
    text = text.strip()
    for prefix in ("run:", "cmd:", "$ ", "run "):
        if text.lower().startswith(prefix):
            return text[len(prefix) :].strip().strip("`")
    return text


def _proof_key(proof: str) -> str:
    """What two proofs share if they prove the same way: a command, or a test's name."""
    kind = proof_kind(proof)
    if kind == "na":
        return f"na {id(proof)}"
    if kind == "run":
        return "run " + run_command(proof)
    return "test " + proof.split("::")[-1].split("[")[0].strip().strip("`")


@dataclass
class Goal:
    """The task's requirements and their proof, kept beside the session file."""

    request: str = ""
    requirements: list[str] = field(default_factory=list)  # split by Quark, plus the model's additions
    proof: dict[str, str] = field(default_factory=dict)  # "n" -> "file::test" | "run: cmd" | "n/a: why"
    check: str = ""
    check_result: str = ""  # "passed", "failed" or ""
    check_auto: bool = False  # Quark chose the check (the project's test command)
    blocked: str = ""
    notes: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)  # calls refused in this task, as "name args"
    finished: bool = False
    changes: int = 0  # file changes that succeeded while this goal was open
    audited: bool = False  # the requirements have been listed to the model
    doubts: list[str] = field(default_factory=list)  # requirement numbers whose proof names none of their terms

    def unproven(self) -> list[int]:
        return [n for n in range(1, len(self.requirements) + 1) if str(n) not in self.proof]

    def proven(self) -> list[int]:
        return [n for n in range(1, len(self.requirements) + 1) if str(n) in self.proof]

    def summary(self) -> str:
        """The goal as the model sees it (short: local models pay for every token). Proven
        requirements are only counted; the ones still missing proof are spelled out."""
        lines = [f"{NAME}: {len(self.proven())}/{len(self.requirements)} requirements proven."]
        missing = self.unproven()
        if missing:
            lines.append("Still without proof:")
            lines += [f"{label(n)}. {self.requirements[n - 1][:REQUIREMENT_CHARS]}" for n in missing]
        if self.check:
            state = f" (last run: {self.check_result})" if self.check_result else ""
            lines.append(f"check: {self.check}{state}")
        if self.notes:
            lines.append("notes: " + " | ".join(self.notes[-4:]))
        if self.refused:
            lines.append("refused, don't retry: " + " | ".join(self.refused[-4:]))
        return "\n".join(lines)

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, data: dict) -> "Goal":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "requirements" not in data and isinstance(data.get("criteria"), list):
            # A goal saved by an earlier version: its criteria carry on, to be proven.
            known["requirements"] = [str(c) for c in data["criteria"]]
        return cls(**known)


class GoalStore:
    """Reads and writes the goal of one session: `.NAME.goal.json` next to `NAME.json`, or in
    memory for a session with no directory."""

    def __init__(self, session):
        self.session = session
        self._memory: Goal | None = None

    def _path(self) -> Path | None:
        directory = getattr(self.session, "directory", None)
        name = getattr(self.session, "name", None)
        if directory is None or not name or not hasattr(self.session, "turn"):
            return None
        return Path(directory) / f".{name}.goal.json"

    def load(self) -> Goal | None:
        path = self._path()
        if path is None:
            return self._memory
        try:
            return Goal.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    def save(self, goal: Goal | None) -> None:
        path = self._path()
        if path is None:
            self._memory = goal
            return
        if goal is None:
            path.unlink(missing_ok=True)
            return
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(goal.to_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)


def _item_text(item: Any) -> str:
    """A requirement or proof as plain text. Some models send objects ({"id": 1, "c": "..."})
    instead of strings: keep their words, not Python's repr of the object."""
    if isinstance(item, dict):
        words = [str(v).strip() for k, v in item.items() if isinstance(v, str) and str(v).strip() and k != "id"]
        return " — ".join(words)
    return str(item).strip()


def label(n: int | str) -> str:
    """How a requirement is named to the model: R6, never a bare 6, which models mixed up with
    a request's own numbered rules (rule 6 cited as requirement 6, in every run of a benchmark)."""
    return f"R{n}"


def _number(key: Any) -> str:
    """"R6", "r6", "#6" or 6 as "6"; anything else as it was."""
    text = str(key).strip().lstrip("#")
    return text[1:].strip() if text[:1] in ("R", "r") and text[1:].strip().isdigit() else text


def _proof_items(value: Any) -> list[tuple[str, str]]:
    """{"R1": "...", "2": "..."}, ["R1: ...", "2: ..."] or [{"n": "R1", "proof": "..."}] as
    pairs keyed by the bare number (a bare number from the model is accepted too)."""
    pairs: list[tuple[str, str]] = []
    if isinstance(value, str):
        value = [line for line in value.splitlines() if line.strip()]
    if isinstance(value, dict):
        for key, proof in value.items():
            pairs.append((_number(key), _item_text(proof)))
    elif isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                number = next((item[k] for k in ("n", "number", "id", "requirement") if k in item), None)
                proof = next((item[k] for k in ("proof", "test", "evidence", "p") if k in item), None)
                if number is not None and proof is not None:
                    pairs.append((_number(number), _item_text(proof)))
            elif isinstance(item, str):
                match = re.match(r"\s*#?[Rr]?(\d+)\s*[:.)=-]\s*(.+)", item)
                if match:
                    pairs.append((match.group(1), match.group(2).strip()))
    return pairs


class GoalTool(Tool):
    """The model's handle on its goal. Only offered in this mode."""

    name = TOOL
    description = (
        "Prove the request's requirements before you finish: `proof` maps each requirement (R1, R2…) "
        "to a test (file::test_name), `run: command` you ran and that passed after your last change, "
        "or `n/a: why`. Also: `check` (the command that runs all tests), `add` (requirements you "
        "found that the list misses, such as rules in a file the request points to), `note` "
        "(decisions, failed attempts) and `blocked` (only the user can unblock you)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "proof": {
                "type": "object",
                "additionalProperties": {"type": "string"},
                "description": 'Requirement number -> proof, e.g. {"R3": "tests/test_q.py::test_null_compare", "R7": "n/a: naming only"}.',
            },
            "check": {"type": "string", "description": "One shell command whose success proves the work (runs all tests)."},
            "add": {"type": "array", "items": {"type": "string"}, "description": "Requirements to add to the list."},
            "note": {"type": "string", "description": "A decision, finding or failed approach worth keeping."},
            "blocked": {"type": "string", "description": "Why you can't go on without the user."},
        },
    }

    # Without proof (the default), the model only says when it's done, sets the check, keeps
    # notes or reports a blocker: the proof arguments would cost tokens in every request.
    plain_description = (
        "Say when the task is finished: `done` (what you did; Quark runs the check, then ends the "
        "task). Also: `check` (the command that runs all tests), `note` (decisions, failed attempts) "
        "and `blocked` (only the user can unblock you)."
    )
    plain_parameters = {
        "type": "object",
        "properties": {
            "done": {"type": "string", "description": "The task is complete: what you did, for the user."},
            "check": {"type": "string", "description": "One shell command whose success proves the work (runs all tests)."},
            "note": {"type": "string", "description": "A decision, finding or failed approach worth keeping."},
            "blocked": {"type": "string", "description": "Why you can't go on without the user."},
        },
    }

    def __init__(self, store: GoalStore, proof: bool = True):
        self.store = store
        self.proof = proof
        if not proof:
            self.description = self.plain_description
            self.parameters = self.plain_parameters
        self.done: str | None = None  # set by a call with done=, read (and cleared) by the agent
        self.request = ""
        self.root: Path | None = None
        self.turn: "Run | None" = None  # the turn in progress: which commands passed since the last change
        self.touched = False  # set on each call, read by the agent to count progress

    def _validate(self, goal: Goal, number: str, proof: str) -> str | None:
        """None if the proof holds, else why not."""
        if not proof:
            return "empty proof"
        kind = proof_kind(proof)
        if kind == "na":
            reason = proof.split(":", 1)[1].strip() if ":" in proof else proof[3:].strip()
            return None if len(reason) >= 3 else "n/a needs a reason"
        if kind == "run":
            command = run_command(proof)
            if self.turn is None or not self.turn.passed_since_change(command):
                return f"`{command}` hasn't passed since your last change: run it, then cite it"
        else:
            problem = find_test(proof, self.root)
            if problem:
                return problem
        # The whole test suite, or one broad test, "proves" everything: that is the lumped
        # criterion again, ticked while a rule inside it is still wrong.
        same = [k for k, v in goal.proof.items() if k != number and _proof_key(v) == _proof_key(proof)]
        if len(same) >= MAX_PER_TEST:
            what = "that command" if kind == "run" else "that test"
            return f"{what} already proves {len(same)} requirements: write a test for this one"
        return None

    def run(self, **kwargs: Any) -> str:  # noqa: C901 - one argument after another
        goal = self.store.load() or Goal(request=self.request)
        changed = False
        added = kwargs.get("add") or kwargs.get("criteria")  # "criteria": the earlier name
        if isinstance(added, str):
            added = [line.strip("-* \t") for line in added.splitlines() if line.strip()]
        for text in map(_item_text, added or []):
            if text and text not in goal.requirements and len(goal.requirements) < MAX_REQUIREMENTS + 12:
                goal.requirements.append(text)
                changed = True
        check = kwargs.get("check")
        if isinstance(check, str) and check.strip():
            if check.strip() != goal.check:
                goal.check_result = ""
            goal.check = check.strip()
            goal.check_auto = False
        problems: list[str] = []
        doubts: list[str] = []
        newly = []
        for number, proof in _proof_items(kwargs.get("proof")):
            if not number.isdigit() or not 1 <= int(number) <= len(goal.requirements):
                problems.append(f"{label(number)}: no such requirement")
                continue
            problem = self._validate(goal, number, proof)
            if problem:
                problems.append(f"{label(number)}: {problem}")
                goal.proof.pop(number, None)
                continue
            if goal.proof.get(number) != proof[:300]:
                goal.proof[number] = proof[:300]
                newly.append(number)
            missed = misses_requirement(goal.requirements[int(number) - 1], proof, self.root)
            if number in goal.doubts:
                goal.doubts.remove(number)
            if missed:
                goal.doubts.append(number)
                shown = ", ".join(missed[:6]) + (", …" if len(missed) > 6 else "")
                # The requirement's own words: models mix up Quark's numbers with the request's
                # own numbered rules (rule 6 cited as requirement 6), and seeing the text shows it.
                said = goal.requirements[int(number) - 1][:90]
                doubts.append(f'{label(number)} ("{said}"): {proof[:80]} mentions none of {shown}')
        note = kwargs.get("note")
        if isinstance(note, str) and note.strip() and note.strip()[:300] not in goal.notes:
            goal.notes = (goal.notes + [note.strip()[:300]])[-12:]
        blocked = kwargs.get("blocked")
        newly_blocked = False
        if isinstance(blocked, str) and blocked.strip():
            newly_blocked = not goal.blocked
            goal.blocked = blocked.strip()[:500]
        done = kwargs.get("done")
        if isinstance(done, str) and done.strip() and not goal.blocked:
            self.done = done.strip()
        # Restating the same proof isn't progress (small models do it every few steps).
        self.touched = bool(newly or changed or newly_blocked)
        self.store.save(goal)
        if self.done and not self.proof:
            return f"{NAME}: done noted. Quark checks the work now."
        if not self.proof:
            return f"{NAME}: noted." if not goal.blocked else "Blocked: now tell the user what's done and what's missing."
        if goal.blocked:
            tail = "Blocked: now tell the user what's done and what's missing."
        elif not goal.audited:
            tail = "Noted. Quark lists the requirements to prove when you finish."
        elif goal.unproven():
            tail = ""
        else:
            tail = "Every requirement has proof."
        out = goal.summary() if goal.audited else f"{NAME}: noted."
        if problems:
            out += "\nNot accepted:\n" + "\n".join(f"- {p}" for p in problems)
        if doubts:
            out += (
                "\nAccepted, but check: is each the test for that requirement (R numbers are Quark's, "
                "not the request's own rule numbers)? If not, write one that exercises it and give that "
                "instead.\n" + "\n".join(f"- {d}" for d in doubts)
            )
        return f"{out}\n{tail}".rstrip()


class OutOfTime(Exception):
    """The time limit passed while the model was still answering."""


@dataclass
class Limits:
    steps: int = DEFAULT_STEPS
    minutes: float | None = DEFAULT_MINUTES
    cost: float | None = None
    proof: bool = False  # ask for proof of each requirement of the request before finishing
    approve_sandboxed: bool = True  # commands that run in the sandbox go ahead without asking
    # Side agents start without asking, within the turn's own limits (their commands as the
    # turn's: sandboxed or refused). Only when edits don't ask either.
    approve_agents: bool = True
    # Their network: "@dev" (package registries and code hosts), "on", "off" or a list of domains.
    network: "str | list" = "@dev"

    @classmethod
    def resolve(cls, saved: dict | None = None, steps=None, minutes=None, cost=None, proof=None) -> "Limits":
        """Flags win over ~/.quark/config.json "momentum", which wins over the defaults."""
        if saved is None:
            from . import config

            saved = config.load_saved_config()
        settings = saved.get(MODE) if isinstance(saved, dict) else None
        settings = settings if isinstance(settings, dict) else {}

        def pick(flag, key, default):
            value = flag if flag is not None else settings.get(key, default)
            return value

        limits = cls(
            steps=int(pick(steps, "steps", DEFAULT_STEPS) or DEFAULT_STEPS),
            minutes=pick(minutes, "minutes", DEFAULT_MINUTES),
            cost=pick(cost, "cost", None),
            proof=bool(pick(proof, "proof", False)),
            approve_sandboxed=bool(settings.get("approve_sandboxed", True)),
            approve_agents=bool(settings.get("approve_agents", True)),
            network=settings.get("network", "@dev") if isinstance(settings.get("network", "@dev"), (str, list)) else "@dev",
        )
        limits.minutes = float(limits.minutes) if limits.minutes else None
        limits.cost = float(limits.cost) if limits.cost else None
        return limits


# Directories never looked at when telling whether the workspace changed on disk.
_FINGERPRINT_SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".tox"}
FINGERPRINT_MAX_FILES = 5000


def workspace_fingerprint(root: Path | None) -> dict[str, tuple[int, int]] | None:
    """Size and modification time of every file under `root`, to notice changes made by shell
    commands (sed, a script, git apply), which the edit tools never see. None when there is no
    root or it has too many files to walk on every turn."""
    if root is None:
        return None
    files: dict[str, tuple[int, int]] = {}
    try:
        for directory, subdirs, names in os.walk(root):
            subdirs[:] = [d for d in subdirs if d not in _FINGERPRINT_SKIP]
            for name in names:
                path = os.path.join(directory, name)
                try:
                    info = os.stat(path)
                except OSError:
                    continue
                files[path] = (info.st_size, info.st_mtime_ns)
                if len(files) > FINGERPRINT_MAX_FILES:
                    return None
    except OSError:
        return None
    return files


class Run:
    """The bookkeeping of one turn in this mode: what decides whether a reply may end it."""

    total_steps: int | None = None
    idle_steps = 0

    def __init__(self, store: GoalStore, limits: Limits, cost_now, root: Path | None = None):
        self.store = store
        self.root = root
        # The workspace as it was when the turn started, so a change made with run_shell counts.
        self.baseline = workspace_fingerprint(root)
        self.last_seen = self.baseline  # after the last tool call, to see what a command changed
        self.limits = limits
        self.started = time.monotonic()
        self.waited_before = approval_seconds()  # time asking the user doesn't count (_elapsed)
        self._cost_now = cost_now
        self.cost_start = cost_now() or 0.0
        self.steps = 0
        self.idle_steps = 0  # model requests since the last progress
        self.idle_nudges = 0  # nudges since the last progress
        self.reassessed = False
        self.checks = 0
        self.nudged_for_criteria = False
        # Files changed since the check last passed: the check has to run again before the end.
        self.dirty = False
        self.changes = 0  # file changes that succeeded in this turn
        self.attempts = 0  # calls that tried to change files, whatever came of them
        self.challenged_block = False
        self.refused_commands: list[str] = []  # not run: outside the sandbox (see run_shell)
        self.asked_done = False  # the model was asked once to say whether it's done
        self.done_now = False  # the stop being judged is a goal call with done=
        self.nudged_no_change = False  # "done" with no file changed was questioned once
        self.idle_nudged = False
        self.next_idle_nudge = STALL_STEPS  # idle_steps at which the next reminder goes
        # Total model requests allowed, whatever the progress (a turn nobody watches); else the
        # step limit counts only requests without progress, up to STEPS_CEILING times it.
        self.total_steps: int | None = None
        self.audits = 0  # times the unproven requirements were listed back
        self.passed: dict[str, int] = {}  # command -> self.changes when it last exited 0
        self.stop_reason: str | None = None
        self.expired = False

    def passed_since_change(self, command: str) -> bool:
        """Whether the model ran `command` and it exited 0 with no file changed since."""
        return self.passed.get(command.strip()) == self.changes

    def changed_on_disk(self) -> bool:
        """Whether any file in the workspace differs from the start of the turn."""
        if self.baseline is None:
            return False
        now = workspace_fingerprint(self.root)
        return now is not None and now != self.baseline

    # -- progress -----------------------------------------------------------------------

    def progress(self) -> None:
        self.idle_steps = 0
        self.idle_nudges = 0
        self.reassessed = False
        self.next_idle_nudge = STALL_STEPS

    def after_tool(self, name: str, arguments: Any, output: str, goal_tool: "GoalTool | None") -> None:
        """Bookkeeping after each tool call the model made."""
        from .agent import STATE_CHANGING_TOOLS  # noqa: PLC0415 - agent imports this module

        if name in STATE_CHANGING_TOOLS:
            self.attempts += 1
        if refused(output):
            self.note_refusal(call_key(name, arguments))
        elif name == "run_shell" and isinstance(arguments, dict):
            goal = self.store.load()
            command = str(arguments.get("command") or "").strip()
            disk_changed = self._disk_changed()
            if disk_changed:
                # Edits made with sed, a script or `git apply` are progress like edit_file's:
                # without this, a model fixing files from the shell was stopped as stuck.
                self._count_change()
            if check_passed(output):
                self.passed[command] = self.changes
            else:
                self.passed.pop(command, None)
            if goal is not None and goal.check and command == goal.check:
                # The model ran the check itself: that result counts, Quark needn't repeat it.
                goal.check_result = "passed" if check_passed(output) else "failed"
                self.store.save(goal)
                self.dirty = False
            else:
                self.dirty = self.dirty or disk_changed or self.root is None
        elif name in STATE_CHANGING_TOOLS and not output.startswith("Error"):
            self.dirty = True
            self._disk_changed()  # this change is counted here, not again after the next command
            self._count_change()
        elif name == TOOL and goal_tool is not None and goal_tool.touched:
            goal_tool.touched = False
            self.progress()

    def _disk_changed(self) -> bool:
        """Whether files changed since the last tool call (and remember how they are now)."""
        if self.root is None:
            return False
        now = workspace_fingerprint(self.root)
        changed = now is not None and self.last_seen is not None and now != self.last_seen
        self.last_seen = now
        return changed

    def _count_change(self) -> None:
        self.changes += 1
        goal = self.store.load()
        if goal is not None:
            goal.changes += 1
            self.store.save(goal)
        self.progress()

    def stuck(self, repeating: bool) -> str | None:
        """"nudge" the first time the model loops, "stop" if it loops again after that nudge.
        STALL_STEPS steps with nothing changed get "idle", and so does every IDLE_AGAIN more
        steps still without a change; those never end the turn by themselves: a model still
        reading and running commands may be narrowing down a bug (one run was cut off that way
        while it debugged). The step limit does, once that many go by. Else None."""
        if repeating:
            if not self.reassessed:
                self.reassessed = True
                self.idle_steps = 0
                self.next_idle_nudge = STALL_STEPS
                return "nudge"
            return "stop"
        if self.idle_steps >= self.next_idle_nudge:
            self.idle_nudged = True
            self.next_idle_nudge = self.idle_steps + IDLE_AGAIN
            return "idle"
        return None

    def idle_text(self) -> str:
        """The reminder for "idle": short the first time, firmer after that."""
        return IDLE if self.idle_steps <= STALL_STEPS else IDLE_LONG.format(n=self.idle_steps)

    def note_refusal(self, key: str) -> None:
        goal = self.store.load()
        if goal is not None and key not in goal.refused:
            goal.refused = (goal.refused + [key])[-12:]
            self.store.save(goal)

    def already_refused(self, key: str) -> bool:
        goal = self.store.load()
        return goal is not None and key in goal.refused

    # -- limits -------------------------------------------------------------------------

    def limit_reached(self) -> str | None:
        if self.total_steps is not None:
            if self.steps >= self.total_steps:
                return f"the step limit ({self.total_steps})"
        elif self.idle_steps >= self.limits.steps:
            return f"{self.idle_steps} steps without progress"
        elif self.steps >= self.limits.steps * STEPS_CEILING:
            return f"the step limit ({self.limits.steps * STEPS_CEILING})"
        if self.limits.minutes and self._elapsed() >= self.limits.minutes * 60:
            return f"the time limit ({self.limits.minutes:g} min)"
        if self.limits.cost:
            now = self._cost_now()
            if now is not None and now - self.cost_start >= self.limits.cost:
                return f"the cost limit (${self.limits.cost:g})"
        return None

    def out_of_time(self) -> bool:
        """Checked while a request runs; once true, the request's stream is dropped."""
        if self.limits.minutes and self._elapsed() >= self.limits.minutes * 60:
            self.expired = True
        return self.expired

    def _elapsed(self) -> float:
        """Seconds of work so far: the time waiting for the user to answer a permission is left
        out, so the limit measures Momentum's own work."""
        return time.monotonic() - self.started - (approval_seconds() - self.waited_before)

    def elapsed(self) -> str:
        seconds = int(self._elapsed())
        return f"{seconds // 60}m {seconds % 60:02d}s" if seconds >= 60 else f"{seconds}s"

    # -- the end of a turn --------------------------------------------------------------

    def report(self, reason: str | None = None) -> str:
        """One line Quark adds under the final answer: what is actually known, not claimed."""
        goal = self.store.load()
        parts = []
        if goal is not None:
            if goal.audited and goal.requirements:
                parts.append(f"{len(goal.proven())}/{len(goal.requirements)} requirements proven")
            if goal.check and (goal.audited or goal.check_result):
                parts.append(f"check `{goal.check}` {goal.check_result or 'not run'}")
            if goal.blocked:
                parts.append("blocked")
        if self.refused_commands:
            shown = ", ".join(f"`{c[:60]}`" for c in self.refused_commands[:3])
            more = f" and {len(self.refused_commands) - 3} more" if len(self.refused_commands) > 3 else ""
            parts.append(f"refused outside the sandbox: {shown}{more}")
        parts.append(f"{self.steps} steps, {self.elapsed()}")
        line = f"— {NAME}: " + " · ".join(parts)
        if reason:
            line += f" · stopped: {reason}"
        return line


def mode_name(mode: str) -> str:
    return NAME if mode == MODE else mode.capitalize()


def mode_line(mode: str) -> str:
    """What a front end says after switching mode."""
    if mode == MODE:
        return f"{NAME} mode: Quark works on its own until the task is done and the check passes."
    return f"{mode.capitalize()} mode."


def limits_from_args(args) -> "Limits | None":
    """The limits from the flags and the config; None if the config's are unusable (the agent
    then falls back to the defaults and says why on the first Momentum turn)."""
    try:
        return Limits.resolve(
            steps=getattr(args, "momentum_steps", None),
            minutes=getattr(args, "momentum_minutes", None),
            cost=getattr(args, "momentum_cost", None),
            proof=getattr(args, "momentum_proof", None) or None,
        )
    except (TypeError, ValueError):
        return None


def number_ranges(numbers: list[int]) -> str:
    """[1, 2, 3, 5] -> "R1-R3, R5"."""
    parts: list[str] = []
    for n in sorted(numbers):
        if parts and int(parts[-1].split("-")[-1]) == n - 1:
            first = parts[-1].split("-")[0]
            parts[-1] = f"{first}-{n}"
        else:
            parts.append(str(n))
    return ", ".join("-".join(label(x) for x in part.split("-")) for part in parts)
