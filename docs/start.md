# Start in five minutes

This page gets Quark answering in your project. Everything else is optional and has a page of its own.

## 1. Install

```bash
pipx install quark-ai          # or: pip install quark-ai
```

It runs on Linux, macOS and Windows (natively or inside WSL). The [desktop app](desktop.md) has its
own installer for the three.

## 2. Choose a model

```bash
cd ~/my-project
quark tui
```

The first time, Quark asks a few questions: the provider (Anthropic, OpenAI, Gemini, OpenRouter,
Ollama, a local server... 19 are built in), the model, and whether it may run commands. It saves
the answers in `~/.quark/config.json`, and a key you type in `~/.quark/.env`, readable only by
you. Nothing is sent anywhere while it asks. To change them later, run `quark init`, or use
`/provider` and `/model` inside Quark.

## 3. Talk to it

```bash
quark tui                      # a full-screen chat in the terminal
quark chat "explain this repo"  # one question, one answer
quark web                      # the same chat in your browser
```

Quark works in the folder you start it from, and nowhere else. By default it reads, searches and
edits files there (`/undo` takes any change back; `--edit-mode ask` shows each one first), but it
**can't run commands**. To let it run them, asking you each time:

```bash
quark --shell-mode ask tui
```

Each command then waits for your OK. See [Permissions and hooks](permissions.md) for the other
choices, and for rules such as "always allow `pytest`, never allow `rm`".

## 4. Useful from the first day

| To | Do |
| --- | --- |
| Plan before touching anything | `/plan` (read-only), then `/build` |
| Take back the last change | `/undo` (files too) |
| Pick up a conversation | `/resume` |
| See what changed | `/diff` |
| Give it project instructions | `/init` writes a `QUARK.md` (or write your own): it reads it before every message |

## Where next

- [Quark on your phone](phone.md): the same conversation from your phone, with notices when it needs you.
- [Telegram](telegram.md): talk to it from a Telegram chat.
- [Permissions and hooks](permissions.md): what it may do without asking.
- [The team: `/equipo`](team.md): an architect, a developer, a tester and a reviewer on one task.
- [Scheduled tasks and webhooks](schedule.md) · [Scripts and CI](scripting.md) · [Editors](editors.md)
- [Getting started](getting-started.md) has every option, and the [reference](reference.md) every setting.
