# Plugin panels

A [Python plugin](https://github.com/rmoya81/Quark#plugins) can show a page of its own beside the
conversation: a list, a dashboard, a form. It appears under **Panels** in the sidebar of
[`quark web`](desktop.md#in-a-browser-quark-web) (on the computer and the phone) and of the
[desktop app](desktop.md), and, in a simpler text version, in the terminal with `/panel`.

The quickest start is a template:

```sh
quark plugin init my-board --panel --user    # writes ~/.quark/plugins/my-board.py
```

and a complete example is
[`examples/plugins/todo_board.py`](https://github.com/rmoya81/Quark/blob/main/examples/plugins/todo_board.py):
a board of the project's TODO, FIXME and HACK notes, with an **Ask Quark** button on each, that
updates itself as soon as Quark changes a file.

## Turning plugins on

Plugins are off until `--plugins-mode` (or `"plugins_mode"` in `~/.quark/config.json`) says
otherwise. `quark web`, the bot and the desktop app can't ask you before loading a plugin, so they
need `auto`. That loads the plugins you installed (`~/.quark/plugins/`), but a project's own
(`.agents/plugins/`, which come with the repository) only once you've read them and run
`quark plugin trust` in its folder. Any change to them needs trusting again; `quark plugin list`
shows what would load and `quark plugin untrust` takes the trust back.

## A panel

```python
from pathlib import Path
from quark.plugins import Panel, Plugin

PAGE = """<ul id="list"></ul>
<script>
  quark.call("files").then((names) => {
    for (const name of names) {
      const li = document.createElement("li");
      li.textContent = name;           // text, never innerHTML: file names are data
      list.append(li);
    }
  });
</script>"""

class Files(Plugin):
    name = "files"

    def tools(self, workspace):
        return []                      # a plugin can be only panels

    def panels(self, workspace: Path):
        files = lambda args: sorted(p.name for p in workspace.iterdir())
        return [Panel(
            "files", "Files", PAGE,
            actions={"files": files},
            text=lambda: "\n".join(f"- {name}" for name in files({})),   # for /panel in the terminal
        )]

PLUGIN = Files()
```

`Panel(id, title, html, actions=None, icon="panel", text=None)`:

| | |
|---|---|
| `id` | 1 to 40 of `a-z`, `0-9`, `-`, `_`; unique within the plugin |
| `title` | what the sidebar shows |
| `html` | the page, as a string or a `Path` (read each time it opens); at most 512 KB |
| `actions` | name → Python function taking one dict (what the page passed) and returning something JSON can carry, at most 512 KB |
| `text` | optional: a function returning Markdown, the terminal's version |
| `push(data)` | sends `data` to the open page as a `push` event, and makes the terminal read `text` again |

Actions run in Quark's own process, like the rest of the plugin, on a thread of their own. A
hook such as `on_tool_result` can call `push()` to update the page while Quark is still
answering; do slow work on a thread so the answer doesn't wait for it, as the example does.

## What the page can use

The page gets one object, `window.quark`:

| | |
|---|---|
| `await quark.call(action, args)` | runs one of this panel's `actions` and returns its result; rejects with the Python error's message |
| `quark.on("turn_end", fn)` | Quark finished an answer |
| `quark.on("push", fn)` | the plugin called `panel.push(data)`; `fn` gets `data` |
| `quark.on("theme", fn)` | the user switched between light and dark |
| `quark.suggest(text)` | writes `text` in the message box, if it's empty, right after the user clicked in the panel; only the user sends it |
| `quark.theme` | `"light"` or `"dark"` |

The app's colours and fonts are CSS variables in the page: `--bg`, `--surface`, `--text`
(also `--fg`), `--text-2`, `--muted`, `--faint`, `--accent`, `--border`, `--ok`, `--warn`,
`--danger`, `--font`, `--mono`, `--radius` and a few more. `<html data-theme>` says which theme
is on. Images and fonts must be inline (`data:` URLs).

## What the page can't do

The page runs in a sandboxed frame with an origin of its own and no network. That's because a
panel usually shows what its plugin read from files or the web, which may have been written to
attack whoever looks at it. So the page:

- can't read the app around it, the sign-in cookie, a phone's key, or anything Quark stores
  in the browser;
- can't reach Quark's API, or any other server: no `fetch`, images, scripts, styles or frames
  from anywhere, no forms, no WebSocket;
- can't open windows, move the app's page, show dialogs, or register a service worker;
- can't approve a permission or send a message: it can only call its own panel's actions (never
  another plugin's, never a Quark method), at most 8 at a time and 240 a minute, with 64 KB of
  arguments each, and offer text for the message box right after a click of the user's in it
  (when that isn't clear, Quark asks the user first).

This was tested with a hostile plugin trying each of these in Chromium and in the desktop app's
WebKit: nothing reached the server standing in for an attacker. The plugin's Python, on the other
hand, is as trusted as any plugin: install only plugins you've read.

## In the terminal

`quark tui` has no room for web pages, so a panel there is its `text`, shown beside the
conversation:

- `/panel` lists the panels (those without `text` say they only show in quark web and the app);
- `/panel <id or title>` shows one; it's read again after each answer and on every `push()`;
- `/panel off` hides it.
