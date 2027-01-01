# Remote API (`quark web`)

`quark web` is more than the browser page: it's an HTTP API that any client can drive, such as a
phone app, a script or another front end. The browser interface uses this same API. This page
describes **API version 2** (`"api": 2` in `GET /api/state`).

The agent itself speaks the line-based JSON protocol of `quark serve` (see the docstring of
[`quark/server.py`](https://github.com/rmoya81/Quark/blob/main/quark/server.py)). `quark web`
starts one `quark serve` process per conversation (a **core**). It relays your requests to that
core and its events back to you, so a remote client sends the same `{"id", "method", "params"}`
requests and receives the same `{"event", "data"}` events.

## Signing in

Every request needs one of two credentials:

| Credential | Who has it | How it's sent |
| --- | --- | --- |
| **Access token** (`~/.quark/web-token`) | The computer itself: the URL `quark web` prints | Cookie `quark_web_token_<port>`, or `Authorization: Bearer <token>` |
| **Device key** (`qd_…`) | One phone, browser or app, after pairing | The same cookie, or `Authorization: Bearer qd_…` |

A device key can be taken back at any moment without affecting the others. To do that, use
**Open on your phone → Sign out** on the computer, or `quark web --revoke ID`. A revoked device is
cut off at once, even in the middle of an event stream. `quark web --new-token` replaces the access
token and signs out every device. A key that goes unused for 90 days stops working by itself (a
phone forgotten in a drawer): `"web_device_days"` in `~/.quark/config.json` changes the days, 0
keeps keys until they're revoked. The app then has to pair again.

The keys are stored as SHA-256 hashes in `~/.quark/web-devices.json` (mode 0600). `quark web
--devices` lists them.

### Pairing a device

1. On the computer, **Open on your phone** (or `quark web --pair`) asks `POST /api/phone`. This
   works only at `localhost` with the access token, and only with `"web_url"` set (or the relay
   on). The reply is `{"url": …, "direct": "https://<web_url>/?pair=<code>", "relay":
   "quark://relay?…&pair=<code>", "minutes": 5, "days": 30}`: `url` is what the QR carries (the
   relay's link when the relay is on, else `direct`), and `direct` or `relay` is null when that way
   isn't set up. The code works **once**, for **5 minutes**, and is kept only in memory.
2. The device opens that URL. The page it gets hands the code to `POST /api/pair` from a
   script, so a link preview that only fetches the address can't use the code up.
3. `POST /api/pair` with `{"code": "…"}` creates the device and sets its key as an HttpOnly,
   SameSite=Strict cookie. The page never sees the key.

An **app** sends `{"code": "…", "name": "Quark for Android", "key": true}` instead. It then
gets the key in the reply, keeps it, and sends it as `Authorization: Bearer qd_…`:

```http
POST /api/pair
Content-Type: application/json

{"code": "pA9IO6rov9uiIC6ZTepnIPrP", "name": "Quark for Android", "key": true}
```

```json
{"device": {"id": "d5060b27", "name": "Quark for Android", "created": 1798573000, "last_used": 1798573000}, "key": "qd_…"}
```

A wrong, used or expired code gets **403**.

### Rules every request follows

- **Host.** The `Host` header must be the address `quark web` listens on, or a name added with
  `--allow-host` / `"web_allow_hosts"` (for example the name `tailscale serve` uses). Any other
  host gets **403**, which blocks DNS rebinding.
- **Origin.** A browser `POST` must come from the same origin. Requests without an `Origin`
  header (apps, scripts) are accepted.
- **Missing or revoked credential.** The reply is **401**.
- **Body size.** Bodies are limited to 64 MiB, because pasted images travel inside `send`.

## Endpoints

Every `?client=` below is an id the client makes up, one per conversation it follows; a UUID is
fine. It ties together that client's requests, its event stream and the replies meant for it.

| Method and path | What it does |
| --- | --- |
| `GET /api/state` | `{"pages", "busy", "api": 2, "version"}`: how many cores are running and whether any is working. |
| `GET /api/cores` | `{"cores": [{"core", "workspace", "session", "busy", "approvals", "waiting", "pages", "running", "streams"}]}`: what's running, to show a list or attach to one. `streams` is how many event streams are open on it now. `waiting` is the id of the newest permission waiting (or `null`), for `POST /api/answer`. |
| `GET /api/me` | `{"device": {...} or null, "computer": bool}`: who this credential is. |
| `POST /api/start?client=C` | Starts a new core for `C`, with body `{"workspace": "/path"}` (optional; default: the one `quark web` serves). |
| `POST /api/attach?client=C` | Body `{"core": "<id>"}`: `C` follows an existing core and sees what its other clients see. Reply: `{"core", "since", "busy", "session"}`. **410** if that core has stopped. |
| `GET /api/events?client=C` | The core's output as Server-Sent Events (below). |
| `POST /api/send?client=C` | One request line for the core: `{"id": 1, "method": "send", "params": {"text": "hi"}}`. |
| `POST /api/visible?client=C` | Body `{"visible": true/false}`: whether `C` is on screen. Push notices go out only when nothing that shows the core is. |
| `POST /api/stop?client=C` | `C` leaves its core. The core stops if nobody else follows it and it isn't working. Add `&force=1` to stop it even while working. |
| `POST /api/answer` | Body `{"core", "approval", "approved": false, "note"?}`: refuses a permission waiting in that core without following it (a notice's **Deny** button). Only refusing: **400** for `"approved": true`, **409** if it was already answered, **410** if the core has stopped. |
| `POST /api/phone` | A pairing link (above). Computer only. |
| `POST /api/pair` | Uses a pairing code (above). No credential needed. |
| `GET /api/devices` | `{"devices": [{"id", "name", "created", "last_used"}]}`. Computer only (access token). |
| `POST /api/devices/revoke` | Body `{"id": "<id>"}` (or `"all"`): signs those devices out. Computer only. |
| `GET /api/push` | `{"available", "key"}`: whether Web Push can be turned on, and the VAPID public key to subscribe with. Add `?endpoint=` to also get `"subscribed"`. |
| `POST /api/push/subscribe` | Body `{"subscription": <PushSubscription.toJSON()>}`: Web Push notices go to this browser (tied to its device: revoking it stops them). |
| `POST /api/push/unsubscribe` | Body `{"endpoint": "…"}`: they stop. |
| `GET /api/schedules`, `POST /api/schedules/…` | Scheduled tasks and webhooks: list, run now, turn on/off, add, remove. See [Scheduled tasks and webhooks](schedule.md). |
| `POST /api/hook/<id>` | A webhook. It takes the hook's own secret instead of a credential. Like every request that isn't signed in, a body over 1 MB is refused (413). |
| `GET /api/update` | `{"current", "latest", "available", "notes", "method", "command", "automatic", "note", "state", "error", "checked_at", "enabled"}`: whether a newer Quark is out (from the last daily check; `?check=1` asks now) and how far an update has got. `state` is `idle`, `waiting` (for running tasks to finish), `installing`, `restarting` or `failed`. |
| `POST /api/update` | Body `{"action": "install"}`: update the Quark on the computer the way it was installed, once no task is running, then restart `quark web` (same options and token: pages reconnect when `GET /api/update` answers with the new `current`). **409** when there is nothing newer or it can't update itself (`automatic: false`: show `command` and `note`). `{"action": "cancel"}` while `waiting`. While `installing`, `/api/start` and `/api/send` answer **503**. |

Without signing in, only what installs the page as an app is served: `/manifest.webmanifest`,
`/sw.js`, `/offline.html` and `/icons/`.

### The event stream

`GET /api/events?client=C` is a standard `text/event-stream`. Each entry is a line of the core,
numbered:

```text
id: 42
event: line
data: {"event": "delta", "data": {"turn": "t3", "text": "Hel"}}

id: 43
event: line
data: {"id": 1, "result": {"turn": "t3"}}
```

- **`event: line`** carries one line of the core. It is either an event (`{"event", "data"}`) or
  the reply to one of *your* requests (`{"id", "result" | "error"}`). Replies go only to the
  client that asked; events go to every client of the core.
- **`event: exit`** means the core stopped: `{"code": <exit code>}`.
- **Resuming.** After a dropped connection, reconnect with `Last-Event-ID: 43` (EventSource does
  this by itself) or `?since=43`, and you get what you missed. Each core keeps its last 20,000
  lines. If what you missed is gone, you get `{"event": "resync"}`: ask for `history` again.
- **Keep-alive.** A comment line (`: keep-alive`) arrives every 15 seconds while nothing else does.
- **Streamed text is joined.** `delta` and `reasoning` pieces of the same turn that arrive within
  60 ms come as one event, with their texts joined. Join them on your side as you would anyway.
- **Compression.** Send `Accept-Encoding: gzip` and the stream comes gzip'd, flushed after each
  batch (a long answer: about 10 times fewer bytes). The interface's files also come gzip'd, with
  an `ETag` for `If-None-Match`.

### Requests and events

Requests are the methods of `quark serve`: `send`, `cancel`, `approve`, `history`, `sessions`,
`open_session`, `new_session`, `set_model` and the rest (`Server.METHODS`). The events are
`ready`, `status`, `turn_start`, `delta`, `reasoning`, `tool_start`, `tool_end`, `turn_end`,
`job_start`, `job_end`, `approval_request`, `approval_done`, `notice`, `queued`,
`session_changed` and `session_updated`.

A minimal remote control needs only these:

| To | Send |
| --- | --- |
| Ask something | `{"id": 1, "method": "send", "params": {"text": "…"}}`, then follow `delta` … `turn_end` |
| Answer a permission | On `approval_request` `{"id": "a3", "question", "detail"}`: `{"id": 2, "method": "approve", "params": {"id": "a3", "approved": true}}`. Add `"always": true` to also allow that kind of step for the rest of the conversation. To refuse and say what to do instead: `"approved": false, "note": "use pytest -x"` (the model gets the note with the refusal). `expires_in` (seconds, or null) says when it's refused by itself (`"approval_deny_after"`); `approval_done` carries `note` when there was one. `rule`, when present, is a permission rule that would allow this and requests like it (`"run_shell(pytest *)"`): approving with `"rule": "..."` (that one or an edited one) also saves it for the project, and `approval_done` then carries `rule`. |
| Permission rules | `permissions` → `{workspace, user: {allow, deny}, everywhere, project, project_file, project_trusted}`; `permissions.add` `{kind: "allow"\|"deny", rule, everywhere}`, `permissions.remove` `{rule}`, `permissions.trust` `{accept}` all answer the same. The project's own allow rules count only while `project_trusted`. |
| Stop the answer | `{"id": 3, "method": "cancel"}` |
| See the conversation | `{"id": 4, "method": "history"}` |

### One conversation, several screens

A conversation is open in at most one core. Several clients can follow that core: the computer
and a phone, for example. The core is never stopped halfway through a task because a page
closed. It goes on while it works or waits for a permission. An idle core that nobody follows
stops after 2 minutes.

- `open_session` of a conversation that another core has open answers with an error
  `{"code": "owned", "core": "<id>"}`. Attach to that core instead.
- While a core has more than one client, a request that would move it to another conversation
  (`open_session`, `new_session`, `fork`, `clone`, `fork_from`) answers
  `{"code": "shared"}`. Start a core of your own for that.
- The event `session_shared` `{"core", "session"}` means that another core already had the
  conversation this one just opened. Attach to it.
- After `rewind`, `undo` or `edit_from`, the other clients get `session_updated`: ask for
  `history` again.

## Push notices

`quark web` can push a notice to your phone through [ntfy](https://ntfy.sh). It sends one when a
task **needs your OK**, **finishes** or **stops with an error**, and only while no screen shows
that conversation. A screen counts if it's on screen (`/api/visible`) with its stream open. If
you leave a permission waiting and nobody comes back within 10 seconds, a notice goes out then.

```bash
quark web --notify new      # makes a secret topic on ntfy.sh and says how to subscribe
quark web --notify https://ntfy.example.com/my-topic   # your own server
quark web --notify off
```

This saves `"web_notify"` in `~/.quark/config.json`. Add `"web_notify_token"` for a server that
needs an access token. Restart `quark web` after changing it.

On a public server anyone who knows the topic can read it, so by default an ntfy notice says only
what happened: no folder, conversation, task or command. Tapping it opens the conversation through
`"web_url"`, with an opaque link (`/?n=...`) that leads anywhere only on a device that is signed
in, and only for 7 days. Set `"web_notify_names": true` in `~/.quark/config.json` to have it name
the folder and the scheduled task or webhook, and carry the full signed link instead.

### Web Push

The page installed as an app (below) can get notices without the ntfy app: the bell at the bottom
of the sidebar turns them on for that browser. They're the same notices, under the same rules, and
tapping one opens the conversation in the app. Since only your browser can read them, they
always name the folder and the task. A notice of a permission waiting also carries `core` and
`approval`, for a **Deny** button (`POST /api/answer`); Quark for Android shows one. They travel through the browser's push service
(Google's for Chrome), encrypted so that only that browser can read them (RFC 8291), and signed
with a key of this computer (VAPID, RFC 8292, kept in `~/.quark/web-push.json`).

It needs the `cryptography` package: `pip install "quark-ai[push]"`, or with pipx
`pipx inject quark-ai cryptography`. Without it the bell isn't shown and ntfy still works. On
Android, Chrome delivers them reliably once the app is installed and isn't battery-restricted;
ntfy (UnifiedPush) needs no Google service at all.

## Example with `curl`

```bash
K=qd_...                                   # a device key, from POST /api/pair with "key": true
H="https://pc.tailnet.ts.net:8444"
curl -s -H "Authorization: Bearer $K" $H/api/cores
curl -s -X POST -H "Authorization: Bearer $K" "$H/api/start?client=me" -d '{}'
curl -sN -H "Authorization: Bearer $K" "$H/api/events?client=me" &     # the stream
curl -s -X POST -H "Authorization: Bearer $K" "$H/api/send?client=me" \
     -d '{"id": 1, "method": "send", "params": {"text": "What changed since yesterday?"}}'
```
