"""`quark lsp` and `quark lsp install`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .. import config
from ..i18n import is_yes, say, tr, yes_no
from .install import LANGUAGE_LABELS, MANUAL, detect_languages, recipe_for, run_install
from .manager import LspManager
from .servers import configured_servers, resolve_lsp_mode


def run_lsp_command(args: argparse.Namespace) -> int:
    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    saved = config.load_saved_config()
    manager = LspManager(workspace, configured_servers(saved))
    languages = detect_languages(workspace)
    if getattr(args, "lsp_command", None) == "install":
        return _install(args, manager, languages)
    mode = resolve_lsp_mode(getattr(args, "lsp", None), saved)
    say(f"Language servers: {mode}" + (" (--lsp off, QUARK_LSP or \"lsp\" in config.json)" if mode == "off" else ""))
    if not languages:
        say(f"No code Quark has a language server for in {workspace}.")
    for language in languages:
        label = LANGUAGE_LABELS.get(language, language)
        server = _server_for(manager, language)
        if server:
            say(f"  {label}: {server}")
            continue
        recipe = recipe_for(language)
        how = f"quark lsp install {language}  (runs `{recipe.text()}`)" if recipe else f"install {MANUAL.get(language, 'one')}"
        say(f"  {label}: none installed. {how}")
    return 0


def _server_for(manager: LspManager, language: str) -> str | None:
    from .install import EXTENSIONS

    for ext, key in EXTENSIONS.items():
        if key == language:
            candidates = manager.candidates(Path(f"x{ext}"))
            if candidates:
                return candidates[0].name
    return None


def _install(args: argparse.Namespace, manager: LspManager, languages: list[str]) -> int:
    wanted = [args.language.strip().lower()] if args.language else [lang for lang in languages if not _server_for(manager, lang)]
    if not wanted:
        say("Nothing to install: every language in this project already has a server.")
        return 0
    status = 0
    for language in wanted:
        label = LANGUAGE_LABELS.get(language, language)
        if language not in LANGUAGE_LABELS:
            say(f"Unknown language '{language}'; use one of: {', '.join(LANGUAGE_LABELS)}", file=sys.stderr)
            status = 2
            continue
        if args.language and _server_for(manager, language):
            say(f"{label}: {_server_for(manager, language)} is already installed.")
            continue
        recipe = recipe_for(language)
        if recipe is None:
            say(f"{label}: Quark can't install it by itself; install {MANUAL.get(language, 'one')}.")
            status = 1
            continue
        if not args.yes:
            if not sys.stdin.isatty():
                say(f"{label}: no terminal to ask; run it yourself or add --yes: {recipe.text()}", file=sys.stderr)
                status = 1
                continue
            answer = input(tr(f"{label}: install {recipe.server} with `{recipe.text()}`?") + f" {yes_no()} ")
            if not is_yes(answer):
                say("  Skipped.")
                continue
        say(f"  Running {recipe.text()} ...", flush=True)
        ok, output = run_install(recipe)
        if ok:
            say(f"  Installed {recipe.server}.")
        else:
            say(f"  Failed:\n{output}", file=sys.stderr)
            status = 1
    return status
