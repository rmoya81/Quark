from __future__ import annotations

import argparse
import atexit
import json
import os
import sys
import time
from pathlib import Path

from . import __version__, config
from .agent import Agent, DEFAULT_SYSTEM_PROMPT
from .commands import (
    format_tree,
    is_routed_message,
    run_builtin_command,
    run_user_shell,
    shell_context,
    model_command,
    parse_clone_argument,
    parse_fork_argument,
    read_dir_command,
)
from .compact import summarize_abandoned_branch
from .i18n import is_yes, model_name, momentum_line, number, provider_name as display_provider, say, tr, yes_no
from .lazy import lazy_import
from .momentum import GLYPH as MOMENTUM_GLYPH, MODE as MOMENTUM_MODE, limits_from_args as momentum_limits, mode_line
from .pricing import estimate_cost
from .providers import OLLAMA_DEFAULT_BASE_URL, PROVIDER_NAMES, get_provider
from .session import Session, validate_name, workspace_dir
from .tools import default_registry
from .user_commands import command_roots, discover_commands, render_command

httpx = lazy_import("httpx")  # imported on first use, not at start: see quark/lazy.py


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="quark",
        # The usage line names the shape, not all 40 options: they're listed below it.
        usage="quark [options] [<command> ...]",
        description="Quark: a lightning-fast micro-agent.",
        epilog=(
            "start here:\n"
            "  quark                        chat in this folder\n"
            "  quark chat \"fix the tests\"   one message, then exit (--json for scripts)\n"
            "  quark init                   choose a provider and a model\n"
            "  quark web                    in the browser; quark web --pair for a phone\n"
            "  quark <command> --help       more about one command"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"quark {__version__}")
    parser.add_argument(
        "--provider",
        default=None,
        # Not restricted to PROVIDER_NAMES via `choices`: a plugin can register one
        # more (see Plugin.providers()), and that name isn't known until plugins are
        # loaded, well after argument parsing. get_provider() rejects an unknown one.
        help=(
            f"LLM provider to use: one of {', '.join(PROVIDER_NAMES)}, or one a loaded plugin "
            "registers (default: from `quark init`, QUARK_PROVIDER, or 'anthropic'). "
            "'ollama' talks to a local Ollama instance (no API key needed)."
        ),
    )
    parser.add_argument("--model", default=None, help="Model name (defaults per provider, or from `quark init`).")
    parser.add_argument(
        "--api-key",
        default=None,
        help="API key override (not required for --provider ollama).",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help=(
            "Override the API base URL (also QUARK_BASE_URL). Useful for --provider ollama "
            f"(default {OLLAMA_DEFAULT_BASE_URL}) or any other OpenAI-compatible endpoint."
        ),
    )
    parser.add_argument(
        "--region",
        default=None,
        help=(
            "Region for --provider bedrock (AWS, also AWS_REGION/AWS_DEFAULT_REGION, default us-east-1) "
            "or --provider vertex (GCP, also VERTEX_REGION, default us-east5)."
        ),
    )
    parser.add_argument(
        "--vertex-project",
        default=None,
        help="GCP project id for --provider vertex (also VERTEX_PROJECT).",
    )
    parser.add_argument(
        "--request-timeout",
        type=float,
        default=None,
        help=(
            "Seconds to wait for the model's next bytes (default 3600, also QUARK_REQUEST_TIMEOUT, "
            "or request_timeout in ~/.quark/config.json). Slow local models need more than a few minutes."
        ),
    )
    parser.add_argument(
        "--effort",
        choices=["low", "medium", "high"],
        default=None,
        help="Reasoning effort for models that support it (OpenAI-compatible `reasoning_effort`, "
        "Anthropic `output_config.effort`). Default: the model's own.",
    )
    parser.add_argument(
        "--max-agents",
        type=int,
        default=None,
        help=(
            "How many side agents (spawn_agent) may run at the same time when the model asks for "
            "several at once and they don't need approval (also QUARK_MAX_AGENTS, or max_agents in "
            "~/.quark/config.json). Default 4, at most 64; fewer start when the disk can't hold "
            "that many copies of the project."
        ),
    )
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=None,
        help=(
            "Maximum output tokens per reply (also QUARK_MAX_TOKENS, or max_tokens in "
            "~/.quark/config.json). Default: 32000 for Anthropic, the server's default otherwise."
        ),
    )
    parser.add_argument(
        "--no-images",
        dest="images",
        action="store_const",
        const=False,
        default=None,
        help="The model is text-only: don't send @image attachments (also QUARK_IMAGES=0, or images: false in ~/.quark/config.json).",
    )
    parser.add_argument(
        "--audio",
        choices=["on", "off", "auto"],
        default=None,
        help=(
            "Whether the model hears audio that MCP tools return (OpenAI-compatible servers only; "
            "also QUARK_AUDIO, or audio in ~/.quark/config.json). auto (default): on for models "
            "named *audio*/*omni* and Gemini. Otherwise audio is transcribed with the voice-note "
            "engine when one is set up, or the model is told it wasn't heard."
        ),
    )
    parser.add_argument("--session", default="default", help="Session name for persistent history.")
    parser.add_argument("--system", default=None, help="Custom system prompt.")
    parser.add_argument(
        "--workspace",
        default=None,
        help="Directory the file tools are confined to (default: from `quark init`, else current directory).",
    )
    parser.add_argument(
        "--read-dir",
        action="append",
        default=None,
        metavar="DIR",
        help=(
            "Extra directory the model may read, list and search but never change (repeatable). "
            "Also QUARK_READ_DIRS, or read_dirs in ~/.quark/config.json; /read-dir changes it in a session."
        ),
    )
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        default=None,
        help="Enable the run_shell tool, asking before each command (same as --shell-mode ask).",
    )
    parser.add_argument(
        "--shell-mode",
        default=None,
        choices=list(config.SHELL_MODES),
        help=(
            "run_shell permissions: off (default, tool hidden), ask (approve each command), "
            "auto (run without asking). Also QUARK_SHELL_MODE, or shell_mode in ~/.quark/config.json."
        ),
    )
    parser.add_argument(
        "--edit-mode",
        default=None,
        choices=list(config.EDIT_MODES),
        help=(
            "Changes to files: auto (default, the agent writes, edits and deletes in the workspace "
            "without asking; /undo takes it back) or ask (approve each change, shown first). Also "
            "QUARK_EDIT_MODE, or edit_mode in ~/.quark/config.json."
        ),
    )
    parser.add_argument(
        "--skills-mode",
        default=None,
        choices=list(config.SHELL_MODES),
        help=(
            "Skills from ~/.quark/skills, ./skills and ./.agents/skills: off (default), ask "
            "(approve each load) or auto. Also QUARK_SKILLS_MODE, or skills_mode in the saved config."
        ),
    )
    parser.add_argument(
        "--mcp-mode",
        default=None,
        choices=list(config.SHELL_MODES),
        help=(
            "MCP servers from ~/.quark/mcp.json: off (default), ask (approve each call) or auto. "
            "Also QUARK_MCP_MODE, or mcp_mode in the saved config."
        ),
    )
    parser.add_argument(
        "--mcp-code-mode",
        action="store_true",
        default=None,
        help=(
            "Offer MCP tools as a single run_mcp_code tool (the model writes a short Python "
            "script calling them as functions) instead of one JSON-schema tool per remote MCP "
            "tool, to cut context overhead when many MCP tools are configured. Off by default. "
            "Each underlying MCP call still goes through --mcp-mode's own approval. Also "
            "QUARK_MCP_CODE_MODE, or mcp_code_mode in the saved config."
        ),
    )
    parser.add_argument(
        "--shell-sandbox",
        action="store_true",
        default=None,
        help=(
            "Confine run_shell's writes to the workspace: bubblewrap (bwrap) on Linux when "
            "it's installed, Seatbelt (sandbox-exec) on macOS, low integrity on Windows. The whole filesystem stays "
            "readable, just not writable outside the workspace (network is unaffected unless "
            "--shell-network off). Falls back to unsandboxed if no sandbox is available. Off by "
            "default. Also QUARK_SHELL_SANDBOX, or shell_sandbox in the saved config."
        ),
    )
    parser.add_argument(
        "--shell-network",
        choices=["on", "off"],
        default=None,
        help=(
            "Whether run_shell commands may use the network (default on). off runs every "
            "command sandboxed (implies --shell-sandbox) with no network access; if no sandbox "
            "can cut it (none installed, or Windows), commands are refused rather than run with "
            "the network. Also "
            "QUARK_SHELL_NETWORK, or shell_network in the saved config."
        ),
    )
    parser.add_argument(
        "--shell-allow-domain",
        action="append",
        default=None,
        metavar="DOMAIN",
        help=(
            "Let run_shell commands reach only these domains (and their subdomains), through a "
            "filtering proxy; everything else is refused. Repeat it or separate with commas. "
            "Presets: @python, @node, @github, @gitlab, @rust, @go, @dev (all of them). Implies "
            "--shell-sandbox; if no sandbox is available, commands are refused. --shell-network "
            "off still cuts everything. Also QUARK_SHELL_ALLOW_DOMAINS, or shell_allow_domains "
            "in the saved config."
        ),
    )
    parser.add_argument(
        "--shell-allow-path",
        action="append",
        default=None,
        metavar="PATH",
        help=(
            "A path outside the workspace that sandboxed run_shell commands may always write to "
            "(a cache, a build folder). Repeatable. Without it, a command that needs one asks "
            "for that path and you approve it for that command. Credentials (~/.ssh, ...) and "
            "Quark's own folder are never opened. Also QUARK_SHELL_ALLOW_PATHS, or "
            "shell_allow_paths in the saved config."
        ),
    )
    parser.add_argument(
        "--lsp",
        choices=["auto", "off"],
        default=None,
        help=(
            "Language servers (pyright, typescript-language-server, rust-analyzer, gopls, "
            "clangd...) already installed on your PATH: auto (default) appends their errors to "
            "every write_file/edit_file and adds find_definition/find_references; off never "
            "starts one. Also QUARK_LSP, or lsp in the saved config; add servers under "
            "lsp_servers."
        ),
    )
    parser.add_argument(
        "--subagents-mode",
        default=None,
        choices=list(config.SHELL_MODES),
        help=(
            "spawn_agent tool, which delegates a bounded sub-task to a short-lived side agent in "
            "its own git worktree (or a plain copy outside a git repo): off (default), ask "
            "(approve each spawn) or auto. Also QUARK_SUBAGENTS_MODE, or subagents_mode in the "
            "saved config."
        ),
    )
    parser.add_argument(
        "--plugins-mode",
        default=None,
        choices=list(config.SHELL_MODES),
        help=(
            "Python plugins (*.py under ~/.quark/plugins/ or ./.agents/plugins/, each registering "
            "its own Tool subclasses): off (default), ask (approve by filename before importing "
            "any of them) or auto. A plugin's code runs in Quark's own process the moment it's "
            "imported, with no per-call approval possible, so only enable this for plugins you "
            "wrote or fully trust. Also QUARK_PLUGINS_MODE, or plugins_mode in the saved config."
        ),
    )
    parser.add_argument(
        "--minimal-tools",
        action="store_true",
        default=None,
        help=(
            "Register only read_file and list_dir (read-only), for the smallest tool-schema "
            "footprint (also QUARK_MINIMAL_TOOLS=1, or set in `quark init`). Takes precedence "
            "over --progressive-tools."
        ),
    )
    parser.add_argument(
        "--no-memory",
        action="store_true",
        default=None,
        help=(
            "Don't read or keep the memory between sessions (~/.quark/memory; also "
            "QUARK_MEMORY=0, or \"memory\": false in ~/.quark/config.json)."
        ),
    )
    parser.add_argument(
        "--no-checkpoints",
        action="store_true",
        default=None,
        help=(
            "Don't snapshot the workspace's files before the agent changes them, so /rewind and "
            "/undo only rewind the conversation (also QUARK_CHECKPOINTS=0, or \"checkpoints\": false "
            "in ~/.quark/config.json)."
        ),
    )
    parser.add_argument(
        "--progressive-tools",
        action="store_true",
        default=None,
        help=(
            "Start with read_file/list_dir plus a cheap request_more_tools tool; the model "
            "unlocks write_file/edit_file/delete_file itself if it needs them (also "
            "QUARK_PROGRESSIVE_TOOLS=1, or set in `quark init`)."
        ),
    )
    parser.add_argument(
        "--plan",
        action="store_true",
        help=(
            "Start in Plan mode: the model can only read, list and search files and "
            "proposes changes instead of making them. Switch with /plan and /build."
        ),
    )
    parser.add_argument(
        "--max-steps",
        type=int,
        default=None,
        help="Most model requests in one Build or Plan turn before Quark stops it (default 120, or QUARK_MAX_STEPS). Momentum has its own limits.",
    )
    parser.add_argument(
        "--momentum",
        action="store_true",
        help=(
            "Start in Momentum mode: the model works on its own until the task is done (it doesn't "
            "stop to ask whether to go on) and the check passes (Quark runs it), within the limits "
            "below. Commands that run in the sandbox go ahead without asking (network only to "
            "package registries and code hosts, no tokens); the rest are refused. "
            "Switch with /momentum, /build and /plan."
        ),
    )
    parser.add_argument(
        "--momentum-steps",
        type=int,
        default=None,
        help='Momentum mode: most model requests in a row with no file changed before the turn stops (default 120; a run still changing files goes on, up to 10 times that; also "momentum": {"steps"} in ~/.quark/config.json).',
    )
    parser.add_argument(
        "--momentum-minutes",
        type=float,
        default=None,
        help="Momentum mode: most minutes one turn may run, 0 for no limit (default 60).",
    )
    parser.add_argument(
        "--momentum-cost",
        type=float,
        default=None,
        help="Momentum mode: most dollars one turn may spend, for models with a known price (default: no limit).",
    )
    parser.add_argument(
        "--momentum-proof",
        action="store_true",
        default=None,
        help=(
            "Momentum mode: before finishing, back each requirement of the request with a test "
            "Quark checks (slower; it solved fewer benchmark tasks than without)."
        ),
    )
    parser.add_argument(
        "--no-stream",
        action="store_true",
        help="Disable streaming output; print the full reply once it's ready.",
    )
    parser.add_argument(
        "--compact-threshold",
        type=int,
        default=None,
        help=(
            "Estimated token count that triggers summarizing older turns (default 20000, "
            "also QUARK_COMPACT_THRESHOLD, or set in `quark init`). 0 disables compaction."
        ),
    )
    parser.add_argument(
        "--context-window",
        type=int,
        default=None,
        help=(
            "The model's context window in tokens (also QUARK_CONTEXT_WINDOW, or context_window "
            "in ~/.quark/config.json). When set and no threshold is given, compaction starts "
            "once history nears it, leaving room for the reply."
        ),
    )

    parser.add_argument(
        "--profile",
        default=None,
        help=(
            "Start on a named provider profile from \"profiles\" in ~/.quark/config.json instead of "
            "--provider/--base-url; --model, if given, replaces the profile's model for this run. "
            "Switch later with /provider NAME."
        ),
    )
    parser.add_argument(
        "--duo",
        choices=("on", "off"),
        default=None,
        help=(
            "Two models on one conversation: a worker profile does routine turns, an expert "
            "takes hard ones and reviews the worker's edits (\"duo\" in ~/.quark/config.json; "
            "default: on when it names a worker). See /duo."
        ),
    )

    subparsers = parser.add_subparsers(dest="command", title="commands", metavar="<command>")

    chat_parser = subparsers.add_parser("chat", help="Send a message or start an interactive chat.")
    chat_parser.add_argument("message", nargs="*", help="Message to send. Omit for interactive mode.")
    chat_parser.add_argument(
        "--json",
        action="store_true",
        help="Run one turn for a script or CI: every step (reply, tool calls, usage) as one JSON "
        "object per line on stdout. Text piped on stdin is added to the message. Nothing can be "
        "approved, so allow what it needs with --shell-mode auto, --edit-mode auto…",
    )
    # Also after `chat` (`quark chat --json --plan "..."`); SUPPRESS keeps the global --plan otherwise.
    chat_parser.add_argument("--plan", action="store_true", default=argparse.SUPPRESS, help="Same as the global --plan.")

    subparsers.add_parser(
        "tui",
        help="Launch an interactive terminal UI (scrollable history, rendered markdown). "
        "Uses the 'textual' package, installed with Quark.",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Serve the agent over line-delimited JSON on stdin/stdout, for the desktop app "
        "and other front ends (see quark/server.py for the protocol). With --web, the same "
        "as `quark web`.",
    )
    web_parser = subparsers.add_parser(
        "web",
        help="Use Quark from your browser: serves the desktop app's interface on "
        "http://localhost:8765 (local only, with an access token in the printed URL).",
    )
    serve_parser.add_argument(
        "--web", action="store_true", help="Serve the browser interface instead (see `quark web`)."
    )
    for sub in (serve_parser, web_parser):
        sub.add_argument("--port", type=int, default=8765, help="Port for the web interface (default 8765).")
        sub.add_argument(
            "--host",
            default="127.0.0.1",
            help="Address to listen on (default 127.0.0.1, this computer only). "
            "0.0.0.0 exposes the agent to your network: anyone with the URL can use it.",
        )
        sub.add_argument(
            "--allow-host",
            action="append",
            metavar="NAME",
            help="Also accept requests addressed to this host name, for a trusted proxy on this "
            "computer such as `tailscale serve`. Give the name only, as the browser shows it: any port is accepted, "
            "wildcards and URLs are not. Repeatable. "
            'Added to "web_allow_hosts" in ~/.quark/config.json. The access token is still needed.',
        )
        sub.add_argument(
            "--idle-exit",
            type=float,
            metavar="MINUTES",
            help="Stop the web server after this long without a page open (default: never).",
        )
        sub.add_argument(
            "--max-answering",
            type=int,
            metavar="N",
            help="How many conversations a page may have answering at once (default 3, or "
            '"web_max_answering" in ~/.quark/config.json). Each one is a Quark process of its own '
            "(about 35-40 MB). Over plain http a browser keeps 6 connections per site, so there it's at most 4.",
        )
        sub.add_argument("--open", action="store_true", help="Open the interface in the default browser.")
        sub.add_argument(
            "--new-token",
            action="store_true",
            help="Make a new access token before starting (kept in ~/.quark/web-token): every browser "
            "and phone signed in with the old one, or with a device key, is signed out and needs the new URL or QR.",
        )
        sub.add_argument(
            "--devices",
            action="store_true",
            help="List the devices (phones, other browsers) signed in with a key of their own, and exit.",
        )
        sub.add_argument(
            "--revoke",
            metavar="ID",
            help="Sign out one device for good (its id from --devices; `all` for every one), and exit. "
            "A running `quark web` cuts it off at once.",
        )
        sub.add_argument(
            "--pair",
            action="store_true",
            help="Print a pairing link from the `quark web` running on --port (what the QR of \"Open on your "
            "phone\" carries: works once, for 5 minutes), and exit. For a script that shows it as a QR.",
        )
        sub.add_argument(
            "--relay",
            metavar="URL|off",
            help="Also let phones in through a Quark relay (wss://...; see `quark relay`), without "
            "Tailscale or an open port. End-to-end encrypted: the relay can't read anything. "
            'Saved as "web_relay" in ~/.quark/config.json; `off` stops it. Needs the relay extra.',
        )
        sub.add_argument(
            "--notify",
            metavar="new|URL|off",
            help="Push notices to your phone through ntfy when a task finishes or needs your OK and no "
            "screen shows it: `new` makes a secret topic on ntfy.sh, a URL uses that topic (your own "
            'server too), `off` stops them. Saved as "web_notify" in ~/.quark/config.json; then exits.',
        )

    login_parser = subparsers.add_parser(
        "login",
        help="Sign in with your ChatGPT plan instead of an API key (`quark login chatgpt`; "
        "then --provider chatgpt). Opens the browser.",
    )
    login_parser.add_argument("service", nargs="?", choices=["chatgpt"], default="chatgpt", help="Only chatgpt for now.")
    login_parser.add_argument("--status", action="store_true", help="Show who is signed in, without signing in.")
    login_parser.add_argument(
        "--new-account", action="store_true", help="Add another ChatGPT account instead of signing in to the saved one."
    )
    login_parser.add_argument("--port", type=int, default=None, help="Local port for the sign-in redirect (default 1455).")
    login_parser.add_argument("--no-browser", action="store_true", help="Only print the sign-in address.")
    login_parser.add_argument(
        "--paste",
        action="store_true",
        help="Browser on another machine: after approving, paste the address the browser ended on "
        "(it fails to load; that's expected).",
    )
    logout_parser = subparsers.add_parser("logout", help="Sign out of ChatGPT (revokes Quark's access).")
    logout_parser.add_argument("service", nargs="?", choices=["chatgpt"], default="chatgpt")

    subparsers.add_parser(
        "ocr-server",
        help="Run Quark's OCR MCP server on stdin/stdout (scanned PDFs and images, with Tesseract). "
        "Add it with `quark mcp add ocr`; see quark/mcp_ocr.py.",
    )

    subparsers.add_parser(
        "acp",
        help="Run as an Agent Client Protocol agent on stdin/stdout, so editors such as Zed, "
        "JetBrains IDEs and Neovim can use Quark (see docs/editors.md).",
    )

    telegram_parser = subparsers.add_parser(
        "telegram",
        help="Talk to Quark from Telegram: replies, tool calls and approvals in a private chat "
        "with your own bot (pair it first with `quark telegram pair`).",
    )
    telegram_sub = telegram_parser.add_subparsers(dest="telegram_command")
    telegram_pair = telegram_sub.add_parser(
        "pair", help="Save the bot token and allow your Telegram account (sends you a one-time code)."
    )
    telegram_pair.add_argument("--token", default=None, help="Bot token from @BotFather (otherwise asked).")

    from .voice import add_parser as add_voice_parser

    add_voice_parser(subparsers)

    subparsers.add_parser(
        "init",
        help="Interactive first-run setup (provider, model, workspace, tool mode). "
        "Saved to ~/.quark/config.json; re-run anytime to redo it.",
    )

    from .updates import add_parser as add_update_parser

    add_update_parser(subparsers)

    eval_parser = subparsers.add_parser(
        "eval",
        help="Run reproducible behavior checks against the configured model (sends real API requests).",
    )
    eval_parser.add_argument(
        "--live", action="store_true", help="Actually run the tasks; without it, only list them."
    )
    eval_parser.add_argument("--task", action="append", help="Run only this task (repeatable).")

    from .schedule import add_parser as add_schedule_parser

    add_schedule_parser(subparsers)
    from .tasks import add_parser as add_task_parser

    add_task_parser(subparsers)
    from .relay import add_parser as add_relay_parser

    add_relay_parser(subparsers)

    sessions_parser = subparsers.add_parser("sessions", help="Manage stored sessions.")
    sessions_sub = sessions_parser.add_subparsers(dest="sessions_command")
    sessions_sub.add_parser("list", help="List saved sessions.")
    export_parser = sessions_sub.add_parser(
        "export",
        help="Write a conversation as a web page to share (html), Markdown (to read) or JSON (to import again elsewhere). html and md hide keys and tokens.",
    )
    export_parser.add_argument("name", help="The session's name (see `quark sessions list`).")
    export_parser.add_argument("--format", choices=("html", "md", "json"), default=None, help="Default: from -o's extension, else md.")
    export_parser.add_argument("-o", "--output", default=None, help="File to write (default: print it).")
    export_parser.add_argument("--no-tools", action="store_true", help="html/md: only what each side said, without the tools Quark used.")
    export_parser.add_argument("--lang", choices=("en", "es", "ca"), default=None, help="html/md: language of the page's own words (default: quark web's, else the system's).")
    import_parser = sessions_sub.add_parser("import", help="Add a conversation exported as JSON to this folder's sessions.")
    import_parser.add_argument("path", help="The exported .json file.")
    import_parser.add_argument("--name", default=None, help="Save it under this name (default: its exported name).")
    import_parser.add_argument("--force", action="store_true", help="Overwrite a conversation with the same name.")
    clear_parser = sessions_sub.add_parser("clear", help="Clear a saved session.")
    clear_parser.add_argument("name", nargs="?", default="default")
    fork_parser = sessions_sub.add_parser(
        "fork",
        help="Branch a saved session into a new one, optionally from an earlier point in it "
        "(also /fork in `quark chat`/`quark tui`).",
    )
    fork_parser.add_argument("name", help="Session to branch from.")
    fork_parser.add_argument("new_name", help="Name for the new, independent branch.")
    fork_parser.add_argument(
        "--at",
        type=int,
        default=None,
        help="Keep only the first N messages of 'name' in the new branch (default: all of them).",
    )
    fork_parser.add_argument("--force", action="store_true", help="Overwrite 'new_name' if it already exists.")

    clone_parser = sessions_sub.add_parser(
        "clone",
        help="Copy a saved session's whole active branch into a new, independent one "
        "(also /clone in `quark chat`/`quark tui`).",
    )
    clone_parser.add_argument("name", help="Session to clone.")
    clone_parser.add_argument("new_name", help="Name for the new, independent copy.")
    clone_parser.add_argument("--force", action="store_true", help="Overwrite 'new_name' if it already exists.")

    sessions_sub.add_parser(
        "tree", help="Show how saved sessions branch off each other via fork/clone/rewind (also /tree)."
    )

    rewind_parser = sessions_sub.add_parser(
        "rewind",
        help="Drop a session's last N messages in place, archiving them instead of losing them "
        "(also /rewind in `quark chat`/`quark tui`, which also summarizes the archived branch).",
    )
    rewind_parser.add_argument("name", help="Session to rewind.")
    rewind_parser.add_argument("back", type=int, help="How many of its last messages to drop and archive.")
    rewind_parser.add_argument(
        "--keep-files",
        action="store_true",
        help="Only rewind the conversation; leave the workspace's files as they are now.",
    )

    checkpoints_parser = subparsers.add_parser(
        "checkpoints",
        help="File snapshots Quark takes before the agent changes files (what /rewind and /undo restore).",
    )
    checkpoints_sub = checkpoints_parser.add_subparsers(dest="checkpoints_command")
    checkpoints_list = checkpoints_sub.add_parser("list", help="List the most recent snapshots of this workspace.")
    checkpoints_list.add_argument("-n", type=int, default=20, help="How many to show (default 20).")
    checkpoints_restore = checkpoints_sub.add_parser(
        "restore",
        help="Put this workspace's files back as they were in a snapshot (the current state is snapshotted first).",
    )
    checkpoints_restore.add_argument("id", help="Snapshot id (or a prefix of it), from 'quark checkpoints list'.")

    lsp_parser = subparsers.add_parser(
        "lsp",
        help="Language servers: which the project needs, which are installed, and install the missing ones.",
    )
    lsp_sub = lsp_parser.add_subparsers(dest="lsp_command")
    lsp_install = lsp_sub.add_parser(
        "install",
        help="Install the language server for the project's languages (or the one named), asking first.",
    )
    lsp_install.add_argument("language", nargs="?", help="python, typescript, rust or go. Default: all the project needs.")
    lsp_install.add_argument("-y", "--yes", action="store_true", help="Don't ask (for scripts).")

    sandbox_parser = subparsers.add_parser(
        "sandbox",
        help="Windows: set up the stronger run_shell sandbox (separate accounts; asks for admin once).",
        description=(
            "On Windows, --shell-sandbox works without setup but can only confine file writes. "
            "`quark sandbox setup` asks for administrator rights once and creates two hidden local "
            "accounts that run_shell commands run as: they can't read your home folder, and the "
            "network can be cut (--shell-network off) or limited (--shell-allow-domain). "
            "`quark sandbox remove` takes them away. Nothing to do on Linux or macOS."
        ),
    )
    sandbox_sub = sandbox_parser.add_subparsers(dest="sandbox_command")
    sandbox_sub.add_parser("setup", help="Create the sandbox accounts and the firewall rule (asks for admin).")
    sandbox_sub.add_parser("remove", help="Remove them again (asks for admin).")
    sandbox_sub.add_parser("status", help="Say whether it's set up (the default).")

    permissions_parser = subparsers.add_parser(
        "permissions",
        help="Rules that allow or refuse what the agent asks, per project, without asking you.",
        description=(
            "Rules are TOOL(PATTERN): run_shell(pytest*), edit_file(src/*), files(docs/*), mcp(github.*). "
            "Deny wins over allow. The project's own .quark/permissions.json: its deny rules always count, "
            "its allow rules only after `quark permissions trust`. Without a subcommand: list them."
        ),
    )
    permissions_sub = permissions_parser.add_subparsers(dest="permissions_command")
    for kind, text in (("allow", "Allow it without asking."), ("deny", "Refuse it, even in auto mode.")):
        kind_parser = permissions_sub.add_parser(kind, help=text)
        kind_parser.add_argument("rule", help="TOOL(PATTERN), e.g. 'run_shell(pytest*)'. Quote it for the shell.")
        kind_parser.add_argument("--everywhere", action="store_true", help="For every project, not only this one.")
    permissions_remove = permissions_sub.add_parser("remove", help="Remove one of your rules.")
    permissions_remove.add_argument("rule")
    permissions_sub.add_parser(
        "trust", help="Accept the allow rules in this project's .quark/permissions.json, as the file is now."
    )
    permissions_sub.add_parser("untrust", help="Stop accepting them.")
    permissions_sub.add_parser("list", help="List the rules (the default).")

    usage_parser = subparsers.add_parser(
        "usage",
        help="Token usage and an estimated cost per session, from the provider's own reported counts.",
    )
    usage_parser.add_argument("name", nargs="?", default=None, help="Session name (default: --session, or 'default').")
    usage_parser.add_argument("--all", action="store_true", help="Every saved session in the workspace.")

    plugin_parser = subparsers.add_parser("plugin", help="Write, find, install, list or trust Quark plugins.")
    plugin_sub = plugin_parser.add_subparsers(dest="plugin_command")
    plugin_init_parser = plugin_sub.add_parser(
        "init", help="Write a starter plugin file from a template."
    )
    plugin_init_parser.add_argument("name", help="Plugin name (becomes the filename and class name).")
    plugin_init_parser.add_argument(
        "--user", action="store_true", help="Write to ~/.quark/plugins/ instead of ./.agents/plugins/."
    )
    plugin_init_parser.add_argument("--force", action="store_true", help="Overwrite an existing file.")
    plugin_init_parser.add_argument(
        "--panel",
        action="store_true",
        help="Start from a plugin with a panel of its own (quark web, the desktop app and /panel in the terminal).",
    )
    plugin_install_parser = plugin_sub.add_parser(
        "install", help="Fetch a plugin from a local file, an http(s) URL, or a git repo."
    )
    plugin_install_parser.add_argument(
        "source",
        nargs="+",
        help="A plugin's name in the plugin index (see `quark plugin search`), a local *.py path, an http(s) "
        "URL to one, or a git repo URL (append #path/to/plugin.py if it isn't exactly one *.py file at the "
        "repo's root). Several at once is fine.",
    )
    plugin_install_parser.add_argument("--name", default=None, help="Filename to install as (default: inferred).")
    plugin_install_parser.add_argument(
        "--project", action="store_true", help="Install into ./.agents/plugins/ instead of ~/.quark/plugins/."
    )
    plugin_install_parser.add_argument("--force", action="store_true", help="Overwrite an existing file.")
    plugin_install_parser.add_argument(
        "--index", default=None, help="Plugin index to look a name up in (URL or file; default: Quark's own, or QUARK_PLUGIN_INDEX)."
    )
    plugin_search_parser = plugin_sub.add_parser(
        "search", help="List the plugins in the plugin index (install one with `quark plugin install <name>`)."
    )
    plugin_search_parser.add_argument("words", nargs="*", help="Only plugins whose name or description has these words.")
    plugin_search_parser.add_argument("--index", default=None, help="Plugin index (URL or file).")
    plugin_update_parser = plugin_sub.add_parser(
        "update", help="Reinstall plugins from the index whose file there has changed."
    )
    plugin_update_parser.add_argument("names", nargs="*", help="Only these plugins (default: every one installed from the index).")
    plugin_update_parser.add_argument("--index", default=None, help="Plugin index (URL or file).")
    plugin_update_parser.add_argument(
        "--project", action="store_true", help="Plugins in ./.agents/plugins/ instead of ~/.quark/plugins/."
    )
    plugin_sub.add_parser("list", help="List the plugins found for this folder, and whether they'd load.")
    plugin_trust_parser = plugin_sub.add_parser(
        "trust",
        help="Trust this project's own plugins (./.agents/plugins/) as they are now, so "
        "--plugins-mode auto loads them. Any change to them needs trusting again.",
    )
    plugin_trust_parser.add_argument("--yes", action="store_true", help="Don't ask (they're listed anyway).")
    plugin_sub.add_parser("untrust", help="Stop trusting this project's own plugins.")

    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Manage MCP servers in ~/.quark/mcp.json: add from the catalog or by URL, import, "
        "and log in to remote servers that use OAuth.",
    )
    mcp_sub = mcp_parser.add_subparsers(dest="mcp_command")
    mcp_sub.add_parser("list", help="List the catalog and which of its servers are already configured.")
    mcp_add_parser = mcp_sub.add_parser("add", help="Add a catalog server, or a remote one with --url.")
    mcp_add_parser.add_argument(
        "name", help="Catalog entry name, e.g. 'filesystem' or 'fetch' (any name with --url)."
    )
    mcp_add_parser.add_argument(
        "path", nargs="?", default=None, help="Directory/repository path, for servers that need one."
    )
    mcp_add_parser.add_argument(
        "--url", default=None, help="Add a remote (HTTP) MCP server at this URL instead of a catalog entry."
    )
    mcp_add_parser.add_argument("--force", action="store_true", help="Overwrite an already-configured entry.")
    mcp_add_parser.add_argument(
        "--env",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="An environment variable for a local server (repeatable).",
    )
    mcp_add_parser.add_argument(
        "--header",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="An HTTP header for a remote server, e.g. Authorization=Bearer... (repeatable).",
    )
    mcp_add_parser.epilog = (
        "Any local server: quark mcp add NAME -- COMMAND [ARGS...], e.g. "
        "quark mcp add time -- uvx mcp-server-time"
    )
    mcp_remove_parser = mcp_sub.add_parser("remove", help="Remove a server from ~/.quark/mcp.json.")
    mcp_remove_parser.add_argument("name", help="The server's name in ~/.quark/mcp.json.")
    mcp_import_parser = mcp_sub.add_parser(
        "import",
        help="Import server entries from another tool's MCP config "
        "(Claude Desktop/Code, Cursor: 'mcpServers'; VS Code: 'servers').",
    )
    mcp_import_parser.add_argument("path", help="Path to the other tool's config file.")
    mcp_import_parser.add_argument(
        "--force", action="store_true", help="Overwrite entries already configured under the same name."
    )

    mcp_login_parser = mcp_sub.add_parser(
        "login", help="Authorize Quark with a remote MCP server that uses OAuth (opens the browser)."
    )
    mcp_login_parser.add_argument("name", help="The server's name in ~/.quark/mcp.json.")
    mcp_login_parser.add_argument(
        "--port", type=int, default=None, help="Local port for the login redirect (default 33418)."
    )
    mcp_login_parser.add_argument(
        "--no-browser", action="store_true", help="Only print the authorization URL; don't open a browser."
    )
    mcp_login_parser.add_argument(
        "--paste",
        action="store_true",
        help="Paste the URL the browser ends up on instead of waiting for it "
        "(for a browser on another machine, e.g. over SSH).",
    )
    mcp_logout_parser = mcp_sub.add_parser("logout", help="Forget the stored OAuth tokens for a server.")
    mcp_logout_parser.add_argument("name", help="The server's name in ~/.quark/mcp.json.")

    return parser


