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
  scripts/dev_bridge.py  `quark web`'s bridge without token/static files, for `npm run dev`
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

`quark web` serves a build of this UI from `quark/web_ui/`, which is committed so a plain
`pip install` has it. After changing the UI, rebuild it and commit the result:

```sh
cd desktop && npm run build:web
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

### Updates

The app updates itself from GitHub Releases with
[tauri-plugin-updater](https://v2.tauri.app/plugin/updater/). It reads
`releases/latest/download/latest.json`, which the `updater-manifest` job in `desktop.yml`
writes from the installers' `.sig` files once every platform is attached
(`scripts/updater_manifest.py`). The installers are signed with the updater key in the
`TAURI_SIGNING_PRIVATE_KEY` and `TAURI_SIGNING_PRIVATE_KEY_PASSWORD` secrets; its public half
is `plugins.updater.pubkey` in `tauri.conf.json`. This key is separate from code signing, and
losing it means installed apps can't take updates any more, so keep a backup of it. Builds
without the secret (forks) skip the update signatures.

To try an update locally, build an older version with `--config` pointing
`plugins.updater.endpoints` at a local `latest.json` (plus `"dangerousInsecureTransportProtocol":
true` for plain http), sign the newer build with a throwaway key from
`npx tauri signer generate`, and use that key's public half in both builds.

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
