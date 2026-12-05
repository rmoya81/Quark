---
title: Quark
---

<div class="hero" markdown>

# Quark

Lightning-fast micro-agent. A stripped-down alternative to heavy AI agents, executing tasks with minimal prompt overhead.

[Get started](getting-started.md){ .md-button .md-button--primary }
[View on GitHub](https://github.com/rmoya81/Quark){ .md-button }

</div>

=== "Linux"

    ![Quark's terminal UI on Linux: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](assets/demo-linux.gif)

=== "Windows"

    ![Quark's terminal UI on Windows: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](assets/demo-windows.gif)

=== "macOS"

    ![Quark's terminal UI on macOS: asking about a project, running a shell command, delegating tests to a side agent that merges its work back, then forking the session and viewing the session tree](assets/demo-macos.gif)

<div class="grid cards" markdown>

-   **Lightweight**

    ---

    No framework, no heavy SDKs — just `httpx` and `textual`. A short default system prompt (~30 tokens) and an `edit_file` tool built for targeted changes, not whole-file rewrites.

-   **Secure by default**

    ---

    File tools confined to the workspace (symlink escapes included). `run_shell` is off unless you opt in, and `--shell-sandbox` confines its writes too (bubblewrap on Linux, Seatbelt on macOS), with `--shell-network off` to cut its network.

-   **Multi-provider**

    ---

    Anthropic, OpenAI, Ollama, Gemini, OpenRouter, or any OpenAI-compatible endpoint — switch with one flag, no code changes.

-   **Real terminal UI**

    ---

    `quark tui`: a live status bar (tokens, context %, cost), `@file` fuzzy attachments, and session branching with `/fork`.

-   **Skills, MCP & plugins**

    ---

    Agent Skills (shared with Claude Code), MCP servers (stdio + HTTP, with an optional code-mode), and a typed Python plugin system.

-   **Read end-to-end**

    ---

    The whole agent loop is a few thousand lines, not a black box — see [Architecture](architecture.md).

</div>

--8<-- "README.md:coming-from"
