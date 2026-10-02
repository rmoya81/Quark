# Changelog

All notable changes to this project are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.3.0] - 2026-10-01

### Added
- `quark` with no subcommand now launches the interactive TUI by default
  (matching how `claude` behaves), falling back to the plain `quark chat`
  REPL if `textual` is somehow missing. `textual` is now a core
  dependency instead of the optional `[tui]` extra, so `pip install
  quark-ai` pulls it in automatically. `quark chat` and `quark tui` keep
  their existing behavior.
- In-session TUI commands: `/model`, `/compact`, and `/new`. ([#15](https://github.com/rmoya81/Quark/pull/15))
- Per-command approval for `run_shell`, instead of an all-or-nothing switch. ([#14](https://github.com/rmoya81/Quark/pull/14))
- `search_files` tool: recursive filename/content search confined to the
  workspace, filling the clearest gap against comparable minimal agents
  (no more relying on `read_file`/`list_dir` alone to find things in an
  unfamiliar codebase). Supports `mode` (filename/content/both, default
  both) and case-insensitive matching by default, skips common
  generated/vendor directories (`.git`, `node_modules`, `__pycache__`,
  `venv`, `dist`, `build`, caches, `.idea`, `.vscode`, ...) and symlinks,
  silently skips binary/unreadable files and files over 2MB for content
  search, and caps results at 200 with a truncation marker. ([#12](https://github.com/rmoya81/Quark/pull/12))
- `quark init`: interactive first-run setup wizard. Asks for provider,
  model (including a picker for locally pulled Ollama models), workspace,
  tool mode, and whether to allow `run_shell`, then saves non-secret
  answers to `~/.quark/config.json`. An entered API key is written to
  `~/.quark/.env` (mode 600) instead, never into the JSON config. Purely
  local file I/O and terminal prompts — no model call, no added token
  overhead. ([#11](https://github.com/rmoya81/Quark/pull/11))

### Fixed
- `quark/__init__.py`'s `__version__` was stuck at `0.1.0` while
  `pyproject.toml` had already moved to `0.2.0`; both now report `0.3.0`.

## [0.2.0] - 2026-10-01

### Added
- `quark tui`: an optional Textual-based terminal UI, plus polish (header
  icon fix, role labels, a welcome line).
- `--provider ollama` (and `--base-url`) for Ollama or any
  OpenAI-compatible endpoint.
- Response streaming and automatic context compaction.

### Documentation
- Documented PyPI publication and pipx usage on Debian/Ubuntu's
  externally-managed environments in the README.

## [0.1.1] - 2026-10-01

### Changed
- Renamed the PyPI package to `quark-ai` and added a Trusted Publishing
  workflow; publish now also triggers on tag push.

## [0.1.0] - 2026-09-30

- Initial release.

[0.3.0]: https://github.com/rmoya81/Quark/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/rmoya81/Quark/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/rmoya81/Quark/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/rmoya81/Quark/releases/tag/v0.1.0