def _env_steps() -> int | None:
    """QUARK_MAX_STEPS, for runs nobody watches (the GitHub Action sets it). An environment
    variable rather than a flag so that older Quark versions just ignore it."""
    value = os.environ.get("QUARK_MAX_STEPS", "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else None


def build_agent(args: argparse.Namespace) -> Agent:
    config.load_environment()

    workspace = Path(config.resolve_workspace(args.workspace)).expanduser().resolve()
    plugins_mode = config.resolve_extension_mode("QUARK_PLUGINS_MODE", "plugins_mode", args.plugins_mode)
    minimal_tools = config.resolve_minimal_tools(args.minimal_tools)

    # Loaded here, before the provider, so a plugin-contributed provider can be
    # selected with --provider; passed into default_registry() below instead of
    # letting it load plugins a second time (importing a plugin file runs it).
    from .plugins import load_plugins, mcp_servers_from_plugins, providers_from_plugins

    plugins = load_plugins(workspace, config.CONFIG_DIR, plugins_mode)
    provider_specs = providers_from_plugins(plugins)

    from .routing import Duo, Profiles, build_profile_provider, load_duo_settings, load_profiles

    profile_specs = load_profiles()
    profile_name = getattr(args, "profile", None)
    if profile_name == "main":
        profile_name = None
    if profile_name and profile_name not in profile_specs:
        raise ValueError(
            f"No profile named '{profile_name}' in ~/.quark/config.json"
            + (f" (profiles: {', '.join(profile_specs)})" if profile_specs else "")
        )

    provider_name = config.resolve_provider(args.provider)
    model = config.resolve_model(provider_name, args.model)
    # A plugin provider manages its own credentials (see Plugin.providers()), the
    # same way BedrockProvider reads straight from the environment — it's never
    # asked for a Quark-managed key.
    if provider_name in provider_specs or profile_name:
        api_key = args.api_key or ""
    else:
        api_key = config.resolve_api_key(provider_name, args.api_key)
    base_url = config.resolve_base_url(args.base_url)
    if profile_name:
        spec = dict(profile_specs[profile_name])
        if args.model:  # an explicit --model wins over the profile's, for this run
            spec["model"] = args.model
        provider = build_profile_provider(profile_name, spec, provider_specs)
    else:
        provider = get_provider(
            provider_name,
            api_key=api_key,
            model=model,
            base_url=base_url,
            api_version=config.resolve_azure_api_version(),
            region=config.resolve_region(getattr(args, "region", None)),
            vertex_project=config.resolve_vertex_project(getattr(args, "vertex_project", None)),
            extra=provider_specs,
        )
        provider.timeout = config.resolve_request_timeout(args.request_timeout)
        if config.request_timeout_is_set(args.request_timeout):
            provider.stall_timeout = None
        provider.max_tokens = config.resolve_max_tokens(getattr(args, "max_tokens", None))
        provider.set_effort(getattr(args, "effort", None))
        provider.supports_images = config.resolve_images(getattr(args, "images", None))
        if provider_name == "chatgpt" and not provider.model:
            # No model chosen: the first one the plan lists, so it shows from the start. If
            # that fails (not signed in, offline) the first request says why.
            try:
                provider._ensure_model()
            except Exception:  # noqa: BLE001
                pass
        from .providers.openai import OpenAIProvider

        provider.supports_audio = config.resolve_audio(
            getattr(args, "audio", None),
            provider.model,
            isinstance(provider, OpenAIProvider) and not getattr(provider, "is_ollama", False),
        )
    session = Session(args.session, workspace=workspace)
    shell_mode = config.resolve_shell_mode(args.shell_mode, args.allow_shell)
    progressive_tools = config.resolve_progressive_tools(args.progressive_tools)
    tools = default_registry(
        workspace=workspace,
        allow_shell=shell_mode != "off",
        shell_auto=shell_mode == "auto",
        skills_mode=config.resolve_extension_mode("QUARK_SKILLS_MODE", "skills_mode", args.skills_mode),
        user_dir=config.CONFIG_DIR,
        read_dirs=[Path(d) for d in config.resolve_read_dirs(args.read_dir)],
        minimal=minimal_tools,
        progressive=progressive_tools,
        subagents_mode=config.resolve_extension_mode(
            "QUARK_SUBAGENTS_MODE", "subagents_mode", args.subagents_mode
        ),
        provider=provider,
        plugins_mode=plugins_mode,
        shell_sandbox=config.resolve_shell_sandbox(getattr(args, "shell_sandbox", None)),
        shell_network=config.resolve_shell_network(getattr(args, "shell_network", None)),
        shell_allow_domains=config.resolve_shell_allow_domains(getattr(args, "shell_allow_domain", None)),
        shell_allow_paths=config.resolve_shell_allow_paths(getattr(args, "shell_allow_path", None)),
        plugins=plugins,
        edit_mode=config.resolve_edit_mode(getattr(args, "edit_mode", None)),
    )

    system_prompt = args.system or DEFAULT_SYSTEM_PROMPT
    if not minimal_tools:
        from .lsp import attach_lsp

        if attach_lsp(tools, workspace, config.load_saved_config(), getattr(args, "lsp", None), progressive_tools):
            system_prompt += (
                "\n\nAfter write_file/edit_file on code, a language server's errors for that file "
                "are appended to the result: fix them before moving on."
            )
    if progressive_tools:
        system_prompt += (
            "\n\nTool topics unlock on request (request_tools). If you can already tell from "
            "the task which topics you'll need — editing files, running shell commands, "
            "delegating to agents — request all of them now, in this same first response "
            "alongside your first exploratory calls, instead of waiting until you hit the need."
        )
    if tools.plugins:
        from .plugins import system_prompt_from_plugins

        plugin_guidance = system_prompt_from_plugins(tools.plugins, workspace)
        if plugin_guidance:
            system_prompt += f"\n\n{plugin_guidance}"

    mcp_mode = config.resolve_extension_mode("QUARK_MCP_MODE", "mcp_mode", args.mcp_mode)
    # MCP servers an editor passes over ACP (session/new). They load even when the user's own
    # mcp.json is off, with each call asked about unless MCP mode is auto.
    client_mcp = getattr(args, "extra_mcp_servers", None) or {}
    mcp = None
    if (mcp_mode != "off" or client_mcp) and not minimal_tools:
        from .tools.mcp import load_mcp, print_warnings

        extra = {**mcp_servers_from_plugins(plugins), **client_mcp} if mcp_mode != "off" else dict(client_mcp)
        mcp = load_mcp(
            config.MCP_CONFIG_PATH if mcp_mode != "off" else None,
            mcp_mode if mcp_mode != "off" else "ask",
            tools.evidence,
            code_mode=config.resolve_mcp_code_mode(getattr(args, "mcp_code_mode", None)),
            extra_servers=extra,
        )
        atexit.register(mcp.close)
        print_warnings(mcp)
        for tool in mcp.tools:
            tools.register(tool)
        if mcp.instructions():
            system_prompt += f"\n\nMCP server guidance:\n{mcp.instructions()}"

    context_window = config.resolve_context_window(args.context_window)
    if profile_name and args.context_window is None and profile_specs[profile_name].get("context_window"):
        context_window = int(profile_specs[profile_name]["context_window"])
    profiles = Profiles(provider, context_window, specs=profile_specs, extra=provider_specs)
    if profile_name:
        provider.profile = profile_name
        profiles._built[profile_name] = provider
    duo = None
    duo_settings = load_duo_settings()
    duo_mode = getattr(args, "duo", None) or ("on" if duo_settings.get("worker") and duo_settings.get("enabled", True) is not False else "off")
    if duo_mode == "on":
        if not duo_settings.get("worker"):
            raise ValueError('--duo on needs "duo": {"worker": "PROFILE"} in ~/.quark/config.json (see /duo)')
        duo_settings["enabled"] = True
        duo = Duo.from_settings(profiles, duo_settings)
        if duo.smallest_window():
            # One history for both models: it has to fit the smaller window.
            context_window = duo.smallest_window()
    compact_threshold = config.resolve_compact_threshold(args.compact_threshold, context_window)

    from .memory import attach_memory, combined_context

    memory = None if getattr(args, "no_memory", None) else attach_memory(tools, workspace, minimal=minimal_tools)

    commands = discover_commands(command_roots(workspace, config.CONFIG_DIR))
    checkpoints = None
    if config.resolve_checkpoints(False if getattr(args, "no_checkpoints", None) else None):
        from .checkpoints import CheckpointStore

        checkpoints = CheckpointStore(workspace)

    agent = Agent(
        provider=provider,
        tools=tools,
        session=session,
        system_prompt=system_prompt,
        compact_threshold=compact_threshold,
        mode="plan" if args.plan else (MOMENTUM_MODE if getattr(args, "momentum", False) else "build"),
        context_loader=combined_context(lambda: config.load_project_context(workspace), memory),
        user_commands={command.name.lower(): command for command in commands},
        checkpoints=checkpoints,
    )
    agent.memory = memory
    agent.context_window = context_window
    agent.profiles = profiles
    agent.momentum_limits = momentum_limits(args)
    max_steps = getattr(args, "max_steps", None) or _env_steps()
    if max_steps:
        agent.max_tool_iterations = max(1, max_steps)
    from .hooks import HOOK_QUESTION, Hooks
    from .tools.approval import stdin_approver

    # Hooks from ~/.quark/config.json, and the project's .quark/hooks.json once approved.
    # Each front end replaces the approver with its own way of asking.
    agent.hooks = Hooks(workspace)
    agent.hooks.notify = agent._notify
    agent.hooks.approver = stdin_approver(HOOK_QUESTION, "permissionDecision allow in the hook")
    agent.mcp = mcp
    agent.workspace = workspace
    agent.mcp_mode = mcp_mode if not minimal_tools else "off"
    spawn = tools.get("spawn_agent")
    if spawn is not None and hasattr(spawn, "shell_template"):
        # Named subagents may use a profile (`profile:`) and, when they list Bash, the shell.
        spawn.profiles = profiles
        spawn.shell_template = tools.get("run_shell")
        spawn.set_max_parallel(config.resolve_max_agents(getattr(args, "max_agents", None)))
    if duo is not None:
        agent.attach_duo(duo)
        # Side agents do routine, well-scoped work: the worker runs them.
        spawn = tools.get("spawn_agent")
        if spawn is not None and hasattr(spawn, "provider"):
            spawn.provider = duo.worker
    # What `/task` passes to a background task's own Quark: the options this one was started with.
    from .tasks import global_options

    agent.launch_options = global_options(getattr(args, "argv", None), getattr(args, "command", None))
    return agent


class _ChatTurn:
    """What `quark chat` prints during one turn: the reply as it streams (stdout), each tool call
    on its own line (stderr, so a script reading stdout gets only the answer), and at the end
    whatever part of the final reply never streamed, such as "Stopped: ..." from a safeguard."""

    def __init__(self, stream: bool):
        self.stream = stream
        self.streamed: list[str] = []
        self.after_tools = False  # a blank line between the steps and the answer that follows

    def delta(self, text: str) -> None:
        if self.after_tools and text.strip():
            print(file=sys.stderr, flush=True)
            self.after_tools = False
        if text.startswith("\n\n— "):  # Momentum's closing line, sent on its own
            text = momentum_line(text)
        self.streamed.append(text)
        print(text, end="", flush=True)

    def tool(self, name: str, arguments: dict, output: str | None) -> None:
        from .toolnames import describe_step

        if output is None:
            if self.streamed and not "".join(self.streamed).endswith("\n"):
                print(flush=True)
                self.streamed.append("\n")
            print(_paint(f"  · {describe_step(name, arguments, translate=True)}", DIM), file=sys.stderr, flush=True)
            self.after_tools = True
        elif output.startswith("Error"):
            first = output.strip().splitlines()[0] if output.strip() else output
            print(_paint(f"    ✗ {tr(first[:160], lines=False)}", RED), file=sys.stderr, flush=True)

    def finish(self, reply: str) -> None:
        reply = momentum_line(reply)
        if not self.stream:
            if self.after_tools:
                print(file=sys.stderr)
            print(reply)
            return
        shown = "".join(self.streamed).strip()
        final = reply.strip()
        if not final or shown.endswith(final):
            print()
        elif shown and final.startswith(shown):
            print(final[len(shown):].rstrip())
        elif shown and final.endswith(shown):
            # Only Momentum's closing line streamed; a safeguard wrote what goes before it
            # ("Stopped at the step limit…"): print that part, not the line a second time.
            print("\n" + final[: -len(shown)].rstrip())
        else:
            print(("\n" if shown else "") + final)

    def run(self, agent: Agent, text: str) -> None:
        before = {key: dict(entry) for key, entry in agent.session.usage.items()}
        started = time.monotonic()
        reply = agent.step(text, on_delta=self.delta if self.stream else None, on_tool=self.tool)
        self.finish(reply)
        summary = turn_summary(before, agent.session.usage, time.monotonic() - started)
        print(_paint(f"  ↳ {summary}", DIM), file=sys.stderr, flush=True)


DIM, RED = "2", "31"


def _paint(text: str, code: str, stream=None) -> str:
    """Steps and totals in a quieter tone than the answer, on a terminal only: never into a
    file or a pipe, and never with NO_COLOR set (https://no-color.org) or TERM=dumb."""
    stream = stream or sys.stderr
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return text
    if not (hasattr(stream, "isatty") and stream.isatty()):
        return text
    return f"\033[{code}m{text}\033[0m"


def turn_summary(before: dict, after: dict, seconds: float) -> str:
    """'1,234 in · 56 out · $0.0012 · 3.4 s': what one turn used, from the session's usage
    before and after it (the cost only when the model's price is known)."""
    from .pricing import estimate_cost

    tokens_in = tokens_out = 0
    cost, priced = 0.0, False
    for key, entry in after.items():
        old = before.get(key, {})
        delta_in = int(entry.get("input", 0)) - int(old.get("input", 0))
        delta_out = int(entry.get("output", 0)) - int(old.get("output", 0))
        if delta_in <= 0 and delta_out <= 0:
            continue
        tokens_in, tokens_out = tokens_in + max(0, delta_in), tokens_out + max(0, delta_out)
        price = estimate_cost(key.partition("/")[2], max(0, delta_in), max(0, delta_out))
        if price is not None:
            cost, priced = cost + price, True
    used = f"{number(tokens_in)} in · {number(tokens_out)} out" if tokens_in or tokens_out else "tokens not reported"
    parts = [tr(used)]
    if priced:
        parts.append(f"${cost:,.4f}")
    parts.append(number(round(seconds, 1)) + " s")
    return " · ".join(parts)


_CHAT_HELP = """Commands:
  /plan, /build        switch mode (Plan only reads)
  /momentum            Momentum mode: works on its own until the task is done and checked
  /model [NAME]        list or pick a model;  /provider, /duo, /context, /rename
  /hooks [trust]       list hooks; approve this project's .quark/hooks.json
  /new [NAME]          start a new conversation (the current one is kept)
  /resume [NAME]       list this folder's conversations, or open one
  /compact [FOCUS]     summarize the history to free context
  /fork, /clone        branch the conversation;  /tree shows the branches
  /rewind N, /undo     go back N messages / the last turn, files included
  /diff                what the last turn changed in the files
  /export [html|md|json]  write this conversation to a file;  /mcp  MCP servers
  /share [PATH]        one web page to send to someone, keys and tokens hidden
  /task WHAT           Momentum in the background on its own branch;  /tasks  how they go
  !COMMAND             run a command here; Quark sees its output with your next message
  /init                write QUARK.md;  /read-dir DIR  add a read-only folder
  @file                attach a file;  exit or Ctrl+D  quit"""


def _print_update_notice() -> None:
    """A newer Quark is out: one line, from what the last check found (never waits for the network)."""
    from .updates import startup_notice

    text = startup_notice()
    if text:
        say(text, file=sys.stderr)


def _switch_chat_session(agent: Agent, text: str) -> str:
    """/new [NAME] and /resume [NAME] in `quark chat`; the conversation left stays saved."""
    from .commands import format_sessions

    command, _, argument = text.partition(" ")
    name = argument.strip().split()[0] if argument.strip() else ""
    directory = agent.session.directory
    if command.lower() == "/resume":
        if not name:
            return format_sessions(Session.tree(directory), current=agent.session.name) + "\nOpen one with /resume NAME."
        if not (directory / f"{name}.json").is_file():
            return f"No saved session '{name}'. /resume lists them."
    else:
        name = name or Session.unused_name(directory)
        if (directory / f"{name}.json").is_file():
            return f"Error: session '{name}' already exists (/resume {name} opens it)."
    try:
        name = validate_name(name)
    except ValueError as exc:
        return f"Error: {exc}"
    previous = agent.session.name if agent.session.path.is_file() else None
    session = Session.__new__(Session)
    session.name, session.directory, session.path = name, directory, directory / f"{name}.json"
    session.messages, session.usage, session.parent = [], {}, None
    session.load()
    agent.session = session
    agent.tools.evidence.clear()
    agent.invalidate_usage()
    kept = f" '{previous}' is kept: /resume {previous} goes back." if previous else ""
    return f"Now in '{name}' ({len(session.messages)} message(s)).{kept}"


def run_chat(args: argparse.Namespace) -> int:
    if getattr(args, "json", False):
        from .headless import run_json_chat

        return run_json_chat(args, build_agent, config.resolve_provider(args.provider))
    agent = build_agent(args)
    stream = not args.no_stream
    provider_name = config.resolve_provider(args.provider)
    # Notices (a duo handover, a context mismatch) show as they happen, not only after the turn.
    agent.on_notice = lambda text: say(f"Note: {text}", file=sys.stderr, flush=True)

    if args.message:
        _ChatTurn(stream).run(agent, " ".join(args.message))
        for notice in agent.pop_notices():
            say(f"Note: {notice}", file=sys.stderr)
        return 0

    say(f"Quark · {model_name(agent.provider.model)} ({display_provider(provider_name)}) · session '{agent.session.name}'")
    say("/help lists the commands, @file attaches a file, !command runs one here; Ctrl+D or 'exit' quits.")
    if agent.user_commands:
        say(f"Your commands: {', '.join('/' + name for name in sorted(agent.user_commands))}")
    _print_update_notice()
    models: list[dict] = []
    pending_shell: list[str] = []  # `!command` outputs that go in front of the next message
    while True:
        try:
            user_input = input({"plan": tr("plan> "), MOMENTUM_MODE: f"{MOMENTUM_GLYPH} "}.get(agent.mode, "> "))
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        command = user_input.strip().lower()
        if command in {"exit", "quit", "/exit"}:
            return 0
        if not command:
            continue
        if command in {"/plan", "/build", f"/{MOMENTUM_MODE}"}:
            agent.mode = command[1:]
            say(mode_line(agent.mode))
            continue
        if command == "/read-dir" or command.startswith("/read-dir "):
            say(read_dir_command(agent.tools.read_roots, user_input.strip()[len("/read-dir"):]))
            continue
        if command == "/model" or command.startswith("/model "):
            models, text = model_command(agent, models, user_input.strip()[len("/model"):])
            say(text)
            continue
        if command == "/init" or command.startswith("/init "):
            _run_init_command(agent, user_input.strip()[len("/init"):].strip())
            continue
        if command == "/fork" or command.startswith("/fork "):
            _run_fork_command(agent, user_input.strip()[len("/fork"):].strip())
            continue
        if command == "/clone" or command.startswith("/clone "):
            _run_clone_command(agent, user_input.strip()[len("/clone"):].strip())
            continue
        if command == "/rewind" or command.startswith("/rewind "):
            _run_rewind_command(agent, user_input.strip()[len("/rewind"):].strip())
            continue
        if command == "/undo" or command.startswith("/undo "):
            _run_rewind_command(agent, user_input.strip()[len("/undo"):].strip(), undo=True)
            continue
        if command == "/tree":
            nodes = Session.tree(agent.session.directory)
            say(format_tree(nodes, current=agent.session.name))
            continue
        if user_input.strip().startswith("!") and len(user_input.strip()) > 1:
            shell_command = user_input.strip()[1:].strip()
            try:
                output = run_user_shell(agent, shell_command)
            except KeyboardInterrupt:
                say("\n[interrupted]")
                continue
            print(output)
            pending_shell.append(shell_context(shell_command, output))
            say("(Quark sees this with your next message.)", file=sys.stderr)
            continue
        if command in {"/help", "/?"}:
            say(_CHAT_HELP)
            continue
        if command == "/new" or command.startswith("/new ") or command == "/resume" or command.startswith("/resume "):
            say(_switch_chat_session(agent, user_input.strip()))
            continue
        if command == "/compact" or command.startswith("/compact "):
            from .compact import compact_now, estimate_tokens

            if not agent.session.messages:
                say("Nothing to compact — the conversation is empty.")
                continue
            before = estimate_tokens(agent.session.messages)
            try:
                agent.session.messages = compact_now(agent.session.messages, agent.provider, user_input.strip()[len("/compact"):].strip())
                agent.session.save()
                agent.invalidate_usage()
                say(f"Compacted: history ~{before:,} → ~{estimate_tokens(agent.session.messages):,} tokens.")
            except Exception as exc:  # noqa: BLE001 - a failed summary shouldn't end the chat
                say(f"Error compacting: {exc}", file=sys.stderr)
            continue
        builtin = run_builtin_command(agent, user_input.strip())
        if builtin is not None:
            say(builtin)
            continue
        if command.startswith("/") and not is_routed_message(user_input):
            custom_name, _, argument = user_input.strip()[1:].partition(" ")
            custom = agent.user_commands.get(custom_name.lower())
            if custom is not None:
                user_input = render_command(custom, argument.strip())
            else:
                say(f"Unknown command: /{custom_name}")
                continue
        if pending_shell:
            user_input = "".join(pending_shell) + user_input
            pending_shell.clear()
        try:
            _ChatTurn(stream).run(agent, user_input)
        except KeyboardInterrupt:
            say("\n[interrupted]")
            continue
        except Exception as exc:  # noqa: BLE001 - one failed request shouldn't end the session
            say(f"\nError: {exc}", file=sys.stderr)
            continue
        for notice in agent.pop_notices():
            say(f"Note: {notice}", file=sys.stderr)


def _run_init_command(agent: Agent, focus: str) -> None:
    from .init_project import InitError, generate_guide

    if agent.mode == "plan":
        say("/init writes a file, so it's not available in Plan mode.")
        return

    def show(name: str, arguments: dict, output: str | None) -> None:
        if output is None:
            print(f"  {name}({', '.join(f'{k}={v!r}' for k, v in arguments.items())})")

    try:
        path = generate_guide(agent, focus, on_tool=show)
    except InitError as exc:
        say(exc)
        return
    say(f"Saved {path.name}.")


def _run_fork_command(agent: Agent, argument: str) -> None:
    try:
        name, keep = parse_fork_argument(agent.session, argument)
    except ValueError as exc:
        say(exc)
        return
    try:
        forked = agent.session.fork(name, keep=keep)
    except (ValueError, FileExistsError) as exc:
        say(f"Error: {exc}")
        return
    agent.session = forked
    agent.invalidate_usage()
    say(f"Forked into session '{name}' ({len(forked.messages)} message(s)) — now continuing there.")


def _run_clone_command(agent: Agent, argument: str) -> None:
    try:
        name = parse_clone_argument(argument)
    except ValueError as exc:
        say(exc)
        return
    try:
        cloned = agent.session.clone(name)
    except (ValueError, FileExistsError) as exc:
        say(f"Error: {exc}")
        return
    agent.session = cloned
    agent.invalidate_usage()
    say(f"Cloned into session '{name}' ({len(cloned.messages)} message(s)) — now continuing there.")


def _run_rewind_command(agent: Agent, argument: str, undo: bool = False) -> None:
    from .checkpoints import describe_rewind, rewind_command

    try:
        result = rewind_command(agent, argument, undo=undo)
    except ValueError as exc:
        say(exc)
        return
    say(describe_rewind(result, undo=undo))
    abandoned = result.abandoned
    if abandoned is None:
        return
    say("Summarizing what was abandoned…")
    try:
        tail = abandoned.messages[len(abandoned.messages) - result.back :]
        summary = summarize_abandoned_branch(tail, agent.provider)
        if summary:
            abandoned.set_abandoned_summary(summary)
            print(summary)
    except Exception as exc:  # noqa: BLE001 - the rewind itself already succeeded
        say(f"(couldn't summarize it: {exc})")


def run_tui(args: argparse.Namespace) -> int:
    try:
        from .tui import QuarkTUI
    except ImportError as exc:
        raise RuntimeError(
            "The TUI needs the 'textual' package. Reinstall Quark or run: pip install textual"
        ) from exc

    agent = build_agent(args)
    provider_name = config.resolve_provider(getattr(args, "provider", None))
    label = f"{provider_name}/{agent.provider.model}"  # the header shows it as people say it
    QuarkTUI(agent=agent, provider_label=label).run()
    return 0


def run_eval(args: argparse.Namespace) -> int:
    from .evaluation import TASKS, run_evaluation

    unknown = [name for name in args.task or [] if name not in TASKS]
    if unknown:
        raise ValueError(f"Unknown task(s): {', '.join(unknown)}. Available: {', '.join(TASKS)}")
    if not args.live:
        say("Tasks: " + ", ".join(TASKS))
        say("Pass --live to run them against the configured provider (this sends real API requests).")
        return 0

    config.load_environment()
    provider_name = config.resolve_provider(args.provider)
    provider = get_provider(
        provider_name,
        api_key=config.resolve_api_key(provider_name, args.api_key),
        model=config.resolve_model(provider_name, args.model),
        base_url=config.resolve_base_url(args.base_url),
        api_version=config.resolve_azure_api_version(),
        region=config.resolve_region(getattr(args, "region", None)),
        vertex_project=config.resolve_vertex_project(getattr(args, "vertex_project", None)),
    )
    provider.timeout = config.resolve_request_timeout(args.request_timeout)
    provider.max_tokens = config.resolve_max_tokens(getattr(args, "max_tokens", None))
    report = run_evaluation(provider, args.task)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] == report["total"] else 1


