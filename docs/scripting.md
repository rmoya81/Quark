# Scripts and CI

Quark can run one turn without a terminal and report every step as JSON, so a script, a
cron job or a CI pipeline can drive it and read the result. On GitHub, the Quark Action
does the same inside a workflow.

## `quark chat --json`

```bash
quark chat --json "Why does test_login fail? Don't change anything." --plan
```

Each line on stdout is one JSON object with a `type`:

| `type` | Fields | When |
|---|---|---|
| `start` | `session`, `provider`, `model`, `mode`, `version` | First, once |
| `delta` | `text` | A piece of the reply as it streams |
| `reasoning` | `text` | A piece of the model's thinking, for models that show it |
| `tool_start` | `id`, `name`, `arguments`, `label` | A tool call begins |
| `tool_end` | `id`, `name`, `output`, `error` | It finished (`error` is `true` when it failed) |
| `approval` | `question`, `detail`, `approved`, `hint` | A step needed approval and was rejected |
| `notice` | `text` | A duo handover, a context warning… |
| `result` | `text`, `error`, `session`, `usage`, `models`, `cost`, `tool_calls`, `duration_ms` | Last, once, when the turn finished |
| `error` | `message` | Instead of `result`, when the turn failed |

`usage` counts this turn only: `{"input": …, "output": …, "requests": …}`, and `models` splits it
by model (useful with the duo). `cost` is an estimate in dollars, or `null` when the model's price
is unknown. The event names are the ones `quark serve` (the protocol behind the [desktop app](desktop.md)) uses, so one parser reads
both.

**Exit code:** 0 when the turn finished, 1 when it failed (no API key, the provider is down…),
2 when there was no message.

**Only JSON reaches stdout.** Anything else that prints (a plugin, an MCP server, a command
the agent runs) goes to stderr, so the stream always parses.

**Input from stdin.** Text piped in is added after the message:

```bash
git diff main | quark chat --json --plan "Review this diff. List real bugs only." \
  | jq -r 'select(.type == "result") | .text'
```

**Approvals.** Nobody is there to approve anything, so a step that would ask is rejected, the
`approval` event names the flag that allows it, and the model carries on without it. Allow
what the job needs up front:

| To let Quark… | Add |
|---|---|
| run shell commands | `--shell-mode auto` |
| edit files when `edit_mode` is `ask` | `--edit-mode auto` |
| call MCP tools | `--mcp-mode auto` |
| start side agents | `--subagents-mode auto` |

`--plan` makes the turn read-only: Quark looks and answers, but changes nothing.

**Sessions.** The turn is saved like any other (`--session NAME`, `default` otherwise), so a
second `quark chat --json --session NAME "..."` continues the same conversation.

### Example: follow it live with `jq`

```bash
quark --shell-mode auto chat --json "Run the tests and fix what fails" |
  jq -r 'if .type == "tool_start" then "· " + .label
         elif .type == "result" then "\n" + .text
         elif .type == "error" then "ERROR: " + .message
         else empty end'
```

## GitHub Action

The repository is also a GitHub Action. It installs Quark, runs one turn with
`quark chat --json` and gives back the reply.

```yaml
name: Quark review
on:
  pull_request:

permissions:
  contents: read
  pull-requests: write

jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with:
          fetch-depth: 0
      - name: Diff of the PR
        run: git diff origin/${{ github.base_ref }}...HEAD > pr.diff
      - id: quark
        uses: rmoya81/Quark@v0.11.0
        with:
          provider: anthropic
          api-key: ${{ secrets.ANTHROPIC_API_KEY }}
          prompt: |
            Review the changes in pr.diff (the diff of this pull request).
            List only real bugs, with file and line. Say "No bugs found." if there are none.
      - name: Comment on the PR
        env:
          GH_TOKEN: ${{ github.token }}
          REPLY: ${{ steps.quark.outputs.result }}
        run: gh pr comment ${{ github.event.pull_request.number }} --body "$REPLY"
```

### Inputs

| Input | Default | What it does |
|---|---|---|
| `prompt` | (required) | What to ask. It reaches Quark through an environment variable, never through the shell. |
| `provider` | `anthropic` | Any Quark provider: `openai`, `gemini`, `openrouter`, `ollama`, `custom`… |
| `model` | provider's default | Model name. |
| `api-key` | | The provider's key. Pass a secret. |
| `base-url` | | For `custom` and `ollama`: an OpenAI-compatible server. |
| `mode` | `plan` | `plan` is read-only. `build` lets Quark edit files in the checkout. |
| `shell-mode` | `off` | `auto` lets Quark run commands (tests, linters). `ask` always rejects them here. |
| `extra-args` | | More `quark` options, such as `--effort high`. |
| `max-steps` | `40` | Most model requests before Quark stops the turn, a guard against a model looping on a paid API. |
| `working-directory` | `.` | Folder Quark works in. |
| `python-version` | `3.12` | Python used to install Quark. |
| `quark-version` | the action's own | A PyPI version to install instead. |

### Outputs

| Output | What it holds |
|---|---|
| `result` | Quark's final reply. |
| `exit-code` | 0 finished, 1 failed, 2 no prompt. The step fails when it isn't 0. |
| `cost` | Estimated cost in dollars, empty when unknown. |
| `events` | Path of the JSON-lines file with every step, to upload as an artifact. |

The job log shows each tool call as it happens, and the job summary shows the reply with its
tokens, cost and time.

!!! warning "Safety in workflows"
    - Keep `mode: plan` and `shell-mode: off` for anything a stranger can trigger, such as
      `pull_request` from forks or issue comments. A prompt or a file in the PR can try to steer
      the agent.
    - Use `build` and `shell-mode: auto` only on events you trust (your own pushes,
      `workflow_dispatch`), and commit or open a PR with the changes in a later step you control.
    - Never pass `github.event.*` text into `prompt` from untrusted events without thinking about
      what it could ask Quark to do.
