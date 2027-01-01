# Privacy policy

This policy covers Quark: the `quark` command (PyPI package `quark-ai`, Homebrew, `quark.exe` for Windows), its browser interface (`quark web`), the desktop app, the Android app, the VS Code extension and the optional relay. It describes what Quark itself does. Quark is open source (MIT), so every statement here can be checked in the code at <https://github.com/rmoya81/Quark>.

## In short

- Quark has **no telemetry, no analytics, no advertising and no account** with the Quark project. The project runs no server that receives your data.
- Your conversations, settings and keys are stored **on your own devices**.
- Quark sends data over the network only to the services **you choose and configure**, plus a version check you can turn off.

## What Quark stores, and where

Everything is kept in files on the computer (or server) where Quark runs, under `~/.quark/` (on Windows `%USERPROFILE%\.quark\`), and in the project folders you work in:

| What | Where | Why |
|---|---|---|
| Conversations (your prompts, the model's replies, tool calls and their output) | `~/.quark/sessions/` | To resume and search past conversations |
| File checkpoints (copies of files before Quark edits them) | `~/.quark/checkpoints/` | So `/rewind` and `/undo` can restore them |
| Settings, provider profiles, MCP servers, hooks, permission rules, schedules | `~/.quark/*.json`, `~/.quark/.env` | Your configuration |
| API keys and sign-in tokens you give Quark (model providers, ChatGPT sign-in, MCP OAuth, Telegram bot token) | `~/.quark/.env`, `~/.quark/*-auth.json`, `~/.quark/telegram.token` | To call those services for you |
| Memory notes (what you or the model choose to remember) | `~/.quark/memory/`, and the project's own files if you keep project memory | To carry context between conversations |
| Files you attach, voice models, sandbox profiles | `~/.quark/attachments/`, `~/.quark/voice/`, `~/.quark/sandbox/` | Features you use |
| Paired devices, access token of `quark web`, push subscriptions, relay keys | `~/.quark/web-token`, `~/.quark/web-devices.json`, `~/.quark/web-push.json`, `~/.quark/relay.json` | To let your own phone or browser reach your Quark |
| Time of the last version check | `~/.quark/update-check.json` | To check at most once a day |

The **Android app** stores only what it needs to reach your computer: the address of each paired computer and a device key, sealed with the Android Keystore. The **desktop app** and the **VS Code extension** run the same Quark on your computer and use the same files.

Nothing of this is sent to the Quark project. You can read, copy or delete it at any time: deleting `~/.quark/` removes all of it (see [Uninstall](#uninstall)).

## What Quark sends, and to whom

**To the model provider you configure.** Your prompts, the conversation so far, and the contents of files, command output and web pages that the model asks to read, go to the AI model provider you chose (for example OpenAI, Anthropic, Google, OpenRouter, Ollama Cloud, or any OpenAI-compatible server), using the key or sign-in you gave it. With a local model (Ollama, llama.cpp, LM Studio...) nothing leaves your machine. That provider's own privacy policy applies to what it receives.

**To services used by features you turn on or use**, and only then:

- `web_search`: your search terms go to DuckDuckGo, or to Brave Search if you configure its key.
- `web_fetch`: the page addresses the model asks for are downloaded from those sites.
- MCP servers and plugins you add: they receive what the model sends them.
- Telegram bridge: messages go through Telegram's servers (`api.telegram.org`).
- Push notices: a notice that a command needs approval or a task finished goes through the push service of your phone or browser (for example Google's for Chrome and for the Android app, Mozilla's for Firefox), or through an ntfy server if you set one. Notices sent to the Android app are end-to-end encrypted.
- Relay (optional, off by default): traffic between your phone and your computer goes through a relay server that you run or choose. It is end-to-end encrypted; the relay cannot read it.
- Voice: speech models are downloaded once from Hugging Face; speech is transcribed on your computer, or by the transcription service you configure.
- Installing a language server or a plugin, when you approve it, downloads it from its usual source (PyPI, npm, the plugin list on GitHub...).

**Version checks.** Once a day Quark asks whether there is a newer version: a plain request to PyPI (`https://pypi.org/pypi/quark-ai/json`), or to GitHub's latest-release page for the Windows `quark.exe`. It carries only `quark/<version>` as its User-Agent. Set `"update_check": false` in `~/.quark/config.json` or `QUARK_UPDATE_CHECK=0` to turn it off. The desktop app and the Android app check GitHub for a signed update in the same way. As with any web request, those sites see your IP address.

Quark does not sell, share or rent any data, and the project never receives it.

## Children

Quark is a developer tool and is not directed at children.

## Uninstall

Uninstall with `pipx uninstall quark-ai`, `pip uninstall quark-ai`, `brew uninstall quark`, `winget uninstall rmoya81.Quark`, or from your system's app settings for the desktop and Android apps. Then delete `~/.quark/` to remove all settings, conversations and keys.

## Changes and contact

Changes to this policy are made in this page's file (`docs/privacy.md`) in the public repository, so its history shows every change. Questions: open an issue at <https://github.com/rmoya81/Quark/issues>.
