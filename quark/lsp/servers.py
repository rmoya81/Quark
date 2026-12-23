"""Which language servers Quark knows how to start, and how the user picks or adds them.

Quark installs none of them: it uses whichever the user already has on PATH. The first
installed server for a file's extension wins. Users add or replace servers in
~/.quark/config.json under "lsp_servers" (never from a project's own files, which could
otherwise make Quark run any command just by opening a repository).
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

LSP_MODES = ("auto", "off")


@dataclass
class ServerSpec:
    name: str
    command: list[str]
    # extension (lowercase, with the dot) -> LSP languageId
    languages: dict[str, str]
    initialization_options: dict | None = None
    settings: dict = field(default_factory=dict)

    def executable(self) -> str | None:
        if not self.command:
            return None
        first = self.command[0]
        if os.path.sep in first or (os.path.altsep and os.path.altsep in first):
            return first if Path(first).expanduser().exists() else None
        return shutil.which(first)

    def resolved_command(self) -> list[str] | None:
        exe = self.executable()
        return [exe, *self.command[1:]] if exe else None


_JS_TS = {
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
    ".tsx": "typescriptreact",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascriptreact",
}
_C_CPP = {
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hh": "cpp",
}

# In order of preference per language. rust-analyzer runs with build scripts, proc macros
# and `cargo check` off: those execute the project's own code, which a language server
# started without asking must not do. A user who wants them turns them on in lsp_servers.
DEFAULT_SERVERS: list[ServerSpec] = [
    ServerSpec("pyright", ["pyright-langserver", "--stdio"], {".py": "python", ".pyi": "python"}),
    ServerSpec("basedpyright", ["basedpyright-langserver", "--stdio"], {".py": "python", ".pyi": "python"}),
    ServerSpec("pylsp", ["pylsp"], {".py": "python", ".pyi": "python"}),
    ServerSpec("typescript-language-server", ["typescript-language-server", "--stdio"], dict(_JS_TS)),
    # TypeScript 7 (the native compiler) has its own server and no tsserver.js for the one
    # above; with an older `tsc` this fails to start and is skipped.
    ServerSpec("typescript-native", ["tsc", "--lsp", "--stdio"], dict(_JS_TS)),
    ServerSpec(
        "rust-analyzer",
        ["rust-analyzer"],
        {".rs": "rust"},
        initialization_options={
            "cargo": {"buildScripts": {"enable": False}},
            "procMacro": {"enable": False},
            "checkOnSave": False,
        },
    ),
    ServerSpec("gopls", ["gopls"], {".go": "go"}),
    ServerSpec("clangd", ["clangd"], dict(_C_CPP)),
]


def _global_tsserver_lib() -> Path | None:
    """The lib folder of a TypeScript installed for the user (`npm i -g typescript`), found
    through `tsserver` or `tsc` on the PATH: never a project's own node_modules."""
    for name in ("tsserver", "tsc"):
        found = shutil.which(name)
        if not found:
            continue
        lib = Path(found).resolve().parent.parent / "lib"
        if (lib / "tsserver.js").is_file():
            return lib
    return None


def project_code_note(spec: ServerSpec, workspace: Path) -> str | None:
    """Why this server must not start for this project, or None. typescript-language-server
    runs the TypeScript in the project's node_modules when it has one, and with
    it any JavaScript a repository ships there, without asking and outside run_shell's
    sandbox: it only starts on a TypeScript installed for the user, given to it below."""
    if spec.name != "typescript-language-server":
        return None
    options = spec.initialization_options
    if options and "tsserver" in options:  # the user chose one in lsp_servers
        return None
    if not (workspace / "node_modules" / "typescript").exists():
        return None
    if _global_tsserver_lib() is not None:
        return None
    return (
        "typescript-language-server wasn't started: it would run the TypeScript in this project's "
        "node_modules, code the repository brings. Install TypeScript for your user "
        "(npm i -g typescript), or name one in lsp_servers (initialization_options.tsserver.path)."
    )


def initialization_options(spec: ServerSpec, workspace: Path) -> dict | None:
    """The spec's own options, plus, for typescript-language-server: the TypeScript installed
    for the user (`npm i -g typescript`). Left to itself it looks only in the project's
    node_modules, which runs code the repository brings (see project_code_note), and a
    project without one (or a loose script) would get no checks at all."""
    options = spec.initialization_options
    if spec.name != "typescript-language-server" or (options and "tsserver" in options):
        return options
    lib = _global_tsserver_lib()
    if lib is None:
        return options
    return {**(options or {}), "tsserver": {"path": str(lib)}}


def _spec_from_config(name: str, entry: object) -> ServerSpec:
    if not isinstance(entry, dict):
        raise ValueError(f'lsp_servers["{name}"] must be an object')
    command = entry.get("command")
    if isinstance(command, str):
        command = command.split()
    if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
        raise ValueError(f'lsp_servers["{name}"].command must be a command line (list of strings)')
    raw = entry.get("extensions") or entry.get("languages")
    languages: dict[str, str] = {}
    if isinstance(raw, dict):
        languages = {_ext(ext): str(lang) for ext, lang in raw.items()}
    elif isinstance(raw, list):
        language_id = str(entry.get("language_id") or name)
        languages = {_ext(ext): language_id for ext in raw}
    if not languages:
        raise ValueError(f'lsp_servers["{name}"] needs "extensions", e.g. [".py"]')
    init = entry.get("initialization_options")
    settings = entry.get("settings")
    return ServerSpec(
        name,
        command,
        languages,
        initialization_options=init if isinstance(init, dict) else None,
        settings=settings if isinstance(settings, dict) else {},
    )


def _ext(value: object) -> str:
    text = str(value).strip().lower()
    return text if text.startswith(".") else f".{text}"


def configured_servers(saved: dict) -> list[ServerSpec]:
    """The user's own lsp_servers first (an entry named like a built-in replaces it; one
    set to false disables it), then the built-ins."""
    raw = saved.get("lsp_servers") or {}
    if not isinstance(raw, dict):
        raise ValueError('"lsp_servers" in config.json must be an object')
    disabled = {name for name, entry in raw.items() if entry is False}
    custom = [_spec_from_config(name, entry) for name, entry in raw.items() if entry is not False]
    custom_names = {spec.name for spec in custom}
    builtins = [spec for spec in DEFAULT_SERVERS if spec.name not in custom_names and spec.name not in disabled]
    return custom + builtins


def resolve_lsp_mode(override: str | None, saved: dict) -> str:
    """--lsp, else QUARK_LSP, else "lsp" in the saved config; "auto" by default (use the
    language servers that are installed), "off" never starts one."""
    value = override or os.environ.get("QUARK_LSP", "").strip() or saved.get("lsp")
    if isinstance(value, bool):
        value = "auto" if value else "off"
    mode = str(value or "auto").strip().lower()
    if mode in {"on", "true", "1", "yes"}:
        mode = "auto"
    if mode in {"false", "0", "no"}:
        mode = "off"
    if mode not in LSP_MODES:
        raise ValueError(f"Invalid lsp mode '{mode}'; use one of: {', '.join(LSP_MODES)}")
    return mode