def run_default(args: argparse.Namespace) -> int:
    """Bare `quark` with no subcommand: launch the interactive TUI, the way
    `claude` does. Falls back to the plain chat loop if the 'tui' extra
    isn't installed, rather than erroring out."""
    try:
        import textual  # noqa: F401
    except ImportError:
        say(
            "Tip: the full interactive UI needs the 'textual' package: pip install textual",
            file=sys.stderr,
        )
        args.message = []
        return run_chat(args)
    return run_tui(args)


def run_init() -> int:
    from .onboarding import run_onboarding

    try:
        run_onboarding()
    except (EOFError, KeyboardInterrupt):
        say("\nSetup cancelled; nothing was saved.", file=sys.stderr)
        return 1
    return 0


def run_permissions(args: argparse.Namespace) -> int:
    from .permissions import Rules, describe, project_path

    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    rules = Rules(workspace)
    command = args.permissions_command or "list"
    try:
        if command in ("allow", "deny"):
            rules.add(command, args.rule, everywhere=args.everywhere)
            say(f"Saved: {command} {args.rule.strip()}" + (" (every project)" if args.everywhere else ""))
            return 0
        if command == "remove":
            if not rules.remove(args.rule):
                say(f"No rule of yours is {args.rule!r} (the project's own file is edited by hand).", file=sys.stderr)
                return 1
            say(f"Removed: {args.rule}")
            return 0
        if command == "trust":
            found = rules.current()["project"]
            if rules.current()["project_file"] is None:
                say(f"This project has no {project_path(workspace)}.", file=sys.stderr)
                return 1
            say(f"Accepting the allow rules in {project_path(workspace)}:")
            for rule in found["allow"] or ["(none)"]:
                say(f"  allow  {rule}")
            rules.trust(True)
            say("If the file changes, they stop counting until you accept them again.")
            return 0
        if command == "untrust":
            rules.trust(False)
            say("The project's allow rules no longer count (its deny rules still do).")
            return 0
    except ValueError as exc:
        say(f"Error: {exc}", file=sys.stderr)
        return 1
    say(describe(rules))
    return 0


