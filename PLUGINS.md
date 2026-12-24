# Plugins

A Quark plugin is a single `*.py` file that adds tools, a panel, or hooks (see `--plugins-mode` in
the README). Install one from the index by name, then turn plugins on:

```bash
quark plugin search                     # what the index has
quark plugin install test-runner git-changes
quark --plugins-mode auto web           # or "plugins_mode": "auto" in ~/.quark/config.json
quark plugin update                     # later: bring them up to date
```

They go into `~/.quark/plugins/` (`--project` for the project's `.agents/plugins/`). The index is
[plugins/index.json](https://github.com/rmoya81/Quark/blob/main/plugins/index.json); each file must
have the sha256 listed there, so what installs is exactly what was reviewed.

## Made with Quark

| Name | What it does | Panel | Runs commands | Network |
|---|---|---|---|---|
| [git-changes](https://github.com/rmoya81/Quark/blob/main/plugins/git_changes.py) | Changes panel: files changed since the last commit, their diffs, "Review these changes" and "Write a commit message". Read-only `git_changes` tool, no approval needed. | yes | no | no |
| [notify-done](https://github.com/rmoya81/Quark/blob/main/plugins/notify_done.py) | A notification when a long answer ends: on the computer (Linux, macOS, Windows, WSL), the phone (ntfy) or a webhook. `notify_me` tool for "let me know when…". Settings in `~/.quark/notify-done.json`. | no | no | only to what you set up |
| [secret-guard](https://github.com/rmoya81/Quark/blob/main/plugins/secret_guard.py) | Blocks keys, tokens and passwords from being written into tracked files, `git add`-ed (.env, id_rsa…) or committed, and tells the model why. | no | no | no |
| [sqlite-browser](https://github.com/rmoya81/Quark/blob/main/plugins/sqlite_browser.py) | Read-only look into the project's SQLite files: `query_sqlite` tool and a Database panel. Can't write, attach or load extensions. | yes | no | no |
| [test-runner](https://github.com/rmoya81/Quark/blob/main/plugins/test_runner.py) | `run_tests` finds the test command (pytest, npm, cargo, go, Gradle, Maven, make) and returns only the failures. Tests panel with "Ask Quark to fix". Asks like `run_shell` and runs in its sandbox. | yes | yes, after asking | no |

The panels also show in the terminal (`/panel` in `quark tui`) on Quark versions that have it.

## Writing your own

Run `quark plugin init <name>` to scaffold one from a template. A plugin can also show a panel in
quark web and the desktop app; [examples/plugins/todo_board.py](https://github.com/rmoya81/Quark/blob/main/examples/plugins/todo_board.py)
is a complete example, and so is every plugin above.

To add yours to the index, open a pull request that adds the file to `plugins/` (or an entry with an
https `url` to it elsewhere) and its entry to `plugins/index.json`, then run
`python scripts/update_plugin_index.py` to fill in its sha256.

A plugin's code runs inside Quark's own process the moment it's imported, with no per-call
approval possible (unlike a skill or an MCP server). Only install one you've read and trust.
