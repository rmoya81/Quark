"""Secret guard: stops keys and passwords from ending up in your repository.

Quark already hides secrets in what it shows the model. This plugin covers the other direction: it
blocks the model from

- writing a real-looking key, token, private key or password into a file git would track
  (write_file / edit_file). A file git ignores, such as .env, is fine;
- `git add` of a file that is usually private (.env, *.pem, *.key, id_rsa, credentials.json…)
  unless git ignores it anyway;
- `git commit` when what is staged contains a secret: it names the file and line.

When it blocks something it says why, so the model can use an environment variable instead or
ask you. Placeholders (your-api-key, xxx, <token>, ${API_KEY}, changeme) are never blocked.

To allow a path on purpose, add a glob per line to .agents/secret-guard-allow (e.g. tests/fixtures/*).

    quark plugin install secret-guard
    quark --plugins-mode auto chat         # or "plugins_mode": "auto" in ~/.quark/config.json

It reads only what the model is about to write and, for a commit, `git diff --cached`. No network.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
import subprocess
from pathlib import Path

from quark.plugins import Plugin
from quark.tools.base import Tool

PATTERNS = [
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----")),
    ("OpenAI/Anthropic-style key", re.compile(r"\b(?:sk|rk)-(?:ant-|proj-|live-|test-)?[A-Za-z0-9_-]{20,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{20,}")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("Stripe key", re.compile(r"\b(?:sk|rk)_live_[0-9A-Za-z]{20,}")),
    ("Telegram bot token", re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_-]{30,}\b")),
    ("Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("password in a URL", re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@]+:([^/\s:@]{6,})@[\w.-]+")),
]
ASSIGNMENT = re.compile(
    r"""(?ix) \b([\w.-]*(?:api[_-]?key|secret|token|passw(?:or)?d|passwd|credential|private[_-]?key|auth)[\w.-]*)
        ["']? \s* (?::|=|=>) \s* ["']([^"'\s]{12,})["']"""
)
PLACEHOLDER = re.compile(
    r"(?i)^(?:x{3,}.*|\*{3,}.*|<.*>|\$\{.*\}|\$\w+|\{\{.*\}\}|%\(.*\)s|.*(?:your|example|sample|dummy|fake|placeholder|"
    r"changeme|change_me|replace|redacted|test|xxxx|here|todo|secret_key_here).*)$"
)
PRIVATE_FILES = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_ed25519", "id_ecdsa",
                 "credentials.json", "service-account*.json", ".npmrc", ".pypirc", ".netrc", "*.keystore", "*.jks")
PUBLIC_EXCEPTIONS = (".env.example", ".env.sample", ".env.template", ".env.dist")
FILE_TOOLS = ("write_file", "edit_file")


def _entropy_ok(value: str) -> bool:
    """A real secret mixes letters and digits and isn't one repeated character."""
    return bool(re.search(r"[A-Za-z]", value) and re.search(r"\d", value) and len(set(value)) >= 8)


def find_secrets(text: str) -> list[tuple[int, str]]:
    """(line number, what) for each likely secret in `text`."""
    found: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        for what, pattern in PATTERNS:
            match = pattern.search(line)
            if match:
                value = match.group(1) if match.groups() and match.group(1) else match.group(0)
                if not PLACEHOLDER.match(value):
                    found.append((number, what))
                    break
        else:
            match = ASSIGNMENT.search(line)
            if match and not PLACEHOLDER.match(match.group(2)) and _entropy_ok(match.group(2)):
                found.append((number, f"value of {match.group(1)}"))
    return found


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.fsmonitor=false", "--no-pager", *args], cwd=root, capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=30, stdin=subprocess.DEVNULL)


def is_ignored(root: Path, path: str) -> bool:
    try:
        return _git(root, "check-ignore", "-q", "--", path).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def allowed(root: Path, path: str) -> bool:
    allow = root / ".agents" / "secret-guard-allow"
    if not allow.is_file():
        return False
    rel = path.replace("\\", "/").lstrip("./")
    for glob in allow.read_text(encoding="utf-8").splitlines():
        glob = glob.strip()
        if glob and not glob.startswith("#") and fnmatch.fnmatch(rel, glob.lstrip("./")):
            return True
    return False


def private_name(path: str) -> bool:
    name = Path(path).name
    if name in PUBLIC_EXCEPTIONS:
        return False
    return any(fnmatch.fnmatch(name, pattern) for pattern in PRIVATE_FILES)


def _shell_words(command: str) -> list[list[str]]:
    """Each simple command in `command` (split on ; && || |), as words; [] when it can't be parsed."""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|")
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        return []
    parts, current = [], []
    for word in words:
        if word and set(word) <= set(";&|"):
            if current:
                parts.append(current)
            current = []
        else:
            current.append(word)
    if current:
        parts.append(current)
    return parts


