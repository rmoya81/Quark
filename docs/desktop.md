# Desktop app

Quark also comes as a native desktop app for Windows, macOS and Linux. It's not a second agent:
each window runs Quark's own core (`quark serve`) for the folder you open, so providers, tools,
sessions and their tree, subagents, plugins, skills and MCP servers behave exactly as in
`quark tui`, and it reads the same `~/.quark` settings. A conversation started in the terminal
shows up in the app, and the other way round.

![Quark's desktop app: a chat with tool cards for read_file and run_shell, a rendered code block and table](assets/desktop/chat-light.png)

## Install

Download the installer for your system from the
[latest GitHub Release](https://github.com/rmoya81/Quark/releases/latest). Quark's Python core is
bundled inside, so nothing else needs installing.

| System | File |
| --- | --- |
| Windows (x64) | `Quark-<version>-windows-x64-setup.exe` (per-user installer) or `.msi` |
| macOS, Apple Silicon | `Quark-<version>-macos-arm64.dmg` |
| macOS, Intel | `Quark-<version>-macos-x64.dmg` |
| Linux (x86_64) | `Quark-<version>-linux-x86_64.AppImage`, `.deb` or `.rpm` |

Every file has a `.sha256` next to it on the release page, and every installer is built from
the tagged commit by GitHub Actions and launch-checked on its OS before it's attached.

!!! warning "The installers aren't code-signed yet"
    - **Windows**: SmartScreen may say it "protected your PC". Click **More info → Run anyway**.
    - **macOS**: the app is signed ad hoc, not notarized. The first time, right-click it in
      Applications and choose **Open**, or go to **System Settings → Privacy & Security → Open
      Anyway**.

    See the [code signing policy](architecture.md#code-signing-policy) for the plan.

On first launch, a setup screen asks for a provider, model and API key, the same as
`quark init`. If you've already run `quark init`, it's skipped. You can reopen it later with
**Ctrl/⌘+,**.

## Updates

The app checks for a new release when it starts, and every few hours while it's open. When
there is one, a card in the corner shows what's new; **Update and restart** downloads the
installer for your system, installs it and reopens Quark. **Later** hides the card until the
next start. You can also check by hand from the command palette (**Ctrl/⌘+K → Check for
updates**).

Each update is signed, and the app refuses one whose signature doesn't match the key it was
built with. How it installs follows how you installed it: the Windows installer runs with a
small progress window, the macOS app is replaced in place, an AppImage replaces its own file,
and a `.deb` or `.rpm` asks for your password to install the new package.

In `quark web` the same card is about the Quark running on the computer: **Update and restart**
updates it the way it was installed (pipx, pip, uv, Homebrew, `quark.exe`, a git checkout),
after the running tasks finish, and `quark web` restarts and the page reloads by itself. When it
can't update itself (a git checkout on another branch, winget), the card shows the command to
run. See the README's [Updating](https://github.com/rmoya81/Quark#updating).

## What it does

- **Streaming chat** with rendered Markdown, code blocks and tables, and the model's reasoning
  when it streams one.
- **Tool cards**: every tool call shows inline with its arguments and result, and expands for
  the full output.
- **Approvals inline**: in `ask` mode, `run_shell`, MCP tools and subagents ask before they run,
  right in the conversation: click Allow or press **Ctrl/⌘+Enter**, **Esc** denies. The card never takes the keyboard focus, so a key typed into your next message can't answer it. **Always in this chat** allows that kind of request (every shell command, one MCP tool...) without asking again in this conversation, until Quark restarts. **Tell it what to do…** denies it and lets you write what to do instead, which the model gets with the refusal. A file change (with `--edit-mode ask`) shows its lines in red and green, like a diff.
- **Build, Plan and Momentum modes**, a **provider menu** and a **model picker** (with one list for each of the two when the duo is on), and a live context gauge.
- **Sessions and their tree** in the sidebar, one window per folder. A conversation whose name
  Quark made up (`chat-202612221844`, `default`) shows the start of its first message instead. Each one's "⋯" menu
  renames it (double-clicking its name does too), pins it to the top, archives it (kept, but folded
  away at the bottom) or deletes it.
- **Search** above the sessions finds them by name or by what you and the model wrote (not
  reasoning or tool output), ignoring case and accents, pinned and archived ones included.
  **Esc** or the ✕ brings the list back.
- **Undo**: `/undo`, `/rewind`, or editing an earlier message puts back the files the agent
  changed since then (see [file checkpoints](getting-started.md#terminal-ui)).
- **`@files`**, **`/commands`** (including your custom ones), pasted and dropped **images**,
  attached **PDFs and text files** (the text of a PDF goes to the model; scanned PDFs without a
  text layer aren't OCR'd), and a **command palette**.
- **Reasoning effort**: the chip next to Build/Plan cycles Auto, Low, Medium and High, for
  models that support it (OpenAI-compatible `reasoning_effort`, Anthropic effort).
- **Plugin panels**: a plugin can show a page of its own beside the conversation (on a phone,
  over it), listed under **Panels** in the sidebar. The page runs isolated, with no network and
  no access to the app: see [plugin panels](https://github.com/rmoya81/Quark#plugin-panels-in-quark-web-and-the-desktop-app).
- Light and dark themes: follows the system by default, or pick one from the sidebar.

![Approving a shell command in the desktop app, dark theme](assets/desktop/approval-dark.png)

## Keyboard

| Keys | Action |
| --- | --- |
| Enter / Shift+Enter | send / new line |
| Shift+Tab or Ctrl/⌘+. | switch Build ↔ Plan |
| Ctrl/⌘+Enter / Esc | allow / deny the command waiting for approval |
| Esc | stop the reply (and drop queued messages) |
| Ctrl/⌘+K | command palette |
| Ctrl/⌘+N | new chat |
| Ctrl/⌘+O | open a folder |
| Ctrl/⌘+Shift+N | new window |
| Ctrl/⌘+B | toggle the sidebar |
| Ctrl/⌘+, | settings |

## In a browser: `quark web`

The same interface also runs in your browser, served by Quark itself, with nothing to install
beyond Quark. Useful where the desktop app can't run (a locked-down work PC, a server over SSH,
Windows with Quark inside WSL):

```bash
quark --provider openai --model gpt-5.2 web      # global options go before `web`
# Quark <version> web UI for /home/you/project
# Open in your browser:  http://localhost:8765/?token=...
```

Open the printed URL. Each browser tab gets its own agent, started with the options you gave
`quark web` (provider, model, tool mode...), in the folder you ran it from; **Open folder**
in the command palette switches to another one. Opening another conversation, or a new one, while
Quark is answering starts a second agent for it; the reply goes on in the background (up to three
answering at once by default: `--max-answering N` or `"web_max_answering"` in
`~/.quark/config.json` changes it; each is a process of about 35-40 MB, and over plain `http` a
browser caps it at 4) and the sidebar shows when it ends or needs a permission. A reply goes on even if you close
the page, reload it or lose the connection (a phone that went to sleep): coming back to that
conversation shows it where it is, with whatever it said meanwhile. The same conversation open on
two screens (the computer and the phone, say) is one agent that both show live: either can send,
approve or stop, and no message is lost. An agent nobody looks at stops two minutes after its
last reply. `--port` picks another port, `--open` opens
the browser for you, and `quark serve --web` is the same command.

It listens on `127.0.0.1` only, so nothing else on the network can reach it; from WSL 2 the
Windows browser reaches it at `localhost` as usual. The URL carries a random access token,
which the page swaps for a cookie on the first visit (kept for 30 days after the last one); requests without it, or from other web
sites, are refused. The token is kept in `~/.quark/web-token`, so an open tab keeps working
after you restart `quark web`. `quark web --new-token` makes a new one, which signs out every
browser and phone that had the old one, and every paired device. `--host 0.0.0.0` makes it reachable from other machines: only do that on
a network you trust, since anyone with the URL can run the agent on your computer.

### From your phone, through a private proxy

To open it from another device without exposing the port, keep `quark web` on `127.0.0.1` and put
a proxy you trust in front, e.g. [Tailscale](https://tailscale.com/kb/1312/serve), which only your
own devices reach:

```bash
tailscale serve --bg --https=8444 http://127.0.0.1:8765
quark web --allow-host my-pc.example.ts.net
```

`quark web` answers `Unknown host.` to any name it doesn't know, so it needs the proxy's:
`--allow-host` (repeatable), or in `~/.quark/config.json` to keep it:

```json
"web_allow_hosts": ["my-pc.example.ts.net"]
```

Give the exact name, without `https://` or port; wildcards aren't accepted. The proxy must pass the
original `Host` header on, as Tailscale does. The first visit from each device still needs the
token: `https://my-pc.example.ts.net:8444/?token=...`, with the one in `~/.quark/web-token`. Whoever
has both can run the agent on your computer, so don't publish it to the internet (no Tailscale
Funnel). Behind an HTTPS proxy that says so (`X-Forwarded-Proto: https`), the cookie is marked
`Secure`.

To sign a phone in without typing that, set `"web_url": "https://my-pc.example.ts.net:8444"` in
`~/.quark/config.json` (the one in `telegram.json` is used otherwise). The page opened at
`localhost` on the computer then has an **Open on your phone** button with a QR code. The code
doesn't carry the token: it works **once, for 5 minutes**, and gives the phone a **key of its
own**. The same window lists the signed-in devices, each with **Sign out**, which cuts it off at
once (also from the terminal: `quark web --devices`, `quark web --revoke ID`). Lost a phone?
Sign it out there; the others stay signed in. Pages opened through the proxy don't have the
button and are refused the code. `quark web --pair` prints the same one-time link, for a script
that shows it as a QR.

### The terminal and Telegram on the same conversation

`quark tui` and `quark telegram` on a conversation that a page of `quark web` has open don't run a
second agent on it: they send their messages to the web's agent, so every screen sees them and
no message is lost (see the README's Telegram section). Without `quark web` running, each runs
its own agent, and turns on the same conversation wait for each other.

### As an app on the phone

Through the HTTPS of `tailscale serve` (or at `localhost`), the page can be installed as an app:
in Chrome on Android, menu **⋮ → Add to Home screen → Install** (or the install button that
appears at the bottom of the sidebar). It then opens full screen from its own icon, without the
browser's bar, and the cookie it signed in with stays with it. When the computer can't be reached
(asleep, `quark web` stopped, Tailscale off) it shows a page that says so and tries again every
15 seconds, instead of the browser's error. On a phone the header is a single line: the
conversation, **Build/Plan** as one switch, and the model, whose list starts with the provider.

Photos are made smaller on the phone before they're sent (2,048 px on the long side): a 20 MB
picture travels as 1-2 MB and is never refused for its size. The answer streams gzip'd and in
batches, about ten times fewer bytes than before on a long reply.

### Notices on the phone

`quark web --notify new` sets up push notices through [ntfy](https://ntfy.sh): install the ntfy
app on the phone and subscribe to the topic it prints. The phone then hears when a task needs your
OK, finishes or stops with an error, but only when no screen is showing that conversation, so the
computer you're sitting at doesn't make your pocket buzz. A notice never carries the
conversation, and tapping it opens that conversation. See [the remote API](remote-api.md#push-notices)
for your own ntfy server, and for the HTTP API an app or a script can use.

Installed as an app, the phone can get the same notices without ntfy: tap the bell at the bottom
of the sidebar and allow notifications ([Web Push](remote-api.md#web-push); needs
`pip install "quark-ai[push]"` on the computer).

Updates, native notifications and drag-and-drop of files are desktop-only; pasting images works
in both.

## Uninstall

Uninstall it from the system's app settings (Windows **Settings → Apps**, dragging `Quark.app`
to the Trash on macOS, or your package manager on Linux). Settings and sessions are in
`~/.quark/`, shared with the CLI, and are left alone.

## Building it yourself

The app lives in [`desktop/`](https://github.com/rmoya81/Quark/tree/main/desktop) (Tauri 2 +
Svelte 5). Its README covers developing it, building the installers and how it talks to
`quark serve`.
