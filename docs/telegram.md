# Telegram

`quark telegram` lets you talk to Quark from a Telegram chat while it runs on your computer. You can
send it a task, watch the reply being written, see each tool it uses, approve or refuse commands
with buttons, and get the files it makes as attachments. Nothing needs to be opened on the
computer: the bot asks Telegram for new messages, so there's no port and nothing to expose.

## Set it up

1. In Telegram, talk to [@BotFather](https://t.me/BotFather), send `/newbot` and copy the token it gives you.
2. On the computer:

    ```bash
    quark telegram pair      # paste the token; it shows a one-time code
    ```

3. From your own Telegram account, send `/pair <code>` to your bot. Your account is now the only one
   it answers. Run `pair` again from another account to allow a second one.
4. Start it in your project, with the same options you'd give `quark tui`:

    ```bash
    quark --workspace ~/projects/my-app --shell-mode ask telegram
    ```

The token and the allowed accounts are saved in `~/.quark/telegram.json`, readable only by you.
The token can also come from `QUARK_TELEGRAM_TOKEN`.

## In the chat

Plain text goes to the agent. A voice note is turned into text on the computer and sent on, and
the bot shows you what it understood (see [voice notes](getting-started.md#voice-notes)). A photo or
file is saved in `telegram-uploads/` in the project, so the agent can open it; photos are also shown
to models that see images.

When you ask for a file ("make me a snake game in HTML"), it arrives as a document you can open or
share.

| Command | Does |
| --- | --- |
| `/stop` | Stops the reply in progress |
| `/status` | Model, conversation, context and cost |
| `/new [name]`, `/sessions`, `/rename` | Start, switch or rename a conversation |
| `/undo`, `/diff`, `/export` | Take back the last turn, see what it changed, get the conversation as a file |
| `/share [only]` | The conversation as one web page to forward to someone, keys and tokens hidden; `only` (or `solo`) leaves out the tools |
| `/plan`, `/build` | Read-only mode, and back |
| `/provider`, `/duo`, `/expert`, `/context` | Models, as in the terminal |
| `/equipo TASK` | [The team](team.md) works on a task |
| `/memory`, `/hooks`, `/mcp` | What it remembers, your hooks, the MCP servers |
| `/web`, `/weboff` | Open this conversation in `quark web`, or turn the web off |
| `/sh COMMAND` | Run a command yourself (see below) |

The bot speaks English or Spanish, following your Telegram language (`"language"` in the file
changes it). The **/** button lists the commands.

## Permissions

With `--shell-mode ask` (or `--edit-mode ask`, `--mcp-mode ask`) each request arrives with buttons:

- ✅ **Approve** and ❌ **Deny**.
- ♾️ **Always in this chat**: the same kind of request isn't asked again in this conversation.
- 📁 **Always in this project**: saves a [permission rule](permissions.md#rules) for requests like it.
  The button shows the rule.
- ✍️ **Tell it what to do**: refuses, and your next message goes to the model with the refusal
  ("use `pytest -x` instead").

An unanswered request waits until you answer, unless `"approval_deny_after"` (minutes, in
`~/.quark/config.json`) is set.

`/sh` runs a command you type, following the same settings as the agent: nothing with
`--shell-mode off`, a ▶️ Run button with `ask`, and straight away with `auto` except for commands
that look destructive. The shell sandbox applies to it too. `"shell_command": false` turns `/sh` off.

## With `quark web` and the terminal

The bot works on the same conversation as `quark tui` and `quark web` in that folder:

- While a page of `quark web` (on the computer or the phone) has the conversation open, the bot
  sends your messages to that page's agent instead of running a second one. Every screen sees them,
  a permission can be answered from any of them, and no message is lost. During that time the bot
  can't send files.
- With `"mirror": true`, replies given at the computer are also forwarded to the chat, headed
  "💻 From the terminal".
- `/web` gives a button that opens the conversation in `quark web` (set `"web_url"`). With
  `"web_start"` and `"web_stop"` (commands, for example `systemctl --user start quark-web`), `/web`
  turns `quark web` on when it's off, and `/weboff` turns it off.

## Settings

All optional, in `~/.quark/telegram.json`:

```json
{
  "language": "es",
  "mirror": false,
  "shell_command": true,
  "shell_timeout": 90,
  "uploads_dir": "telegram-uploads",
  "web_url": "https://my-pc.example.ts.net:8444",
  "web_start": "systemctl --user start quark-web",
  "web_stop": "systemctl --user stop quark-web",
  "web_follow": true,
  "fallbacks": [{"provider": "custom", "model": "qwen3", "base_url": "http://localhost:8082/v1"}]
}
```

`fallbacks` are tried in order when a reply fails before anything was written (the server is off,
a quota ran out). The bot says which model it switched to, and goes back to the main one after
30 minutes. `"web_follow": false` stops it from joining `quark web`'s agent.

## Keep it running

```ini
# ~/.config/systemd/user/quark-telegram.service
[Unit]
Description=Quark on Telegram
After=network-online.target

[Service]
ExecStart=%h/.local/bin/quark --workspace %h/projects/my-app --shell-mode ask telegram
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

```bash
systemctl --user enable --now quark-telegram
```

If the connection drops, the bot keeps retrying. If another program reads the same bot (an old
bridge, a second `quark telegram`), Telegram only lets one in, and the log says so.

## Privacy

- Only private chats with the paired accounts are answered. Anyone else gets "This is a private
  bot" and nothing else. Groups are ignored.
- Messages that arrived while the bot was off and are more than 10 minutes old are skipped, so an
  old instruction doesn't run when it starts.
- Telegram does **not** encrypt chats with bots end to end, and the bot token works like a
  password. Don't send anything you wouldn't put in a cloud service.