def run_checkpoints(args: argparse.Namespace) -> int:
    from .checkpoints import CheckpointError, CheckpointStore

    config.load_environment()
    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    store = CheckpointStore(workspace)
    if not store.enabled:
        say(f"Error: {store.disabled_reason}", file=sys.stderr)
        return 1
    try:
        if args.checkpoints_command == "list":
            entries = store.log(args.n) if store.git_dir.is_dir() else []
            if not entries:
                say(f"No file snapshots for {workspace} yet.")
            for commit, date, label in entries:
                print(f"{commit[:12]}  {date}  {label}")
            return 0
        if args.checkpoints_command == "restore":
            restored = store.restore(store.resolve(args.id))
            if not restored.files:
                say("The files already match that snapshot; nothing changed.")
                return 0
            say(f"Restored {len(restored.files)} file(s):")
            for name in restored.files:
                print(f"  {name}")
            say(f"To undo this: quark checkpoints restore {restored.saved[:12]}")
            return 0
    except CheckpointError as exc:
        say(f"Error: {exc}", file=sys.stderr)
        return 1
    say("Unknown checkpoints command. Use 'list' or 'restore'.")
    return 1


def run_sessions(args: argparse.Namespace) -> int:
    if args.sessions_command == "list":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        from .commands import format_sessions

        say(format_sessions(Session.tree(workspace_dir(workspace))))
        return 0
    if args.sessions_command in ("export", "import"):
        from .export import FORMATS, export_text, hidden_note, import_session
        from .secrets import ShareRedactor

        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        directory = workspace_dir(workspace)
        if args.sessions_command == "import":
            try:
                text = Path(args.path).expanduser().read_text(encoding="utf-8")
                session = import_session(text, directory, name=args.name, force=args.force)
            except (OSError, ValueError, FileExistsError) as exc:
                say(f"Error: {exc}", file=sys.stderr)
                return 1
            say(f"Imported '{session.name}' ({len(session.messages)} message(s)). Open it with --session {session.name} or /resume {session.name}.")
            return 0
        if not (directory / f"{args.name}.json").is_file():
            say(f"Error: no saved session '{args.name}' here (see `quark sessions list`).", file=sys.stderr)
            return 1
        fmt = args.format or (Path(args.output).suffix.lstrip(".").lower() if args.output else "md")
        if fmt not in FORMATS:
            fmt = "md"
        redactor = ShareRedactor.for_machine(workspace)
        text = export_text(Session(args.name, workspace=workspace), fmt, redactor, args.lang, not args.no_tools)
        if args.output:
            Path(args.output).expanduser().write_text(text, encoding="utf-8")
            say(f"Wrote {args.output}. {hidden_note(redactor, fmt)}", file=sys.stderr)
        else:
            sys.stdout.write(text)
            if fmt != "json":
                say(hidden_note(redactor, fmt), file=sys.stderr)
        return 0
    if args.sessions_command == "clear":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        Session(args.name, workspace=workspace).clear()
        say(f"Cleared session '{args.name}'.")
        return 0
    if args.sessions_command == "fork":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        session = Session(args.name, workspace=workspace)
        try:
            forked = session.fork(args.new_name, keep=args.at, force=args.force)
        except (ValueError, FileExistsError) as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        say(f"Forked '{args.name}' into '{args.new_name}' ({len(forked.messages)} message(s)).")
        say(f"Continue it with --session {args.new_name}.")
        return 0
    if args.sessions_command == "clone":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        session = Session(args.name, workspace=workspace)
        try:
            cloned = session.clone(args.new_name, force=args.force)
        except (ValueError, FileExistsError) as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        say(f"Cloned '{args.name}' into '{args.new_name}' ({len(cloned.messages)} message(s)).")
        say(f"Continue it with --session {args.new_name}.")
        return 0
    if args.sessions_command == "tree":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        nodes = Session.tree(workspace_dir(workspace))
        say(format_tree(nodes, current=getattr(args, "session", None) or "default"))
        return 0
    if args.sessions_command == "rewind":
        from .checkpoints import CheckpointStore, describe_rewind, rewind_session

        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        session = Session(args.name, workspace=workspace)
        store = CheckpointStore(workspace) if config.resolve_checkpoints() else None
        try:
            result = rewind_session(session, args.back, store, restore_files=not args.keep_files)
        except ValueError as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        # No live provider here to ask for a summary (unlike /rewind in `quark chat`/`quark tui`) —
        # the archived session is still fully usable, just without one in `quark sessions tree`.
        say(describe_rewind(result).replace("(see /tree)", "(see 'quark sessions tree')"))
        return 0
    say("Unknown sessions command. Use 'list', 'clear', 'fork', 'clone', 'rewind' or 'tree'.")
    return 1


