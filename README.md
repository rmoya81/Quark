# Quark

Lightning-fast micro-agent. A stripped-down alternative to heavy AI agents, executing tasks with minimal prompt overhead.

Quark is a minimal CLI agent loop: send a message, let the model call tools (read/edit/write files, list directories, optionally run shell commands), and get an answer back — with conversation history persisted to disk between runs. It talks to any LLM provider through a small abstraction layer (Anthropic and OpenAI included) instead of depending on a heavy vendor SDK.

Two things it optimizes for on purpose:
- **Liviano**: no framework, no heavy SDKs (just `httpx`), a short default system prompt, and an `edit_file` tool so the model can make targeted changes instead of re-sending whole files.
- **Productivo por defecto, seguro por defecto**: file tools are confined to a workspace directory (symlink escapes included), `run_shell` is off unless you opt in, and if a `QUARK.md`/`AGENTS.md` file exists it's folded into the system prompt automatically so the agent already knows about your project.

## Install

```bash
pip install -e ".[dev]"
```

Requires Python 3.10+.

## Configure

Copy `.env.example` to `.env` and fill in the key(s) for the provider(s) you want to use:

```bash
cp .env.example .env
```

```
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
QUARK_PROVIDER=anthropic
```

`.env` is loaded automatically from the current working directory. You can also export the variables directly, or pass `--api-key` on the command line.

## Usage

```bash
# One-shot message, prints the reply and exits
quark chat "list the files in this directory"

# Interactive REPL (Ctrl+D or 'exit' to quit)
quark chat

# Choose a provider/model
quark --provider openai --model gpt-4o chat "what's in README.md?"

# Named sessions keep separate histories on disk
quark --session project-a chat "remember that we're using Postgres"
quark --session project-a chat "what database are we using?"

# Confine file tools to a specific directory (default: cwd)
quark --workspace ./my-project chat "list the files here"

# Opt in to the run_shell tool (off by default)
quark --allow-shell chat "run the test suite"

# Read-only mode: only read_file + list_dir, smallest tool-schema footprint
quark --minimal-tools chat "what does this project do?"

# Manage sessions
quark sessions list
quark sessions clear project-a
```

Sessions are stored as JSON under `~/.quark/sessions/<name>.json`.

### Project context

If a `QUARK.md` or `AGENTS.md` file exists at the workspace root, its contents are appended to the system prompt automatically — a cheap way to give the agent standing context (stack, conventions, gotchas) without repeating it every session.

### Token overhead

On the first turn (empty session), before the model generates anything, Quark sends the system prompt plus the JSON schema of every registered tool. Rough token counts (`tiktoken` `cl100k_base`, an approximation — Claude's real tokenizer isn't public — but the right order of magnitude either way):

| Mode | Tools registered | Tool-schema tokens | Total (system + tools + a short message) |
|---|---|---|---|
| default | `read_file`, `write_file`, `edit_file`, `delete_file`, `list_dir` | ~380 | ~415 |
| `--minimal-tools` | `read_file`, `list_dir` | ~120 | ~155 |
| default + `--allow-shell` | + `run_shell` | ~380 + ~65 | ~480 |

Use `--minimal-tools` for read-only/Q&A tasks (explaining code, answering questions about a repo) where the model never needs to write, edit, delete, or run anything — it more than halves the fixed per-turn overhead. Every subsequent turn in a session also carries the accumulated conversation history on top of these numbers.

## Architecture

```
quark/
  message.py       Internal Message/ToolCall representation
  session.py        Persistent, named conversation history
  agent.py           The chat + tool-calling loop
  providers/          Provider abstraction (unified request/response shape)
    base.py
    anthropic.py       Anthropic Messages API
    openai.py           OpenAI Chat Completions API
  tools/               Built-in tools the agent can call
    base.py             Tool + ToolRegistry
    workspace.py         Path confinement (resolve_within)
    fs.py                read_file / write_file / edit_file / delete_file / list_dir
    shell.py             run_shell (opt-in)
  cli.py               argparse-based entry point
```

Adding a provider means implementing `Provider.complete()` in `quark/providers/` and registering it in `quark/providers/__init__.py`. Adding a tool means subclassing `Tool` in `quark/tools/` and adding it to `default_registry()`.

## Security note

- `read_file`, `write_file`, `edit_file`, `delete_file`, and `list_dir` are confined to `--workspace` (default: the current directory); paths that escape it, including via symlinks, are rejected.
- `run_shell` executes arbitrary shell commands and is **off by default** — enable it with `--allow-shell` or `QUARK_ALLOW_SHELL=1` only when you trust the prompts/provider you're running against.
- `write_file` and `delete_file` still mutate the filesystem inside the workspace without asking for confirmation. Only point Quark at trusted providers/prompts, and run it in an environment you're comfortable with an autonomous agent touching.

## Roadmap / not yet implemented

- Streaming responses (print tokens as they arrive instead of waiting for the full reply).
- Automatic context compaction for long-running sessions that approach the model's context window.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests mock the HTTP layer (`httpx.post`), so the suite runs offline with no API keys required.
