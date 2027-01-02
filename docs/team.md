# The team: `/equipo`

`/equipo TASK` puts a small development team on one task. Each role works in turn and hands over
to the next:

```text
arquitecto  →  senior  →  junior  →  reviewer
  plans         builds      tests       reviews
```

```text
/equipo add a --json option to the export command, with tests
```

- The **arquitecto** reads the code and writes a plan. It changes nothing.
- The **senior** implements the plan.
- The **junior** writes and runs the tests for what the senior did.
- The **reviewer** reads it all and gives a verdict.

Each role works in its own copy of the project, and its changes are brought back before the next
one starts. That way the junior tests the senior's code and the reviewer sees both. Each role gets
the task plus the earlier roles' reports and changes.

The chain stops if the architect or the senior fails. The reply ends with the reviewer's verdict.

The whole team counts as one turn, so `/undo` takes back every file it changed.

It works the same in the terminal, the TUI, `quark web`, the desktop app, Telegram and editors.

## What it needs

- **Build mode.** It doesn't run in Plan mode.
- **A shell, to test.** With `--shell-mode off`, no role can run the tests. With `ask`, each command
  asks you as usual. [Permission rules](permissions.md#rules) such as `run_shell(pytest *)` save the
  questions.
- It doesn't need `--subagents-mode`: you asked for the team yourself.

## The seven roles

| Role | Does | Tools |
| --- | --- | --- |
| `arquitecto` | Designs and plans | Reads and searches the web; writes nothing |
| `senior` | Implements | Files and shell |
| `junior` | Writes and runs tests | Files and shell |
| `reviewer` | Reviews and gives a verdict | Read-only |
| `devops` | Environment, CI/CD, packaging | Files and shell |
| `pm` | Requirements and task plans | Files, no shell |
| `researcher` | Compares options, with sources | Web and files |

`/equipo` alone lists them, with the model and tools each one gets. The chain uses the first four.
The others are there for you, or for the agent with `--subagents-mode` on, to call by name.

## Make them yours

```text
/equipo init
```

This copies the seven templates to `.agents/agents/` in the project, leaving alone any file
already there. Each is a Markdown file whose header says the role's `tools`, `model` (or
`profile`), and whose body holds its instructions. Edit them as you like. A role you define in any
subagent folder replaces the bundled one.

By default every role uses the current model (`model: inherit`). With `--provider ollama`,
`/equipo init` writes the Ollama cloud models the roles were tuned for. A role can use another
[profile](getting-started.md#provider-profiles), for example a strong cloud model for the reviewer
and a cheap local one for the junior.

The files use the same format as Claude Code's subagents, so `.claude/agents/*.md` load as they
are (see [named subagents](reference.md#named-subagents)).

## Your own flows

For a chain of your own, open **Settings › Models** in `quark web` or the desktop app and choose
**Agent flow**. Start from a template (plan, do and review; do and review; research and
summarise) or from scratch, and for each step set its name, its model (from any of your
providers), what it does in your own words, and whether it may change files. **Save and use**
makes every message go through the flow's steps, one after another; each step works in its own
copy of the project, like the roles above, and the last one answers. Messages that start with `/`
never go through a flow. **One model** or **Worker + expert** in the same page turns it off.

Flows are kept in `~/.quark/config.json`:

```json
"flows": {
  "Do and review": {
    "steps": [
      {"name": "Developer", "profile": "strata", "model": "qwen3-coder-30b", "does": "Do the task and check it works.", "edits": true},
      {"name": "Reviewer", "profile": "main", "does": "Review it and answer the person.", "edits": false}
    ]
  }
},
"active_flow": "Do and review"
```