def _print_usage(session: Session) -> None:
    if not session.usage:
        say(f"{session.name}: no recorded usage.")
        return
    say(f"{session.name}:")
    total_cost = 0.0
    any_cost = False
    for key, entry in sorted(session.usage.items()):
        provider_name, _, model = key.partition("/")
        input_tokens, output_tokens, requests = entry["input"], entry["output"], entry["requests"]
        cost = estimate_cost(model, input_tokens, output_tokens)
        if cost is not None:
            total_cost += cost
            any_cost = True
            cost_text = f"${cost:,.4f}"
        elif provider_name == "ollama":
            cost_text = tr("local, no cost")
        else:
            cost_text = tr("cost unknown")
        say(
            f"  {key}: {requests:,} request(s), {input_tokens:,} in + {output_tokens:,} out = "
            f"{input_tokens + output_tokens:,} tokens ({cost_text})"
        )
    if any_cost:
        say(f"  Estimated total: ${total_cost:,.4f} (rough estimate; prices can be out of date)")


def run_usage(args: argparse.Namespace) -> int:
    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    if args.all:
        names = Session.list_sessions(workspace)
        if not names:
            say("No saved sessions.")
            return 0
        for name in names:
            _print_usage(Session(name, workspace=workspace))
        return 0
    name = args.name or getattr(args, "session", None) or "default"
    _print_usage(Session(name, workspace=workspace))
    return 0


