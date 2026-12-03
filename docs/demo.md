# Recording the demo GIF

`demo.tape` is a script for [VHS](https://github.com/charmbracelet/vhs) (Charm's terminal-recording
tool) that drives `quark tui` through a short, realistic session: ask a question about the repo,
run a shell command, branch the session. It's meant to produce the GIF used in the README/listing
pages, recorded against a real provider rather than staged screenshots.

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
