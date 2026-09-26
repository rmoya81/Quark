# Quark

Lightning-fast micro-agent. A stripped-down alternative to heavy AI agents, executing tasks with minimal prompt overhead.

Quark is a minimal CLI agent loop: send a message, let the model call tools (read/write files, list directories, run shell commands), and get an answer back — with conversation history persisted to disk between runs. It talks to any LLM provider through a small abstraction layer (Anthropic and OpenAI included) instead of depending on a heavy vendor SDK.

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

# Manage sessions
quark sessions list
quark sessions clear project-a
```

Sessions are stored as JSON under `~/.quark/sessions/<name>.json`.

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
    fs.py                read_file / write_file / list_dir
    shell.py             run_shell
  cli.py               argparse-based entry point
```

Adding a provider means implementing `Provider.complete()` in `quark/providers/` and registering it in `quark/providers/__init__.py`. Adding a tool means subclassing `Tool` in `quark/tools/` and adding it to `default_registry()`.

## Security note

The built-in `run_shell` tool executes arbitrary shell commands the model asks for, and `write_file` will overwrite files on disk. Only point Quark at trusted providers/prompts, and run it in an environment you're comfortable with an autonomous agent touching.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests mock the HTTP layer (`httpx.post`), so the suite runs offline with no API keys required.
