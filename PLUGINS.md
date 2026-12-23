# Community plugins

A Quark plugin is a single `*.py` file that registers its own tools (see `--plugins-mode` in the
README). This page is an index of ones people have written beyond the examples in the README —
Quark itself doesn't load anything from here; it's just a list to find and copy from.

Run `quark plugin init <name>` to scaffold a new one from a template. A plugin can also show a
panel in quark web and the desktop app; [examples/plugins/todo_board.py](https://github.com/rmoya81/Quark/blob/main/examples/plugins/todo_board.py)
is a complete example.

To add yours, open a pull request adding a row below, alphabetically by name:

| Name | What it does | Link |
|---|---|---|
| _(none yet — be the first)_ | | |

A plugin's code runs inside Quark's own process the moment it's imported, with no per-call
approval possible (unlike a skill or an MCP server). Only install one you've read and trust.
