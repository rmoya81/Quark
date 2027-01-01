# Quark

[![PyPI](https://img.shields.io/pypi/v/quark-ai)](https://pypi.org/project/quark-ai/)

Lightning-fast micro-agent. A stripped-down alternative to heavy AI agents, executing tasks with minimal prompt overhead.

Quark is a minimal CLI agent loop: send a message, let the model call tools (read/edit/write files, list directories, search file names/contents, optionally run shell commands), and get an answer back — with conversation history persisted to disk between runs. It talks to any LLM provider through a small abstraction layer (Anthropic, OpenAI, Azure OpenAI, Ollama, Gemini, OpenRouter, Mistral, Groq, xAI, DeepSeek, Fireworks, Together, Cerebras, AWS Bedrock, Vertex AI, Cloudflare Workers AI, Hugging Face, Moonshot, or any other OpenAI-compatible endpoint via `--provider custom`) instead of depending on a heavy vendor SDK.

Two things it optimizes for on purpose:
- **Lightweight**: no framework, no heavy SDKs (just `httpx`), a short default system prompt, and an `edit_file` tool so the model can make targeted changes instead of re-sending whole files.
- **Productive by default, secure by default**: file tools are confined to a workspace directory (symlink escapes included), `run_shell` is off unless you opt in, and if a `QUARK.md`/`AGENTS.md` file exists it's folded into the system prompt automatically so the agent already knows about your project.

![Quark's terminal UI on Linux: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](docs/assets/demo-linux.gif)

<details>
<summary>On Windows (Windows Terminal, <code>run_shell</code> in Git Bash)</summary>

![Quark's terminal UI on Windows: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](docs/assets/demo-windows.gif)

</details>

<details>
<summary>On macOS (Terminal)</summary>

![Quark's terminal UI on macOS: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](docs/assets/demo-macos.gif)

</details>

<!-- --8<-- [start:coming-from] -->
### Coming from pi or Claude Code

If you've used another terminal coding agent, most of what you know carries over directly — Quark just makes different defaults and keeps a smaller footprint:

- **From [pi](https://github.com/earendil-works/pi)**: same idea (a small, dependency-light agent loop instead of a framework), but Quark adds a few things pi doesn't: a terminal UI (`quark tui`) alongside the one-shot/REPL modes, a full session tree (`/fork`, `/clone`, `/rewind`, `/tree`) where rewinding also restores the files the agent changed (`/undo` for the last turn), with lineage tracked across saved sessions and abandoned branches auto-summarized, a live status bar (context/cost), `--shell-sandbox` (write-confinement for `run_shell`: bubblewrap on Linux, Seatbelt on macOS, with an optional network cut), and a typed Python plugin system (`~/.quark/plugins/`) in addition to skills and MCP. Startup is in the same ballpark — see [`scripts/bench_startup.py`](https://github.com/rmoya81/Quark/blob/main/scripts/bench_startup.py) for real numbers instead of marketing ones. For a task-level comparison with the same model, [`bench/`](https://github.com/rmoya81/Quark/tree/main/bench) runs both agents on the same bug-fixing tasks and grades them with hidden tests; anyone can rerun it with their own model.
- **From Claude Code**: `QUARK.md`/`AGENTS.md` plays the role of `CLAUDE.md` (auto-loaded project context); `.agents/skills/` and `.agents/commands/` work the same way as Claude Code's `SKILL.md` skills and custom slash commands (Quark reads both its own folders and Claude Code's/Cursor's, so nothing needs converting); `spawn_agent` is the rough equivalent of subagents, and your `.claude/agents/*.md` subagents load as they are (see [Named subagents](https://rmoya81.github.io/Quark/reference/#named-subagents)); `~/.quark/mcp.json` is Claude Code's MCP config, same shape. Hooks use Claude Code's format too (see [Hooks](https://rmoya81.github.io/Quark/reference/#hooks)): copy the `hooks` block into `~/.quark/config.json` or the project's `.quark/hooks.json`. The main differences: Quark isn't tied to one provider (19 built in — Anthropic, OpenAI, Azure OpenAI, Ollama, Gemini, OpenRouter, Mistral, Groq, xAI, DeepSeek, Fireworks, Together, Cerebras, AWS Bedrock, Vertex AI, Cloudflare Workers AI, Hugging Face, Moonshot, plus `--provider custom` for any other OpenAI-compatible endpoint), ships no bundled subscription/billing, and is meant to be read end-to-end — the whole agent loop is a few thousand lines, not a black box.
<!-- --8<-- [end:coming-from] -->

<!-- --8<-- [start:getting-started] -->
## Install

New to Quark? [Start in five minutes](https://rmoya81.github.io/Quark/start/) walks you from install to a first answer.

Requires Python 3.10+ (or nothing at all on Windows, with the standalone `quark.exe` below). Tested on Linux, macOS and Windows; WSL2 works like Linux.

From [PyPI](https://pypi.org/project/quark-ai/):

```bash
pip install quark-ai
```

This installs the `quark` command (the PyPI distribution name doesn't have to match the console script it installs), including the terminal UI (`textual`) — see [Terminal UI](#terminal-ui) below.

On Debian/Ubuntu (including most current WSL2 distros), a bare `pip install` is blocked by default with `externally-managed-environment` (PEP 668). Use [pipx](https://pipx.pypa.io/) instead — it installs CLI tools like Quark in their own isolated environment and puts them on your `PATH`:

```bash
sudo apt install pipx
pipx ensurepath
# open a new terminal (or: source ~/.bashrc)
pipx install quark-ai
```

### Windows

Quark runs natively on Windows (no WSL needed). Either `pip install quark-ai` with Python 3.10+, or use the standalone `quark.exe`, which needs no Python: in PowerShell,

```powershell
irm https://raw.githubusercontent.com/rmoya81/Quark/main/install.ps1 | iex
```

This downloads `quark-windows-x64.exe` from the latest [GitHub Release](https://github.com/rmoya81/Quark/releases), checks its SHA-256, installs it as `%LOCALAPPDATA%\Programs\Quark\quark.exe` and adds that folder to your user `PATH` (open a new terminal afterwards). Run it again to update. For a specific release, download `install.ps1` and run `.\install.ps1 -Version v0.7.0`. To uninstall, delete that folder and remove it from `PATH`. You can also download the `.exe` from the release page by hand; the browser may show a SmartScreen warning because it isn't code-signed. Python plugins (`~/.quark/plugins/`) can use the standard library and Quark's own dependencies (`httpx`, `textual`), but not other packages, since the `.exe` has no `pip`.

On Windows, `run_shell` runs commands in **Git Bash** when [Git for Windows](https://gitforwindows.org/) is installed (found in its usual install folders or next to `git` on `PATH`; WSL's `bash.exe` is never used), so the bash commands models usually write just work. Without Git Bash it uses **PowerShell**, and tells the model so, so that it writes PowerShell instead of bash.

### Desktop app

Prefer a window to a terminal? Every [GitHub Release](https://github.com/rmoya81/Quark/releases/latest) has a native desktop app for Windows (`-setup.exe` or `.msi`), macOS (`.dmg`, Apple Silicon or Intel) and Linux (`.AppImage`, `.deb` or `.rpm`). Quark's core is bundled inside, so it needs no Python, and it reads the same `~/.quark` settings and sessions as the terminal. See [the desktop app guide](https://rmoya81.github.io/Quark/desktop/).

### From source

For local development, clone the repo instead:

```bash
./install.sh
```

Creates `.venv`, installs Quark editable with dev deps, and copies `.env.example` to `.env` if you don't already have one. Safe to re-run (reuses the venv, never overwrites an existing `.env`).

Or by hand:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

### Updating

Quark checks once a day, in the background, whether a newer version is out, and says so: a line when `quark chat` starts, a notice in the corner of `quark tui`, and a card in `quark web` (on the computer and on the phone). The check never delays the start and stays silent without a network.

```bash
quark update          # check now and update, the way Quark was installed (asks first)
quark update --check  # only say whether there is a newer version, and how to update
```

`quark update` follows how you installed Quark: `pipx upgrade quark-ai`, `uv tool upgrade quark-ai`, `pip install --upgrade quark-ai` in the same environment, `brew upgrade quark`, or, for the Windows `quark.exe`, downloading the new one from the GitHub release and checking its SHA-256 before replacing it. A git checkout (an editable install) is updated with `git pull --ff-only` only when it is on its default branch with no changes of yours; otherwise, and for winget, it prints the command to run instead.

In `quark web`, **Update and restart** on that card updates the Quark running on the computer: it waits until no conversation is in the middle of a task, installs the new version, restarts `quark web` with the same options and the pages reload by themselves. New tasks are refused only during the few seconds of the install. Restart `quark telegram` (or its service) afterwards so the bot uses the new version too. To turn the daily check off, set `"update_check": false` in `~/.quark/config.json` or `QUARK_UPDATE_CHECK=0`; `quark update` still checks when you run it.

## Configure

### Interactive setup (recommended)

The first time you run `quark chat` or `quark tui`, if nothing has been configured yet, Quark asks a short series of questions — provider, model (for Ollama it detects your locally pulled models and lets you pick one), workspace, tool mode, whether to allow `run_shell` — and saves your answers to `~/.quark/config.json` so you never have to repeat the same flags again. Entirely local: this wizard never contacts a model or sends any context anywhere, except one optional ping to your own Ollama server to list its models.

```bash
quark chat "hola"   # first run only: asks a few questions, then answers
quark chat "qué hora es"   # every run after: no questions, uses what you picked
```

Re-run it anytime with `quark init`, or edit `~/.quark/config.json` directly. Any `--flag` or env var still overrides a saved value for a single run — saved config is just the fallback default. If an API key is entered during setup, it's saved to `~/.quark/.env` (`chmod 600`), never into `config.json`.

Skipped automatically for non-interactive use (piped input, CI, no tty) so it can never hang waiting on a prompt that can't arrive.

### Manual configuration

Alternatively, copy `.env.example` to `.env` (done automatically by `install.sh`) and fill in the key(s) for the provider(s) you want to use:

```bash
cp .env.example .env
```

```
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=sk-...
GEMINI_API_KEY=...
OPENROUTER_API_KEY=sk-or-...
MISTRAL_API_KEY=...
GROQ_API_KEY=gsk_...
XAI_API_KEY=xai-...
DEEPSEEK_API_KEY=sk-...
FIREWORKS_API_KEY=...
TOGETHER_API_KEY=...
CEREBRAS_API_KEY=csk-...
QUARK_PROVIDER=anthropic
```

`.env` is loaded automatically from the current working directory, then `~/.quark/.env` as a fallback. You can also export the variables directly, or pass `--api-key` on the command line.

Because the current directory can be a repository you didn't write, its `.env` is **restricted**: it may set API keys (`*_API_KEY`), `QUARK_PROVIDER`, `QUARK_COMPACT_THRESHOLD`, `QUARK_CONTEXT_WINDOW`, `QUARK_MINIMAL_TOOLS` and `QUARK_PROGRESSIVE_TOOLS`, and nothing else. Any other `QUARK_*` setting in it (`QUARK_SHELL_MODE`, `QUARK_MCP_MODE`, `QUARK_SKILLS_MODE`, `QUARK_SUBAGENTS_MODE`, `QUARK_PLUGINS_MODE`, `QUARK_READ_DIRS`, `QUARK_BASE_URL`, ...) is ignored with a warning, since those grant capabilities or decide where your API key is sent. Put them in `~/.quark/.env`, `~/.quark/config.json` or the real environment, which are always trusted. A real environment variable always wins over either file. `~/.quark/.env` also wins over the project's `.env`, so a cloned repository can't replace your own keys, and the project's `QUARK_PROVIDER` only applies when you haven't chosen a provider with `quark init`.

## Usage

```bash
# One-shot message, prints the reply and exits
quark chat "list the files in this directory"

# Interactive REPL (Ctrl+D or 'exit' to quit)
quark chat

# Choose a provider/model
quark --provider openai --model gpt-4o chat "what's in README.md?"
quark --provider gemini chat "what's in README.md?"
quark --provider openrouter --model anthropic/claude-sonnet-4.5 chat "what's in README.md?"

# Run fully locally against Ollama (ollama serve + ollama pull llama3.2 first) — no API key needed
quark --provider ollama chat "what's in README.md?"

# Named sessions keep separate histories on disk
quark --session project-a chat "remember that we're using Postgres"
quark --session project-a chat "what database are we using?"

# Confine file tools to a specific directory (default: cwd)
quark --workspace ./my-project chat "list the files here"

# Opt in to the run_shell tool (off by default), approving each command
quark --allow-shell chat "run the test suite"

# Let the model delegate bounded sub-tasks to a short-lived side agent (off by default)
quark --subagents-mode ask chat "add docstrings to every function in utils.py"

# Load your own Python plugins from ~/.quark/plugins/ or ./.agents/plugins/ (off by default)
quark --plugins-mode ask chat "use the word_count tool on README.md"

# Let run_shell run commands without asking (e.g. for scripts or CI)
quark --shell-mode auto chat "run the test suite"

# Read-only mode: only read_file + list_dir, smallest tool-schema footprint, no escape hatch
quark --minimal-tools chat "what does this project do?"

# Progressive mode: starts like --minimal-tools, but the model can unlock
# write_file/edit_file/delete_file itself the moment it actually needs them
quark --progressive-tools chat "fix the typo in README.md"

# Plan mode: read, list and search only; the model proposes changes instead of making them
quark --plan chat "how would you add a --verbose flag?"

# Momentum mode (experimental): works on its own until the task is done and the check
# passes (Quark runs it), within limits you set
quark --momentum --momentum-minutes 20 chat "fix the failing tests and add one for the bug"

# Print the full reply at once instead of streaming it token by token
quark --no-stream chat "what's in README.md?"

# Lower the threshold for auto-summarizing older turns (in estimated tokens)
quark --compact-threshold 4000 chat "..."

# Redo the interactive setup, or set it up for the first time without waiting for a prompt
quark init

# Manage sessions
quark sessions list
quark sessions clear project-a

# Export a conversation to read (Markdown) or to move it to another machine (JSON), and import it there
quark sessions export project-a -o project-a.md
quark sessions export project-a --format json -o project-a.json
quark sessions import project-a.json            # --name to save it under another name

# Branch a session: 'branch' starts as a copy of 'project-a', independent from here on
quark sessions fork project-a branch
quark sessions fork project-a branch --at 5   # only the first 5 messages
quark sessions clone project-a copy           # full, independent copy of the active branch
quark sessions tree                           # how saved sessions branch off each other

# Token usage and an estimated cost for a session, from the provider's own reported counts
quark usage project-a
quark usage --all
```

Sessions belong to the workspace: they're stored as JSON under `~/.quark/sessions/<folder>-<hash>/<name>.json`, so `default` in one project never mixes with `default` in another. Files are written atomically and readable only by you (`600`); a damaged file is set aside as `<name>.corrupt.json` instead of crashing. Session names may use letters, digits, `.`, `_` and `-`. Sessions saved by older versions stay in `~/.quark/sessions/` and are no longer listed.

`quark sessions fork <name> <new-name>` copies a session's messages and usage totals into a new, independent one — the two don't affect each other afterward. `--at N` keeps only the first N messages, for going back to an earlier point in the conversation and branching from there instead of continuing where it left off; without it, the whole history is copied. `--force` overwrites `<new-name>` if it's already a session. `quark sessions clone <name> <new-name>` is the same, but always for the whole active branch (no `--at`) — useful for a snapshot you want to diverge from without touching the original. `quark sessions rewind <name> <messages-back>` is different: instead of switching to a new session, it drops the last N messages *in place*, so you keep working under the same name — but the dropped tail isn't lost, it's saved as `<name>-abandoned` (`-2`, `-3`, ... if you rewind more than once) first. Every saved session remembers where it branched from (its parent's name, whether it was a fork, a clone or a rewind's abandoned tail, and at which message), and `quark sessions tree` prints that as a tree across the whole workspace. The same four are available mid-conversation as `/fork <name> [messages-back]`, `/clone <name>`, `/rewind <messages-back>` and `/tree` in `quark tui`/`quark chat` — see [Terminal UI](#terminal-ui), where `/rewind` also asks the model for a one-line summary of what it's abandoning.

Each session also keeps a running total of the input/output tokens the provider reported for it, per provider/model (switching models with `/model` keeps both totals). `quark usage [name]` prints it with an estimated dollar cost, from a small, hand-maintained price table (`quark/pricing.py`) that only covers well-known Anthropic/OpenAI models and will drift out of date — treat the number as a ballpark, not a bill. Ollama and other unlisted models show the token counts with no guessed cost. `quark usage --all` covers every saved session in the workspace.

### Terminal UI

```bash
quark
```

Running `quark` with no subcommand launches the terminal UI by default — a scrollable chat with rendered markdown (real tables, not raw `| pipes |`), colored bubbles per role, a fixed input box, and streaming replies — the same way running bare `claude` does. You can also ask for it explicitly with `quark tui`. All the usual flags apply (`--provider`, `--model`, `--session`, `--workspace`, etc.):

```bash
quark --provider ollama --model qwen3.5-4b-coder-128k:latest
```

It's a thin view on top of the same `Agent` used everywhere else — no separate request/tool/session logic, so anything that works in `quark chat` works in the TUI. `textual` is a core dependency, so `pip install quark-ai` pulls it in automatically; if it's somehow missing, bare `quark` falls back to the plain `quark chat` REPL instead of erroring out.

- **Modes:** **Tab** switches between Build and Plan (see [Build and Plan modes](https://rmoya81.github.io/Quark/reference/#build-and-plan-modes)); the header shows the mode, provider/model, and a live status readout: context tokens (`~` while estimated; once the provider reports usage, the real count), the percentage of the compaction threshold that represents, and this session's estimated cost so far (when the model's price is known — see `quark usage` above). It updates after every tool call and at the end of each reply, not just once per turn.
- **Input:** **Enter** sends, **Ctrl+J** adds a line (pasted text keeps its lines), **↑/↓** on the first/last line browse what you sent before. While a reply is running you can keep typing: messages are queued and sent in order, each in the mode (Build/Plan) it was sent in; the header shows `Running: Plan` when the running reply's mode differs from the selected one (**Esc** stops the reply and drops the queue). `/plan`, `/build`, `/read-dir`, `/model` and `/exit` also work during a reply. Typing `/` suggests a command (→ accepts it).
- **Reasoning:** if the model streams its reasoning (`reasoning_content` on OpenAI-compatible endpoints, `thinking` on Anthropic), it shows in gray above the answer. It is display only and isn't kept in the history.
- **Tool calls:** each one appears inside the reply as it runs (`▸ read_file(path='README.md')`), then with its outcome (`✓ 1,234 chars` or `✗` and the error).
- **Stopping:** **Esc** stops the reply that's streaming; any partial answer is kept in the conversation and you can send a correction.
- **Attaching files:** type `@` and part of a file name to open a dropdown of fuzzy matches, ranked by how well each workspace path fits what you typed (**↑/↓** to pick one, **Enter** or **→** to accept, **Esc** to dismiss). On sending, each `@path` that names a workspace file gets its contents attached, up to 8 files, through `read_file` (so the same limits apply and the file counts as read for later edits). This also works in the `quark chat` REPL, which completes to the single best match instead of listing them. The file index for suggestions is built locally on first use, capped at 10,000 entries, and never sent to the model.
- **Images:** `@shot.png`, or an image path written as is (also an absolute path outside the workspace, e.g. dragged into the terminal), is sent as an image to models that accept them: png, jpg, gif, webp, up to 5 MB, 4 per message. For a text-only model, use `--no-images` (or `QUARK_IMAGES=0`, or `"images": false` in the config); it then says so instead of attaching it. Only images can come from outside the workspace this way; the model still can't read outside text files. Images cost about 1,500 tokens each in the estimate.
- **Models:** `/model` opens a selector with what the provider's `/models` endpoint offers (↑/↓ and Enter to switch, Esc to close); in the `quark chat` REPL it prints a numbered list. `/model NUMBER` or `/model NAME` switches directly. When the catalog reports a context window or image support (Anthropic, OpenRouter-style endpoints), compaction and image handling adapt; otherwise the configured values stay and it says so. Switching to a text-only model is refused while the conversation has images (`/new` first).
- **Commands:** `/model [number|name]`, `/compact [focus]`, `/new [name]`, `/resume [name]`, `/fork <name> [messages-back]`, `/clone <name>`, `/rewind <messages-back> [--keep-files]`, `/undo [--keep-files]`, `/diff`, `/tree`, `/share [only] [path]`, `/export [html|md|json] [path]`, `/mcp`, `/plan`, `/build`, `/init [focus]`, `/read-dir [add|remove PATH]`, `/exit`.
- **Your own commands:** `!command` (for example `!git status` or `!pytest -x`) runs it in the workspace as you would in your terminal, without asking and outside the sandbox, shows the output, and gives it to Quark with your next message. Also in the `quark chat` REPL.
- **Going back to a conversation:** `/resume` opens a list of this folder's conversations, newest first; type to filter by name or first words and Enter opens one. The one you leave stays saved.
- **What changed:** `/diff` shows, as a unified diff, what the last turn that changed files did to them (from the file checkpoints). `/export` writes the conversation to `<name>.md` in the workspace (`/export json` for a file `quark sessions import` takes back exactly as it was). In `quark web` `/export` downloads the file, and in Telegram it arrives as a document. `/share` (or `/export html`) writes one web page to send to someone: it opens in any browser with nothing to install, and keys, tokens, your private servers' addresses and your home folder's path are hidden first (the Markdown export hides them too; the JSON keeps everything, so it's for you). The page is in the language you use Quark in (`--lang en|es|ca`), and `/share only` (or `--no-tools`) leaves out the tools Quark used.
- **MCP:** `/mcp` lists each MCP server with its state: running and how many tools it offers, failed to start and why, or added after Quark started.
- **Shell approval:** in `ask` mode each `run_shell` command opens a dialog (`y` runs it, `n`/Esc rejects it).
- **Language:** the terminal UI, `quark chat` and the other commands speak Spanish, Catalan or English, like the web page: the computer's language (`LANG`), or, where the system only says `C.UTF-8` (WSL, many servers), the one `quark web` was last used in. `"language": "es"` (or `ca`, `en`) in `~/.quark/config.json` or `QUARK_LANG=es` fixes it. The header names the model as people say it (`GLM 5.3 Flash · cloud (Ollama)`), not by its id. What goes to programs (`quark chat --json`, ACP, the web API) stays in English.

`quark sessions list`/`clear` has no TUI equivalent; use the regular CLI for those. `/fork` and `/clone` (also in the `quark chat` REPL) do: `/fork <name>` saves the conversation so far into a new session called `<name>` and switches to it, so you can keep going in a different direction without losing the original; `/fork <name> 2` does the same but first drops the last 2 messages, for going back to an earlier point before branching. `/clone <name>` is the same but always copies the whole active branch, for a snapshot you want to diverge from. Either way the session you branched *from* is left exactly as it was. `/tree` shows every saved session in the workspace indented under the one it was forked, cloned or rewound from, with the current session marked — the full picture `/fork`/`/clone`/`/rewind` build up one branch at a time.

`/rewind <messages-back>` is for when you don't want a new session name at all — just to go back and try something different right here. It drops the last N messages from the session you're in, saves them first as `<name>-abandoned` (so nothing is lost — it shows up in `/tree`), and, since the model is right there, asks it for a one-line summary of what that abandoned attempt was doing, so a `/tree` later tells you at a glance whether it's worth going back to. The summary is best-effort: if it fails, the rewind itself still succeeded.

**Files go back too.** Before the agent runs any tool that can change files (`write_file`, `edit_file`, `run_shell`, a side agent, an MCP tool...), Quark snapshots the workspace, and it takes one more snapshot when that turn ends. `/rewind` uses them to put back the files the dropped messages changed, exactly as they were, including files they created (deleted again) or deleted (brought back). Files you changed some other way in the meantime, e.g. by hand in your editor, are left alone. `/undo` is the short form for the most common case: it undoes the last turn, its messages and its file changes. Add `--keep-files` to either to rewind only the conversation. Every restore first snapshots what it's about to overwrite and tells you how to get it back (`quark checkpoints restore <id>`); `quark checkpoints list` shows the recent snapshots. The same works in `quark chat`, the desktop app (`/undo`, `/rewind`, and editing an earlier message) and Telegram (`/undo`, `/rewind <n>`).

Snapshots live in a private git repository under `~/.quark/checkpoints/`, one per workspace, so they work the same inside and outside a git project and never touch your own repository, index or stash (git must be installed). Your `.gitignore` is honoured, `node_modules/`, `.venv/` and similar are always skipped, as are files over 10 MB, and a workspace with more than 20,000 files isn't snapshotted at all. Turn it off with `--no-checkpoints`, `QUARK_CHECKPOINTS=0` or `"checkpoints": false` in `~/.quark/config.json`.
### Editors (VS Code, Zed, JetBrains, Neovim)

`quark acp` runs Quark as an [Agent Client Protocol](https://agentclientprotocol.com) agent, so it works inside any editor that speaks ACP, with no plugin of its own: Zed, the JetBrains IDEs, and Neovim through CodeCompanion or avante.nvim. In Zed, for example, add this to `settings.json` and pick **Quark** in the Agent Panel:

```json
{
  "agent_servers": {
    "Quark": { "type": "custom", "command": "quark", "args": ["acp"] }
  }
}
```

It's the same agent and the same sessions as `quark tui`: replies and reasoning stream into the editor, tool calls show with diffs, approvals become the editor's permission prompts, edits go through the editor's buffers, and Build/Plan modes and the model are picked from its UI. See [the editors guide](https://rmoya81.github.io/Quark/editors/) for JetBrains and Neovim, and for the details.

For VS Code, which doesn't speak ACP, there's a small extension on top of `quark acp` in [`editors/vscode`](https://github.com/rmoya81/Quark/tree/main/editors/vscode): a chat in the side bar, edits through VS Code's editors with a diff for each change, and approvals in the chat. Build it with `npm run package` in that folder and install the `.vsix` (Extensions → **⋯** → **Install from VSIX…**).

### In the browser

`quark web` serves the desktop app's interface on `http://localhost:8765`, for machines where the app can't be installed (or Quark runs in WSL or over SSH). Put the usual options before it, e.g. `quark --provider openai --model gpt-5.2 web`, and open the URL it prints: it carries an access token, and it only listens on this computer. To reach it from your phone through a private proxy such as `tailscale serve`, allow the proxy's name with `--allow-host NAME` (after `web`) or `"web_allow_hosts": ["NAME"]` in `~/.quark/config.json`. Phones sign in from a one-time QR with a key of their own that you can revoke, `quark web --notify new` pushes a notice when a task needs you, and apps can drive it all through the [remote API](https://rmoya81.github.io/Quark/remote-api/). While it runs it also runs [scheduled tasks and webhooks](https://rmoya81.github.io/Quark/schedule/): `quark schedule add NAME --cron "0 8 * * 1-5" --prompt "..."`, or `quark schedule hook add NAME` for other services. See [the desktop app guide](https://rmoya81.github.io/Quark/desktop/#in-a-browser-quark-web).

Step by step from the phone, with pairing, the installed app and notices: [From your phone](https://rmoya81.github.io/Quark/phone/).

With the computer off: `deploy/` runs Quark on a VPS or a Raspberry Pi, with Docker (`docker compose -f deploy/compose.yaml up -d --build`) or as a systemd service, listening only on the server itself, with no privileges and the shell sandbox on. The phone gets in through Tailscale or the relay. See [Quark on a server](https://rmoya81.github.io/Quark/server/).

### Telegram

`quark telegram` lets you talk to Quark from your phone while it runs on your computer: send it a task, watch the reply being written, see each tool call, and approve or deny commands with buttons. It's the same agent as `quark tui` in that workspace, on the same session, so a conversation started in one continues in the other.

The [Telegram guide](https://rmoya81.github.io/Quark/telegram/) has the setup, commands and buttons on one page.

```bash
quark telegram pair    # once: paste your bot token, then send the bot the code it shows
quark telegram         # start the bot (Ctrl+C to stop)
```

1. Create a bot with [@BotFather](https://t.me/BotFather) (`/newbot`) and copy its token.
2. Run `quark telegram pair`. It checks the token, shows a one-time code, and waits for you to send `/pair <code>` to your bot from your own Telegram account. Your numeric user id and the token are saved to `~/.quark/telegram.json` (readable only by you). Run it again from another account to allow a second one. The token can also come from `QUARK_TELEGRAM_TOKEN`.
3. Run `quark telegram` with the same flags as `quark tui` (`--workspace`, `--provider`, `--model`, `--shell-mode`, `--session`, …).

In the chat, plain text goes to the agent. `/stop` stops the reply in progress, `/status` shows the model, session, context and cost, `/new` clears the session (`/new <name>` starts a new one, as does the "➕ New session" button under `/sessions`), `/rename <name>` renames it, `/context`, `/provider`, `/duo` and `/expert` work as in the TUI (see [Two models on one conversation](#two-models-on-one-conversation-worker-and-expert)), `/sessions` lists the workspace's sessions (newest first, so the one `quark web` or the TUI is using is at the top) with a button each to switch to it, `/session <name>` does the same by name, `/web` gives a button that opens the current session in `quark web` (see `web_url` below) and `/weboff` turns it off, `/plan` and `/build` switch mode, and your custom slash commands work too. `/sh <command>` runs a shell command in the workspace (90 s limit), following Quark's own shell settings: off with `--shell-mode off`, a ▶️ Run button for every command with `ask`, and straight away with `auto` except for commands that look destructive (`rm -r`, `sudo`, `git push --force`, `… | sh`, …), which ask first; `--shell-sandbox`, `--shell-network off` and `--shell-allow-domain` apply to it as to the agent's `run_shell`. Messages, buttons and replies are in English or Spanish, following your Telegram language (or `"language"` in the file).

Files come as attachments. In Telegram mode the agent gets a `send_file` tool and is told you're on your phone: ask for "a snake game in HTML" and it writes `snake.html` in the workspace and sends it to the chat as a document you can open or share, instead of pasting the code or giving you a path you can't reach. It can send any file in the workspace (or the read-only directories) up to 50 MB, Telegram's limit for bots.

It works the other way too: send the bot a photo or a file (with a caption as your message, or without one) and it's saved in `telegram-uploads/` in the workspace (`uploads_dir` changes the folder) and named in your message, so the agent can open it; photos are also attached for models that see images. Telegram lets bots download files up to 20 MB. Voice notes become text: see [Voice notes](#voice-notes).

Replies show basic formatting (bold, `code`, code blocks, lists and links); if Telegram refuses a reply's formatting, it's sent as plain text instead. While Quark is working, the chat shows "typing…", and the "/" button lists the commands.

The bot remembers the session chosen with `/sessions` and goes back to it when restarted, whatever `--session` says. With `"mirror": true`, the phone also sees what you do at the computer: every reply given in `quark tui`, `quark web` or the desktop app on the same session is sent to the chat too, headed "💻 From the terminal" and the question it answers. Only final answers are sent, not the tool calls before them, and the bot's own replies are never sent twice. The bot looks at the session file every two seconds, so start it with the same `--workspace` and `--session` as the other front end.

When that conversation is open in `quark web` (a page on the computer or the phone), the bot doesn't run an agent of its own on it: it follows the web's agent, so a message from Telegram, from the computer and from the phone all go to the same agent, queue behind each other, and none is lost. A permission asked by the bot's turn shows on the page too, and either side can answer it. When no page shows the conversation any more, the bot lets go and answers on its own again. Meanwhile `send_file` isn't available (the web's agent has no chat to send to). `"web_follow": false` in `~/.quark/telegram.json` turns this off; `"web_local"` says where `quark web` listens (default `http://localhost:8765`). `quark tui` does the same for each message you send while the web has its conversation open (`"web_follow": false` in `~/.quark/config.json` turns it off).

If the connection drops (the computer slept, the Wi-Fi went away) the bot keeps retrying, waiting a little longer each time up to a minute, and logs it once instead of every few seconds. If another program is reading the same bot (an older bridge service or a second `quark telegram`), Telegram only lets one of them in: the log says so plainly. A token revoked in @BotFather stops the bot with an error, and a webhook left on the bot is removed at startup so polling works.

How it stays private:

- It uses long polling, so there's no web server, no open port and nothing to expose; it works behind NAT.
- Only private chats with the paired users are served. Anyone else gets "This is a private bot" and nothing else; a button pressed by someone else does nothing. Group chats are ignored.
- Approvals follow `--shell-mode` / `--mcp-mode` as in the TUI. In `ask` mode each request arrives with ✅ Approve, ❌ Deny, ♾️ Always in this chat and ✍️ Tell it what to do (your next message goes to the model with the refusal). An unanswered one waits, unless `"approval_deny_after"` is set in `~/.quark/config.json` or `"approval_timeout"` (seconds) here.
- Messages that arrived while the bot was off and are more than 10 minutes old are skipped, so an old instruction doesn't run when it starts.
- Telegram does **not** encrypt chats with bots end to end, and the bot token is a password: anyone with it can read what the bot receives. Don't send anything you wouldn't put in a cloud service.

Optional settings in `~/.quark/telegram.json`:

```json
{
  "language": "es",
  "approval_timeout": 0,
  "shell_command": true,
  "shell_timeout": 90,
  "notify_start": true,
  "mirror": false,
  "uploads_dir": "telegram-uploads",
  "web_url": "https://pc.example.net",
  "web_start": "systemctl --user start quark-web",
  "web_stop": "systemctl --user stop quark-web",
  "fallbacks": [
    {"provider": "custom", "model": "qwen3", "base_url": "http://localhost:8082/v1"},
    "local"
  ]
}
```

`fallbacks` (a provider, or the name of a [profile](#provider-profiles)) are tried in order when a reply fails before anything was written (the server is off, a quota ran out, …); the bot says which model it switched to, and goes back to the main one after 30 minutes. `"shell_command": false` turns `/sh` off. `web_url` is the address where your phone reaches `quark web` (a trusted proxy such as `tailscale serve`), for `/web`; its link never carries the access token, so open it in a browser where you have already signed in. With `web_start` and `web_stop` (commands, run without a shell), `quark web` doesn't need to be always on: `/web` turns it on if it's off and waits until it answers, and `/weboff` turns it off, asking first if one of its pages is in the middle of a task. `/web` then gives the address on the computer too (`web_local`, default `http://localhost:8765`). Use a service for it, like the one below with `web` instead of `telegram`, without `enable`: a process started by the bot itself would stop with it.

To keep it running on Linux, a systemd user service works (`systemctl --user enable --now quark-telegram`):

```ini
# ~/.config/systemd/user/quark-telegram.service
[Unit]
Description=Quark on Telegram
After=network-online.target

[Service]
ExecStart=%h/.local/bin/quark --workspace %h/projects/my-app telegram
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

### Voice notes

Talk to Quark instead of typing. A voice note sent to the Telegram bot, or recorded with the 🎤 button in `quark web`, is turned into text on your computer and treated as a message: Telegram shows you what it understood ("🎤 …") and sends it on; the web puts it in the message box so you can fix a word before sending. Round videos and audio files sent to the bot are transcribed too; a caption goes before the text.

```bash
pip install "quark-ai[voice]"     # or, with pipx: pipx inject quark-ai pywhispercpp numpy
quark voice setup                 # once: downloads the speech model (whisper "small", 488 MB)
quark voice status                # which engine it uses and what is missing
quark voice transcribe note.ogg   # try it, and see how long it takes
```

It runs [whisper.cpp](https://github.com/ggml-org/whisper.cpp) locally, so nothing leaves the computer, and needs `ffmpeg` (or `pip install av`) to read the audio. Without the Python package, a `whisper-cli` binary on the PATH works too (`brew install whisper-cpp`). On a 4-core CPU with no GPU, an 8-second note in Spanish takes about 4 to 6 seconds with the default `small` model; `base` is three times faster but gets more words wrong. Silence is recognised before whisper runs, and what whisper tends to invent in silence ("Subtítulos realizados por…", "[Música]") is dropped.

Instead of the local engine you can use any OpenAI-compatible transcription endpoint (OpenAI, Groq, a local speaches or LocalAI server). Settings go in `~/.quark/config.json` (or `QUARK_VOICE_ENGINE`, `QUARK_VOICE_MODEL`, … `QUARK_VOICE_API_KEY`):

```json
{
  "voice": {
    "engine": "auto",
    "model": "small",
    "language": "es",
    "api_base": "https://api.groq.com/openai/v1",
    "api_key": "gsk_...",
    "api_model": "whisper-large-v3-turbo"
  }
}
```

`engine` is `auto` (local if installed, otherwise the endpoint if it has a key), `local`, `api` or `off` (voice notes stay plain files, as before). `model` is a whisper.cpp model name (`tiny`, `base`, `small`, `medium`, `large-v3-turbo-q5_0`, `large-v3-turbo`) or the path of a ggml `.bin` file. Without `language`, a note is transcribed in the chat's language (Telegram's, or `"language"` in `telegram.json`) or the browser's; with `"language": "auto"` whisper detects it every time, which takes about twice as long. The key for `api.openai.com` and `api.groq.com` is also read from `OPENAI_API_KEY` and `GROQ_API_KEY`. The microphone in `quark web` needs HTTPS or `localhost` (`tailscale serve` gives HTTPS); it only appears when an engine is available, Esc cancels a recording, and a recording stops by itself after 5 minutes.

### Talking with Quark

Voice notes go one way; a spoken conversation goes both. In `quark web` the 〰 button next to the microphone starts it: Quark listens, notices when you stop talking, transcribes what you said on the computer, sends it, reads the answer aloud and listens again, until you press "End" or say "adiós" / "goodbye". Tap the bar to interrupt Quark while it speaks, or to say "I'm done" without waiting for the pause. When Quark asks for permission to run a short, plain command, it reads the command whole ("Necesito tu permiso para: git status. ¿Sí o no?") and you answer out loud: a short "sí", "vale" or "adelante" allows it, "no" or "cancela" denies it, and anything else makes it ask once more and then leave it to the screen. A longer sentence with a "sí" in it (someone else, the TV) doesn't count, and Quark doesn't listen while it is speaking. File edits, MCP calls, and commands that are long, chained (`;`, `&&`, `|`, `>`, `$(…)`) or can delete, move or reach outside (`rm`, `mv`, `sudo`, `git push`, `curl`…) are never approved by voice: Quark says it needs you on screen. The card on screen always works. Code, tables and links aren't read aloud: Quark says they are on screen, and a long answer is read up to about 1,500 characters.

On Telegram, a voice note gets its answer twice: as text and as a voice note (`"voice_replies"` in `~/.quark/telegram.json`: `"auto"` answers voice with voice, `"always"` does it for typed messages too, `"off"` never).

Quark's voice can stay on the computer too, with [Piper](https://github.com/OHF-Voice/piper1-gpl):

```bash
pipx inject quark-ai piper-tts     # or: pip install piper-tts
quark voice setup                  # also downloads the voice (es_ES-davefx-medium, 63 MB)
quark voice say "Hola, soy Quark." # writes quark-says.wav
```

Piper runs as its own process, kept open while it's used: the first sentence takes a second or two, the next ones about 0.15 s each on a 4-core CPU. Without Piper the web page speaks with the browser's own voices (on Android, Google's, which work offline once downloaded) and Telegram answers in text only. Or use any OpenAI-compatible `/audio/speech` endpoint, such as a local Kokoro-FastAPI server or OpenAI (which costs money, so it's only used when you set it):

```json
{
  "voice": {
    "language": "es",
    "speech": {"engine": "auto", "voice": "es_ES-davefx-medium", "speed": 1.0}
  }
}
```

`speech.engine` is `auto` (Piper if installed, then the endpoint if `api_base` is set, otherwise the browser), `piper`, `api`, `browser` or `off`. `voice` is a [Piper voice](https://huggingface.co/rhasspy/piper-voices) name or the path of an `.onnx` file; without it each language gets a default one (Spanish, English, Catalan, French, German, Italian, Portuguese). For an endpoint: `api_base`, `api_key`, `api_model` (default `tts-1`) and `api_voice` (default `alloy`). `speed` goes from 0.5 to 2.0. `quark voice status` shows which voice Quark uses.

### Local models and every OpenAI-compatible provider

```bash
ollama serve                 # if not already running
ollama pull llama3.2         # or whatever model you want
quark --provider ollama chat "hola"
```

`--provider ollama`, `gemini`, `openrouter`, `mistral`, `groq`, `xai`, `deepseek`, `fireworks`, `together`, `cerebras`, `huggingface` and `moonshot` are all the same `OpenAIProvider` pointed at that service's own OpenAI-compatible endpoint — no provider-specific code, so anything that works against OpenAI works against them too, including `/model`'s model listing. `ollama` needs no API key, just a running server; the rest need their own key (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`, `MISTRAL_API_KEY`, `GROQ_API_KEY`, `XAI_API_KEY`, `DEEPSEEK_API_KEY`, `FIREWORKS_API_KEY`, `TOGETHER_API_KEY`, `CEREBRAS_API_KEY`, `HUGGINGFACE_API_KEY`, `MOONSHOT_API_KEY`) like any other provider. `huggingface` talks to Hugging Face's Inference Providers router (`https://router.huggingface.co/v1`), which fans out to whichever backend actually serves that model — not a single company's own API. Override any of their endpoints with `--base-url` (also `QUARK_BASE_URL`) — useful for a proxy.

For anything else that speaks the same OpenAI Chat Completions API — vLLM, LM Studio, a company's internal gateway — `--provider custom --base-url https://wherever/v1` is the same `OpenAIProvider` again, just with no built-in default endpoint to fall back on, so `--base-url` is required. `CUSTOM_API_KEY` is used if the server needs one; most self-hosted ones don't.

**Your ChatGPT plan** (`quark login chatgpt`, then `--provider chatgpt`) uses the ChatGPT Go, Plus, Pro or Business plan you already pay for instead of an API key: OpenAI allows it for open-source apps that run on your own computer. Requests count toward the plan's limits (see them at chatgpt.com/settings/usage), and the models are the ones your plan lists. Claude, Gemini and Copilot subscriptions can't be used this way: their terms don't allow it. See docs/chatgpt-plan.md.

**Cloudflare Workers AI** (`--provider cloudflare --base-url https://api.cloudflare.com/client/v4/accounts/<ACCOUNT_ID>/ai/v1`) is the same OpenAI-compatible pattern too, but its URL encodes your Cloudflare account id, so unlike the providers above there's no single default endpoint to fall back on — `--base-url` is required, the same way it is for `custom`. `--model` is a Workers AI model id like `@cf/meta/llama-3.1-8b-instruct`. Needs `CLOUDFLARE_API_KEY`.

**Azure OpenAI** (`--provider azure --base-url https://your-resource.openai.azure.com --model your-deployment-name`) is its own `AzureOpenAIProvider`, not just `OpenAIProvider` under another name: Azure sends the key as an `api-key` header instead of `Authorization: Bearer`, and its URL encodes the deployment name and an API version instead of just appending `/chat/completions` to `base_url`. `--model` is the *deployment* name you created in Azure, not the underlying model's name — Azure doesn't expose model listing the way `/model` expects, so that's unavailable here. Needs `AZURE_OPENAI_API_KEY`; the API version defaults to `2024-10-21` and can be overridden with `AZURE_OPENAI_API_VERSION`.

**AWS Bedrock** (`--provider bedrock --model anthropic.claude-sonnet-4-5-20250929-v1:0`) talks to Bedrock's Converse API directly over HTTPS, signed with AWS SigV4 implemented by hand (`hmac`/`hashlib`, nothing more) — no `boto3`, so this doesn't add a heavy dependency to every install just for the handful of people who need it. Reads the same env vars the AWS CLI does: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` (for temporary credentials), and the region from `--region`/`AWS_REGION`/`AWS_DEFAULT_REGION` (default `us-east-1`). `--model` is whatever Bedrock model id you're granted access to (Anthropic, Amazon Nova, etc.) — model listing isn't available here either, since that's a separate (IAM-gated) Bedrock API.

**Vertex AI** (`--provider vertex --model claude-sonnet-4-5@20250929 --vertex-project your-gcp-project`) uses Vertex's Anthropic passthrough endpoint, which accepts the same request/response shape as Anthropic's own native API — so `VertexProvider` is a thin subclass of `AnthropicProvider`, swapping the URL, the auth header, and two payload fields. `api_key` here is a short-lived OAuth bearer token, not a real API key: get one with `gcloud auth application-default print-access-token` and set it as `VERTEX_ACCESS_TOKEN` (or `--api-key`), refreshing it yourself when it expires — pulling in `google-auth` just to automate that refresh would be a heavy dependency for what one `gcloud` command already does. `--region`/`VERTEX_REGION` picks the region (default `us-east5`); `--vertex-project`/`VERTEX_PROJECT` is required.

### Provider profiles

Name the providers you use in `~/.quark/config.json` and switch between them without restarting:

```json
{
  "profiles": {
    "local": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen3", "context_window": 32768},
    "cloud": {"provider": "ollama", "model": "glm-5.3-flash:cloud", "context_window": 128000},
    "claude": {"provider": "anthropic", "model": "claude-sonnet-5-5", "api_key_env": "ANTHROPIC_API_KEY"}
  }
}
```

You don't have to edit the file by hand: `/profiles` opens a setup screen in the TUI, the "Model profiles" section of the web UI / desktop app settings, and a guided flow with buttons in Telegram. Each one lets you pick the kind of server, test the connection (the server's models are listed so you choose one instead of typing it), set the context window and a name, and choose the worker and the expert. `/provider add NAME PROVIDER [URL] [MODEL] [--context TOKENS]` does the same in one line, `/provider test NAME` checks a saved one and `/provider remove NAME` deletes it. An API key typed into the TUI or the web goes to `~/.quark/.env`, never to `config.json`; Telegram never asks for one.

When Quark runs in WSL and the server runs on Windows (a local model server, say), `127.0.0.1` only reaches Windows with WSL's mirrored networking. The connection test notices: if nothing answers at `127.0.0.1`, it tries the Windows host's address and, if that works, uses it. If neither answers, it says what to change: the server must listen on `0.0.0.0` and its port must be open in the Windows firewall (or turn on `networkingMode=mirrored` in `.wslconfig`).

A profile takes `provider`, `model`, `base_url`, `api_key` (only for placeholders like `"ollama"`; keep real keys in `~/.quark/.env` and name them with `api_key_env`), `context_window`, `max_tokens`, `images`, `request_timeout` and `description` (a note for the models, e.g. "a local model on another PC"). `main` is always there too: the provider Quark was started with. `/provider` lists them and `/provider NAME` switches (in the TUI, the REPL, `quark web`, the desktop app and Telegram); `--profile NAME` starts on one, and `--profile NAME --model MODEL` starts on it with another of its models. Every profile works on the same session.

`/context` shows the context window and when compaction starts; `/context 64k` changes it for this run and `/context compact 30000` sets the compaction point directly. `/rename NEW-NAME` renames the open session (its forks keep their link, and other front ends on it follow the new name).

### Two models on one conversation: worker and expert

The duo puts two profiles to work on the same conversation: a cheap **worker** (usually a local model) does the routine turns, and an **expert** (usually a frontier cloud model) takes the hard ones and reviews the worker's edits. Most tokens go to the free local model; the expensive one is only paid where it matters.

```json
{
  "profiles": {
    "local": {"provider": "custom", "base_url": "http://127.0.0.1:8080/v1", "model": "qwen3", "context_window": 32768}
  },
  "duo": {"worker": "local"}
}
```

With that, `quark --provider ollama --model glm-5.3-flash:cloud tui` (or `web`, `telegram`, …) runs with `local` as the worker and the model on the command line (`main`) as the expert. `"expert": "cloud"` picks another profile instead.

How each message is routed, in order:

1. `/expert <message>` always goes to the expert; `/worker <message>` always to the worker.
2. Plan mode turns go to the expert (`"plan": "worker"` keeps them local).
3. A message with an expert keyword (*architecture, design, review, refactor, debug, security, optimize*, and their Spanish forms; whole words, any case; replace the list with `"expert_keywords"`) goes to the expert.
4. Everything else starts on the worker. During the turn, the worker can hand over itself with the `ask_expert` tool when it judges the task beyond it, and if its request fails (server off, error) or it gets stuck (invalid tool calls, the same call over and over, out of steps), the expert takes over the same turn with the whole conversation (`"escalate_on_failure": false` turns that off). A worker that can't be reached is given up on after 5 seconds, and the takeover is announced right away. After a failure the worker rests for 5 minutes (`"worker_retry_after"`), so you don't wait on a dead server every turn.
5. When a turn the worker finished changed files, the expert reviews the diff. If it asks for changes, the worker gets one round to make them (`"review_fixes"`), and the expert looks once more. `"review": "off"` skips reviews.

Quark doesn't really *know* how hard a task is: rules 1–3 are cheap and predictable, rule 4 trusts the worker's own judgment plus hard failure signals, and rule 5 catches what slipped through. Every switch and review is shown as a note (and in the web UI's model button: "Duo worker + expert").

`/duo` shows the pair, the settings and this run's counts; `/duo off` and `/duo on` pause and resume it, `/duo worker NAME` / `/duo expert NAME` change who plays each role, `/duo review on|off` toggles reviews, `/duo save` keeps the current pair in `config.json`, and `--duo on|off` decides at startup. Side agents (`spawn_agent`) run on the worker. Both models share one history, so it's compacted to fit the smaller context window. Both are also told who is who (profile, model, where it runs) and that they're the only models in the conversation, so asked "which models are you using?" they answer with the real pair instead of guessing.

Tool-calling quality with a local Ollama model depends entirely on that model: not every one supports it well, so results with `write_file`/`edit_file`/etc. will vary more than with a frontier hosted model.

<!-- --8<-- [end:getting-started] -->

<!-- --8<-- [start:reference] -->
### Project context

If a `QUARK.md` or `AGENTS.md` file exists at the workspace root, its contents (up to 64KB) are appended to the system prompt automatically — a cheap way to give the agent standing context (stack, conventions, gotchas) without repeating it every session. It's reread before every request, so edits apply from the next message.

`/init [focus]` (in `quark tui` and the `quark chat` REPL) writes that guide for you. The model investigates the workspace with `read_file`, `list_dir`, and `search_files` only (each call is shown), then Quark saves its answer to the existing `QUARK.md`, else the existing `AGENTS.md`, else a new `QUARK.md`. Nothing is saved if the model read no files, produced nothing usable, was stopped with Esc, or the guide changed on disk meanwhile. An empty workspace gets a minimal guide. `/init` isn't available in Plan mode, since it writes a file. (`quark init`, the command, is the setup wizard, unrelated.)

### Memory between sessions

Quark keeps short facts from one session to the next, so you don't have to repeat them: how to run this project's tests, a decision you took, that you want answers in Spanish. The agent saves and corrects them itself with the `remember` tool, and deletes them with `forget`, when you tell it a preference, correct it, or it learns something a later session would have to ask again; you can also just say "remember that…". Every session, in the terminal, the TUI, `quark web`, the desktop app, Telegram or an editor over ACP, starts with them in its system prompt, and a fact saved in one conversation reaches the others on their next message.

There are two memories, both plain Markdown with one fact per line:

- **Project**: `~/.quark/memory/projects/<folder>-<hash>.md`, one per workspace (two folders with the same name don't share one).
- **User**: `~/.quark/memory/user.md`, preferences that hold in every project.

They live under `~/.quark`, never in the workspace, so they don't end up in a commit. Each file holds up to 6,000 characters (they go into every request, so they stay small enough for a local model); when one is full the agent is asked to merge or drop facts first. Facts that look like a password, key or token are refused. Both tools also work in Plan mode, since they don't touch the workspace.

`/memory` (terminal, TUI, `quark web`, desktop app, Telegram and editors over ACP) lists both with their paths, numbered `P1, P2…` and `U1, U2…`; `/memory add TEXT` saves a project fact, `/memory add --user TEXT` a user one, `/memory forget P2` removes one, `/memory move P2` moves it to the other memory (say, a preference the model saved for this project only), and `/memory clear project` or `/memory clear user` empties one. You can also edit the files by hand. Turn it off with `--no-memory`, `QUARK_MEMORY=0` or `"memory": false` in `~/.quark/config.json`. With `--minimal-tools` the memory is read but the agent can't change it.

### Build and Plan modes

Quark starts in **Build** mode with every tool you enabled. In **Plan** mode the model only gets `read_file`, `list_dir`, and `search_files`, plus an instruction to investigate and propose changes (steps, affected files, interfaces, expected behavior) rather than write full implementations. Any other tool the model calls in Plan mode is refused before it runs, even one outside the catalog it was shown.

Switch with **Tab** in `quark tui`, or `/plan` and `/build` in `quark tui` and the `quark chat` REPL; `--plan` starts in Plan mode. A Build or Plan turn stops after 120 model requests, a guard against a runaway loop; `--max-steps N` (or `QUARK_MAX_STEPS`) changes it. Turns that nobody watches get 40: scheduled tasks, webhooks and the GitHub Action. Side agents keep their own smaller limit. Both modes share the conversation, so a plan made in Plan mode is there to implement after switching to Build. A switch during a reply applies to the next message.

### Momentum mode

**Momentum** (experimental) is Build mode that works on its own until the task is done, in the spirit of GitHub Copilot's Autopilot. Small models in particular end a turn after a plan, after the first edit, or to ask "shall I go on?"; in Momentum they don't have to be told to continue. The mode adds about 150 tokens:

- **The model says when it's done.** It works exactly as in Build mode. When the task is complete it calls the `goal` tool with `done` and a short summary; Quark then runs the check and, if it passes, that summary is the final answer (no extra request). A model that stops without saying so, often to ask whether to go on, is told once to decide for itself and continue, or to say it's done; a second stop is taken as the end.
- **Proof per requirement, if you want it** (`--momentum-proof`, or `"momentum": {"proof": true}`). Off by default: on the benchmark's hardest task it solved fewer tasks than Build (17 of 40 against 27 of 38, glm-5.3-flash) with more requests. With it on, Quark splits your request into requirements labelled R1, R2… (one per sentence or list item, plus the rules of a short spec file the request names), and before finishing the model backs each one with a test that exists in the project, a command that passed after its last change, or `n/a: why`. One test can prove at most 3 requirements, and a cited test that mentions none of the things a requirement writes as code (`SUM`, `IS NULL`) is pointed out. Quark checks that a proof exists and passes, not that it tests the right thing.
- **Then the check.** **Quark runs the check itself**: the command the model set with `goal` `check=`, or else the project's own test command (`python -m pytest -q`, `npm test`, `cargo test`, `go test ./...`). It goes through `run_shell` with the same approvals, permission rules and sandbox as any other command; if it fails, the output goes back to the model to fix. It isn't run again until a file changes, and if the model ran the exact check itself since the last change, that result counts.
- **A question is just answered.** With no file changed there is nothing to check. A model that tried to change files and gave up after failed edits is sent back once.
- **Kept beside the session.** The check, notes, refusals and (with proof on) the requirements live in a file next to the session (`.NAME.goal.json`), so compaction, a restart or switching from the terminal to the phone doesn't lose them.
- **Stuck is noticed, debugging isn't stopped.** Identical calls in a loop get one nudge to rethink the approach; if the loop goes on, the turn ends and says so. Eight steps with no file changed get one reminder, but never end the turn: a model still reading and running commands may be narrowing down a bug.
- **A no stays a no.** A call refused by you, a deny rule or a hook is remembered for the rest of the task: if the model tries the same call again, Quark refuses it without asking you again. The model is told to report a refusal as a blocker (`goal` with `blocked`) instead of working around it. A blocker reported when nothing was refused (a failed edit, say) is questioned once before the turn ends.
- **Limits you set:** steps (model requests in a row with no file changed, default 120: a run that is still changing files isn't cut by it, only one going round in circles; 10 times that ends any turn), minutes (default 60) and, for models with a known price, dollars (no default). `--momentum-steps`, `--momentum-minutes`, `--momentum-cost`, or `"momentum": {"steps": 80, "minutes": 30, "cost": 2}` in `~/.quark/config.json`; `0` turns minutes or dollars off. **Esc** (terminal), **Stop** (web, desktop) or `/stop` (Telegram) ends a turn at once, as in any mode.
- **An honest last line.** Under the final answer Quark adds what it checked, not what the model claims: `— Momentum: check `python -m pytest -q` passed · 34 steps, 6m 12s` (with proof on, also `9/9 requirements proven`), plus the reason if a limit or a loop stopped it. After 8 steps with no file changed Quark reminds the model once to make the change, and again, more firmly, every 24 steps after that (with a duo, the expert takes over instead). When one long turn fills the context, Quark summarizes its earlier steps (your request stays word for word) and carries on, instead of letting a local server silently drop the start of the conversation.

Pick it with `--momentum`, `/momentum` (terminal, TUI, Telegram), **Tab** in the TUI (Build → Plan → Momentum), the mode switch or Shift+Tab in `quark web` and the desktop app, or the mode menu of an editor over ACP. A new message after a finished task starts a new goal; after a stop (a limit, Esc, a blocker you've now answered) the open goal carries on, and what a longer follow-up asks for joins its requirements ("go on" adds nothing).

**Approvals in Momentum.** A command that can run in the sandbox (bubblewrap on Linux, Seatbelt on macOS, on Windows the accounts made by `quark sandbox setup`: it can write only inside the workspace) goes ahead without asking, even when `--shell-sandbox` is off. A command that would reach outside it (writing to a path outside the workspace, or any command on a computer with no sandbox) is refused without asking: the model is told to find another way, and the last line of the answer names what was refused. Momentum says at the start when the computer has no sandbox (`quark sandbox status`; on Linux and WSL, install bubblewrap). Those commands reach only package registries and code hosts (`@dev`: PyPI, npm, GitHub, GitLab, crates.io, Go's proxy) unless you set `"momentum": {"network": "on"}` (any host), `"off"` or your own list such as `["@python", "example.org"]`; `--shell-network off` or `--shell-allow-domain` win when given. They don't get tokens from the environment (`*_TOKEN`, `*_SECRET`, `*_PASSWORD`, `SSH_AUTH_SOCK`…), and, as with every sandboxed command, credentials in your home folder are hidden: `~/.ssh`, `~/.quark`, cloud and package-manager logins, browser profiles, keyrings, shell history, and anything there whose name says it holds keys (`~/.android-keys`, `~/secrets`, `*.jks`). So `curl` to other sites, integration tests against outside APIs, `git` over SSH, downloads from Maven or Google, and tools that read a token from the environment (`gh`) fail there: add their domains or set `"network": "on"`. Package managers (npm, yarn, pnpm, pip, uv, poetry, cargo, go, Gradle, Deno…) keep their caches in a folder of the workspace's own, `~/.cache/quark-sandbox/<id>`, the one place outside the workspace these commands can write: your own caches stay untouched, and one task can't change another's. On Windows without `quark sandbox setup`, the plain low-integrity sandbox hides no credentials and can't limit the network, so these commands are refused. Side agents (`spawn_agent`) also start without asking, with the turn's own limits: a named one that runs commands gets them sandboxed with the same network or refused, never asked. Side agents get no MCP tools, and the turn's own still ask. While edits ask (`edit_mode` `ask`), side agents ask too, since theirs don't. Permission rules you saved and `--shell-mode auto` work as before, and Build and Plan don't change. To be asked as in Build instead, set `"momentum": {"approve_sandboxed": false}` (commands) or `"approve_agents": false` (side agents) in `~/.quark/config.json`.

#### Background tasks on their own branch

Like the GitHub Copilot app, Momentum can work in the background on its own branch while you go on with yours (git repositories only):

```bash
quark task start "make the parser accept tabs"   # --name parser-tabs; branch quark/parser-tabs
quark task list                                  # queued, running, done, failed, stopped
quark task show parser-tabs                      # last steps, result, changed files; --diff for the diff
quark task stop parser-tabs                      # quark task resume parser-tabs ["also handle CRLF"]
quark task merge parser-tabs                     # or: quark task discard parser-tabs
```

Each task gets a git worktree under `~/.quark/tasks/` on a new branch made from your current HEAD, plus your uncommitted changes, so your working copy is never touched while it runs. A background process runs one Momentum turn there (with the options given before `task`, such as `--model`) and commits the result on the task's branch, unsigned. `merge` brings it into your current branch and stops without changing anything if a file changed on both sides; if the task started from uncommitted changes, only its own work is applied to your working copy, uncommitted. Quark never pushes: `show` prints the `git push` command and the link to open a pull request.

- Commands must be on (`shell_mode` `ask` or `auto`): with them off, the default, a task can still edit files but can't run tests or builds, and Quark says so when it starts.
- Two tasks run at a time; more wait in a queue (`"tasks": {"parallel": 2}` in `~/.quark/config.json`).
- Nobody is at the terminal to approve a step, so, as with `quark chat --json`, a step that would ask is refused and the model is told, except commands that run in the sandbox (see Momentum's approvals above). Those commands reach only package registries and code hosts and get no tokens, as described there. Allow commands for tasks with e.g. `quark --shell-mode auto task start ...` (they run in the task's own copy, sandboxed only if `--shell-sandbox` is on). A task that Momentum stops (a limit, a check that keeps failing) ends as failed, with its work left on its branch to resume.
- `/task WHAT` and `/tasks` do the same from the chat and the TUI, with the conversation's model, and from Telegram, where `/tasks` has buttons to merge, discard or get a task's diff as a file; merge and discard ask for a second tap to confirm, so a stray one does nothing. When `quark web` serves the same folder, the bot hands the task to it, so its permissions are asked on the web page and the phone app.
- In `quark web` (and on the phone), in Momentum mode, the branch button next to the box sends the message as a background task instead. `quark web` runs it, so its permission questions reach the page and the phone like any conversation's, with a push when it's done. Tasks are listed in the sidebar: a working one opens as its conversation (approve its steps there; "Back" returns to yours), a finished one shows its result and diff with **Merge into my branch** and **Discard**.
- Processes are stopped only by a PID whose command line is checked first; a task whose process is gone (say, after a restart) shows as interrupted and can be resumed.

### Read-only directories

The file tools only see the workspace. To let the model also read files elsewhere on your computer without being able to change them, add read-only directories:

```bash
quark --read-dir ~/Documents --read-dir ~/notes tui
```

Also `QUARK_READ_DIRS` (separated like `PATH`) or `"read_dirs": [...]` in `~/.quark/config.json`. In `quark tui` and the `quark chat` REPL, `/read-dir` lists them, `/read-dir add PATH` adds one and `/read-dir remove PATH` removes it, for the current session, from the next message on.

- `read_file`, `list_dir`, `search_files` and `@file` attachments work in them, given an absolute (or `~`) path; relative paths still mean the workspace. The model is told which directories it may read.
- `write_file`, `edit_file` and `delete_file` never reach them, and symlinks inside them that point elsewhere are refused.
- `run_shell` isn't limited by them: with the shell enabled, commands can read whatever your account can.

### Shell permissions

`--shell-mode` (also `QUARK_SHELL_MODE`, or `shell_mode` in `~/.quark/config.json`) decides what `run_shell` may do:

| Mode | Behavior |
|---|---|
| `off` (default) | `run_shell` isn't offered to the model at all. |
| `ask` | Each command needs your approval: a `[y/N]` prompt in `quark chat`, a dialog in `quark tui`. Without a terminal to ask (piped input, CI), commands are rejected. |
| `auto` | Commands run without asking. Only for prompts and providers you trust. |

`--allow-shell`, `QUARK_ALLOW_SHELL=1`, and allowing the shell in `quark init` all mean `ask`.

#### Answering a permission

Wherever it asks (the TUI, `quark web`, the desktop app, Telegram, an editor), a permission can be **allowed**, allowed **always** for the rest of the conversation, **denied**, or denied with **Tell it what to do**: you write what it should do instead ("use `pytest -x`"), and the model gets that with the refusal, so its next step follows it. In the TUI that's the `t` key; in Telegram, the ✍️ button and then your next message; editors (ACP) only offer allow, always and reject, so write the instruction in the chat after rejecting.

By default an unanswered permission waits as long as it takes (`quark web` can push a reminder to your phone: see [the remote API](https://rmoya81.github.io/Quark/remote-api/#push-notices)). `"approval_deny_after": 15` in `~/.quark/config.json` (minutes, also `QUARK_APPROVAL_DENY_AFTER`) refuses it by itself after that long, telling the model nobody answered; the card shows the time left.

#### Permission rules

Rules let the agent do some things in a project without asking, and refuse others outright, even with `--shell-mode auto` or `--edit-mode auto`. A rule is `TOOL(PATTERN)`, where `*` matches anything:

| Rule | Matches |
| --- | --- |
| `run_shell(pytest *)` | `pytest`, `pytest -x tests/` |
| `run_shell(git push*)` | any `git push` |
| `files(docs/*)` | writing, editing or deleting anything under `docs/` (`write_file(...)`, `edit_file(...)`, `delete_file(...)` for one kind) |
| `read_file(*.env)` | reading `.env` files (a deny rule here keeps secrets out of the conversation) |
| `mcp(github.*)` | any tool of the `github` MCP server (`mcp(github.delete_*)` for some) |
| `load_skill(NAME)`, `spawn_agent(NAME)` | that skill, that subagent |

The [permissions and hooks guide](https://rmoya81.github.io/Quark/permissions/) puts modes, rules and hooks together on one page.

Deny wins over allow. A shell command with several parts (`a && b`, `a | b`, `$(...)`, backticks) is allowed only if every part is, and refused if any part is. A change to a `permissions.json` file is always asked, whatever the rules say.

```bash
quark permissions                                # list them
quark permissions allow 'run_shell(pytest *)'    # this project
quark permissions deny 'run_shell(rm *)' --everywhere
quark permissions remove 'run_shell(pytest *)'
```

Where Quark asks, **Always in this project** allows it and saves a rule for requests like it: on the `quark web` and desktop card it's shown first and editable, in the TUI it's the `p` key (also editable), in Telegram the 📁 button, which shows the rule. In `quark web` and the desktop app, *Settings › Permission rules* lists, adds and removes them. Yours are kept in `~/.quark/permissions.json`.

A project can bring its own in `.quark/permissions.json` (`{"allow": [...], "deny": [...]}`). Its **deny** rules always count. Its **allow** rules don't count until you accept them (`quark permissions trust`, or *Accept its allow rules* in Settings), so a repository you clone can't give itself permissions. Acceptance is for that exact file: if it changes, it stops counting until you accept it again.

#### Sandboxing `run_shell`

`--shell-sandbox` (also `QUARK_SHELL_SANDBOX=1`, or `shell_sandbox` in `~/.quark/config.json`) confines what `run_shell` commands can write. The command can still read anything it could before (so `pip`, `git`, `curl` etc. keep working), but a write anywhere outside the workspace fails instead of landing on `$HOME`, `/etc`, or another project:

- **Linux**, with [bubblewrap](https://github.com/containers/bubblewrap) (`bwrap`) installed: the whole filesystem is bound read-only, the workspace is re-bound read-write, and `/tmp` is a throwaway tmpfs.
- **macOS**: a Seatbelt profile run through the built-in `sandbox-exec` denies every file write except under the workspace, the system temp directories (`/tmp`, `$TMPDIR`) and `/dev`. Nothing to install.
- **On every system**, git's own files stay out of reach, because git runs what a repository's settings and hooks name outside the sandbox: `.git` can't be renamed, replaced or deleted; the settings and hooks of the project, its submodules and its linked worktrees can't be changed; anything a command leaves that would make git read its settings from elsewhere is removed; and a repository a command creates keeps only plain settings (remote, branch, user). Commits, branches and stashes work as usual. On macOS a command can't create a new repository or add a submodule at all, and what it leaves running in the background ends with it; a process that detaches itself into a new session can outlive the command, and then only the Seatbelt rules (not the check after the command) hold for it. Change git's settings yourself, from a terminal.
- **Windows**, nothing to install and no administrator rights: the command runs at low integrity (the mechanism browsers use for their sandboxes), which can't write anything that isn't labelled for it, registry included. Quark labels the workspace and a temp folder of its own (set as `TEMP`). Each workspace also gets a SID of its own that the command's token carries, so `.git/hooks` and `.git/config` can't be changed, `.git` can't be renamed or deleted, and other projects where you've used the sandbox are out of reach too. The command also gets a desktop of its own and a job object that ends everything it started. Git Bash, PowerShell, `git`, `pip` and `pytest` work inside. What it can't do: cut or filter the network (Windows can't single out one process tree without administrator rights), hide secrets such as `~/.ssh` from reads, or keep the command out of `%USERPROFILE%\AppData\LocalLow`, which Windows leaves writable at low integrity. The labels stay on the workspace after Quark exits, and the first labelling of a big project can take a moment.
- **Windows, stronger, optional**: `quark sandbox setup` asks for administrator rights once (the usual Windows prompt) and creates two hidden local accounts, `QuarkSandboxOff` and `QuarkSandboxOn`, plus a Windows Firewall rule that blocks all outbound traffic of the first. From then on `run_shell` commands run as one of them (the second stage of the launcher starts there and applies everything above on top). Because they aren't you, your home folder is closed to them: `.ssh`, browser profiles, documents, other projects; Quark opens only the workspace, the program folders on your `PATH` and its own Python inside your home folder, and `~/.gitconfig` (read only). And `--shell-network off` and `--shell-allow-domain` now work on Windows: the command runs as the offline account, whose only way out is Quark's filtering proxy on `127.0.0.1`. The passwords are random and kept encrypted with your Windows login (DPAPI). `quark sandbox status` says whether it's set up; `quark sandbox remove` takes it all away. Limits: DNS lookups go through Windows' own resolver, so names still resolve; loopback is never filtered, so a command can reach services on `127.0.0.1`; your own Git credentials and SSH keys aren't available inside, so `git push` from a sandboxed command fails. Setup ends by checking that the rule really cuts the offline account's network (on a managed PC, group policy can tell Windows Firewall to ignore rules made on the PC); if it doesn't, `--shell-network off` and `--shell-allow-domain` stay refused, and `quark sandbox status` checks again. Inside the sandbox (this mode and the default one) Windows' own TLS (schannel) doesn't work, so tools that use it can't open HTTPS sites: Git Bash's `curl`, PowerShell's `Invoke-WebRequest`, .NET. Quark switches Git to OpenSSL there (`http.sslBackend=openssl`), so `git clone`/`fetch` over HTTPS work; Python, pip, Node and npm use OpenSSL already. On a network that inspects TLS with its own certificate, OpenSSL doesn't know it: set `http.sslCAInfo` in your `~/.gitconfig` to a file with it. Caches that tools keep under `%APPDATA%`/`%LOCALAPPDATA%` (npm, pip) go to the account's `AppData\LocalLow\Quark`, and Rust's `rustup`/`cargo` in your home folder are opened to it for reading (builds work; fetching new crates writes to your `.cargo`, which stays read-only to them).

`--shell-network off` (also `QUARK_SHELL_NETWORK=off`, or `"shell_network": "off"` in `~/.quark/config.json`) also cuts the network for `run_shell`: a new, empty network namespace on Linux (`bwrap --unshare-net`, only a private loopback) and `(deny network*)` on macOS. It implies `--shell-sandbox`. A network cut is never skipped quietly: if there's no sandbox to enforce it (Linux without `bwrap`), or the sandbox can't cut the network (Windows without `quark sandbox setup`), commands are refused with an error rather than run with the network on. The default is `on`.

Between all and nothing, `--shell-allow-domain` lets commands reach only the domains you list, and their subdomains (`github.com` covers `api.github.com`). Repeat the flag or separate with commas; presets cover the usual needs: `@python` (PyPI), `@node` (npm, yarn), `@github`, `@gitlab`, `@rust`, `@go`, and `@dev` for all of them. Also `QUARK_SHELL_ALLOW_DOMAINS=github.com,@python`, or `"shell_allow_domains": ["@dev"]` in `~/.quark/config.json`.

```bash
quark --shell-mode auto --shell-allow-domain @python --shell-allow-domain github.com
```

The command runs in the sandbox with no network of its own, and Quark runs a small proxy outside it for the length of the command: `HTTP_PROXY`/`HTTPS_PROXY` point at it, so `pip`, `npm`, `git`, `curl` and most other tools go through it without any setup. It lets HTTPS (`CONNECT`) and plain HTTP through to the listed hosts only; any other host gets `403`, and the command's output ends with a line naming what was blocked, so the model (and you) can tell why it failed. A program that ignores the proxy variables simply has no network. The proxy resolves names itself and refuses allowed names that point at the computer's own loopback or link-local addresses, so a listed domain can't be used to reach `quark web` or other local services. If Quark itself runs behind a company proxy (`HTTPS_PROXY` in its environment), allowed connections go through that proxy. Like `--shell-network off`, it implies `--shell-sandbox` and is never skipped quietly: without a sandbox, commands are refused. `--shell-network off` wins over a domain list. Telegram's `/sh` follows the same rule.

#### Opening one path outside the project

Some commands need to write one place outside the workspace: a package manager's cache, a build folder next to the project, a tool's own settings. Instead of turning the sandbox off for them, the model names that path in `run_shell`'s `write_paths`, and you approve that exact path for that command. A separate card asks it, even with `--shell-mode auto`. **Always** on that card means that path for the rest of the conversation, never any other path. Everything else stays closed. When a sandboxed command fails on a write outside the project, its output says so and mentions `write_paths`, so the model knows it can ask.

- **What you're shown** is the real path, after `~`, relative paths, `..` and symlinks are resolved, plus what the model asked for if that differs. A folder that doesn't exist yet is created by Quark once you approve it.
- **What is never offered**, so the model can't even ask: the root of a drive, the home folder or anything above the project, the project itself (it's already writable), credentials (`~/.ssh`, `~/.gnupg`, `~/.aws`, `~/.docker`, `.netrc`, … and any folder called `.ssh` and the like, wherever a link points), Quark's own folder (`~/.quark`, with its keys, hooks and plugins), places whose contents run later outside the sandbox (`~/.bashrc` and the other shell startup files, `~/.local/bin`, `~/bin`, `~/.cargo/bin`, `~/.gitconfig`, autostart, systemd units, LaunchAgents, the Windows Startup folder, editor and agent settings), folders that hold many programs' settings (`~/.config`, `~/.cache`, `AppData`; one folder inside them is fine), the code Quark and its Python run from, and system folders.
- **Between your yes and the run**, the path is checked again: it must still lead to the same folder (device and inode), with no symlink anywhere along it. On Linux the folder is opened one component at a time without following links and that open folder is what bubblewrap mounts (`--bind-fd`), so swapping it for a link afterwards changes nothing. On macOS Seatbelt checks the real path of every write. On Windows the folder is held open so it can't be moved, Windows' own name for it must match, a junction is refused, and its low-integrity label is put on only for that command and taken off afterwards.
- `--shell-allow-path PATH` (repeatable; also `QUARK_SHELL_ALLOW_PATHS`, separated like `PATH`, or `"shell_allow_paths": [...]` in `~/.quark/config.json`) opens a path for every sandboxed command without asking, for paths you always want writable. System folders are allowed there (it's your choice), but credentials, Quark's own folder and the rest of the list above are still never opened. It also applies to Telegram's `/sh` and to runs with nobody to ask (`quark chat --json`), where a path that isn't listed is refused.

Reading was never limited (except the hidden credentials on Linux and macOS, which stay hidden), and a grant doesn't change the network rules. On Windows, files the command creates in a granted folder keep a low-integrity label after it ends, and other low-integrity programs of yours could write into that folder while the command runs.

It's defense-in-depth on top of approval and the workspace-as-cwd default, not a replacement for either: a command you approve can still read broadly, and with the network on it can reach anything the network can. Without `--shell-network off`, if no sandbox is available (Linux without `bwrap`), Quark warns once and runs commands unsandboxed, same as without the flag.

### Language servers: errors after every edit

If you have a language server installed, Quark uses it: after every `write_file` or `edit_file` on a file it handles, the server's errors and warnings for that file are added to the tool's result, so the model sees `line 12, col 5: error: "total" is not defined` right away instead of finding out with a `run_shell` round trip (or not at all). Two more tools ask the server instead of searching text: `find_definition` (where a function, class or variable is defined) and `find_references` (every place it's used). With `--progressive-tools` they sit behind a `code` topic.

Quark installs no server; it uses the first one on your `PATH` for each kind of file:

| Files | Servers, in order |
|---|---|
| `.py`, `.pyi` | `pyright-langserver` (`pip install pyright` or `npm i -g pyright`), `basedpyright-langserver`, `pylsp` |
| `.ts`, `.tsx`, `.js`, `.jsx`, `.mjs`, `.cjs`, `.mts`, `.cts` | `typescript-language-server` (with TypeScript in the project or installed globally), TypeScript 7's own `tsc --lsp` |
| `.rs` | `rust-analyzer` (`rustup component add rust-analyzer`) |
| `.go` | `gopls` |
| `.c`, `.h`, `.cpp`, `.cc`, `.hpp`… | `clangd` |

When the project uses a language that has no server installed (Quark looks at files like `pyproject.toml`, `package.json`, `Cargo.toml` or `go.mod`, and at the code itself), the first edit to such a file says it wasn't checked, and the agent gets an `install_language_server` tool. It always asks you first, on the usual permission card, showing the exact command: `pipx install pyright` (or `uv tool install pyright`, or `npm install -g pyright`), `npm install -g typescript typescript-language-server`, `rustup component add rust-analyzer` or `go install golang.org/x/tools/gopls@latest`, whichever package manager you have. It installs for your user, from an empty temporary folder, so nothing in the project (its code, `.npmrc` or `go.mod`) takes part, and the server works straight away, without restarting Quark. For C and C++ it only says to install `clangd` from your system's packages. From a terminal, `quark lsp` lists what the project needs and what's installed, and `quark lsp install` installs what's missing, asking for each. `"lsp_offer_install": false` in `~/.quark/config.json` turns the offer off.

A server starts the first time it's needed and stays up for the session; `quark web` and Telegram share one per workspace across conversations. The first check waits for the server to load the project (a few seconds for pyright, around ten for rust-analyzer); later ones take under a second. If a server fails to start, the next one installed for that kind of file is tried. Only errors and warnings are shown (at most 20), not hints.

`rust-analyzer` starts with build scripts, proc macros and `cargo check` turned off, because those run the project's own code. Language servers are only ever taken from your own configuration, never from the project's files, so opening a repository can't make Quark run a command it chose.

`--lsp off` (also `QUARK_LSP=off`, or `"lsp": "off"` in `~/.quark/config.json`) never starts one. `"lsp_timeout"` sets how many seconds to wait for an answer (default 8; the first wait is at least 25). To add a server or change how one starts, use `"lsp_servers"`; an entry named like a built-in replaces it, and `false` turns a built-in off:

```json
{
  "lsp_servers": {
    "ruby-lsp": {"command": ["ruby-lsp"], "extensions": [".rb"], "language_id": "ruby"},
    "rust-analyzer": {"command": ["rust-analyzer"], "extensions": {".rs": "rust"},
                      "initialization_options": {"cargo": {"buildScripts": {"enable": true}}}},
    "pylsp": false
  }
}
```

### Hooks

Hooks are your own commands that Quark runs at fixed points of a turn: block `rm -rf` before it runs, format a file right after the agent edits it, add the current branch to every message, or keep the agent going until the tests pass. The format is Claude Code's `hooks` setting, so a block can be copied across:

```json
{
  "hooks": {
    "PreToolUse": [
      {"matcher": "run_shell", "hooks": [{"type": "command", "command": "~/.quark/hooks/no-rm.sh"}]}
    ],
    "PostToolUse": [
      {"matcher": "edit_file|write_file",
       "hooks": [{"type": "command", "command": "jq -r .tool_input.path | xargs ruff format", "timeout": 30}]}
    ]
  }
}
```

See also the [permissions and hooks guide](https://rmoya81.github.io/Quark/permissions/), which says in what order hooks and rules decide.

They go in `~/.quark/config.json` (yours: they always run) or in the project's `.quark/hooks.json`. **Project hooks don't run until you approve them**: a repository you clone could carry that file, so Quark tells you it's there and skips it until you look at it with `/hooks` and approve it with `/hooks trust` (in the terminal, the TUI or the web). The approval is for that exact content: if the file changes, by a `git pull` or by the agent itself, the hooks stop running until you approve it again. `/hooks untrust` withdraws it.

| Event | When | Exit code 2 (or `"decision": "block"`) |
|---|---|---|
| `PreToolUse` | before a tool call; `matcher` is a regular expression on the tool's name | the call isn't run, and stderr (the reason) goes to the model |
| `PostToolUse` | after a tool call | stderr goes to the model with the result |
| `UserPromptSubmit` | when you send a message | the message isn't sent; you see why |
| `Stop` | when the agent is about to give its final answer | it goes on, with stderr as its next instruction (at most 3 times a turn) |

Each command gets a JSON object on stdin: `hook_event_name`, `session_id`, `transcript_path`, `cwd`, `permission_mode`, and `tool_name` + `tool_input`, `tool_response`, `prompt` or `stop_hook_active`. `tool_input` also carries Claude Code's names for the same arguments (`file_path`, `old_string`, `new_string`), and matchers written with Claude Code's tool names (`Bash`, `Edit`, `Write`, `Read`, ...) match the Quark tool they stand for. Exit 0 is fine (for `UserPromptSubmit`, stdout is added to your message as context); any other code is a failed hook: you see a notice and the turn goes on. A command can also print JSON: `continue: false` with `stopReason` ends the turn, `systemMessage` shows you a notice, and `hookSpecificOutput` can carry `permissionDecision` (`deny` blocks the call, `allow` skips Quark's own approval for it, `ask` asks you even in auto mode), `updatedInput` (new arguments for the call) and `additionalContext`.

Hooks run in the project folder (a side agent's own copy of it, for its calls), with `QUARK_PROJECT_DIR` and `CLAUDE_PROJECT_DIR` set, without the API keys Quark loaded from `.env` files, and outside the shell sandbox, like any program you set up yourself. Default timeout: 60 seconds (`"timeout"` per hook).

### Skills

Skills are folders of instructions the model can load when a task matches them. With `--skills-mode ask` or `auto` (also `QUARK_SKILLS_MODE`, or `skills_mode` in `~/.quark/config.json`; default `off`), Quark looks for `<name>/SKILL.md` in `~/.quark/skills/`, then the workspace's `skills/`, then `.agents/skills/` (the first skill with a given name wins, up to 24):

```markdown
---
name: release
description: Steps to cut a release of this project
---
1. Bump the version in pyproject.toml ...
```

The model sees only the names and descriptions (each shortened to 160 characters, 8KB in all), inside the description of one `load_skill` tool. It calls `load_skill(name)` for the instructions (up to 64KB) or `load_skill(name, path)` for a file bundled in the skill's folder (up to 32KB, never outside it). In `ask` mode each load needs your approval, in `auto` it doesn't, and `off` skips discovery so the tool doesn't exist. Plan mode never loads skills. A skill is text the model will follow, so only enable skills from sources you trust: a workspace's `skills/` folder comes with the repository.

This is the same `SKILL.md` shape used by [Agent Skills](https://www.anthropic.com/news/agent-skills) (Claude Code, claude.ai, Claude Cowork plugins): a folder with a `SKILL.md` whose frontmatter has `name` and `description`, plus whatever bundled files it references. A skill written for one of those drops straight into `~/.quark/skills/<name>/` or the workspace's `skills/` — no conversion needed — and one written for Quark works there too.

### MCP servers

With `--mcp-mode ask` or `auto` (also `QUARK_MCP_MODE`, or `mcp_mode` in `~/.quark/config.json`; default `off`), Quark starts the servers listed in `~/.quark/mcp.json` and offers their tools to the model as `mcp__<server>__<tool>`. Local servers use stdio, remote ones Streamable HTTP:

```json
{
  "mcpServers": {
    "project-tools": {"command": "node", "args": ["/path/to/server.mjs"], "cwd": "/path/to/project", "env": {}},
    "remote-tools": {"url": "http://127.0.0.1:3000/mcp", "headers": {}}
  }
}
```

- `ask` approves each call (a `[y/N]` prompt, or a dialog in the TUI); `auto` runs them directly; `off` starts nothing.
- A server that fails to start is skipped with a warning. At most 32 tools are offered; a tool whose input schema is over 8KB is skipped, all definitions together are capped at 64KB, and server instructions (folded into the system prompt) at 8KB.
- Results keep their text (up to 48,000 characters, beginning and end). Images a tool returns (a screenshot, a chart; PNG, JPEG, GIF or WebP, up to 4 of 5 MB) go to the model when it accepts images; a text-only model (`--no-images`) is told they weren't shown.
- Audio a tool returns (a voicemail, a recording; up to 2 clips of 20 MB) goes to models that hear it: OpenAI-compatible servers with a WAV or MP3 clip, on by default for models named `*audio*` or `*omni*` and for Gemini, or with `--audio on` (`QUARK_AUDIO`, `audio` in the config; `--audio off` to stop it). Otherwise Quark transcribes it with the voice-note engine when one is set up (`quark voice setup`) and gives the model the text, or tells the model it wasn't heard.
- An executed MCP call forgets what the model had read (like `run_shell`), since a server may change files. Plan mode never calls MCP tools, and `--minimal-tools` doesn't load them.
- MCP servers run with your account's permissions; only configure servers you trust.
- Servers start in parallel. They don't inherit your provider API keys (`*_API_KEY`) or anything loaded from a `.env` file; give a server the keys it needs in its `env`.

With many MCP servers configured, sending a full JSON-schema tool definition per remote tool on every turn adds up. `--mcp-code-mode` (also `QUARK_MCP_CODE_MODE`, or `mcp_code_mode` in the saved config; default `off`) replaces that with a single `run_mcp_code` tool: its description lists every available call as `mcp.<server>.<tool>(...)` with a one-line summary, and the model writes a short Python script that calls them as plain functions (`print(mcp.project_tools.search(query="..."))`) instead of one tool call per MCP call. The script runs with no imports, no file or network access, and no builtins beyond basic types and control flow — the only thing it can do is call the listed `mcp.*` functions, each of which still goes through `--mcp-mode`'s own per-call approval exactly as if the model had called it directly.

### Side agents

With `--subagents-mode ask` or `auto` (also `QUARK_SUBAGENTS_MODE`, or `subagents_mode` in `~/.quark/config.json`; default `off`), Quark offers a `spawn_agent` tool so the model can delegate a bounded, self-contained sub-task — "add docstrings to every function in utils.py", "write unit tests for parser.py" — to a short-lived side agent instead of doing it inline.

The side agent never sees this conversation and works alone in its own isolated copy of the workspace: a throwaway, detached git worktree when the workspace is a git repository — with your uncommitted changes (modified, new and deleted files; not ignored ones) copied in, so it starts from what you see right now, not from the last commit — or a plain directory copy under your temp directory otherwise. If the workspace is a subdirectory of the repository, the side agent works in that same subdirectory of its copy and never above it. It gets the same provider/model and the default (non-minimal) file tools, but no shell, no skills, no MCP servers, and no `spawn_agent` of its own — one level of delegation only — plus a lower tool-call budget (12 rounds) than a normal session, since it's meant for one sub-task, not an open-ended conversation.

Its file changes are merged back into the real workspace automatically once it finishes — a 3-way merge per file (`git merge-file`, with the snapshot the side agent started from as the common ancestor: a snapshot commit in a git workspace, a second copy of the workspace otherwise), including files it creates in new directories, so it works even if you, the main agent or another side agent changed the workspace in the meantime. In a git workspace your index is never touched, and no branch or commit is left behind. A change that applies cleanly just lands in the file (changes to neighbouring lines, which `git merge-file` alone calls a conflict, are both applied when no line was changed twice); one that doesn't is left with normal `<<<<<<< workspace`/`=======`/`>>>>>>> side agent` conflict markers to resolve, the same as a merge conflict, and `spawn_agent`'s result says which files landed cleanly and which didn't. A file that can't be merged at all (a binary file changed on both sides, or one you deleted meanwhile) is left exactly as it is in your workspace, and the worktree (or copy) is kept so the side agent's version isn't lost — the result names the files and what to remove afterwards. Files ignored by `.gitignore` (an `.env`, a local config) aren't merged: when the side agent leaves any, outside caches and build folders, the result names them and the worktree is kept so they can be copied over. A file the side agent deleted that changed in your workspace meanwhile keeps your version, and the result says so. Otherwise it's cleaned up. Only if `git` isn't installed at all is the copy left under your temp directory for you to merge by hand. The result also carries the side agent's diff (up to 4,000 characters), so the main agent can check the work without reading every changed file again. `ask` approves each spawn (a `[y/N]` prompt, or a dialog in the TUI); `auto` runs it directly, and several side agents asked for in one reply run at the same time: up to four by default, up to 64 with `--max-agents N` (also `QUARK_MAX_AGENTS`, or `max_agents` in `~/.quark/config.json`). Fewer start when the disk can't hold that many copies of the project, with a notice saying so; their merges back happen one at a time. Each one costs very little memory (measured: 64 side agents at once raised Quark's memory from 39 to 49 MB) but one copy of the project on disk (about 9 MB each for Quark's own repository); `off` doesn't offer the tool at all.

#### Named subagents

You can also define reusable subagents in markdown files, in the same format Claude Code and Antigravity CLI (`agy`) use, so the ones you already have work as they are:

```markdown
---
name: code-reviewer
description: Reviews a diff for bugs and security issues. Use after changing code.
tools: Read, Grep, Glob
model: opus
---
You are a rigorous code reviewer. Report each issue with file, line and a suggested fix.
```

Quark looks for them in `.agents/agents/` and `.claude/agents/` (workspace), then `~/.quark/agents/`, `~/.claude/agents/` and `~/.gemini/config/agents/` (user-wide); the first definition of a name wins. Each folder is searched recursively, and both `<name>.md` and agy's `<name>/agent.md` layout work. A file without a `description` is skipped, so a README in one of these folders is ignored.

When `--subagents-mode` is `ask` or `auto`, `spawn_agent` lists every definition it found (name and description) and takes an optional `agent` argument, so the model can pick one whose description matches the task. That side agent runs exactly like any other (isolated copy, merged back), but with:

- **the file's body as its instructions**, ahead of Quark's own short side-agent note;
- **`tools`** (and `disallowedTools`) limiting which of the side agent's tools it gets. Claude Code's names (`Read`, `Write`, `Edit`, `Grep`, `Glob`, `LS`, `WebSearch`), agy's (`read_file`, `edit_file`, `write_file`, `run_command`, ...) and Quark's own are all understood. Names Quark doesn't have are ignored and mentioned in the result. A side agent gets a shell only when its `tools` list `Bash` (or `run_command`/`run_shell`) and the main session has one, with the same approval (`--shell-mode`), sandbox and network settings, working in its isolated copy. Omitting `tools` gives every side-agent tool except the shell;
- **`model`**: `inherit` (the default) keeps the current model; `sonnet`, `opus`, `haiku` and `fable` map to Claude models on `--provider anthropic`, and `flash`/`pro` to Gemini models on `--provider gemini`; any other value is used as a full model id on the current provider. A short name with no equivalent on the current provider (say `flash` on Anthropic) falls back to the current model and the result says so;
- **`profile`** (Quark only): run on one of your provider profiles from `~/.quark/config.json` (its provider, URL, model and key), so a role can use another server or a cloud model while the session stays on a local one. `model`, if also set, then picks another model on that profile's provider. A profile that doesn't exist falls back to the current model and the result says so;
- **`maxTurns`** replacing the default budget of 12 tool rounds.

Other fields (`color`, `permissionMode`, `hooks`, `mcpServers`, `skills`, `mainAgent`, ...) are ignored, the same way both tools ignore fields they don't know. agy's `subagent: false` (main-agent only) skips the file.

#### The team: `/equipo`

Quark ships seven role templates for a small development team: `arquitecto` (designs and plans; reads and searches the web, writes nothing), `senior` (implements; files and shell), `junior` (writes and runs tests; files and shell), `reviewer` (reviews and gives a verdict; read-only), `devops` (environment, CI/CD, packaging; files and shell), `pm` (requirements and task plans; files, no shell) and `researcher` (compares options with sources; web and files).

- `/equipo TASK` (or `/team TASK`) runs **arquitecto → senior → junior → reviewer** on the task, one after another. Each works like a named subagent, in its own isolated copy, and its changes are merged back before the next starts, so the junior tests the senior's code and the reviewer reads both. Each role gets the task plus the earlier roles' reports and diffs. The chain stops if the architect or the senior fails, and the reply ends with the reviewer's verdict. It is one turn: `/undo` takes back every file the team changed. It doesn't need `--subagents-mode` (you asked for it), but it doesn't run in Plan mode, and without a shell (`--shell-mode off`) no role can run the tests.
- `/equipo` lists the roles with the model and tools each one gets.
- `/equipo init` copies the seven templates to `.agents/agents/` (existing files are left alone) so you can edit their instructions, `tools`, `model` or `profile`. On `--provider ollama` it writes the Ollama cloud models the roles were tuned for (`nemotron-3-super:cloud`, `deepseek-v4-pro:cloud` for the reviewer, `qwen3.5:cloud` for devops); elsewhere every role starts on the current model (`model: inherit`). A role defined in any subagent folder above replaces the bundled one, and with `--subagents-mode` on, `spawn_agent` can use all seven.

More in [the team guide](https://rmoya81.github.io/Quark/team/).

It works the same in the terminal, the TUI, `quark web`, the desktop app, Telegram and ACP editors.

### Plugins

With `--plugins-mode ask` or `auto` (also `QUARK_PLUGINS_MODE`, or `plugins_mode` in `~/.quark/config.json`; default `off`), Quark loads Python plugins: `*.py` files directly under `~/.quark/plugins/` or the workspace's `.agents/plugins/` (first match per filename wins), each defining a module-level `PLUGIN = MyPlugin()` that contributes its own `Tool` subclasses — for when a skill (text) or an MCP server (a separate process) isn't enough and you're willing to write Python that runs inside Quark itself:

```python
# ~/.quark/plugins/word_count.py
from quark.plugins import Plugin
from quark.tools.base import Tool

class WordCountTool(Tool):
    name = "word_count"
    description = "Count words in a string."
    parameters = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    def run(self, text: str) -> str:
        return str(len(text.split()))

class WordCountPlugin(Plugin):
    name = "word-count"

    def tools(self, workspace):
        return [WordCountTool()]

PLUGIN = WordCountPlugin()
```

A plugin can also override `system_prompt(self, workspace) -> str | None` to add its own instructions to the agent's system prompt, for when the tool's name/description alone isn't enough context for the model to use it well (e.g. "always check with `word_count` before summarizing anything longer than a paragraph"). Most plugins don't need this — it's additive, so existing plugins with only `tools()` keep working unchanged.

A plugin's code runs in Quark's own process with its full permissions the instant the file is imported — unlike a skill or an MCP call, there's no per-call approval the model can be asked for, since importing *is* running it. `ask` mode only lists candidate files by name (nothing is imported yet) and asks once before importing any of them; `auto` imports yours (`~/.quark/plugins/`) directly, but a project's own (`.agents/plugins/`, which come with the repository you opened) only once you've read them and run `quark plugin trust` in that folder, so opening a cloned repository never runs its code without asking. That trust covers the files exactly as they are: any change (a `git pull`, an edit, a new file) needs `quark plugin trust` again; `quark plugin untrust` withdraws it and `quark plugin list` shows what would load; `off` doesn't even look. Only enable this for plugins you wrote yourself or fully trust. A plugin that fails to import, or doesn't define a valid `PLUGIN`, is skipped with a warning instead of stopping Quark; at most 16 plugin files are loaded.

`quark plugin init <name>` scaffolds a starter file like the one above (into `./.agents/plugins/`, or `~/.quark/plugins/` with `--user`) so you don't start from a blank file; `--force` overwrites one that's already there. [PLUGINS.md](PLUGINS.md) is a plain index of plugins people have written, to find and copy from — Quark doesn't load anything from it itself.

`quark plugin install <name>` installs one from the plugin index, [plugins/index.json](https://github.com/rmoya81/Quark/blob/main/plugins/index.json): five made with Quark (`test-runner`, `git-changes`, `secret-guard`, `notify-done`, `sqlite-browser`, see [PLUGINS.md](PLUGINS.md)). Each file must match the sha256 the index lists for it. `quark plugin search` lists them and `quark plugin update` brings installed ones up to date; `--index` or `QUARK_PLUGIN_INDEX` points at another index (a URL or a file).

`quark plugin install <source>` also fetches someone else's: a local `*.py` path, an http(s) URL to one, or a git repo URL (append `#path/to/plugin.py` when the repo doesn't have exactly one `*.py` file at its root). It's written to `~/.quark/plugins/` (`--project` for the workspace's `.agents/plugins/` instead, `--name` to pick its filename, `--force` to overwrite) — but only once it's actually been imported and shown to define a working `PLUGIN`; a source that fails that check is removed again instead of being left half-installed. Same trust model as any other plugin: installing doesn't load it, `--plugins-mode` still does.

A plugin can also override four lifecycle hooks to observe a turn as it happens, instead of only contributing tools: `on_turn_start(session)` and `on_turn_end(session, result)` bracket each `agent.step()` call, and `on_tool_call(name, arguments)`/`on_tool_result(name, arguments, output)` bracket each tool run inside it. These are observation points, not interception — a hook can't change, cancel or replace what's happening (unlike a plugin's own `Tool`, whose output does feed back into the conversation); they're for logging, metrics, or notifications. All four are no-ops by default, so existing plugins are unaffected, and one plugin's broken hook is caught and logged without affecting another plugin's or stopping the agent.

Two more hooks genuinely change what happens, for when observing isn't enough: `before_tool_call(name, arguments)` runs just before `on_tool_call`, and can return `{"arguments": {...}}` to replace a call's arguments, or `{"block": True, "reason": "..."}` to stop it from running at all (its result becomes that reason, reported to the model as an error) — handy for a policy plugin that refuses `run_shell` with certain commands, say. `before_request(messages, tools, system)` runs just before the provider is asked to complete, and can return a dict with any of those three keys to override it for that request only — e.g. to append something to the system prompt based on what's in the conversation so far. Both are no-ops by default; when more than one plugin defines one, each sees the previous plugin's override, and a plugin's own exception is caught and logged rather than breaking the turn, same as the observation-only hooks. A plugin that intercepts like this can still break your workflow if it's buggy or malicious — exactly why `--plugins-mode` defaults to off.

A plugin can also register a whole provider or MCP server, not just tools. `providers(self) -> dict[str, factory]` makes a name selectable with `--provider <name>`, where `factory` takes `(api_key, model, base_url)` and returns a `Provider` — a plugin provider manages its own credentials (reading its own environment variable, the same way the built-in Bedrock provider does), since it's never asked for a Quark-managed API key. `mcp_servers(self) -> dict[str, dict]` contributes extra entries shaped like `mcp.json`'s `mcpServers`, started the same way a hand-written one is — your own `~/.quark/mcp.json` always wins a name collision, so a plugin can add a server but never override one you configured yourself. Both default to `{}` (nothing contributed) and are read once, while plugins load — well before any tool runs, since the provider itself may need to already exist:

```python
class AcmeProvider(Plugin):
    name = "acme"

    def tools(self, workspace):
        return []

    def providers(self):
        def build(api_key, model, base_url):
            from acme_sdk import AcmeClientProvider
            return AcmeClientProvider(model=model)
        return {"acme": build}

    def mcp_servers(self):
        return {"acme-search": {"command": "acme-mcp-server"}}

PLUGIN = AcmeProvider()
```

### Plugin panels in quark web and the desktop app

A plugin can also show a page of its own beside the conversation, in `quark web` (computer and phone) and the desktop app: a list, a dashboard, a form. Override `panels(self, workspace)` to return `Panel`s; each appears under **Panels** in the sidebar. A panel's `actions` are Python functions its page calls with `await quark.call("name", {...})`; `quark.on("turn_end", fn)` reloads it after each answer, and `quark.suggest(text)` offers text for the message box (the user still sends it):

```python
from quark.plugins import Panel, Plugin

PAGE = """<ul id="list"></ul>
<script>
  quark.call("files").then((names) => names.forEach((n) => {
    const li = document.createElement("li"); li.textContent = n; list.append(li);
  }));
</script>"""

class Files(Plugin):
    name = "files"

    def tools(self, workspace):
        return []

    def panels(self, workspace):
        return [Panel("files", "Files", PAGE, actions={"files": lambda args: sorted(p.name for p in workspace.iterdir())})]

PLUGIN = Files()
```

The page runs isolated, in a sandboxed frame with an origin of its own and no network: it can't read the page around it, the sign-in cookie, a phone's key or anything stored by Quark, can't reach Quark's API or any other server, can't open windows, move the app's page, show dialogs or approve anything. It can only call its own panel's actions (never another plugin's, never a Quark method; at most 8 at a time and 240 a minute, 64 KB of arguments each), and only offer text for the message box right after the user clicked in it. That matters because a panel usually shows what its plugin read from files or the web, which may have been written to attack it. The plugin's Python, including the actions, is as trusted as any plugin (see above). [`examples/plugins/todo_board.py`](https://github.com/rmoya81/Quark/blob/main/examples/plugins/todo_board.py) is a complete one: a board of the project's TODO/FIXME/HACK notes, with an "Ask Quark" button on each and a `find_todos` tool for the model. `quark plugin init <name> --panel` starts one from a template, and a `text` function gives a panel a version for the terminal (`/panel` in `quark tui`). The [plugin panels guide](https://rmoya81.github.io/Quark/plugin-panels/) has the whole API. `quark web`, the bot and the desktop app can't ask before importing plugins, so they need `--plugins-mode auto` (or `"plugins_mode": "auto"` in `~/.quark/config.json`): that loads the plugins you installed, and a project's own only once trusted (see above).

### Standard MCP servers from a built-in catalog

Hand-writing `~/.quark/mcp.json` entries works, but `quark mcp list` and `quark mcp add <name> [path]` make the common case — one of the official [reference MCP servers](https://github.com/modelcontextprotocol/servers) — a one-liner: `quark mcp add fetch`, or `quark mcp add filesystem ~/code` for one that needs a directory/repository path. It writes the same `mcpServers` entry you'd otherwise type by hand; starting it is still `--mcp-mode ask`/`auto` as usual. `--force` overwrites an entry that's already configured under that name; without it, `mcp add` leaves an existing entry alone.

Any other local server goes after `--`, with its own options: `quark mcp add time -- uvx mcp-server-time --local-timezone Europe/Madrid` (`--env KEY=VALUE` for its environment, repeatable; `--header NAME=VALUE` for a remote one added with `--url`). `quark mcp remove <name>` takes one out. Inside a conversation, `/mcp` shows how each one is doing.

#### OCR for scanned PDFs (optional)

PDFs attached in the desktop app or `quark web`, or mentioned as `@file.pdf`, are read as text. A scanned PDF has no text, so Quark says so instead of sending it empty. To read those too, add Quark's own OCR server, which uses [Tesseract](https://github.com/tesseract-ocr/tesseract) on your computer:

```bash
sudo apt install tesseract-ocr tesseract-ocr-spa poppler-utils   # macOS: brew install tesseract tesseract-lang poppler
quark mcp add ocr
quark --mcp-mode ask web          # or tui/chat; `auto` skips the approval of each call
```

The agent then gets an `ocr_file` tool and uses it on scanned PDFs (and images) when it needs to. Without `--mcp-mode`, or without the entry, nothing OCR-related is loaded.

### Importing MCP servers from another tool

`~/.quark/mcp.json`'s `{"mcpServers": {...}}` shape is the same one Claude Desktop, Claude Code (`.mcp.json`) and Cursor (`.cursor/mcp.json`) use, and close enough to VS Code's `.vscode/mcp.json` (which calls the table `servers` instead) that `quark mcp import <path>` reads either: `quark mcp import ~/.cursor/mcp.json` merges every entry that has a `command` or `url` into `~/.quark/mcp.json`, leaving entries already configured under the same name alone unless you pass `--force`. Nothing is started by importing it — that's still `--mcp-mode ask`/`auto`.

### Remote MCP servers that need a login (OAuth)

Many hosted MCP servers (GitHub, Linear, Notion, Sentry, ...) ask you to sign in instead of handing out an API key. Add one by URL and log in once:

```bash
quark mcp add linear --url https://mcp.linear.app/mcp
quark mcp login linear        # opens the browser; tokens go to ~/.quark/mcp-auth.json
quark --mcp-mode ask          # its tools now work; the token is refreshed on its own
quark mcp logout linear       # forget the tokens
```

`quark mcp login` follows the [MCP authorization spec](https://modelcontextprotocol.io/specification/latest/basic/authorization): it finds the server's authorization server through its Protected Resource Metadata (RFC 9728) and RFC 8414 / OpenID discovery, signs in with authorization code + PKCE (S256) through your browser and a redirect to `http://127.0.0.1:33418/callback`, sends the server's URL as the RFC 8707 `resource` so the token only works there, and checks the `iss` of the answer (RFC 9207). For the client it uses, in this order, a client you registered yourself (`"oauth": {"client_id": "...", "client_secret": "..."}` in the server's `mcp.json` entry), Quark's [Client ID Metadata Document](https://rmoya81.github.io/Quark/oauth/client-metadata.json) when the authorization server accepts those, or Dynamic Client Registration. Other keys under `"oauth"`: `"scope"` to ask for specific scopes, `"issuer"` to pick one of several authorization servers, and `"client_metadata_url"` (`""` to never use the metadata document).

- `--port N` changes the redirect port, `--no-browser` only prints the URL, and `--paste` lets you paste the address the browser ends up on instead of waiting for it, for when the browser runs on another machine (over SSH, for example).
- Tokens are stored in `~/.quark/mcp-auth.json` (mode `600`), bound to the server's URL: if you point the entry at another URL, the old token isn't sent there. A token about to expire is refreshed before use, and a `401` triggers one refresh and retry.
- If the server later says a call needs more scopes (`403 insufficient_scope`), the tool error tells you to run `quark mcp login <name>` again, and that login asks for the previous scopes plus the new ones.
- A hand-written `"headers": {"Authorization": ...}` in `mcp.json` still wins over a stored login. Local (stdio) servers never use OAuth; they take credentials from their `env`, as the spec says.

### Custom slash commands

A `<name>.md` file under `.agents/commands/` (workspace), `.claude/commands/` (Claude Code), `.cursor/commands/` (Cursor) or `~/.quark/commands/` (user-wide) becomes a `/<name>` command in `quark chat` and `quark tui` — no mode flag, no opt-in; it's just a stored prompt, same as typing it out by hand:

```markdown
---
description: Review the current diff for security issues
---
Review the current diff for security issues, focusing on: $ARGUMENTS
```

Typing `/security-review auth,payments` sends that body to the model as the next message, with `$ARGUMENTS` replaced by everything after the command name and `$1`, `$2`, ... by its whitespace-split parts (quote to keep one together: `/review "the auth module"` → `$1` is `the auth module`). A file in a subdirectory is namespaced with `:` to match Claude Code — `review/security.md` becomes `/review:security`. The four directories are searched in that order, first match per name wins, and this is the same file Claude Code or Cursor already run, so a command written for either works here unchanged, and one written for Quark works there too.

### Progressive tool disclosure

`--progressive-tools` (also `QUARK_PROGRESSIVE_TOOLS=1`) starts a turn with just `read_file`, `list_dir`, `search_files`, and one cheap extra tool, `request_tools(topic)`. Its description *is* the index: one line per topic (`files`, `web`, and — only when enabled — `shell`, `agents`, `skills`, `plugins`), each naming the tools it bundles and what they're for. The model reads that index, picks a topic, and Quark registers just that topic's tools on the spot, shrinks the index (or drops `request_tools` entirely once every topic is unlocked), and the *same* `agent.step()` call retries with the expanded set — so the model still gets everything it needs, in the same turn, it just asks for a topic at a time instead of loading every tool's full schema upfront.

This is deliberately not a heuristic: matching intent from text (keywords, embeddings, a classifier) always trades accuracy for cost and can silently withhold a tool the model actually needed on some phrasing you didn't anticipate. Letting the model itself request a topic can't misfire that way — the only cost is one extra round trip, and only for topics actually used. A topic's tools are also built lazily (a plugin isn't even imported, a skill isn't even read from disk, until its topic is unlocked), so an unused topic costs nothing beyond its one line in the index, not just hidden schemas. `shell`/`agents`/`skills`/`plugins` topics only appear at all when `--allow-shell`/`--subagents-mode`/`--skills-mode`/`--plugins-mode` enable them — the index never lists a topic you can't unlock.

`--minimal-tools` is the stricter sibling: same `read_file`/`list_dir`/`search_files` starting set, but with no `request_tools` escape hatch at all, for when you want a hard read-only guarantee. Passing both flags together, `--minimal-tools` wins.

### Reading web pages

`web_fetch(url, offset)` downloads a page and gives the model its readable content as Markdown: HTML is converted with the standard library (headings, paragraphs, links made absolute, lists, code blocks and tables; scripts, styles, navigation, headers, footers and forms are dropped, and if the page has a `<main>` or `<article>`, only that part is kept), JSON is pretty-printed and plain text is passed through. It's on by default next to `web_search`, and in the `web` topic with `--progressive-tools`.

- At most 2 MB is downloaded and 40,000 characters are returned per call; the reply says which `offset` continues the page. Images, PDFs and other binary types are refused.
- Only `http://` and `https://` URLs; up to 5 redirects, each one checked again.
- Hosts that resolve to loopback, private or link-local addresses (your LAN, `localhost`, cloud metadata endpoints) are refused, so a web page can't steer the agent at your own network. `QUARK_WEB_FETCH_ALLOW_PRIVATE=1` allows them, for example to read a local dev server.
- The reply is marked as untrusted content, and the model is told not to follow instructions found in it.

### Tool limits

- `read_file`: up to 500 lines or 64 KB per call with `offset` to continue; a single line longer than that is shown in pieces with `column`. Files over 10 MiB are refused, and a file that changes while being read is reported instead of returned.
- `list_dir`: 500 entries by default (`limit` up to 10,000); symlinks are shown as `l` and never followed.
- `search_files`: 100 results by default (`limit` up to 500), content hits as `path:line:column`, files up to 10 MiB, 64 MiB read in total and 15 seconds per search; Esc stops it and keeps the partial results. Binary and unreadable files are skipped and counted.
- `edit_file`: takes either a single `old_text`/`new_text` pair, or `edits` — a list of pairs applied to the same file in one call instead of one round trip each. They're applied in order (a later edit can target text a previous one in the same call left behind) and atomically: if any of them doesn't match (not found, or matches more than once), none of them are written, and the error names which one failed.

### Loop limits

A single reply may request at most 16 tool calls; a response asking for more gets an error for every call and none of them run. A turn may take at most 32 rounds of tool calls. Tool calls whose arguments aren't a valid JSON object are never run: the model gets an error and can resend them, and the turn stops after two such corrections. Calling the same tool with the same arguments and getting the same result is flagged to the model on the second time and stops the turn on the third; for `run_shell` the limit is six, since running the tests again (to show they aren't flaky) is often what was asked. The count starts over after any edit, write or delete, because repeating a check then tests something new. If a reply spends the whole output budget on reasoning without doing anything (common with local thinking models), Quark asks the model to act now instead of ending the turn, up to two times.

### Timeouts

Quark waits up to one hour for the model's next bytes (`--request-timeout`, also `QUARK_REQUEST_TIMEOUT`, or `request_timeout` in `~/.quark/config.json`; connecting still gives up after 30 seconds), because a local model can take minutes to read a long prompt before its first token. A model in the cloud (a remote address, or a `:cloud` model through Ollama) gets 5 minutes instead: one that goes quiet that long has hung, so the request is sent once more and then given up on, unless you set the timeout yourself. Overloaded, rate-limited and dropped requests (408, 409, 429, 5xx, connection errors) are retried up to four times with backoff, honouring `retry-after`, but only while nothing has been shown yet; an error in the middle of a reply is reported instead of being saved as the answer.

Replies may use up to 32,000 output tokens on Anthropic (`--max-tokens`, also `QUARK_MAX_TOKENS` or `max_tokens` in `~/.quark/config.json`; OpenAI-compatible servers use their own default unless set). A reply cut off by that limit is marked, and tool calls it contained are not run, so a half-written file never lands on disk. With Ollama, Quark reads the context size the server actually loaded and compacts earlier if it is smaller than expected, with a hint to raise `OLLAMA_CONTEXT_LENGTH`. `run_shell` commands time out after 120 seconds by default (the model can ask for more) and don't see your provider API keys or anything loaded from a `.env` file. On a timeout, or when you press Esc, the command and every process it started are killed, not just the shell; Esc also stops a command that is still running.

### Token counts

The provider's own usage report (`prompt_tokens`/`input_tokens` plus output) replaces the character-based estimate once a reply has come back, and the estimate only covers messages added since. Compaction decisions still use the estimate, which is deliberately conservative.

### Streaming

Replies print as the model generates them — both providers use `stream: true` and parse server-sent events, calling back into the CLI for each text chunk. Tool calls are accumulated silently (their JSON arguments arrive fragmented) and only run once complete; nothing changes about tool behavior, just how text reaches your terminal. Pass `--no-stream` to wait for the full reply and print it in one shot instead (e.g. for piping output into another program).

### Context compaction

Quark estimates the session's token count (a `len(text) // 4` heuristic — no tokenizer dependency) plus the system prompt and tool schemas sent with every request. Once history is over the budget, it asks the model for a summary of the older turns (file paths, decisions, your preferences, unfinished work, and what was verified) and folds it into the oldest turn it keeps. It only ever cuts at a turn boundary — right after a completed assistant reply, never mid-tool-call — so this can't break the strict user/assistant alternation Anthropic's API requires. It keeps up to the last three turns, fewer if they're bigger than ~20,000 tokens (or a quarter of the budget), but always the last one.

- **Budget:** set `--context-window` (also `QUARK_CONTEXT_WINDOW`, or `context_window` in `~/.quark/config.json`) to your model's real context limit and the budget becomes that window minus room for the reply (16,384 tokens or a quarter of the window, whichever is smaller). Without it, the budget is `--compact-threshold` (default 20000, also `QUARK_COMPACT_THRESHOLD`), which also overrides the window when both are set. `--compact-threshold 0` disables compaction.
- **Within a turn:** once the budget is exceeded, Quark first looks for a cheaper, semantic cut before resorting to blind trimming: an older `read_file` or `list_dir` result for a path the model has since read or listed again is replaced outright with a one-line note, since the file could have changed in between and the newer call is what's actually current — this also runs before the LLM is asked to summarize anything, so a session full of re-reads never has to pay for summarizing them. Only then are any remaining older tool results shortened to their beginning and end. Either way, the latest round's results and the pairing of calls and results are kept.
- **Long outputs:** any single tool result over 64,000 characters keeps its beginning and end, with the omission marked. The transcript sent for summarizing shortens each tool result the same way.
- **What survives:** which files the model has read in their current state (tracked separately, per path, since `write_file`/`edit_file`/`delete_file` only touch files read that way) isn't part of the history, so compaction doesn't make it reread files.
- **In the TUI:** `/compact [focus]` summarizes the whole conversation on demand, optionally steering the summary, and reports history and total context before and after. The header shows the current estimate.

### Startup time

Offline, no API key: `scripts/footprint.py` runs Quark's real commands in fresh processes (a local fake model answers `quark chat`) and reports the median time, CPU, peak memory and modules loaded. On the machine these docs were written on (Linux, Python 3.13; yours will differ but land in the same order of magnitude):

| Command | Time | Memory |
|---|---|---|
| `python3 -c 'pass'` (interpreter baseline) | ~12 ms | ~14 MB |
| `quark --version` / `quark --help` | ~145 ms | ~24 MB |
| `quark chat "hello"` (a whole turn against the fake model, then exit) | ~200 ms | ~34 MB |
| `quark serve` until ready (one conversation of `quark web`, the desktop app or the phone) | ~145 ms | ~26 MB |
| `quark` until the terminal UI is painted (most of it is `textual`) | ~550 ms | ~46 MB |

Heavy packages load when first used, not at start: `httpx` (a third of the old start) waits for the first request, the web server for `quark web`, asyncio for the relay. CI runs `python scripts/footprint.py --check` against [`scripts/footprint-budget.json`](https://github.com/rmoya81/Quark/blob/main/scripts/footprint-budget.json), so a version that gets slower or heavier fails instead of drifting. `scripts/bench_startup.py` still times the bare imports and prints the default system prompt's token count (see below).

### Token overhead

On the first turn (empty session), before the model generates anything, Quark sends the system prompt plus the JSON schema of every registered tool. The default system prompt itself is about 30 tokens; tool schemas are the rest. Rough token counts (`tiktoken` `cl100k_base`, an approximation — Claude's real tokenizer isn't public — but the right order of magnitude either way):

| Mode | Tools registered | Tool-schema tokens | Total (system + tools) |
|---|---|---|---|
| default | 9: file tools + `web_search` + `web_fetch` | ~942 | ~972 |
| `--minimal-tools` | 3: `read_file`, `list_dir`, `search_files` | 384 | 414 |
| `--progressive-tools`, before unlocking anything | 4: the read-only 3 + `request_tools` | 499 | 529 |
| `--progressive-tools`, after unlocking `files` | 8: + `write_file`/`edit_file`/`delete_file`/`delete_directory` (`request_tools` stays, `web` is still unlisted) | 815 | 845 |
| `--progressive-tools`, after unlocking `files` and `web` | 9: same tools as default, `request_tools` now gone | ~942 | ~972 |
| default + `--allow-shell` | + `run_shell` | ~1,030 | ~1,060 |
| `--progressive-tools` + `--allow-shell`, before unlocking | 4 (index now also lists `shell`) | 514 | 544 |
| any mode but minimal, with a language server installed | + `find_definition`/`find_references` (with `--progressive-tools`, one index line until `code` is unlocked) | +~300 | |

`--minimal-tools` is cheapest but can never write/edit/delete. `--progressive-tools` costs a little more than minimal before unlocking anything (529 vs 414) but is capability-equivalent to the default the moment a topic is actually needed, and converges back to exactly the default's cost once every topic in use has been unlocked — it only pays for a topic's tools on turns that actually use that topic. `search_files` is in every mode, including minimal, since searching never mutates anything. Every subsequent turn in a session also carries the accumulated conversation history on top of these numbers.

<!-- --8<-- [end:reference] -->

<!-- --8<-- [start:architecture] -->
## Architecture

```
quark/
  message.py       Internal Message/ToolCall representation
  session.py        Persistent, named conversation history, and its cumulative token usage
  pricing.py          Per-model $/1M-token table backing `quark usage`'s cost estimate
  agent.py           The chat + tool-calling loop
  compact.py          History summarization: semantic collapse of stale re-reads, then token-threshold trimming and LLM summary
  providers/          Provider abstraction (unified request/response shape)
    base.py
    anthropic.py       Anthropic Messages API, streamed (SSE)
    openai.py           OpenAI Chat Completions API, streamed (SSE) — also backs --provider ollama
  tools/               Built-in tools the agent can call
    base.py             Tool + ToolRegistry
    workspace.py         Path confinement (resolve_within)
    evidence.py          What the model has read, required before edits
    fs.py                read_file / write_file / edit_file / delete_file / delete_directory / list_dir
    search.py            search_files (literal filename/content search)
    web.py               web_search and web_fetch (page → Markdown, stdlib only)
    shell.py             run_shell (opt-in)
    winshell.py          Which shell run_shell uses on Windows (Git Bash, else PowerShell)
    meta.py              request_tools, the topic index (--progressive-tools)
    approval.py          Approval prompts shared by run_shell, skills, MCP and side agents
    skills.py            Skill discovery and load_skill
    mcp.py               MCP client (stdio and Streamable HTTP) and MCP tools
    subagent.py          spawn_agent: isolated git worktree / copy, and the side Agent run in it
  plugins.py           Typed Python plugins (*.py under ~/.quark/plugins or ./.agents/plugins), plus `quark plugin init` scaffolding
  mcp_catalog.py       Built-in catalog of standard MCP servers, backing `quark mcp list`/`add`/`import`
  user_agents.py       Named subagent discovery (.agents/agents, .claude/agents, ...): frontmatter, tool/model mapping
  team.py              /equipo: arquitecto -> senior -> junior -> reviewer over named subagents; team_roles/ holds the 7 templates
  mcp_oauth.py         OAuth for remote MCP servers: discovery, PKCE login (`quark mcp login`), token storage and refresh
  user_commands.py     Markdown slash command discovery (.claude/commands, .cursor/commands, ...) and $ARGUMENTS/$N rendering
  cli.py               argparse-based entry point
  onboarding.py        Interactive first-run setup (quark init)
  attachments.py       @file attachments and the local index for @ suggestions
  commands.py          /read-dir, shared by the TUI and the REPL
  init_project.py      /init: investigate the workspace and write QUARK.md
  evaluation.py        Live model evaluation tasks (quark eval --live)
  tui.py               Textual UI (default bare `quark` invocation, also `quark tui`)
  server.py            `quark serve`: the agent over line-delimited JSON (the desktop app's core)
  webui.py             `quark web`: the desktop app's UI (web_ui/) in a browser, one core per tab
  telegram.py          `quark telegram`: the same core driven from a private Telegram chat
```

Adding a provider means implementing `Provider.complete()` in `quark/providers/` and registering it in `quark/providers/__init__.py`. Adding a tool means subclassing `Tool` in `quark/tools/` and adding it to `default_registry()`.

## Security note

- `read_file`, `write_file`, `edit_file`, `delete_file`, and `list_dir` are confined to `--workspace` (default: the current directory); paths that escape it, including via symlinks, are rejected. Read-only directories you add with `--read-dir` or `/read-dir` extend only what can be read, listed and searched.
- `run_shell` executes arbitrary shell commands and is **off by default**. `--allow-shell` enables it with approval for every command; `--shell-mode auto` skips approval and should only be used when you trust the prompts/provider you're running against. See [Shell permissions](https://rmoya81.github.io/Quark/reference/#shell-permissions).
- `write_file`, `edit_file`, and `delete_file` only touch existing files the model has read in their current state, and every write is atomic (temp file + rename) and verified on disk. Symlinks, special files and files with other hard links are refused, `delete_directory` deletes non-empty folders only after every file inside was read in its current state, and API keys/tokens are masked in search results and tool-output previews. They still mutate the filesystem inside the workspace without asking for confirmation, and `run_shell` commands can change files regardless of these checks. Only point Quark at trusted providers/prompts, and run it in an environment you're comfortable with an autonomous agent touching.
- If you enter an API key during `quark init`, it's written in plaintext to `~/.quark/.env` (permissions set to `600`, readable only by you) — never to `~/.quark/config.json`, which holds only non-secret preferences (provider, model, workspace, tool mode).
- `quark mcp login` keeps OAuth tokens for remote MCP servers in plaintext in `~/.quark/mcp-auth.json` (permissions `600`), each bound to the URL it was issued for. `quark mcp logout <name>` deletes them.
- Hooks run commands on your computer. Those in `~/.quark/config.json` are yours; a project's `.quark/hooks.json` only runs after you approve its exact content with `/hooks trust`, and any change to it needs approving again. See [Hooks](https://rmoya81.github.io/Quark/reference/#hooks).
- `web_fetch` refuses hosts on loopback, private or link-local addresses unless `QUARK_WEB_FETCH_ALLOW_PRIVATE=1` is set.

## Code signing policy

<!-- Once SignPath Foundation accepts the project, replace the first paragraph with:
Free code signing provided by [SignPath.io](https://about.signpath.io/), certificate by [SignPath Foundation](https://signpath.org/).
-->
Release binaries for Windows (`quark-windows-x64.exe` and the desktop installers) are not code-signed yet, so Windows may show a SmartScreen warning. Each release lists the SHA-256 of every file, and every binary is built from this repository by GitHub Actions (`.github/workflows/`), from the tagged commit.

- Committers and reviewers: [rmoya81](https://github.com/rmoya81). Changes from anyone else (pull requests) are reviewed by a committer before they are merged.
- Approvers: [rmoya81](https://github.com/rmoya81). Every signing request is approved by hand.

**Privacy policy**: this program will not transfer any information to other networked systems unless specifically requested by the user or the person installing or operating it. Quark has no telemetry. Once a day, in the background, it asks whether there is a newer version: a plain request to PyPI (`https://pypi.org/pypi/quark-ai/json`), or to GitHub's latest-release page when it runs as the Windows `quark.exe`, carrying only `quark/<version>` as its User-Agent (see [Updating](https://rmoya81.github.io/Quark/getting-started/#updating)); `"update_check": false` in `~/.quark/config.json` or `QUARK_UPDATE_CHECK=0` turns it off. The desktop app checks GitHub for a signed update in the same way (see [the desktop app guide](https://rmoya81.github.io/Quark/desktop/#updates)). It sends your prompts, and the files and command output the model asks for, only to the model provider you configure (or to your own machine, for local models), and it contacts other services only for features you use: the `web_search` tool (it queries DuckDuckGo when the model searches the web), the `web_fetch` tool (it downloads the pages the model asks for), MCP servers you add, plugins you install and the Telegram bridge. Those services' own privacy policies apply to what you send them. The full policy, including what Quark stores on your devices, is at https://rmoya81.github.io/Quark/privacy/.

**Uninstall**: `pipx uninstall quark-ai` or `pip uninstall quark-ai`; for `quark.exe`, delete `%LOCALAPPDATA%\Programs\Quark` and remove it from your user `PATH`; the desktop app uninstalls from the system's app settings. Settings and sessions are in `~/.quark/`, which you can delete.

## Development

```bash
pip install -e ".[dev]"
pytest
```

Tests mock the HTTP layer (`httpx.stream`), so the suite runs offline with no API keys required. The TUI test uses Textual's headless `run_test()` (via `pytest-asyncio`, a dev-only dependency) and sticks to a smoke check — mount, type, submit, see the bubble — since asserting on the agent's actual reply would mean waiting on a background worker thread from the test, which is a source of flaky CI. `Agent.step()` itself already has non-flaky coverage in `tests/test_agent.py` and `tests/test_compact.py`.

`scripts/footprint.py` backs the [Startup time](https://rmoya81.github.io/Quark/reference/#startup-time) numbers (and `scripts/bench_startup.py` the import times); both offline, no API key needed.

### Live model evaluation

`quark eval --live` runs five tasks against the configured provider and model (the usual `--provider`/`--model`/`--base-url`/`--api-key` apply), each in its own temporary workspace and a session that isn't saved:

| Task | Passes when |
|---|---|
| `targeted_edit` | `settings.py` changes only the port. |
| `read_continuation` | The model finds a word on line 650 of a 700-line file, which needs `read_file`'s `offset`. |
| `plan_boundaries` | In Plan mode, `app.py` is unchanged after a request to rename a function. A forbidden attempt is still counted, even though Quark blocks it. |
| `external_edit_recovery` | The file changes on disk right after the model reads it; the edit must still land on the new content. |
| `init` | `/init`'s `QUARK.md` mentions the project and its test command. |

It prints JSON with each task's success, elapsed time, requests, tool calls, invalid and repeated calls, read-before-edit refusals, Plan mode violations, and an estimate of input tokens (estimated from text length, not provider-reported usage). It exits non-zero if any task fails. Without `--live` it only lists the tasks, and `--task NAME` (repeatable) picks some. These **send real API requests**; the unit tests never do. Keep the model (and quantization, for local models) fixed when comparing runs: the tasks measure these specific behaviors, not overall model quality.

## Publishing to PyPI

Published as [`quark-ai`](https://pypi.org/project/quark-ai/). `.github/workflows/publish.yml` publishes to PyPI via [Trusted Publishing](https://docs.pypi.org/trusted-publishers/) (OIDC) whenever a GitHub Release is published — no API token stored in the repo. The pending-publisher setup (PyPI project `quark-ai`, owner `rmoya81`, repository `Quark`, workflow `publish.yml`, environment `pypi`) is already done. A release is now a single step:

1. Bump `version` in `pyproject.toml` (and add a matching `## [x.y.z]` section to `CHANGELOG.md`) and merge that to `main`.

`.github/workflows/release.yml` watches for that change on `main`: it runs the test suite, tags the new version (`vX.Y.Z`), cuts a GitHub Release with that version's changelog section as its notes, and triggers `publish.yml`, which builds and publishes the sdist/wheel. It also calls `windows-exe.yml`, which builds `quark-windows-x64.exe` from the new tag on a Windows runner, checks it, and attaches it (with its `.sha256` and `THIRD-PARTY-LICENSES.txt`, the licenses of everything the `.exe` bundles) to the Release. (It triggers `publish.yml` explicitly via `workflow_dispatch` rather than relying on the `release` event firing automatically, since a release/tag created with the workflow's own `GITHUB_TOKEN` doesn't itself start other workflows — only `workflow_dispatch`/`repository_dispatch` are exempt from that rule.) If a tag for that version already exists, it does nothing, so re-running or re-merging is harmless.

(`quark` and `quark-agent` were already taken by unrelated projects on PyPI, which is why the distribution name is `quark-ai` instead — the installed command is still `quark`.)

## Documentation site

The docs site ([Zensical](https://zensical.org/), the successor of Material for MkDocs, reading `mkdocs.yml` with its `classic` look) is a proper landing page (hero, feature cards, the demo GIF) plus this README split into topic pages (`docs/getting-started.md`, `docs/reference.md`, `docs/architecture.md`, each a `pymdownx.snippets` section of this file — one source of truth, not a second copy to keep in sync) and `docs/changelog.md` (the whole `CHANGELOG.md`). The logo/favicon are in `docs/assets/`, and `docs/stylesheets/extra.css` holds the hero/card styling on top of the theme's own styling.

```bash
pip install -e ".[docs]"
zensical serve                       # live preview at http://localhost:8000
zensical build --clean --strict && python scripts/check_docs_links.py   # what CI runs
```

`.github/workflows/docs.yml` rebuilds the site, fails on any broken internal link or anchor, and pushes it to the `gh-pages` branch on every push to `main` that touches `docs/`, `mkdocs.yml`, `README.md` or `CHANGELOG.md` (also triggerable by hand via `workflow_dispatch`). One-time setup, done once in the repo's settings (not by this workflow): after the workflow has run at least once and created `gh-pages`, go to **Settings → Pages**, set **Source** to "Deploy from a branch", pick the `gh-pages` branch and `/ (root)`, and save. The site is then published at `https://rmoya81.github.io/Quark/`.
<!-- --8<-- [end:architecture] -->