def run_plugin(args: argparse.Namespace) -> int:
    from .plugins import install_plugin, plugin_roots, scaffold_plugin

    if args.plugin_command == "init":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        user_root, workspace_root = plugin_roots(workspace, config.CONFIG_DIR)
        directory = user_root if args.user else workspace_root
        try:
            path = scaffold_plugin(args.name, directory, force=args.force, panel=args.panel)
        except (ValueError, FileExistsError) as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        say(f"Wrote {path}")
        if args.panel:
            say("Enable it with --plugins-mode ask (or auto), then make the panel show what you need.")
        else:
            say("Enable it with --plugins-mode ask (or auto), then edit the tool to do something real.")
        if not args.user:
            say("A project's own plugins load in auto mode only once trusted: quark plugin trust.")
        return 0
    if args.plugin_command == "install":
        workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
        user_root, workspace_root = plugin_roots(workspace, config.CONFIG_DIR)
        directory = workspace_root if args.project else user_root
        if args.name and len(args.source) > 1:
            say("Error: --name works with one plugin at a time.", file=sys.stderr)
            return 1
        failed = 0
        for source in args.source:
            try:
                path = install_plugin(source, directory, name=args.name, force=args.force, index=args.index)
            except FileExistsError as exc:
                say(f"Error: {exc}. Add --force to replace it (or `quark plugin update`).", file=sys.stderr)
                failed += 1
                continue
            except ValueError as exc:
                say(f"Error: {exc}", file=sys.stderr)
                failed += 1
                continue
            say(f"Installed {path}")
        if failed < len(args.source):
            say("Enable plugins with --plugins-mode ask (or auto).")
            if args.project:
                say("A project's own plugins load in auto mode only once trusted: quark plugin trust.")
        return 1 if failed else 0
    if args.plugin_command == "search":
        return _plugin_search(args)
    if args.plugin_command == "update":
        return _plugin_update(args)
    if args.plugin_command in ("list", "trust", "untrust"):
        return _plugin_trust_command(args)
    say("Unknown plugin command. Use 'init', 'install', 'search', 'update', 'list', 'trust' or 'untrust'.")
    return 1


