# Recording the demo GIF

Two ways to produce it, depending on what you want:

- **`scripts/record_demo.py`** (used for the GIF and screenshots currently in the README and this
  site): needs no provider, no API key, and no terminal-recording tool — it drives the real
  `quark tui` app headlessly with Textual's own pilot and a scripted fake provider, capturing real
  screenshots of the real UI (the model's replies are canned, everything else — the agent loop,
  `run_shell` in the OS's own shell, a `spawn_agent` side agent merging its work back, the
  session tree — is genuine). Run `python scripts/record_demo.py [out-dir]` (default
  `docs/assets`); it writes `demo-<os>.gif` and `screenshots/<os>/` for the OS it runs on, with
  that OS's terminal window around it. The **Demo GIFs** workflow (`.github/workflows/demo.yml`)
  runs it on Linux, Windows and macOS and uploads each as an artifact. Converting its SVG screenshots to PNG/GIF needs Playwright's Chromium
  (`pip install playwright`, then either `playwright install chromium` or point
  `QUARK_DEMO_CHROMIUM` at an existing one). Deterministic and reproducible, so prefer it unless
  you specifically want a recording against a real model's own replies.
- **`demo.tape`**, below: a script for [VHS](https://github.com/charmbracelet/vhs) (Charm's
  terminal-recording tool) that drives `quark tui` through a short, realistic session against a
  real provider: ask a question about the repo, run a shell command, branch the session.

## Prerequisites

- VHS installed (`brew install vhs`, or see its README for other platforms) and a terminal font it
  can render (the script assumes a monospace font is already the default).
- Quark configured (`quark init`, or an existing `~/.quark/config.json`) with a provider that will
  actually answer — either a cheap API-key provider or `--provider ollama` with a model already
  pulled, so the recording doesn't stall waiting on `ollama pull`.
- Run it from a throwaway workspace (a scratch git repo with a `README.md` in it), not this repo's
  own working tree — the script's `run_shell` step lists files and that output ends up in the GIF.

## Recording

```bash
cd /path/to/some/scratch/workspace
vhs /path/to/quark/docs/demo.tape
```

This writes `docs/demo.gif` relative to wherever you ran `vhs` from (set `Output` to an absolute
path in `demo.tape` if you want it to land in Quark's own `docs/` instead). Re-run it until the
model's replies are the ones you actually want shown — model output isn't scripted, so a few takes
are normal.

## Before using the result anywhere

Watch the full GIF back once. Check in particular that:
- No real file paths, hostnames, or API keys appear (use the throwaway workspace above, not a real
  project).
- The model's replies in that take are accurate and not something you'd be embarrassed to have
  committed to the README.

This script only produces a local file; it doesn't publish anything on its own. Get a second look
before it goes into the README or anywhere else public.
