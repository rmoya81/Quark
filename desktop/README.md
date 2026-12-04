# Quark desktop

A native desktop app for Quark on Windows, macOS and Linux, built with
[Tauri 2](https://tauri.app) and [Svelte 5](https://svelte.dev).

It doesn't reimplement the agent: each window starts Quark's own Python core with
`quark --workspace <folder> serve` and talks to it over line-delimited JSON (see
`quark/server.py`). Providers, tools, sessions and their tree, subagents, plugins, skills and
MCP servers all behave exactly as in the terminal, and read the same `~/.quark` settings.

```
desktop/
  src/                 Svelte UI (chat, sidebar, setup, palette…)
  src-tauri/           Rust shell: windows, native dialogs, one core process per window
  scripts/build_core.py  bundles the Python core with PyInstaller (core-dist/quark-core/)
  scripts/dev_bridge.py  runs the core behind HTTP so the UI can be developed in a browser
  scripts/mock_provider.py  scripted OpenAI-compatible endpoint for trying the UI offline
```

## Develop

Needs Node 22, Rust (stable) and, on Linux, the WebKitGTK packages listed in
[Tauri's prerequisites](https://tauri.app/start/prerequisites/).

```sh
pip install -e .                        # the core, from the repo root
cd desktop && npm install
QUARK_CORE_COMMAND="python -m quark" npm run tauri dev
```

Or just the UI in a browser, against the real core:

```sh
python desktop/scripts/dev_bridge.py &   # from the repo root
cd desktop && npm run dev                # open http://localhost:1420/?workspace=/path/to/project
```

## Build

```sh
pip install . "pyinstaller>=6.10,<7"
python desktop/scripts/build_core.py
cd desktop && npm ci && npx tauri build
```

CI (`.github/workflows/desktop.yml`) builds the Windows installer (.exe and .msi), macOS
disk images (Apple Silicon and Intel) and Linux packages (AppImage, .deb, .rpm), launches each
app to check it starts its core, and attaches them to the GitHub Release on a version bump.

The macOS build is signed ad hoc, not notarized: the first time, open it with right-click →
Open (or System Settings → Privacy & Security → Open Anyway). Windows SmartScreen may warn
until the installer is code-signed.

## Keyboard

| | |
| --- | --- |
| Enter / Shift+Enter | send / new line |
| Shift+Tab or Ctrl/⌘+. | switch Build ↔ Plan |
| Esc | stop the reply (and drop queued messages) |
| Ctrl/⌘+K | command palette |
| Ctrl/⌘+N | new chat |
| Ctrl/⌘+O | open a folder |
| Ctrl/⌘+Shift+N | new window |
| Ctrl/⌘+B | toggle the sidebar |
| Ctrl/⌘+, | settings |
