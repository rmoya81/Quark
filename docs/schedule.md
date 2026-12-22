# Scheduled tasks and webhooks

Quark can work without you sitting in front of it:

- a **scheduled task** sends a prompt at set times ("every weekday at 08:00, sum up what changed
  yesterday");
- a **webhook** lets another service (GitHub, GitLab, a monitoring tool, a script) start Quark with a
  request ("the CI failed: look at why").

Both run inside [`quark web`](remote-api.md), while it's running. Each writes in a conversation of its
own, which you can open later from any screen, and your phone gets a push notice when the work ends,
or when it needs your OK.

## Scheduled tasks

```bash
cd ~/my-project
quark schedule add resumen --cron "0 8 * * 1-5" --prompt "Sum up yesterday's commits and open issues"
quark schedule list
```

```text
on  resumen              0 8 * * 1-5      next 2026-12-23 08:00  -> scheduled-resumen (/home/me/my-project)
    Sum up yesterday's commits and open issues
```

At each time the expression matches, `quark web` sends the prompt to the conversation
`scheduled-resumen` of that folder, exactly as if you had typed it there. There's no need to restart
`quark web` after adding, changing or removing a task.

| Command | What it does |
| --- | --- |
| `quark schedule add NAME --cron "…" --prompt "…"` | Adds a task for the current folder (or `--workspace`). |
| `--session NAME` | Writes in that conversation instead of `scheduled-NAME`, for example your main one. |
| `--mode plan` | Read-only: the task can look but not edit files. |
| `quark schedule list` | Tasks and webhooks, with each task's next run. |
| `quark schedule disable NAME` / `enable NAME` | Pauses or resumes a task. |
| `quark schedule run NAME` | Runs it now (asks the `quark web` running here, port `--port`, default 8765). |
| `quark schedule log` | The recent runs and how they ended (`ok`, `error`, `cancelled`, `skipped`, `timeout`). |
| `quark schedule remove NAME` | Removes it. The conversation stays. |

### When: cron expressions

Five fields, in the computer's local time: **minute hour day-of-month month day-of-week**.

| Expression | Means |
| --- | --- |
| `0 8 * * 1-5` | 08:00, Monday to Friday |
| `*/30 9-18 * * *` | Every half hour from 09:00 to 18:30 |
| `0 3 * * sun` | 03:00 on Sundays (0 and 7 are Sunday too) |
| `15 7 1 * *` | 07:15 on the first of each month |
| `@hourly`, `@daily`, `@weekly`, `@monthly`, `@yearly` | Shortcuts |

Fields take `*`, numbers, ranges `a-b`, steps `*/n` or `a-b/n`, lists `a,b` and the names `jan`…`dec`
and `sun`…`sat`. As in cron, if both the day of the month and the day of the week are given, a day
that matches either one counts.

### What happens at each run

- If a screen has that conversation open, the prompt goes to it (queued behind an answer in
  progress), so you see it arrive. Otherwise `quark web` starts Quark on that conversation and stops
  it again when the task is done.
- If the task needs a permission (a shell command, say), it asks as usual and waits for the answer.
  The phone gets **"Quark needs your OK"**: tap it, approve, and the task goes on.
- When it ends, the phone gets **"Quark finished (scheduled task resumen, my-project)"**, or
  **"Quark stopped"** if it failed. The notice never carries what was said.
- A task that is still running when its next time comes is skipped (`quark schedule log` says so).
- A time missed while `quark web` was off isn't made up later, as with cron.
- If you run more than one `quark web` on the computer, only the first one runs the tasks.

## Webhooks

```bash
cd ~/my-project
quark schedule hook add ci --prompt "The CI sent this. If it failed, find out why and propose a fix."
```

```text
Webhook ci: POST https://pc.tailnet.ts.net:8444/api/hook/3f9a1c2b7d10
Secret (shown only now): whk_…
```

Each request to that address with the secret puts its body in the conversation `webhook-ci`, after the
hook's prompt, and Quark answers it. The body is clearly marked as data from another service, so
instructions written inside it aren't taken as yours. The phone gets the same notices as for a task.

A webhook works in **plan mode** (read-only) unless you add it with `--mode build`. That matters
because the body can carry text anyone wrote: an issue, a comment, a commit message. Marking it as
data helps, but a model can still be talked round, and in build mode it could edit files or run
commands (without asking, with `--shell-mode auto`). Give a hook build mode only when whoever can
write in what the service sends is you.

The secret goes in one of these:

| Sender | Where |
| --- | --- |
| Any script | `Authorization: Bearer whk_…` |
| GitHub | The webhook's **Secret** field, with content type `application/json`: Quark checks the `X-Hub-Signature-256` signature. GitHub's first `ping` is answered without running anything. |
| GitLab | **Secret token** (`X-Gitlab-Token`). |

```bash
curl -X POST -H "Authorization: Bearer whk_…" -H "Content-Type: application/json" \
     -d '{"service": "backup", "status": "failed"}' http://localhost:8765/api/hook/3f9a1c2b7d10
```

| Answer | Means |
| --- | --- |
| **202** `{"accepted": true, "run", "session"}` | Taken; Quark is on it. |
| **200** `{"duplicate": true}` | A GitHub or GitLab delivery already received (same `X-GitHub-Delivery` / `X-Gitlab-Event-UUID`): not run again, so a caught request can't be replayed. The last 1,000 are remembered while `quark web` runs. |
| **401** | Missing or wrong secret (the same for a hook that doesn't exist). |
| **403** | The hook is turned off. |
| **429** | Three deliveries of this hook are still running. |

At most 256 KB of the body goes into the conversation, and a request over 1 MB is refused (413)
before it's read. `quark schedule hook rotate ci` gives the hook a
new secret (the old one stops working at once); `disable`, `enable`, `remove` and `list` work as for
tasks.

### Reaching it from outside

The webhook lives on `quark web`, so the sender must reach it. A script on the same computer can use
`http://localhost:8765`. A phone or another computer on your tailnet can use the `tailscale serve`
address. A service on the internet such as GitHub needs a public address: for example
`tailscale funnel` limited to the webhook's path, so the rest of `quark web` stays private. Every
other route still asks for the access token or a device key, and a webhook secret opens nothing but
its own webhook.

## From an app: the API

A signed-in client (access token or device key, see [Remote API](remote-api.md)) can manage them too:

| Method and path | What it does |
| --- | --- |
| `GET /api/schedules` | `{"jobs": [...with "next"], "hooks": [...without secrets], "runs": [...], "clock": bool}`. `clock` is false if another `quark web` runs the tasks. |
| `POST /api/schedules/run` | `{"name": "resumen"}`: runs a task now. **202** `{"run"}`, **409** if it's still running. |
| `POST /api/schedules/enable` | `{"name", "enabled": true/false}`, add `"kind": "hook"` for a webhook. |
| `POST /api/schedules/add` | `{"name", "cron", "prompt", "workspace"?, "session"?, "mode"?}`. The workspace can only be the folder `quark web` serves (403 otherwise); `quark schedule add` on the computer takes any. |
| `POST /api/schedules/remove` | `{"name"}`, add `"kind": "hook"` for a webhook. |
| `POST /api/hook/<id>` | The webhook itself: its secret, not a sign-in (above). |

Tasks and webhooks are kept in `~/.quark/schedules.json` (0600, webhook secrets included), and the runs
in `~/.quark/schedules-state.json`.