def _plugin_search(args: argparse.Namespace) -> int:
    from .plugins import installed_from_index, load_index, plugin_roots

    try:
        entries, where = load_index(args.index)
    except ValueError as exc:
        say(f"Error: {exc}", file=sys.stderr)
        return 1
    words = [w.lower() for w in args.words]
    shown = [e for e in entries if all(w in (e["name"] + " " + str(e.get("description", ""))).lower() for w in words)]
    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    user_root, _ = plugin_roots(workspace, config.CONFIG_DIR)
    installed = installed_from_index(user_root, entries)
    if not shown:
        say("No plugin in the index matches." if words else f"The index at {where} lists no plugins.")
        return 0
    for entry in shown:
        marks = []
        if entry.get("panel"):
            marks.append("panel")
        if entry.get("runs_commands"):
            marks.append("runs commands (asks first)")
        if entry.get("network"):
            marks.append("network")
        state = installed.get(entry["name"])
        if state:
            marks.append("installed" if state == "current" else "installed, update available")
        print(f"{entry['name']}" + (f"  [{', '.join(marks)}]" if marks else ""))
        print(f"    {entry.get('description', '')}")
    say(f"\nInstall one with: quark plugin install <name>   (index: {where})")
    return 0


def _plugin_update(args: argparse.Namespace) -> int:
    from .plugins import fetch_from_index, installed_from_index, load_index, plugin_roots, write_plugin

    try:
        entries, where = load_index(args.index)
    except ValueError as exc:
        say(f"Error: {exc}", file=sys.stderr)
        return 1
    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    user_root, workspace_root = plugin_roots(workspace, config.CONFIG_DIR)
    directory = workspace_root if args.project else user_root
    installed = installed_from_index(directory, entries)
    unknown = [n for n in args.names if n not in installed]
    if unknown:
        say(f"Error: not installed from the index in {directory}: {', '.join(unknown)}", file=sys.stderr)
        return 1
    failed = 0
    for entry in entries:
        name = entry["name"]
        if name not in installed or (args.names and name not in args.names):
            continue
        if installed[name] == "current":
            say(f"{name}: up to date")
            continue
        try:
            write_plugin(fetch_from_index(entry, where), directory, name, True, name)
            say(f"{name}: updated")
        except ValueError as exc:
            failed += 1
            say(f"{name}: {exc}", file=sys.stderr)
    if not installed:
        say(f"No plugins from the index are installed in {directory}.")
    elif args.project and any(installed[n] == "changed" for n in installed):
        say("A project's plugins need trusting again after a change: quark plugin trust.")
    return 1 if failed else 0


def _plugin_trust_command(args: argparse.Namespace) -> int:
    from .plugins import (
        is_project_plugin,
        list_plugin_files,
        plugin_roots,
        project_plugin_files,
        project_plugins_trusted,
        trust_project_plugins,
        untrust_project_plugins,
    )

    workspace = Path(config.resolve_workspace(getattr(args, "workspace", None))).expanduser().resolve()
    user_dir = config.CONFIG_DIR
    mode = config.resolve_extension_mode("QUARK_PLUGINS_MODE", "plugins_mode", None)
    if args.plugin_command == "untrust":
        done = untrust_project_plugins(workspace, user_dir)
        say("No longer trusted." if done else "This project's plugins weren't trusted.")
        return 0
    if args.plugin_command == "list":
        files = list_plugin_files(plugin_roots(workspace, user_dir))
        if not files:
            say("No plugins found (~/.quark/plugins/ or ./.agents/plugins/).")
        trusted = project_plugins_trusted(workspace, user_dir)
        for path in files:
            if is_project_plugin(path, workspace, user_dir):
                state = "project, trusted" if trusted else "project, NOT trusted (quark plugin trust)"
            else:
                state = "yours"
            print(f"{path}  [{state}]")
        say(f"plugins_mode: {mode}" + ("  (nothing loads)" if mode == "off" else ""))
        return 0
    project = project_plugin_files(workspace, user_dir)
    if not project:
        say(f"This project has no plugins of its own ({workspace / '.agents' / 'plugins'}).")
        return 0
    say("This project's plugins run inside Quark with your permissions, without asking each time:")
    for path in project:
        print(f"  {path}  ({path.stat().st_size} bytes)")
    say("Read them first. Any later change to them (a git pull, an edit) needs trusting again.")
    if not args.yes:
        if not sys.stdin.isatty():
            say("No terminal to ask: run it again with --yes once you've read them.", file=sys.stderr)
            return 1
        if not is_yes(input(f"{tr('Trust them?')} {yes_no()} ")):
            say("Not trusted.")
            return 1
    trust_project_plugins(workspace, user_dir)
    say("Trusted. Restart quark web or the bot for them to load.")
    return 0


