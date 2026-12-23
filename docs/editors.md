# Editors (VS Code, Zed, JetBrains, Neovim)

`quark acp` runs Quark as an [Agent Client Protocol](https://agentclientprotocol.com) agent.
ACP is to coding agents what LSP is to language servers: an editor that speaks it starts the
agent as a subprocess and talks to it over stdin/stdout. So Quark works inside any ACP editor
without a plugin of its own: Zed, the JetBrains IDEs (IntelliJ IDEA, PyCharm, WebStorm, …),
Neovim through CodeCompanion or avante.nvim, and others. VS Code doesn't speak ACP, so Quark
ships a small extension for it that does.

It's the same agent as `quark tui`: your provider, model, tools, skills, plugins, MCP servers
and `QUARK.md` from `~/.quark/config.json` and the project. Set it up once with `quark init`
before using it from an editor.

## VS Code

The extension lives in [`editors/vscode`](https://github.com/rmoya81/Quark/tree/main/editors/vscode).
It isn't on the Marketplace: build the file once and install it.

```bash
cd editors/vscode        # in a clone of the Quark repository, Node 20+
npm run package          # writes quark-vscode-<version>.vsix
code --install-extension quark-vscode-*.vsix
```

Or, in VS Code: Extensions view → **⋯** → **Install from VSIX…**. Then open a folder and click
the Quark icon in the activity bar.

![Quark in VS Code asking before it runs a command](assets/screenshots/vscode-permission.png)

- The chat streams the reply and the reasoning, and shows each tool call; a file name opens
  the file.
- Edits go through VS Code's open editors (unsaved changes included, undo keeps working) and
  each one shows `+added −removed · view changes`, which opens the diff.
- Approvals appear in the chat with *Allow*, *Always allow in this session* and *Reject*, and
  as a notification while the chat is hidden.
- Mode and model pickers at the top; **+** for a new conversation and the history button to
  reopen an earlier one; **Quark: Ask About Selection** (`Ctrl+Alt+Q`) attaches the selection.
- Settings: `quark.path` (the `quark` command, if VS Code can't find it), `quark.args`
  (options before `acp`, e.g. `["--profile", "local"]`) and `quark.openDiffs`.

**WSL**: open the folder with the WSL extension (`code .` in the WSL terminal) and choose
*Install in WSL* for the extension, so it uses the `quark` installed in WSL.

## Zed

Add Quark to `agent_servers` in Zed's `settings.json` (`~/.config/zed/settings.json`, or
`%APPDATA%\Zed\settings.json` on Windows):

```json
{
  "agent_servers": {
    "Quark": {
      "type": "custom",
      "command": "quark",
      "args": ["acp"]
    }
  }
}
```

Then open the Agent Panel, click **+** and pick **Quark**. If Zed can't find `quark`, give
the full path from `which quark` (on macOS, apps started from the Dock don't get your shell's
`PATH`). Command palette → `dev: open acp logs` shows the traffic if something goes wrong.

## JetBrains IDEs

In the **AI Chat** tool window, open the ⋮ menu → **Add Custom Agent**. The IDE opens
`~/.jetbrains/acp.json`; add Quark under `agent_servers`:

```json
{
  "default_mcp_settings": {},
  "agent_servers": {
    "Quark": {
      "command": "/full/path/to/quark",
      "args": ["acp"]
    }
  }
}
```

Quark then appears in the agent list of AI Chat. `which quark` (or `where quark` on Windows)
gives the path.

## Neovim

**avante.nvim**:

```lua
vim.g.avante = {
  provider = "quark",
  acp_providers = {
    quark = { command = "quark", args = { "acp" } },
  },
}
```

**CodeCompanion.nvim**: define an ACP adapter (see
[Creating custom ACP adapters](https://codecompanion.olimorris.dev/configuration/adapters-acp)):

```lua
require("codecompanion").setup({
  adapters = {
    acp = {
      quark = function()
        local helpers = require("codecompanion.adapters.acp.helpers")
        return {
          name = "quark",
          formatted_name = "Quark",
          type = "acp",
          roles = { llm = "assistant", user = "user" },
          commands = { default = { "quark", "acp" } },
          defaults = { mcpServers = {}, timeout = 20000 },
          parameters = {
            protocolVersion = 1,
            clientCapabilities = { fs = { readTextFile = true, writeTextFile = true } },
            clientInfo = { name = "CodeCompanion.nvim", version = "1.0.0" },
          },
          handlers = {
            lifecycle = {
              setup = function() return true end,
              auth = function() return true end,
            },
            request = { build_messages = helpers.build_messages },
          },
        }
      end,
    },
  },
  strategies = { chat = { adapter = "quark" } },
})
```

## Options

Global flags go before `acp` and apply to every session the editor opens, for example a model
or shell mode just for the editor:

```bash
quark --model claude-sonnet-5-5 --shell-mode ask acp
```

In Zed that's `"args": ["--model", "claude-sonnet-5-5", "--shell-mode", "ask", "acp"]`.

## What works

- **Sessions.** Each editor thread is a Quark session for the project folder the editor
  opened, saved under `~/.quark/sessions` like any other. The editor can list them, reopen one
  (its history is replayed into the panel) and continue it, and you can pick one up in the
  terminal with `quark --workspace <folder> --session <id> tui`, or the other way around.
- **Streaming.** The reply, the model's reasoning (where the provider sends it) and every tool
  call appear as they happen. File edits come with a diff, shell output with its own block,
  and reads and edits link to the file.
- **Approvals.** Whatever asks for approval in the terminal (`run_shell` in `ask` mode, MCP
  calls, subagents, plugins) asks in the editor instead: *Allow*, *Always allow in this
  session*, or *Reject*. Stopping the reply also rejects a pending request.
- **Writes through the editor.** When the editor offers it (Zed and the VS Code extension do), `write_file` and
  `edit_file` save through the editor, so the change lands in the open buffer and in the
  editor's review of agent edits. If the editor refuses, Quark writes the file itself.
- **Reads through the editor.** When the editor offers it, `read_file` asks the editor for the
  file, so the model sees what you typed and haven't saved yet (it is told the text is an
  unsaved buffer). Edits then build on that same text, so they never put the saved version
  back over your changes; if you keep typing after the read, the edit is refused and the
  model reads again. Files that aren't open, or match the disk, are read from disk as usual.
- **Modes and models.** Build and Plan are the session's modes, and the model can be switched
  from the editor's model picker (filled from your provider's model list).
- **Commands.** `/compact`, `/init` and your own custom commands (`.agents/commands/*.md`, see the README) appear in the
  editor's `/` menu.
- **Context.** Files and selections you add to the message (`@file`, pasted images, embedded
  snippets) are sent along with it.
- **MCP servers from the editor.** Servers the editor passes (stdio or HTTP) start for that
  session, together with your own `~/.quark/mcp.json` when `--mcp-mode` is on. Each of their
  calls asks for approval unless `--mcp-mode auto`.
- **Context and cost.** The editor's context meter shows how full the context is (relative to
  where Quark compacts) and the session's estimated cost.

Not yet: running shell commands in the editor's own terminal (they run in Quark's, as usual,
including the sandbox). Search (`search_files`) still looks at the files on disk.

## Not set up yet?

If Quark has no provider or API key yet, the editor shows "Quark couldn't start" with the
reason. Run `quark init` in a terminal, or, in editors that support it, use the **Set up Quark**
login action, which runs `quark init` in the editor's terminal.