def _git_subcommand(words: list[str]) -> tuple[str, list[str]] | None:
    if not words or Path(words[0]).name not in ("git", "git.exe"):
        return None
    i = 1
    while i < len(words) and words[i].startswith("-"):
        i += 2 if words[i] in ("-C", "-c") else 1
    return (words[i], words[i + 1:]) if i < len(words) else None


class Guard:
    def __init__(self, workspace: Path):
        self.workspace = workspace
        self.blocked: list[str] = []

    def block(self, reason: str) -> dict:
        self.blocked.append(reason)
        return {"block": True, "reason": f"Blocked by the secret-guard plugin: {reason}"}

    def check_file(self, path: str, texts: list[str]) -> dict | None:
        if not path or is_ignored(self.workspace, path) or allowed(self.workspace, path):
            return None
        hits = [hit for text in texts if isinstance(text, str) for hit in find_secrets(text)]
        if not hits:
            return None
        where = ", ".join(f"line {n}: {what}" for n, what in hits[:5])
        return self.block(
            f"{path} would contain what looks like a real secret ({where}), and git would track that file. "
            "Read it from an environment variable or a git-ignored file (e.g. .env) instead, or ask the user."
        )

    def check_shell(self, command: str) -> dict | None:
        for words in _shell_words(command):
            sub = _git_subcommand(words)
            if sub is None:
                continue
            name, args = sub
            if name == "add":
                result = self.check_add(args)
            elif name == "commit":
                result = self.check_commit(args)
            else:
                result = None
            if result:
                return result
        return None

    def check_add(self, args: list[str]) -> dict | None:
        paths = [a for a in args if not a.startswith("-")]
        everything = not paths or any(a in ("-A", "--all", "-u", "--update") for a in args) or "." in paths
        candidates = list(paths)
        if everything:
            listed = _git(self.workspace, "ls-files", "--others", "--modified", "--exclude-standard")
            candidates += listed.stdout.splitlines()
        risky = sorted({p for p in candidates if private_name(p) and not is_ignored(self.workspace, p)
                        and not allowed(self.workspace, p)})
        if risky:
            return self.block(
                f"`git add` would stage {', '.join(risky[:5])}, which usually holds private keys or passwords. "
                "Add it to .gitignore, or ask the user whether it really belongs in the repository."
            )
        return None

    def check_commit(self, args: list[str]) -> dict | None:
        if any(a == "--all" or (a.startswith("-") and not a.startswith("--") and "a" in a[1:].split("m")[0])
               for a in args):  # -a, -am "msg": commits every tracked change, staged or not
            staged = _git(self.workspace, "diff", "HEAD", "--no-ext-diff", "--no-textconv", "-U0").stdout
        else:
            staged = _git(self.workspace, "diff", "--cached", "--no-ext-diff", "--no-textconv", "-U0").stdout
        hits, current, line = [], "", 0
        for text in staged.splitlines():
            if text.startswith("+++ "):
                current = text[6:] if text.startswith("+++ b/") else ""
            elif text.startswith("@@"):
                m = re.search(r"\+(\d+)", text)
                line = int(m.group(1)) if m else 0
            elif text.startswith("+") and current:
                if not allowed(self.workspace, current):
                    for _, what in find_secrets(text[1:]):
                        hits.append(f"{current}:{line} ({what})")
                line += 1
        if hits:
            return self.block(
                f"the commit would include what looks like a real secret: {', '.join(hits[:5])}. Take it out "
                "(environment variable or git-ignored file), stage again, then commit. Ask the user if it's meant to be there."
            )
        return None


class SecretGuard(Plugin):
    name = "secret-guard"

    def __init__(self):
        self.guards: dict[Path, Guard] = {}
        self.workspace: Path | None = None

    def tools(self, workspace: Path) -> list[Tool]:
        self.workspace = Path(workspace).resolve()
        return []

    def guard(self) -> Guard | None:
        if self.workspace is None:
            return None
        return self.guards.setdefault(self.workspace, Guard(self.workspace))

    def system_prompt(self, workspace: Path) -> str | None:
        return ("Never write real keys, tokens or passwords into files git tracks; read them from environment "
                "variables or a git-ignored file. A secret-guard plugin blocks it if you try.")

    def before_tool_call(self, name: str, arguments: dict) -> dict | None:
        guard = self.guard()
        if guard is None or not isinstance(arguments, dict):
            return None
        try:
            if name == "write_file":
                return guard.check_file(str(arguments.get("path") or ""), [arguments.get("content")])
            if name == "edit_file":
                texts = [arguments.get("new_text")]
                edits = arguments.get("edits")
                if isinstance(edits, list):
                    texts += [e.get("new_text") for e in edits if isinstance(e, dict)]
                return guard.check_file(str(arguments.get("path") or ""), texts)
            if name == "run_shell":
                return guard.check_shell(str(arguments.get("command") or ""))
        except (OSError, subprocess.SubprocessError):
            return None  # git missing or stuck: don't stand in the way
        return None


PLUGIN = SecretGuard()