def run_mcp_catalog(args: argparse.Namespace) -> int:
    from . import mcp_catalog

    if args.mcp_command == "list":
        configured = mcp_catalog.load_configured(mcp_catalog.MCP_CONFIG_PATH)
        for server in mcp_catalog.CATALOG:
            mark = "configured" if server.name in configured else "not configured"
            say(f"{server.name} ({mark}): {server.description}")
        return 0
    if args.mcp_command == "remove":
        if not mcp_catalog.remove_server(args.name, config_path=mcp_catalog.MCP_CONFIG_PATH):
            say(f"No MCP server '{args.name}' in {mcp_catalog.MCP_CONFIG_PATH}.", file=sys.stderr)
            return 1
        say(f"Removed '{args.name}' from {mcp_catalog.MCP_CONFIG_PATH}. It stops with the next Quark start.")
        return 0
    for item in getattr(args, "env", []) + getattr(args, "header", []):
        if not item.partition("=")[0] or "=" not in item:
            say(f"Error: '{item}' should be KEY=VALUE.", file=sys.stderr)
            return 1
    env = dict(item.partition("=")[::2] for item in getattr(args, "env", []))
    headers = dict(item.partition("=")[::2] for item in getattr(args, "header", []))
    if args.mcp_command == "add" and getattr(args, "server_command", None) is not None:
        if args.url or args.path:
            say("Error: give either a command after --, a --url or a catalog entry, not several.", file=sys.stderr)
            return 1
        if not args.server_command:
            say("Error: nothing after --: give the command that starts the server.", file=sys.stderr)
            return 1
        entry = {"command": args.server_command[0], "args": args.server_command[1:]}
        if env:
            entry["env"] = env
        if not mcp_catalog.add_server(args.name, entry, config_path=mcp_catalog.MCP_CONFIG_PATH, force=args.force):
            say(f"'{args.name}' is already configured; pass --force to overwrite it.", file=sys.stderr)
            return 1
        say(f"Added '{args.name}' ({' '.join(args.server_command)}) to {mcp_catalog.MCP_CONFIG_PATH}.")
        say("It starts with the next Quark started with --mcp-mode ask (or auto); /mcp shows how it is doing.")
        return 0
    if args.mcp_command == "add" and args.url:
        if not args.url.startswith(("https://", "http://")):
            say("Error: --url must be an http:// or https:// URL.", file=sys.stderr)
            return 1
        remote = {"url": args.url, **({"headers": headers} if headers else {})}
        if not mcp_catalog.add_server(args.name, remote, config_path=mcp_catalog.MCP_CONFIG_PATH, force=args.force):
            say(f"'{args.name}' is already configured; pass --force to overwrite it.", file=sys.stderr)
            return 1
        say(f"Added '{args.name}' ({args.url}) to {mcp_catalog.MCP_CONFIG_PATH}.")
        say(f"If it needs an account, run: quark mcp login {args.name}")
        return 0
    if args.mcp_command in ("login", "logout"):
        return run_mcp_auth(args)
    if args.mcp_command == "add":
        server = mcp_catalog.find(args.name)
        if server is None:
            names = ", ".join(s.name for s in mcp_catalog.CATALOG)
            say(f"Error: no catalog entry '{args.name}'. Known servers: {names}", file=sys.stderr)
            return 1
        try:
            entry = mcp_catalog.build_entry(server, args.path)
        except ValueError as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        if env:
            entry["env"] = env
        added = mcp_catalog.add_server(
            server.name, entry, config_path=mcp_catalog.MCP_CONFIG_PATH, force=args.force
        )
        if not added:
            say(f"'{server.name}' is already configured; pass --force to overwrite it.", file=sys.stderr)
            return 1
        say(f"Added '{server.name}' to {mcp_catalog.MCP_CONFIG_PATH}.")
        say("Start it with --mcp-mode ask (or auto).")
        return 0
    if args.mcp_command == "import":
        from pathlib import Path

        try:
            added, skipped = mcp_catalog.import_servers(
                Path(args.path).expanduser(), config_path=mcp_catalog.MCP_CONFIG_PATH, force=args.force
            )
        except ValueError as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        if added:
            say(f"Imported into {mcp_catalog.MCP_CONFIG_PATH}: {', '.join(added)}")
        if skipped:
            say(f"Already configured (pass --force to overwrite): {', '.join(skipped)}", file=sys.stderr)
        if not added and not skipped:
            say(f"No importable server entries found in {args.path}.", file=sys.stderr)
            return 1
        if added:
            say("Start them with --mcp-mode ask (or auto).")
        return 0
    say("Unknown mcp command. Use 'list', 'add', 'import', 'login' or 'logout'.")
    return 1


def run_chatgpt_auth(args: argparse.Namespace) -> int:
    """`quark login chatgpt` / `quark logout chatgpt` (see quark/chatgpt_auth.py)."""
    import webbrowser

    from . import chatgpt_auth

    if args.command == "logout":
        try:
            was_in, confirmed = chatgpt_auth.logout()
        except chatgpt_auth.ChatGPTAuthError as exc:
            say(f"Error: {exc}", file=sys.stderr)
            return 1
        if not was_in:
            say("You weren't signed in with ChatGPT.")
        elif confirmed:
            say("Signed out of ChatGPT; Quark's access was revoked.")
        else:
            say(
                "Signed out here, but OpenAI didn't confirm the revocation. To be sure, disconnect "
                "Quark in ChatGPT: Settings > Security and login."
            )
        return 0
    if args.status:
        state = chatgpt_auth.status()
        if not state["signed_in"]:
            say("Not signed in with ChatGPT. Run: quark login chatgpt")
            return 1
        say(f"Signed in with ChatGPT as {state.get('email') or 'an account without email'}.")
        say("Plan use: " + ("allowed" if state["plan_use"] else "NOT allowed (run quark login chatgpt again)"))
        say(f"Manage usage: {chatgpt_auth.USAGE_URL}")
        return 0
    try:
        record = chatgpt_auth.login(
            new_account=args.new_account,
            port=args.port,
            open_browser=None if (args.no_browser or args.paste) else webbrowser.open,
            paste=(lambda: input(tr("Paste the address the browser ended on: "))) if args.paste else None,
        )
    except (chatgpt_auth.ChatGPTAuthError, httpx.HTTPError) as exc:
        say(f"Error: {exc}", file=sys.stderr)
        return 1
    say(f"\nSigned in with ChatGPT as {record.get('email') or 'your account'}.")
    say("You're using your ChatGPT plan: Quark's requests count toward its usage limits.")
    say(f"Manage usage: {chatgpt_auth.USAGE_URL}")
    say("Use it with: quark --provider chatgpt   (or choose ChatGPT plan in `quark init`)")
    return 0


def run_mcp_auth(args: argparse.Namespace) -> int:
    from . import mcp_catalog, mcp_oauth

    store = mcp_oauth.TokenStore()
    if args.mcp_command == "logout":
        if store.remove_server(args.name):
            say(f"Forgot the stored login for '{args.name}'.")
            return 0
        say(f"No stored login for '{args.name}'.", file=sys.stderr)
        return 1
    settings = mcp_catalog.load_configured(mcp_catalog.MCP_CONFIG_PATH).get(args.name)
    if not isinstance(settings, dict):
        say(f"Error: no MCP server '{args.name}' in {mcp_catalog.MCP_CONFIG_PATH}.", file=sys.stderr)
        return 1
    try:
        entry = mcp_oauth.login(
            args.name,
            settings,
            store=store,
            port=args.port,
            open_browser=None if (args.no_browser or args.paste) else mcp_oauth.webbrowser.open,
            paste=(lambda: input(tr("Paste the full URL the browser was sent to: "))) if args.paste else None,
        )
    except (mcp_oauth.OAuthError, httpx.HTTPError) as exc:
        say(f"Error: login to '{args.name}' failed: {exc}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        say("\nLogin cancelled.", file=sys.stderr)
        return 1
    scope = f" (scope: {entry['scope']})" if entry.get("scope") else ""
    refresh = "" if entry.get("refresh_token") else " No refresh token was issued, so you'll log in again when it expires."
    say(f"Logged in to '{args.name}'{scope}. Tokens saved in {store.path}.{refresh}")
    return 0


def _maybe_run_onboarding(command: str | None, args: argparse.Namespace | None = None) -> None:
    """First-ever `chat`/`tui` run with no saved config yet triggers the
    interactive wizard once, so the common flags don't need retyping every
    time. Skipped for scripted/non-interactive use (no tty) so it never
    blocks waiting on input that can't arrive."""
    if command not in (None, "chat", "tui"):
        return
    if getattr(args, "json", False):
        return  # a script reads stdout: never stop to ask
    if config.load_saved_config():
        return
    if args is not None and (getattr(args, "provider", None) or getattr(args, "profile", None)):
        return  # chosen on the command line: nothing to ask
    if not sys.stdin.isatty():
        return
    from .onboarding import run_onboarding

    try:
        run_onboarding()
    except (EOFError, KeyboardInterrupt):
        say("\nSetup cancelled; run `quark init` whenever you want to do it.", file=sys.stderr)
        raise SystemExit(1) from None


def main(argv: list[str] | None = None) -> int:
    from .tools.winsandbox import WINSANDBOX_FLAG

    if argv is None and sys.argv[1:2] == [WINSANDBOX_FLAG]:  # quark.exe running one sandboxed command
        from .tools.winsandbox import main as winsandbox_main

        return winsandbox_main(sys.argv[2:])

    core_args = None
    # Only a core that `quark web` started has this set (webui.CHILD_ENV): checked here so that
    # every other command doesn't import the whole web server just to find out.
    if argv is None and "QUARK_WEB_CORE_ARGS" in os.environ:
        from .webui import child_args

        core_args = child_args()
    if core_args is not None:  # a core that `quark web` started for one browser tab
        from .server import serve

        core_args.web_core = True  # its pages may be phones elsewhere (see Server.m_export)
        return serve(core_args)

    parser = build_parser()
    argv = sys.argv[1:] if argv is None else list(argv)
    # `quark mcp add NAME -- COMMAND ARGS...`: everything after `--` is the server's command
    # line, options included, so argparse never sees it.
    server_command = None
    if "--" in argv:
        cut = argv.index("--")
        head = argv[:cut]
        if any(head[i : i + 2] == ["mcp", "add"] for i in range(len(head) - 1)):
            server_command, argv = argv[cut + 1 :], head
    args = parser.parse_args(argv)
    args.server_command = server_command
    args.argv = argv  # `quark task start` forwards the global options given before it

    try:
        if args.command == "sessions":
            return run_sessions(args)
        if args.command == "checkpoints":
            return run_checkpoints(args)
        if args.command == "lsp":
            from .lsp.command import run_lsp_command

            return run_lsp_command(args)
        if args.command == "relay":
            from .relay import run as run_relay

            return run_relay(args)
        if args.command == "task":
            from .tasks import command as task_command

            return task_command(args)
        if args.command == "schedule":
            from .schedule import run as run_schedule

            return run_schedule(args)
        if args.command == "sandbox":
            from .tools.winusers import command as sandbox_command

            return sandbox_command(args)
        if args.command == "usage":
            return run_usage(args)
        if args.command == "permissions":
            return run_permissions(args)
        if args.command == "plugin":
            return run_plugin(args)
        if args.command in ("login", "logout"):
            return run_chatgpt_auth(args)
        if args.command == "mcp":
            return run_mcp_catalog(args)
        if args.command == "init":
            return run_init()
        if args.command == "eval":
            return run_eval(args)
        if args.command == "update":
            from .updates import cli_update

            return cli_update(args)
        if args.command == "web" or (args.command == "serve" and getattr(args, "web", False)):
            from .webui import serve_web

            return serve_web(args)
        if args.command == "serve":
            from .server import serve

            return serve(args)
        if args.command == "ocr-server":
            from .mcp_ocr import serve as serve_ocr

            return serve_ocr()
        if args.command == "acp":
            from .acp import serve_acp

            return serve_acp(args)
        if args.command == "voice":
            from .voice import run as run_voice

            return run_voice(args)
        if args.command == "telegram":
            from .telegram import run as run_telegram

            return run_telegram(args)
        _maybe_run_onboarding(args.command, args)
        if args.command == "tui":
            return run_tui(args)
        if args.command is None:
            return run_default(args)
        if args.command == "chat":
            return run_chat(args)
    except (RuntimeError, ValueError) as exc:
        say(f"Error: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as exc:
        say(f"Error: {exc.response.status_code} from provider API: {exc.response.text}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        say(f"Error: network request to provider API failed: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
