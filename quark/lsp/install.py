"""Find out which languages a project uses and how to install a language server for them.

Installing is always the user's own package manager (pipx, uv, npm, rustup, go) installing a
published server for the user, run from an empty temporary folder: never anything the project
ships, and never from inside the project, so its .npmrc, pyproject.toml or go.mod can't change
what gets installed. Quark only ever does it after asking (see InstallServerTool).
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from ..tools.cancel import is_cancelled
from .servers import find_program

# extension -> language key
EXTENSIONS = {
    ".py": "python",
    ".pyi": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".js": "typescript",
    ".jsx": "typescript",
    ".mjs": "typescript",
    ".cjs": "typescript",
    ".rs": "rust",
    ".go": "go",
    ".c": "c",
    ".h": "c",
    ".cc": "c",
    ".cpp": "c",
    ".cxx": "c",
    ".hpp": "c",
}
# Files that say what a project is even before it has much code.
MARKERS = {
    "pyproject.toml": "python",
    "setup.py": "python",
    "setup.cfg": "python",
    "requirements.txt": "python",
    "package.json": "typescript",
    "tsconfig.json": "typescript",
    "jsconfig.json": "typescript",
    "Cargo.toml": "rust",
    "go.mod": "go",
    "CMakeLists.txt": "c",
    "compile_commands.json": "c",
}
LANGUAGE_LABELS = {
    "python": "Python",
    "typescript": "TypeScript/JavaScript",
    "rust": "Rust",
    "go": "Go",
    "c": "C/C++",
}
SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", "target",
    "dist", "build", ".tox", ".mypy_cache", ".pytest_cache", "vendor", ".next", ".idea", ".vscode",
}
MAX_SCANNED = 3000
INSTALL_TIMEOUT = 600.0


@dataclass(frozen=True)
class Recipe:
    """One way to install a server: `tool` must be on the PATH; `server` is the executable it
    provides; `warmup` runs once after installing (pip's pyright fetches its Node part then,
    instead of during the first edit)."""

    language: str
    server: str
    tool: str
    command: tuple[str, ...]
    warmup: tuple[str, ...] = ()

    def text(self) -> str:
        return " ".join(self.command)


RECIPES: list[Recipe] = [
    Recipe("python", "pyright-langserver", "pipx", ("pipx", "install", "pyright"), ("pyright", "--version")),
    Recipe("python", "pyright-langserver", "uv", ("uv", "tool", "install", "pyright"), ("pyright", "--version")),
    Recipe("python", "pyright-langserver", "npm", ("npm", "install", "-g", "pyright")),
    Recipe(
        "typescript",
        "typescript-language-server",
        "npm",
        ("npm", "install", "-g", "typescript", "typescript-language-server"),
    ),
    Recipe("rust", "rust-analyzer", "rustup", ("rustup", "component", "add", "rust-analyzer")),
    Recipe("go", "gopls", "go", ("go", "install", "golang.org/x/tools/gopls@latest")),
]
# No package manager Quark can rely on for these: say what to install instead.
MANUAL = {
    "c": "clangd from your system's packages (e.g. apt install clangd, brew install llvm, winget install LLVM.LLVM)",
    "python": "pyright: pipx install pyright, uv tool install pyright or npm install -g pyright",
    "typescript": "npm install -g typescript typescript-language-server (needs Node.js)",
    "rust": "rust-analyzer: rustup component add rust-analyzer",
    "go": "gopls: go install golang.org/x/tools/gopls@latest",
}


def detect_languages(workspace: Path) -> list[str]:
    """Languages of the project, most files first: marker files count as many files, so a
    fresh project is recognised by its pyproject.toml or package.json alone."""
    counts: dict[str, int] = {}
    for name, language in MARKERS.items():
        if (workspace / name).is_file():
            counts[language] = counts.get(language, 0) + 50
    scanned = 0
    for root, dirs, files in os.walk(workspace):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS and not d.startswith(".")]
        for name in files:
            scanned += 1
            language = EXTENSIONS.get(os.path.splitext(name)[1].lower())
            if language:
                counts[language] = counts.get(language, 0) + 1
        if scanned >= MAX_SCANNED:
            break
    return sorted(counts, key=lambda language: -counts[language])


def recipe_for(language: str) -> Recipe | None:
    """The first recipe whose package manager is installed."""
    for recipe in RECIPES:
        if recipe.language == language and _which(recipe.tool):
            return recipe
    return None


def _which(name: str) -> str | None:
    """The package manager or server program: in the PATH's folders or the user's program
    folders, never the project's (see find_program)."""
    return find_program(name, os.environ.get("PATH", "") + os.pathsep + os.pathsep.join(map(str, _user_bins())))


def _user_bins() -> list[Path]:
    """Where these package managers put programs for the user, which may not be on the PATH
    of this process yet (a pipx or go install made just now)."""
    home = Path.home()
    bins = [home / ".local" / "bin", home / ".cargo" / "bin", Path(os.environ.get("GOBIN") or "")]
    gopath = os.environ.get("GOPATH")
    bins.append(Path(gopath) / "bin" if gopath else home / "go" / "bin")
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        if appdata:
            bins.append(Path(appdata) / "npm")
        bins.append(home / ".local" / "bin")
    return [b for b in bins if str(b) not in ("", ".") and b.is_dir()]


def expose_user_bins(executable: str) -> bool:
    """If `executable` is now in one of the user's program folders but not on this process's
    PATH, add that folder, so the server can start without restarting Quark."""
    if find_program(executable):
        return True
    for folder in _user_bins():
        if find_program(executable, str(folder)):
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")
            return True
    return False


def run_install(recipe: Recipe, timeout: float = INSTALL_TIMEOUT) -> tuple[bool, str]:
    """Runs the recipe from an empty temporary folder. Returns (worked, last lines of output)."""
    tool = _which(recipe.tool)
    if tool is None:
        return False, f"{recipe.tool} is not installed"
    command = [tool, *recipe.command[1:]]
    with tempfile.TemporaryDirectory(prefix="quark-lsp-install-") as folder:
        ok, output = _run(command, folder, timeout)
        if ok and not expose_user_bins(recipe.server):
            ok = False
            output += f"\n{recipe.server} was installed but isn't on the PATH; add your package manager's bin folder to it."
        if ok and recipe.warmup:
            warm = _which(recipe.warmup[0])
            if warm:
                _run([warm, *recipe.warmup[1:]], folder, timeout)
    return ok, output


def _run(command: list[str], cwd: str, timeout: float) -> tuple[bool, str]:
    # Output to a file, not a pipe: npm can print more than a pipe holds before it exits.
    log = Path(cwd) / ".quark-install.log"
    try:
        with open(log, "w", encoding="utf-8", errors="replace") as out:
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
            )
            deadline = time.monotonic() + timeout
            while process.poll() is None:
                if is_cancelled() or time.monotonic() > deadline:
                    process.kill()
                    process.wait()
                    return False, "cancelled" if is_cancelled() else f"took longer than {timeout:.0f}s"
                time.sleep(0.2)
    except OSError as exc:
        return False, str(exc)
    output = log.read_text(encoding="utf-8", errors="replace")
    tail = "\n".join(output.strip().splitlines()[-15:])
    return process.returncode == 0, tail
