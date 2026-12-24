#!/usr/bin/env python3
"""Write a benchmark home: the same model and endpoint for every agent.

    python bench/make_home.py --out ~/quark-bench/home-glm --base-url http://127.0.0.1:8790/v1 \\
        --model glm-5.3-flash:cloud

Writes pi's `~/.pi/agent/models.json`, OpenCode's `~/.config/opencode/opencode.json`, Codex's
`~/.codex/config.toml` and Claude Code's `~/.claude/settings.json`, all pointing at
`--base-url` (Claude Code at the same server without `/v1`, where Anthropic's API lives) with
provider id `bench`. Quark takes its endpoint on the command line (`--quark-args`).

The files can hold `--api-key`: keep the directory private and delete it after the run.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

PROVIDER = "bench"


def write_home(
    home: Path,
    base_url: str,
    models: dict[str, str] | str,
    api_key: str = "none",
    context: int = 131072,
    max_output: int = 32000,
) -> None:
    """`models`: one model name for every agent, or {"pi": ..., "opencode": ..., "codex": ..., "claude-code": ...}."""
    pick = (lambda agent: models) if isinstance(models, str) else (lambda agent: models[agent])
    base_url = base_url.rstrip("/")

    pi = home / ".pi" / "agent"
    pi.mkdir(parents=True, exist_ok=True)
    (pi / "models.json").write_text(
        json.dumps(
            {
                "providers": {
                    PROVIDER: {
                        "baseUrl": base_url,
                        "api": "openai-completions",
                        "apiKey": api_key,
                        "models": [{"id": pick("pi"), "contextWindow": context, "maxTokens": max_output}],
                    }
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    opencode = home / ".config" / "opencode"
    opencode.mkdir(parents=True, exist_ok=True)
    (opencode / "opencode.json").write_text(
        json.dumps(
            {
                "$schema": "https://opencode.ai/config.json",
                "providers": {
                    PROVIDER: {
                        "name": "Bench",
                        "package": "@opencode/ai/providers/openai-compatible",
                        "settings": {"baseURL": base_url, "apiKey": api_key},
                        "models": {pick("opencode"): {"name": pick("opencode"), "limit": {"context": context, "output": max_output}}},
                    }
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )

    codex = home / ".codex"
    codex.mkdir(parents=True, exist_ok=True)
    key_line = f'experimental_bearer_token = "{api_key}"\n' if api_key and api_key != "none" else ""
    (codex / "config.toml").write_text(
        f"""model = "{pick("codex")}"
model_provider = "{PROVIDER}"
model_context_window = {context}
web_search = "disabled"

[model_providers.{PROVIDER}]
name = "Bench"
base_url = "{base_url}"
wire_api = "responses"
{key_line}""",
        encoding="utf-8",
    )

    claude = home / ".claude"
    claude.mkdir(parents=True, exist_ok=True)
    model = pick("claude-code")
    root = base_url[: -len("/v1")] if base_url.endswith("/v1") else base_url
    (claude / "settings.json").write_text(
        json.dumps(
            {
                "env": {
                    "ANTHROPIC_BASE_URL": root,
                    "ANTHROPIC_AUTH_TOKEN": api_key,
                    "ANTHROPIC_MODEL": model,
                    "ANTHROPIC_DEFAULT_OPUS_MODEL": model,
                    "ANTHROPIC_DEFAULT_SONNET_MODEL": model,
                    "ANTHROPIC_DEFAULT_HAIKU_MODEL": model,
                    "CLAUDE_CODE_SUBAGENT_MODEL": model,
                    "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(max_output),
                    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": str(context),
                    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                    "DISABLE_AUTOUPDATER": "1",
                }
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    if os.name != "nt":
        for path in home.rglob("*"):
            path.chmod(0o700 if path.is_dir() else 0o600)
        home.chmod(0o700)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True, help="Home directory to write (created if missing).")
    parser.add_argument("--base-url", required=True, help="OpenAI-compatible base URL ending in /v1 (the proxy's, for a measured run).")
    parser.add_argument("--model", required=True)
    parser.add_argument("--api-key", default=os.environ.get("OLLAMA_API_KEY") or "none")
    parser.add_argument("--context", type=int, default=131072)
    parser.add_argument("--max-output", type=int, default=32000)
    args = parser.parse_args()
    home = Path(args.out).expanduser()
    home.mkdir(parents=True, exist_ok=True)
    write_home(home, args.base_url, args.model, args.api_key, args.context, args.max_output)
    print(f"wrote {home}: pi, OpenCode, Codex and Claude Code -> {args.base_url} model {args.model}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
