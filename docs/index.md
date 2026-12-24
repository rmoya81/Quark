---
title: Quark
---

<div class="hero" markdown>

# Quark

Lightning-fast micro-agent. A stripped-down alternative to heavy AI agents, executing tasks with minimal prompt overhead.

<div class="hero-install" markdown>

```bash
pipx install quark-ai
```

</div>

[Get started](getting-started.md){ .md-button .md-button--primary }
[Desktop app](desktop.md){ .md-button }

</div>

=== "Linux"

    ![Quark's terminal UI on Linux: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](assets/demo-linux.gif)

=== "Windows"

    ![Quark's terminal UI on Windows: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](assets/demo-windows.gif)

=== "macOS"

    ![Quark's terminal UI on macOS: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](assets/demo-macos.gif)

<div class="grid cards" markdown>

-   :material-feather:{ .lg .middle } **Lightweight**

    ---

    No framework, no heavy SDKs — just `httpx` and `textual`. A short default system prompt (~30 tokens) and an `edit_file` tool built for targeted changes, not whole-file rewrites.

-   :material-shield-lock-outline:{ .lg .middle } **Secure by default**

    ---

    File tools confined to the workspace (symlink escapes included). `run_shell` is off unless you opt in, and `--shell-sandbox` confines its writes too (bubblewrap on Linux, Seatbelt on macOS), with `--shell-network off` to cut its network or `--shell-allow-domain` to limit it to some domains.

-   :material-swap-horizontal:{ .lg .middle } **19 providers**

    ---

    Anthropic, OpenAI, Gemini, Ollama, OpenRouter, Bedrock, Vertex AI and more, or any OpenAI-compatible endpoint — switch with one flag, no code changes.

    [:octicons-arrow-right-24: Configure](getting-started.md#configure)

-   :material-undo-variant:{ .lg .middle } **Undo anything**

    ---

    A session tree (`/fork`, `/clone`, `/rewind`, `/tree`) where rewinding also puts back the files the agent changed. `/undo` reverts the last turn, files included.

    [:octicons-arrow-right-24: Terminal UI](getting-started.md#terminal-ui)

-   :material-console:{ .lg .middle } **Terminal UI**

    ---

    Just run `quark`: streaming replies, a live status bar (tokens, context %, cost), `@file` fuzzy attachments, images, Build, Plan and Momentum modes.

-   :material-monitor:{ .lg .middle } **Desktop app**

    ---

    A native app for Windows, macOS and Linux with the same core, settings and sessions as the terminal. Nothing else to install.

    [:octicons-arrow-right-24: Desktop app](desktop.md)

-   :material-code-braces:{ .lg .middle } **In your editor**

    ---

    A VS Code extension, and `quark acp` for Zed, JetBrains IDEs and Neovim through the Agent Client Protocol, with diffs and the editor's own approval prompts.

    [:octicons-arrow-right-24: Editors](editors.md)

-   :material-cellphone-message:{ .lg .middle } **From your phone**

    ---

    Quark keeps running on your computer and your phone becomes a screen for it: the Android app, `quark web` installed from the browser, or a Telegram bot. Follow conversations, approve steps and get a notice when it needs you.

    [:octicons-arrow-right-24: Your phone](phone.md)

-   :material-puzzle-outline:{ .lg .middle } **Skills, MCP & plugins**

    ---

    Agent Skills and subagents in Claude Code's format, MCP servers (stdio and HTTP, with OAuth login and an optional code mode), `web_fetch`, and a typed Python plugin system.

    [:octicons-arrow-right-24: Reference](reference.md)

-   :material-book-open-page-variant-outline:{ .lg .middle } **Read end-to-end**

    ---

    The whole agent loop is a few thousand lines, not a black box.

    [:octicons-arrow-right-24: Architecture](architecture.md)

</div>

--8<-- "README.md:coming-from"
