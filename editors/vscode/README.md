# Quark for VS Code

Chat with [Quark](https://github.com/rmoya81/Quark) in VS Code's side bar. Quark edits your
files through VS Code's editors, shows a diff for every change and asks in the chat before it
runs a command.

![Quark asking before it runs a command](https://raw.githubusercontent.com/rmoya81/Quark/main/docs/assets/screenshots/vscode-permission.png)

It's a thin client for `quark acp`, the same [Agent Client Protocol](https://agentclientprotocol.com)
agent that Zed, JetBrains IDEs and Neovim use. Your provider, model, tools, skills, MCP servers,
`QUARK.md` and permission settings all come from Quark (`~/.quark/config.json` and the project),
so nothing here needs setting up twice.

## Install

1. Install Quark and set it up once: `pipx install quark-ai`, then `quark init`.
2. Get `quark-vscode-<version>.vsix`: build it with `npm run package` (see below).
3. In VS Code: Extensions view → **⋯** → **Install from VSIX…**, or
   `code --install-extension quark-vscode-<version>.vsix`.
4. Open a folder and click the Quark icon in the activity bar.

If VS Code can't find `quark`, set **Quark: Path** (`quark.path`) to the full path from
`which quark` (`where quark` on Windows).

**WSL**: open the folder with the WSL extension (`code .` from the WSL terminal) and install
the VSIX there too (VS Code offers "Install in WSL"). The extension then runs inside WSL and
uses the `quark` you installed there.

## What it does

- **Chat** with streamed replies, the model's reasoning (folded), and each tool call with its
  result. Click a file name to open it.
- **Edits through the editor**: when a file is open, Quark reads its current text, unsaved
  changes included, and writes its edit into the same editor, which keeps undo working; the
  file is saved so Quark's own tools see the same text.
- **Changes**: each edit shows `+added −removed · view changes`; that opens VS Code's diff
  editor with the file before and after. Set `quark.openDiffs` to open them by themselves.
- **Permissions**: when Quark needs approval (commands with `--shell-mode ask`, edits with
  `--edit-mode ask`, hooks), the chat shows the command and Allow / Always allow in this session
  / Reject. If the chat is hidden, a notification asks too.
- **Mode and model** pickers at the top (Build, Plan, Momentum; the models your provider lists),
  and the share of the context window used.
- **Conversations** are Quark sessions: **+** starts a new one, the history button reopens an
  earlier one for this folder. `quark --workspace <folder> --session <id> tui` continues the same
  conversation in the terminal.
- **Ask About Selection** (editor context menu, `Ctrl+Alt+Q` / `Cmd+Alt+Q`) attaches the
  selected lines, or the whole file, to your next message.
- Slash commands work as in the terminal: `/compact`, `/init`, `/memory`, and your own commands.

## Settings

| Setting | Default | |
| --- | --- | --- |
| `quark.path` | `quark` | The Quark command. |
| `quark.args` | `[]` | Options before `acp`, e.g. `["--profile", "local"]` or `["--shell-mode", "ask"]`. |
| `quark.openDiffs` | `false` | Open each change in a diff editor as soon as it's done. |

**Quark: Show Log** shows Quark's messages (its stderr) when something goes wrong.

## Build and test

No dependencies and no build step.

```bash
cd editors/vscode
npm run check      # syntax + protocol tests (Node 20+)
npm run package    # writes quark-vscode-<version>.vsix
```

The end-to-end test opens a real VS Code with Playwright, against a real `quark acp` and a
scripted model (`test/e2e/mock_provider.py`): it chats, checks the edit went through the open
editor and kept its unsaved lines, approves a command, opens the diff, switches mode, reopens
the conversation, attaches a selection and checks the message when `quark` is missing.

```bash
# VS Code from https://code.visualstudio.com (the .tar.gz), Playwright installed
VSCODE=/path/to/VSCode-linux-x64/code QUARK=$(which quark) xvfb-run -a node test/e2e/run.js shots/
```
