from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx

from . import config
from .agent import Agent, DEFAULT_SYSTEM_PROMPT
from .providers import OLLAMA_DEFAULT_BASE_URL, PROVIDER_NAMES, get_provider
from .session import Session
from .tools import default_registry


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="quark", description="Quark: a lightning-fast micro-agent.")
    parser.add_argument(
        "--provider",
        default=os.environ.get("QUARK_PROVIDER", "anthropic"),
        choices=list(PROVIDER_NAMES),
        help="LLM provider to use. 'ollama' talks to a local Ollama instance (no API key needed).",
    )
    parser.add_argument("--model", default=None, help="Model name (defaults per provider).")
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
    parser.add_argument("--session", default="default", help="Session name for persistent history.")
    parser.add_argument("--system", default=None, help="Custom system prompt.")
    parser.add_argument(
        "--workspace",
        default=".",
        help="Directory the file tools are confined to (default: current directory).",
    )
    parser.add_argument(
        "--allow-shell",
        action="store_true",
        help="Enable the run_shell tool (also enabled by QUARK_ALLOW_SHELL=1).",
    )
    parser.add_argument(
        "--minimal-tools",
        action="store_true",
        help=(
            "Register only read_file and list_dir (read-only), for the smallest tool-schema "
            "footprint (also enabled by QUARK_MINIMAL_TOOLS=1). Takes precedence over "
            "--progressive-tools."
        ),
    )
    parser.add_argument(
        "--progressive-tools",
        action="store_true",
        help=(
            "Start with read_file/list_dir plus a cheap request_more_tools tool; the model "
            "unlocks write_file/edit_file/delete_file itself if it needs them (also enabled "
            "by QUARK_PROGRESSIVE_TOOLS=1)."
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
            "also QUARK_COMPACT_THRESHOLD). 0 disables compaction."
        ),
    )

    subparsers = parser.add_subparsers(dest="command")

    chat_parser = subparsers.add_parser("chat", help="Send a message or start an interactive chat.")
    chat_parser.add_argument("message", nargs="*", help="Message to send. Omit for interactive mode.")

    subparsers.add_parser(
        "tui",
        help="Launch an interactive terminal UI (scrollable history, rendered markdown). "
        "Requires the 'tui' extra: pip install 'quark-ai[tui]'.",
    )

    sessions_parser = subparsers.add_parser("sessions", help="Manage stored sessions.")
    sessions_sub = sessions_parser.add_subparsers(dest="sessions_command")
    sessions_sub.add_parser("list", help="List saved sessions.")
    clear_parser = sessions_sub.add_parser("clear", help="Clear a saved session.")
    clear_parser.add_argument("name", nargs="?", default="default")

    return parser


def build_agent(args: argparse.Namespace) -> Agent:
    config.load_dotenv()
    model = config.resolve_model(args.provider, args.model)
    api_key = config.resolve_api_key(args.provider, args.api_key)
    base_url = config.resolve_base_url(args.base_url)
    provider = get_provider(args.provider, api_key=api_key, model=model, base_url=base_url)
    session = Session(args.session)

    workspace = Path(args.workspace).expanduser().resolve()
    allow_shell = config.resolve_allow_shell(args.allow_shell)
    minimal_tools = config.resolve_minimal_tools(args.minimal_tools)
    progressive_tools = config.resolve_progressive_tools(args.progressive_tools)
    tools = default_registry(
        workspace=workspace,
        allow_shell=allow_shell,
        minimal=minimal_tools,
        progressive=progressive_tools,
    )

    system_prompt = args.system or DEFAULT_SYSTEM_PROMPT
    project_context = config.load_project_context(workspace)
    if project_context:
        system_prompt = f"{system_prompt}\n\nProject context ({workspace}):\n{project_context}"

    compact_threshold = config.resolve_compact_threshold(args.compact_threshold)

    return Agent(
        provider=provider,
        tools=tools,
        session=session,
        system_prompt=system_prompt,
        compact_threshold=compact_threshold,
    )


def _print_delta(text: str) -> None:
    print(text, end="", flush=True)


def run_chat(args: argparse.Namespace) -> int:
    agent = build_agent(args)
    on_delta = None if args.no_stream else _print_delta

    if args.message:
        reply = agent.step(" ".join(args.message), on_delta=on_delta)
        print(reply if args.no_stream else "")
        return 0

    print(f"Quark chat — session '{args.session}' ({args.provider}). Ctrl+D or 'exit' to quit.")
    while True:
        try:
            user_input = input("> ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if user_input.strip().lower() in {"exit", "quit"}:
            return 0
        if not user_input.strip():
            continue
        reply = agent.step(user_input, on_delta=on_delta)
        print(reply if args.no_stream else "")


def run_tui(args: argparse.Namespace) -> int:
    try:
        from .tui import QuarkTUI
    except ImportError as exc:
        raise RuntimeError(
            "The TUI needs the 'textual' package. Install it with: pip install 'quark-ai[tui]'"
        ) from exc

    agent = build_agent(args)
    label = f"{args.provider}/{agent.provider.model}"
    QuarkTUI(agent=agent, provider_label=label).run()
    return 0


def run_sessions(args: argparse.Namespace) -> int:
    if args.sessions_command == "list":
        names = Session.list_sessions()
        if not names:
            print("No saved sessions.")
        else:
            for name in names:
                print(name)
        return 0
    if args.sessions_command == "clear":
        Session(args.name).clear()
        print(f"Cleared session '{args.name}'.")
        return 0
    print("Unknown sessions command. Use 'list' or 'clear'.")
    return 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "sessions":
            return run_sessions(args)
        if args.command == "tui":
            return run_tui(args)
        if args.command is None or args.command == "chat":
            if args.command is None:
                args.message = []
            return run_chat(args)
    except (RuntimeError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except httpx.HTTPStatusError as exc:
        print(f"Error: {exc.response.status_code} from provider API: {exc.response.text}", file=sys.stderr)
        return 1
    except httpx.HTTPError as exc:
        print(f"Error: network request to provider API failed: {exc}", file=sys.stderr)
        return 1

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
