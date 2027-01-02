# Changelog

All notable changes to this project are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

### Added

- Settings › Providers: each provider has an Edit button next to the bin (a tap on a connected
  one in Add provider opens it too), to change its name, address or key in place. The models
  and roles that use it keep running on it, with the new details.

## [0.18.0] - 2027-01-02

### Added
- Flows of agents: in Settings › Models (quark web, desktop app) you can make your own chains of
  agents, each step with its own name, model, job and whether it may change files, starting from
  a template (plan, do and review; do and review; research and summarise). With a flow chosen,
  every message goes through its steps, one after another, each in its own copy of the project;
  the last step answers. Saved in `~/.quark/config.json` (`flows`, `active_flow`).

### Fixed

- A local server added in Settings › Providers lost the name given to it (it was saved as «custom»).
- Settings › Providers: Quark started as `--provider openai --base-url http://localhost:11434/v1`
  is the same provider as Ollama at that address. Adding Ollama again no longer makes a second
  one (a copy made before is shown as one), and a model of it chosen for the worker, the expert
  or a flow step no longer fails with "Missing API key for provider 'openai'".
- Choosing a model that can't start leaves the settings as they were, instead of half saved.
- Settings › Providers: every provider can be removed, the main one too. One in use asks first
  which model of another provider takes its place (main, worker, expert, flow steps move there);
  the only one left says to add another first.
- The model chooser shows the model in use at the top, keeps the search box clear of the rows
  scrolling under it, and marks a saved model the server doesn't list.
- Deleting the flow in use goes back to how Quark worked before it (one model, or worker +
  expert) and says so; removing a provider in use can be cancelled; the chat's model picker
  also puts the model in use first.
- quark web in Spanish or Catalan: "Model changed…" and its notes (context window, images), the
  duo summary, and a flow's own notes (a step failed, stopped, no files changed) were in English.
  A flow's reply no longer repeats the message as "Flow \"name\": …".
- A flow step given a model of the main provider keeps it when the main model changes later.
- Settings pages with long titles on a phone: the back button gives way (its word is cut, or only
  the arrow is left) instead of running into the title; provider icons are bigger.

### Changed
- Settings › Models and › Providers show each provider's own logo, bundled with Quark, and a server icon for a local server. Sources, licenses and brand terms: `THIRD-PARTY-NOTICES.md`.
- Add provider: the providers you use are shown big on top (tap one to test it or give it a new key), then every provider as a big logo to add one more, without the key notes. The back button shows only its arrow when its word doesn't fit whole.
- Settings › Models redone: choose how Quark works (one model, worker + expert, or a flow) and
  pick each role's model from the real lists of all your providers, with a search box. Settings ›
  Providers lists the providers in use with their state, and adds or removes them. "Model
  profiles" is gone as a separate page.
- **Behaviour change:** models chosen in Settings, or in the chat's model picker, are saved, and
  they now win over the `--provider`/`--model`/`--base-url` that `quark web` or `quark serve` was
  started with. Until now the start options won and Settings only said so. If you start Quark
  with those options (a service, a script) and want them to apply, change the model in Settings
  to match, or don't save one there. Settings › Models shows the model that actually runs.

## [0.17.10] - 2027-01-02

### Changed
- `quark web` with a duo profile: tapping a model on the first screen's card opens the model
  picker at that model, under Worker or Expert. The two are separate blocks, each with its own
  title and icon (a robot for the worker, a brain for the expert), and the models in use are
  marked the same way in both.

## [0.17.9] - 2027-01-01

### Changed
- `quark web` on a phone: the first screen drops the greeting and shows the Quark mark inside the
  project card.
- `quark web` on a phone: behind a pop-up (model and provider pickers, commands, a task's detail,
  the drawer) the page is blurred and dimmed, in light and dark; in dark the pop-up is a shade
  lighter with a thin border, so it stands out.

### Fixed
- Scheduled tasks and webhooks on Windows: a run could go missing from the runs log when the log
  was being read (by `quark schedule` or quark web) just as Quark saved it. Saving now waits a
  moment and tries again.
- `quark web` with a duo profile: the model on the first screen's card and the one ticked in the
  model picker are the same again.
- `quark web`: a page (often the Android app when opening) no longer stays on "Starting Quark…"
  when its event stream connects after the core said it was ready.
- `quark web`: a message sent while following a conversation from another screen is no longer
  lost when the browser runs out of connections (it allows 6 per computer, shared by every page):
  the page pauses its own stream meanwhile, and if no answer starts in 30 s it says so and puts
  the text back in the box. `GET /api/cores` also says how many event streams each core has open.

## [0.17.8] - 2027-01-01

### Added
- `quark web` (computer, phone and the Android app): the files under an answer now have an Open
  button next to Download. In a browser it opens in a new tab (a PDF, a picture, a sound or a
  video as itself; any text, HTML and SVG included, as plain text, never as a page of the site);
  in the Android app, in the phone's own app for that kind of file. Same limits as Download.
- The list under an answer now has every file the task added or changed, however it did it: a
  PDF made by a command, a file written by a helper agent, not only those written with
  `write_file` and `edit_file` (from the file checkpoints, so not with `--no-checkpoints`). It
  stays after reloading the page.

### Changed
- `quark web` on a phone (and the Android app) has a new look: a first screen with the computer
  and the project, a New conversation button, ready-made first messages and the recent
  conversations, in Material 3 colours, with tabs for the chat, the conversations and Settings.
  The menu button is bigger (48 px) and every tap target is finger-sized. A reload, or Android
  remaking the app's screen, comes back to the open conversation; opening it afresh later starts
  on the first screen. Names and suggestions wrap instead of being cut.

### Fixed
- `quark web`: a conversation no longer vanishes when you switch devices. A page that lost its core
  (a phone asleep, quark web restarted) or starts again (a reload, Android remaking the app's
  screen) now starts right on the conversation it showed, in the folder it had chosen, instead of
  briefly on another one that a second device could take it to. Every page, not only the Android
  app, comes back to the conversation it showed last, and the list of conversations is looked at
  again when the page comes back on screen and every 15 s, so one started on another device shows
  up. A tap in the list while another conversation is opening is no longer dropped, and a page
  closed without saying so (a phone's browser closed by the system) stops counting after a while,
  so its conversation no longer says "also open on another screen". Android app: a notice, the
  widget or a shortcut for another paired computer switches to it and says so.
- The Thinking box keeps its latest line in view while the model thinks (it stayed on its first
  lines, out of sight on a phone), until you scroll it up to read.

## [0.17.7] - 2026-12-30

### Added
- `quark web` (computer, phone and the Android app): under an answer, the files Quark wrote or
  edited in that task, each with a Download button, as a chat app offers its files. Only files
  inside the conversation's own folder can be downloaded (nothing through `..`, a link that leads
  out, or `.git`), always as an attachment and never shown as a page of the site. The Android app
  saves them in Downloads (needs the 0.17.7 app; an older one says to update). Not in the desktop
  app, whose files are already on that computer.

## [0.17.6] - 2026-12-30

### Fixed
- The model is told the full path of the folder it works in and the system it runs on (under WSL,
  also how Windows opens it), and to give that path when it says where a file is. Seen in `quark
  web`: after writing a file it told the user `C:\ia\...`, a folder recalled from another project.
- Momentum ran no check when the shell was only locked by `--progressive-tools`: the goal ended
  with "check not run (no shell)". Quark now unlocks the shell for the check, as a call from the
  model would; with the shell off it still says the check didn't run.
- Files Quark creates get the usual permissions (`-rw-r--r--` with the common umask) instead of
  being readable only by their owner.
- `write_file` and `edit_file` refuse content holding the model's own tool-call markup (`</think>`
  followed by `<tool_call>`, `<arg_key>`, DeepSeek's and Kimi's tags), which means its output broke
  down mid-file: a GLM model once wrote 41 KB of that into a document. Repeating the exact call
  writes it, for files where that text belongs.
- `search_files` searches a single file when its path is one, instead of "is not a directory".

## [0.17.5] - 2026-12-30

### Changed
- Momentum's step limit now counts model requests in a row with no file changed, so a run that is
  still changing files goes on (its minutes, cost and ten times the step limit still end it); a
  turn nobody watches keeps its cap on all requests. After the first "8 steps without changing a
  file" reminder, a firmer one comes every 24 more steps; with a duo the expert takes over instead.
  Seen on a phone with a local model: a run was cut at "the step limit (120)" after 10 minutes,
  with the context full and its last steps nearly identical debug scripts.

### Fixed
- One turn that outgrows the context by itself: long arguments of old tool calls (whole files,
  scripts) are shortened, then the turn's earlier steps are summarized into its request (the request
  is kept word for word, and /undo and /rewind still restore the whole turn). Before, only tool
  results were trimmed and a local server could drop the start of the conversation, request too.
- Quark's own "Stopped…" lines and every stop reason in Momentum's last line are in Spanish and
  Catalan (terminal, TUI, web, desktop); `quark chat` no longer prints the last line twice.
- Hiding secrets in a tool result with a long run of letters (minified code, base64) took time
  growing with the square of its length (20,000 characters: 10 s per result); it is now quick.

## [0.17.4] - 2026-12-30

### Fixed
- Quark for Android: every Copy button (a message, a reply, a code block, the update command) did
  nothing, with no error, because the app's web view refuses the page the clipboard; a long press
  on the message box then offered no Paste. Copying now falls back to the app's own clipboard, and
  a button says so when copying fails. Needs the 0.17.4 app.

## [0.17.3] - 2026-12-30

### Fixed
- Settings in `quark web` and the desktop app: Ollama showed twice in the provider list (OpenAI
  pointed at Ollama took its name) and there was no way to pick another server on your computer or
  network. Each provider now keeps its own name, and "Local server" comes right after Ollama: any
  OpenAI-compatible server (LM Studio, llama.cpp, vLLM…) at the address you give, with a button
  that tests the connection and lists its models (and finds a Windows server from WSL). Saving no
  longer drops the address of a provider that had one, such as OpenAI pointed at Ollama.
- The chat stopped following the answer while it was written: a finger resting on the text left it
  "touched" for good, and the smallest jump then stopped following. Now only recent finger or wheel
  movement counts, the very bottom always follows, and sending a message follows its answer even
  if you had scrolled up.
- A long name or path in the model's reasoning added a sideways scrollbar (and a white corner in dark
  mode); it now wraps. The reasons for the expert taking over in a duo (request failed, error
  mid-response, stuck, out of steps, asked for it) are now in Spanish and Catalan too.

## [0.17.2] - 2026-12-29

### Fixed
- A model in the cloud (or a `:cloud` model through Ollama) that sends nothing for 5 minutes is
  dropped and asked once more, instead of waiting up to an hour; models on your computer or network
  keep the long wait, and a `request_timeout` you set yourself wins.
- Momentum: a shell unlocked during the turn (progressive tools, `request_tools`) or restored from
  history asked for every command and ran it with the open network, as in Build; it now gets
  Momentum's permissions (sandboxed without asking, network limited) like one there from the start.
  Same for side agents.
- Momentum's time limit leaves out the time spent waiting for you to answer a permission.
- Settings in `quark web` and the desktop app: Model and Provider open separate pages, and each
  shows only its own choice.
- On a phone, text selected in the conversation no longer keeps its handles over the sidebar,
  Settings or the next conversation: a new screen starts with nothing selected.
- After a compaction, the conversation list (web, terminal, editors) showed "[Earlier conversation
  summary]…" as the title; titles now use what was said after the summary.

## [0.17.1] - 2026-12-29

### Changed
- Momentum starts side agents without asking, within the turn's limits: their commands run sandboxed
  with the same network or are refused and listed, as the turn's own. Not while edits ask. Off with
  `"momentum": {"approve_agents": false}`.
- Background tasks say where Merge puts their work (folder, branch, and whether as a merge commit or as
  uncommitted changes) in Telegram's confirmation and in `quark web`, which now asks before merging too.
  A task that changed no files offers no Merge. Telegram's task buttons are short enough to read, its
  notices give Momentum's closing line in the chat's language, and a task waiting for a permission says
  what it asks.

### Fixed
- Settings in `quark web` and the desktop app: "main" (the provider Quark starts with) can now be
  edited like the other profiles. A new context size applies at once; another change reopens the
  conversation on screen with the new settings, losing nothing. A setting fixed for this run by a
  command-line flag or an environment variable is saved and the page says it counts only once Quark
  starts without it. With main as the only profile, the page says what other profiles are for.
- On a phone, scrolling up works while an approval waits (the chat no longer pulls back down after
  a few pixels), and Settings opens while Quark answers: a note says Quark is still working, with a
  button back to the chat, and Save waits until the reply ends.

## [0.17.0] - 2026-12-28

### Security
- Every sandboxed command now also has browser profiles, keyrings, shell history and anything in
  the home folder named like keys (`~/.android-keys`, `*.jks`) hidden.
- With the network limited by domain (`--shell-allow-domain`), npm's own no-proxy list no longer
  lets it skip the filter.

### Added
- Background tasks (`quark task start|list|show|stop|resume|merge|discard`, `/task`, `/tasks`):
  Momentum works on its own git worktree and branch `quark/<name>` while you go on with yours,
  two at a time by default, and commits its result there; `merge` brings it into your branch
  (nothing changes on a conflict), `discard` deletes it, and Quark prints the push command for a
  pull request instead of pushing. In `quark web` and on the phone, a button next to the box
  (Momentum mode) sends the message as such a task; `quark web` runs it, so its permissions are
  asked on the page and the phone, and the sidebar lists the tasks with Merge and Discard.
  Telegram has `/task` and `/tasks`, with buttons to merge, discard (both confirmed with a second
  button) or get the diff, and says when a task ends or waits for a permission. With commands off, a
  task says so when it starts and how to turn them on. Names keep the base letter of accents
  ("Añade" → `anade`), and new caches such as `__pycache__` aren't copied as uncommitted changes.

### Changed
- When the model thinks through a whole reply up to the output limit, the notice now suggests only
  a larger `--max-tokens`. Measured with glm-5.3-flash, a lower `--effort` stopped those cut-offs but
  solved no more and took more steps, and `--effort medium` changed nothing at all.
- Package managers in the sandbox get a cache of the workspace's own
  (`~/.cache/quark-sandbox/<id>`), so `npm install` works there without opening the home folder.
- Benchmark: bench/README.md adds the follow-up with a 64,000-token output cap. pi solved 5 of 5
  query-engine runs with it, against 1 of 10 with the 32,000-token cap all agents had, so the
  main table no longer reads as a measure of pi.
- Momentum (experimental) works like GitHub Copilot's Autopilot by default: the model works as in
  Build mode and says when it's done (`goal` with `done`); Quark runs the check and the model's
  summary ends the turn. A stop without that (often "shall I go on?") gets one push to decide and
  continue, an empty reply never ends the turn, and "done" with no file changed is questioned
  once. Proof per requirement is now optional (`--momentum-proof`, or
  `"momentum": {"proof": true}`). In Momentum, a command that can run in the sandbox (writing only
  inside the workspace) runs without asking, even with `--shell-sandbox` off, and one that would
  reach outside it is refused without asking and named in the answer's last line; off with
  `"momentum": {"approve_sandboxed": false}`. Those commands reach only package registries and
  code hosts by default (`"momentum": {"network": "@dev"}`; `"on"` for any host), get no tokens
  from the environment, and on Windows need `quark sandbox setup`. Build and Plan don't change.

### Fixed
- `quark web`: Shift+Tab in the message box (switch mode) did nothing, with an error in the page.
- The Docker image (`docker compose -f deploy/compose.yaml up -d --build`, also the update
  command quark web shows on a server) failed to build from the source in 0.16.0 with
  "Forced include not found: /src/desktop/src/i18n/server.json": `.dockerignore` left out the
  core's Spanish and Catalan texts that the wheel takes from `desktop/`. A test now checks that
  everything the wheel takes reaches the Docker build. Building from PyPI
  (`QUARK_VERSION=0.16.0`) was not affected.

## [0.16.0] - 2026-12-27

### Added
- `quark sandbox setup` and `quark sandbox status` check that the firewall rule really cuts the
  sandbox's network. On a managed PC, group policy can tell Windows Firewall to ignore rules
  made on the PC; then `--shell-network off` and `--shell-allow-domain` stay refused instead of
  running with the network open.
- The terminal speaks Spanish and Catalan as well as English: `quark chat`, the full-screen
  TUI, `quark init`, `quark update` and the other commands follow the computer's language
  (`LANG`), or, where the system only says `C.UTF-8` (WSL, many servers), the one `quark web`
  was last used in. `"language"` in `~/.quark/config.json` or `QUARK_LANG` fixes it. Output for
  programs (`quark chat --json`, ACP, the web API) stays in English.

### Changed
- The TUI header and the `quark chat` greeting name the model as people say it
  (`GLM 5.3 Flash · cloud (Ollama)`) instead of `ollama/glm-5.3-flash:cloud`; the `/model`
  picker shows both.
- `[y/N]` questions in the terminal also take `s`/`sí`.
- quark web and the desktop app have a calmer design ("Calma"). The conversation drops the
  "Quark" line over every answer, and steps that only look (reading, listing, searching, a
  command that changes nothing) fold into one grey line that opens them; edits, errors, running
  steps and approvals stay as cards, and an approval is one card with the question, the risk,
  the command and two equal buttons. The sidebar puts search first and groups conversations by
  day. On the phone the composer is one card with attach, mode, model, voice and send in one
  line, and Settings is one flat page. One type scale everywhere (7 sizes, 3 weights, 3 greys),
  model and provider names as people say them ("Claude Sonnet 5.5", "Ollama", "This computer"
  for a server on the computer), embedding models left out of the model picker, the reasoning
  effort chosen in the model picker, and errors from the file tools in Spanish and Catalan.
- A first run shows the welcome again instead of landing on Settings.
- The VS Code extension is version 0.15.0, like Quark, with a link to report issues; its
  package leaves `.gitignore` out.

### Fixed
- Android app: a computer paired through a relay is now called by its own name, such as
  "PTMOYAR (relay)", instead of the relay's server. Computers paired that way before take their
  own name the next time the app opens them, unless you renamed them. With an older `quark web`
  that doesn't say its name, the relay's name stays.
- With the relay on, the pairing QR (`quark web --pair` and "Open on your phone") carried the
  Tailscale address whenever one was set, so a phone with Tailscale off couldn't pair ("Unable to
  resolve host"). The QR now carries the relay's link; the page offers the Tailscale one as a
  second choice, and `--pair` says which link is which. Without `segno`, `--pair` says what to
  install to see the QR, and the `relay` extra now brings it.
- Windows sandbox with its own accounts (`quark sandbox setup`), found by running it end to end
  through `quark chat` on GitHub's Windows machines, from the packaged `quark.exe` and as a user
  who isn't an administrator:
  - Git failed (`git init`, `commit`, `ls-remote`) and PowerShell refused to start in a project
    inside your home folder: the accounts may now see the folders above the project (that they
    exist, not what's in them).
  - From `quark.exe`, commands could fail with "Access is denied" on its unpacked copy in your
    temp folder; each copy now unpacks its own.
  - npm and pip couldn't write their caches; they now go to the account's `AppData\LocalLow`.
  - `cargo` looked for Rust's toolchain in the account's own (empty) home folder. The accounts
    may now read your `~/.cargo`, except its credentials (`credentials.toml`, also one made by a
    later `cargo login`), which stay closed to them.
- Git over HTTPS inside either Windows sandbox: Windows' own TLS doesn't work there, so Git uses
  OpenSSL inside it.
- Turns Quark writes in your place to steer the model (the request to act after a reply spent
  on reasoning, Momentum's reminders, a Stop hook's reason) showed as your own messages when a
  conversation was opened again in quark web, the TUI or an export, and could name the
  conversation ("Your last reply used the whole output budget…" when the first message was only
  a greeting). They are now left out, along with the "[truncated…]" mark of the reply before
  them, also in conversations saved by earlier versions; "edit this message", /undo, editors
  (ACP) and Telegram count only what you wrote. What you, a webhook or a scheduled task send is
  always shown, even when it starts the same way ("[Momentum] …").
- In Spanish and Catalan, the line Momentum adds under its answer ("— Momentum: 2/3 requirements
  proven · 4 steps, 1m 05s · stopped: …") stayed in English in `quark chat` and the TUI; it now
  reads as on the web page, and so do the step, time and cost limits it can stop at.
- The TUI's permission dialog put its buttons in one row and the last ones fell off the
  dialog; they now go three to a row.
- When the model spends a whole reply thinking and runs out of output tokens before acting,
  Quark says so once per conversation and suggests `--effort low` or `medium` (when no effort is
  set and the provider takes one) or a larger `--max-tokens`. Quark already asked the model to
  act and carried on; but each such reply costs a full output budget and minutes of waiting. In
  the benchmark with glm-5.3-flash on Ollama, every hard Quark run had one.
- Momentum points out a proof that doesn't seem to touch its requirement. When a requirement
  names things as code (`SUM`, `IS NULL`, `QueryError`, `--verbose`) and the cited test (its
  body, decorators and data) or command mentions none of them, the proof is still accepted, but
  the model is shown the requirement's words and asked whether that is really its test, and to
  write one if not. A requirement in plain prose, or naming only one thing, isn't compared;
  paths and what a requirement says to leave out (`Without GROUP BY`) aren't terms. Replayed on
  the 20 real runs of the last measurement it pointed out 25 of 443 proofs, 23 of them really
  for another requirement (mostly the request's own rule 6 and 7 cited as requirements 6 and 7).
- Momentum labels the requirements R1, R2… instead of 1, 2…, so the model can't cite the
  request's own rule 6 as requirement 6, the most common mismatch in those runs. A bare number
  from the model still counts. On the benchmark, every run proved every
  requirement while a broad test stood in for a narrow rule; this catches that case, not a rule
  the model never thought to test.

## [0.15.0] - 2026-12-25

### Security
- The check Momentum runs itself (now also the project's own test command when the model sets
  none) goes through your hooks and plugins' tool checks like any other command, so one that
  blocks or rewrites commands sees it too.
- A scheduled task or webhook in Momentum mode keeps the 40-step limit of turns nobody watches.

### Added
- Benchmark: Codex CLI and Claude Code join Quark, pi and OpenCode in `bench/`, all on the same
  model. `bench/record_proxy.py` now understands the three APIs the agents use (OpenAI chat
  completions and responses, Anthropic messages), gives every request the same output limit
  (`--max-output`) and counts requests and tokens the same way for every agent
  (`run.py --proxy-log`). `bench/make_home.py` writes every agent's endpoint settings; `--resume`
  continues an interrupted run. Three harder tasks: `tracker-priority` (a feature through every
  layer of a CLI app), `query-engine` (a SQL-like engine to a written spec, 66 hidden tests) and
  `recon-bugs` (five causes behind four symptoms).
- Benchmark results with glm-5.3-flash for Claude Code, Codex, OpenCode, pi and Quark (174 runs),
  with every run's diff, in `bench/published/`, and `bench/regrade.py` to grade saved runs again
  with the current hidden tests.

### Changed
- Momentum no longer takes the model's word that the work is done. Quark splits the
  request into numbered requirements, one per sentence or list item (plus the rules of a short
  spec file the request names), instead of asking the model for its own criteria, which lumped
  several rules together and were ticked while one was still wrong. When the model stops after
  changing files, each requirement needs proof Quark can verify: a test that exists in the
  project, a command that passed after the last change, or `n/a: why`. One test or command can
  prove at most 3. Then the check runs: the model's, or the project's own test command if it set
  none. The model works as in Build mode until then, with no criteria to write first. Steps
  without a change now get one reminder and never end the turn (a run still debugging was cut
  off); a loop still does. The last line says `N/M requirements proven`. Quark checks that a
  proof exists and passes, not that it tests the right thing: with glm-5.3-flash on the
  benchmark's two hardest tasks (10 runs each) Momentum solved 16 of 20, against 14 before and
  18 for Build in an earlier batch; too few runs to call it better, and not above Build.
- A shell command or an MCP call no longer makes the model read every file again before its
  next edit. Quark now forgets only the files the command actually changed (or removed); a test
  run or a `grep` leaves what the model has read intact. Edits still check the file's bytes, so a
  change made later by something the command left running is caught as before. On the
  benchmark's query-engine task (glm-5.3-flash, 10 runs) requests per run fell from 59 to 38 on
  average, with no change in tasks solved.
- Momentum asks the model for one criterion per requirement the request states (up to 12)
  instead of 2-6. With a request listing eight rules, merged criteria were ticked while one of
  the rules inside them was still wrong.

### Fixed
- Benchmark: the runner no longer passes other agents' and providers' environment variables to
  the agents, so a run started from inside an agent's session doesn't inherit its settings.

## [0.14.1] - 2026-12-25

### Fixed
- Android app: a new conversation opens again after leaving the app and coming back (it went
  back to the previous one), and Back on a remade screen leaves the app instead of reloading.
- A commit that git couldn't sign inside the `run_shell` sandbox (the signing key in `~/.ssh` or
  `~/.gnupg` is hidden there) now says so, and tells the model to leave the commit to you
  rather than turn signing off.

### Fixed
- Momentum: criteria that a model sends as objects (`{"id": 1, "c": "..."}`) are kept as their
  words instead of Python's text of the object, which was repeated in every request and shown to
  the user.

## [0.14.0] - 2026-12-25

### Security
- `--plugins-mode auto` no longer loads a project's own plugins (`.agents/plugins/`) until you
  trust them with `quark plugin trust`, so opening a cloned repository in quark web, the bot or
  the terminal can't run its code without asking. Trust covers the files as they are; any change
  needs trusting again. Your own plugins (`~/.quark/plugins/`) load as before. `quark plugin
  list` shows what would load and `quark plugin untrust` withdraws it; quark web and the desktop
  app say when a project's plugins were left out.
- Git's own files are out of reach of the model. Since git runs programs that a repository's
  settings and hooks name, and does so outside Quark's sandbox, a model misled by text it read
  could arrange for a command to run unsandboxed at your next `git status`. The file tools now
  refuse any path inside `.git` (in every spelling Windows and macOS treat as the same), and the
  command sandbox on Linux, macOS and Windows now also keeps `.git` in place and protects the
  settings of submodules and linked worktrees; anything a command leaves that would make git
  read its settings from elsewhere is removed, and a repository a command creates keeps only
  plain settings. Affects 0.13.0 and earlier; update.
- Tools that run commands for a plugin (such as `run_tests`) follow your `run_shell` permission
  rules for the whole command.
- A permission rule saved for a plain command no longer covers that command running or deleting
  through its options: `find *` doesn't allow `find -exec …` or `find -delete`, and `git *`
  doesn't allow `git -c …`, unless the rule names that option itself.
- Plugins load only from their source files, never from compiled files beside them, and the
  plugin index must be fetched over HTTPS (plain HTTP only on this computer).
- The approval card no longer calls a command harmless when any of its lines changes files
  (including commands hidden in `env`, `find -exec` or `$(...)`).

### Added
- `scripts/footprint.py`: start time, CPU, memory and modules loaded for `quark --version`,
  `--help`, a whole `quark chat` turn (against a local fake model), the terminal UI's first paint
  and `quark serve`, plus the package's size. `--check` compares them with
  `scripts/footprint-budget.json`, and a new CI job runs it, so a version that gets slower or
  heavier fails instead of drifting.
- **`quark sandbox setup` on Windows**: an optional, one-time setup with administrator rights that
  creates two hidden local accounts and a firewall rule. `run_shell` commands then run as one of
  them, so they can't read your home folder (`.ssh`, browser profiles, documents) and
  `--shell-network off` and `--shell-allow-domain` work on Windows too. Without it, the sandbox
  that needs no administrator rights stays the default. `quark sandbox remove` undoes it.
- Sharing a conversation, better: the page (and the Markdown) speaks the language you use Quark
  in, English, Spanish or Catalan (`--lang` to choose). "Share without tools" in each
  conversation's menu, `/share only` (`solo`, `només`) or `--no-tools` leave out the commands and
  files Quark used, for when only the dialogue matters. In a phone's browser that can share files,
  Share opens the phone's share sheet instead of downloading; in the desktop app it asks where to
  save the file.
- **Use your ChatGPT plan instead of an API key.** `quark login chatgpt` signs in with ChatGPT in
  the browser and `--provider chatgpt` (or "your ChatGPT plan" in `quark init`) sends requests that
  count toward that plan's limits, the way OpenAI documents it for open-source apps that run on your
  own computer. The status line says "Using ChatGPT plan", a reached limit stops with a link to
  ChatGPT's usage settings, and `quark logout chatgpt` revokes the access. Tokens are kept in
  `~/.quark/chatgpt-auth.json` (owner-only) and renew on their own. Guide: docs/chatgpt-plan.md.
- `quark plugin init <name> --panel` starts a plugin with a panel of its own, and the docs site
  has a guide to the panel API (Reference → Plugin panels).
- Plugin panels in the terminal: a panel can give a `text` function (Markdown), and `/panel` in
  `quark tui` lists the panels and shows one beside the conversation (`/panel off` hides it).
- The TODO board example updates as soon as Quark changes a file, with `Panel.push()`, and shows
  in the terminal too (`/panel todos`).
- **Plugins made with Quark, installable by name.** `plugins/` holds five, listed in
  `plugins/index.json` with the sha256 each file must have: `quark plugin install test-runner`
  (several names at once work too), `quark plugin search [words]` to see them, `quark plugin update`
  to bring installed ones up to date. Another index can be used with `--index` or
  `QUARK_PLUGIN_INDEX`. The five:
  - `test-runner`: a `run_tests` tool that finds the test command (pytest, npm/pnpm/yarn/bun, cargo,
    go, Gradle, Maven, make) and returns only the failures, with their error and place; a Tests panel
    with "Ask Quark to fix". It runs like `run_shell`: same approval, mode and sandbox.
  - `git-changes`: a Changes panel (changed files, their diffs, "Review these changes", "Write a
    commit message") and a read-only `git_changes` tool that needs no approval.
  - `secret-guard`: blocks writing keys, tokens or passwords into files git tracks, `git add` of
    files like .env or id_rsa, and commits whose staged lines hold a secret, and says why.
  - `notify-done`: a notification on the computer (Linux, macOS, Windows, WSL), the phone (ntfy) or a
    webhook when a long answer ends, and a `notify_me` tool.
  - `sqlite-browser`: a read-only `query_sqlite` tool and a Database panel for the project's SQLite files.
- A plugin tool that runs commands sets `runs_commands = True`: Quark then offers it only when
  `run_shell` is on and gives it `run_shell`'s approval and sandbox settings.

### Changed
- **Quicker, lighter start.** Heavy packages now load when first used instead of at start:
  `httpx` waits for the first request, the web server for `quark web`, asyncio for the relay,
  `urllib.request` for the few places that use it, and the update check no longer imports
  `importlib.metadata`. `quark --version`/`--help` start about 30% faster with 6 MB less memory,
  each `quark web` conversation (`quark serve`) about 20% faster with 5 MB less, and the terminal
  UI paints before loading `httpx` (Linux, Python 3.13). Looking for language servers on the PATH
  no longer resolves every PATH folder, which is slow on WSL.

### Fixed
- `quark web` on iPhone and iPad (Safari, and the app added to the Home Screen):
  - An **Install** button explains how to add it to the Home Screen (Safari has no install prompt),
    and that notices only work there.
  - Notices: permission asked straight from the tap (Safari refuses otherwise); a push that arrives
    while Quark is on screen still shows (silently, closed at once), since Safari ends the
    subscription after pushes that show nothing; a subscription iOS drops is made again when Quark
    opens. Apple's push service accepts Quark's VAPID signature (checked against it).
  - Talking: sound is unlocked by the tap that starts it, so Quark's spoken replies and the
    level meter work on iPhone, where audio started later is blocked.
  - Coming back after a while in the background reopens the live stream from the last event, and
    a page restored from the back/forward cache reloads instead of showing a stopped conversation.
  - The installed app, which has cookies of its own, can be signed in by pasting a pairing link
    on the signed-out page.
- A Build turn no longer stops at 32 model requests. Real tasks (a parser to a spec, a fix across
  several files) need more, and the benchmark showed Quark stopping half done where other agents
  went on to finish. The limit is now 120, a guard against a runaway loop, and `--max-steps N`
  changes it.
- Turns that nobody watches get 40 model requests, not 120: scheduled tasks, webhooks and the
  GitHub Action (new `max-steps` input), since no one can stop a model looping on a paid API
  there. A side agent's `maxTurns` from an agent file can't go above a Build turn's limit either.
- Files changed with a shell command (sed, a script, `git apply`) now count as progress. Momentum
  stopped a model as "no progress" while it was fixing files step after step from the shell, and
  in any mode, rerunning the tests after such a change counted as a loop.

## [0.13.0] - 2026-12-24

### Added
- Language servers without the setup: when the project uses Python, TypeScript/JavaScript, Rust or Go and
  no server for it is installed, Quark says so on the first edit and offers to install one
  (`install_language_server`), asking first on the permission card with the exact command (`pipx`/`uv`/
  `npm`/`rustup`/`go`). It installs for your user from a temporary folder, never anything from the
  project, and works without restarting. `quark lsp` shows what the project needs; `quark lsp install`
  installs it from the terminal.
- **Quark on a server, for the phone with the computer off.** `deploy/` runs `quark web` on a
  VPS or a Raspberry Pi: with Docker (`deploy/compose.yaml`) or as a systemd service
  (`deploy/systemd/install.sh`). Safe defaults: it listens on the server's 127.0.0.1 only, runs
  as its own user with no privileges (read-only system in Docker), `run_shell` starts in `ask`
  mode and keeps its bubblewrap sandbox inside the container. Optional profiles add your own relay
  with Caddy for HTTPS. `quark web --pair` draws the QR in the terminal (new extra
  `quark-ai[server]`), and the update button says how to update the server instead of replacing
  files there (`QUARK_UPDATE_COMMAND`). Guide: docs/server.md.
- `bench/record_proxy.py` records every request an agent sends and the cache hits the server
  reports, and shows what changed from one request to the next.

### Changed
- Quark for Android: on a phone with Android's Advanced Protection on (or a device rule against
  installing apps), the update says why it can't install itself and offers the command to update
  from a computer with wireless debugging, instead of sending you to a setting that can't be
  turned on.
- Quark for Android: the first update explains in a dialog what Android needs ("Allow from this
  source") and opens that setting, instead of a toast cut to two lines over the message box. The
  test build ("Quark debug") no longer offers releases it could never install over itself.

### Fixed
- On a phone, the message box's buttons (attach, microphone, send) sit level with the text again
  when the phone's font size setting makes the text bigger (the Android app scales it).
- Language-server errors after an edit: a server still reporting work in progress is waited for,
  so a slow machine no longer gets its early, empty answer ("no errors").
- A sandboxed command that used `/tmp` (Linux) now hears that it has an empty `/tmp` of its own,
  thrown away when it ends, and that `write_paths` opens a folder under the real one. Before,
  writing to `/tmp/x/file` failed with "Directory nonexistent" and `/tmp/file` was lost unsaid.
- `/share` hides your user and computer names where a shell prompt shows them (`you@pc:~$`),
  as `user@host`. Each name alone is left as it is, since it can be an ordinary word.
- Momentum mode reuses the server's prompt cache like Build mode. The goal note went at the end
  of each request and was dropped from the next one, so Ollama re-read everything after the first
  note (55% of the input cached against 89% in Build, measured with glm-5.3-flash). The goal now
  stays in the conversation as a note, added only when the model can't already see the current
  one (an earlier turn's goal, Quark's own check, compaction), so requests only grow at the end.

## [0.12.0] - 2026-12-23

### Added
- **Opening one path outside the project for one sandboxed command.** `run_shell` takes
  `write_paths` when the sandbox is on: the user approves each path on a card of its own
  (terminal, web, phone, Telegram, editors), even with `--shell-mode auto`, and "always" there
  covers that path only. The real path is shown (links and `..` resolved) and checked again
  right before the run; on Linux the approved folder's open descriptor is what bubblewrap
  mounts, on Windows it's held open and labelled only for that command. Credentials, Quark's
  own folder, shell startup files and other places that run code later, the code Quark runs
  from and system folders are never offered. `--shell-allow-path` (also
  `QUARK_SHELL_ALLOW_PATHS`, `shell_allow_paths`) opens a path for every command. A command
  that fails on a write outside the project now says so and mentions `write_paths`.
- The Android app in two builds: the one on GitHub Releases, as before, and one for F-Droid with no
  Google library and no self-update (notices through a UnifiedPush app such as ntfy; F-Droid
  updates it). Store texts in English and Spanish (`android/fastlane/`), and the F-Droid metadata
  in `packaging/fdroid/`, checked with F-Droid's own build and lint tools.
- `scripts/update_packaging.py` points the Homebrew formula and cask and the winget manifests at a
  published release, from the hashes PyPI and GitHub report. A new Packaging workflow installs
  them for real (formula on macOS and Linux, cask on macOS, both winget packages on Windows).
- Release builds of `quark-windows-x64.exe` can be signed through SignPath: off until the
  repository has `SIGNPATH_ORGANIZATION_ID` and `SIGNPATH_API_TOKEN` (`packaging/README.md`).

### Changed
- Packaging for 0.11.1: winget manifests on schema 1.28.0; the Homebrew formula takes `certifi`
  from Homebrew and current dependency versions; the cask follows current `brew style`. Users of
  the tap run `brew trust rmoya81/quark` once (Homebrew 7).
- **`--shell-sandbox` on Windows**, with no administrator rights and nothing to install:
  `run_shell` commands run at low integrity with a restricted token, so they can write only in the
  workspace and a temp folder of their own (not the home folder, other projects, the registry).
  `.git/hooks` and `.git/config` can't be changed and `.git` can't be renamed or deleted; other
  projects where the sandbox was used are out of reach of each other. Each command also gets a
  desktop of its own and a job object that ends everything it started. Git Bash, PowerShell,
  `git`, `pip` and `pytest` work inside. The network can't be cut or filtered on Windows without
  administrator rights, so `--shell-network off` and `--shell-allow-domain` keep refusing
  commands there, now with an error that says why.
- Plugin panels: a plugin can show a page of its own beside the conversation in quark web
  (computer and phone) and the desktop app (`Plugin.panels()`, `quark.plugins.Panel`). The page
  runs in a sandboxed frame with its own origin and no network: it can't read the app, its cookie
  or keys, reach Quark's API or any server, or approve or send anything. It can call its own
  panel's Python actions and, right after the user clicks in it, offer text for the message box.
  Example: `examples/plugins/todo_board.py`, a board of the project's TODO/FIXME notes.
- Share a conversation: `/share` (terminal, `quark web`, Telegram) writes it as one web page that
  opens in any browser, phone included, with nothing to install and nothing fetched from the
  internet (styles and images inside; the page allows no scripts). `/export html` and
  `quark sessions export --format html` do the same. In `quark web` every conversation's menu has
  "Share"; in the Android app it opens the phone's share sheet.
- What leaves your machine is cleaned first: keys and tokens, the values you actually configured
  (Quark's config and .env files, the project's .env, environment variables named like secrets,
  the Telegram and quark web tokens), your private servers' addresses and your home folder's path.
  The page and the Markdown export say how many were hidden. JSON exports keep everything, as
  before, and now say they are not for sharing.
- Spoken conversation in `quark web`: the new 〰 button listens, notices when you stop talking,
  sends what you said, reads the answer aloud and listens again. A short, plain, harmless command
  can be approved out loud (it is read whole; a short "sí" allows, "no" denies); edits, MCP calls
  and long, chained or destructive commands need the screen. Tap to interrupt; "End" or "adiós" stops it.
- Quark's own voice, on your computer: Piper (`pipx inject quark-ai piper-tts`, voice downloaded
  by `quark voice setup`), an OpenAI-compatible `/audio/speech` endpoint, or the browser's voices.
  `quark voice say "…"` tries it.
- Telegram answers a voice note with a voice note as well as text (`"voice_replies"`: `"auto"`,
  `"always"` or `"off"` in `~/.quark/telegram.json`).
- MCP: audio a tool returns reaches models that hear it (`input_audio` on OpenAI-compatible
  servers: models named *audio*/*omni*, Gemini, or `--audio on`). Otherwise it is transcribed with
  the voice-note engine when one is set up, or the model is told it wasn't heard. Images and audio
  the model doesn't get are no longer described to it as "attached".
- `--max-agents N` (`QUARK_MAX_AGENTS`, `max_agents`): up to 64 side agents at the same time,
  instead of a fixed 4. Fewer start when the disk can't hold that many copies of the project.
- Quark records the prompt-cache hits that OpenAI-compatible servers report (OpenAI, Ollama,
  vLLM, DeepSeek) in the session's usage, as `cache_read` (still part of the input count).
- Quark for Android: **Deny** and **Tell it what to do** right on the "needs your OK" notice,
  without opening the app (`POST /api/answer`; Web Push notices carry the ids it needs). A
  home screen widget with what waits for your OK and what is working on each paired computer.
  The phone button of the page switches between paired computers, and the launcher's long press
  lists them too.
- **Phone access without Tailscale**: an optional relay you host yourself (`quark relay serve`)
  that the computer (`quark web --relay wss://...`) and the phone both dial out to, so nothing is
  opened on the computer. The phone and the computer talk TLS 1.3 through it, and the phone checks
  the computer's public key (carried by the pairing QR), so the relay can't read, change or answer
  anything. `quark relay connect` is the tunnel for a laptop's browser; the Android app reads the
  `quark://relay` QR (Android 10 or newer) and keeps a tunnel per computer on 127.0.0.1, so the
  page, notices and the widget work through it. Off by default; Tailscale stays the recommended way. Needs the `relay` extra.
  See docs/relay.md.
- A VS Code extension (`editors/vscode`), a thin client for `quark acp`: chat in the side bar,
  edits through VS Code's open editors (unsaved changes kept) with a diff for each change,
  approvals in the chat, mode and model pickers, earlier conversations, and "Ask About
  Selection". Installed from a `.vsix` built with `npm run package`; not on the Marketplace.

### Fixed
- A reply cut off at the output limit after a line like "Now I'll rewrite the parser." and
  thousands of tokens of reasoning no longer ends the turn with nothing done: it gets the same
  "act now" retry as an empty one. In Momentum mode a cut-off reply never ends the task while
  its criteria are open. Seen in the benchmark with glm-5.3-flash (0/5 criteria met, check
  never run).
- Side agents: nothing is lost on the merge back. Changes to neighbouring lines (two agents
  editing lines 1 and 2) are both applied instead of ending in conflict markers; files ignored by
  `.gitignore` are named and kept instead of dropped silently; a deletion that loses to a change
  in the workspace is reported instead of being called a conflict. Reading what a side agent
  changed no longer holds up the others, so 64 at once take 15 s instead of 34 s.
- The benchmark (`bench/`) now compares Quark, Quark in Momentum mode, pi and OpenCode on eight
  tasks, four of them new and harder (trace a cent-rounding bug from its symptoms, an API
  migration across six modules, an LRU cache with TTL, an expression evaluator with exact error
  positions). Every task has a reference solution that `--self-check` verifies. `--home` gives
  every run a fresh copy of the same home directory. `bench/e2e_fake.py` checks the whole
  harness against a scripted fake model at no cost, and `bench/estimate.py` estimates a full
  run's tokens before any are spent.
- Momentum mode no longer says "no file has been changed" when the model changed files with
  `run_shell` (sed, a script, `git apply`): it compares the workspace with how it was when the
  turn started. Before, such a run got three needless nudges and ended as stopped.
- Momentum mode keeps the server's prompt cache working: the goal now goes as a note after the
  conversation instead of in the system prompt, where every update made the server re-read the
  whole history (measured with the benchmark: 65-80% of each request reused instead of 100%).

## [0.11.1] - 2026-12-23

### Fixed
- Old conversations no longer lose tools to their own history: some models (glm-5.3-flash)
  kept believing old "unknown tool" errors and their own refusals after them ("the shell is
  disabled") even with the tool offered again. What the model reads now marks those failures
  as a fixed Quark problem and, until a tool has worked again, notes which tools are available.
  The saved conversation keeps what really happened.
- Releases attach the Android app again (0.11.0 came out without it): the update manifest reads
  the signing certificate in the format newer Android build tools print. The Android workflow can
  also be run by hand with a tag, to attach the APK to a release that's already out.

## [0.11.0] - 2026-12-23

### Added
- **Momentum mode**, next to Build and Plan: the model writes down checkable criteria and a check
  command with the new `goal` tool, and Quark keeps it working until every criterion is met and
  the check passes (Quark runs the check itself, with the usual approvals, rules and sandbox).
  The goal survives compaction and restarts; loops and steps with no progress get one nudge, then
  end the turn; a refused call is never retried in the same task; limits on steps, minutes and
  dollars (`--momentum-steps/-minutes/-cost`, `"momentum"` in the config). `--momentum`,
  `/momentum`, Tab in the TUI, the mode switch in `quark web` and the desktop app, Telegram and ACP.
- **Quark for Android** (`android/`): a remote control for the `quark web` on your computer. Pair
  it with the QR of Open on your phone; its device key is kept in the Android Keystore. It shows
  the same interface as the browser and adds notices that turn on by themselves with nothing
  else to install (Web Push through the phone's Google Play services, encrypted for the phone;
  a UnifiedPush app such as ntfy as an option, for phones without Google),
  Share → Quark into the composer, an optional fingerprint before allowing a step, several
  paired computers, and updates from GitHub Releases that install only an APK signed with the
  app's own key. Releases attach `quark-android.apk` and its update manifest when the signing
  secrets are set (see `android/README.md`).
- MCP: images a tool returns (screenshots, charts) reach the model when it accepts images,
  instead of `[image omitted]`; text-only models get a note. Also in `--mcp-code-mode`.
- `/equipo` checks the result after the reviewer: changed Python files must compile and the
  project's tests must pass (`team_test_command` in `~/.quark/config.json` to set the command,
  `"off"` to skip). If the reviewer asked for changes or the check failed, the senior gets one
  round of fixes and the closing line says how it ended, broken code included.
- `quark acp`: reads go through the editor when it offers it, so the model sees unsaved changes
  in open buffers and its edits build on them.
- Update notices: once a day, in the background, Quark checks PyPI (or GitHub releases for
  `quark.exe`) for a newer version and says so in `quark chat`, `quark tui` and `quark web`.
  `quark update` installs it the way Quark was installed (pipx, uv, pip, Homebrew, `quark.exe`
  checked against its SHA-256, a clean git checkout on its default branch) and prints the
  command when it can't. In `quark web`, **Update and restart** waits for running tasks,
  updates the Quark on the computer and restarts it; the pages reload by themselves.
  `"update_check": false` or `QUARK_UPDATE_CHECK=0` turns the check off.
- **Permission rules** per project: `quark permissions allow 'run_shell(pytest *)'`,
  `deny 'run_shell(rm *)'`, `files(docs/*)`, `read_file(*.env)`, `mcp(github.*)`. Deny wins, even
  in auto mode; a compound shell command needs every part allowed. **Always in this project** saves
  one from the question (web and desktop card, TUI `p`, Telegram 📁); *Settings › Permission rules* edits them. A project's own
  `.quark/permissions.json` can refuse things, but its allow rules count only once you accept that
  exact file (`quark permissions trust`), so a cloned repository can't give itself permissions.
- Language servers: after every `write_file`/`edit_file`, the errors and warnings of the language
  server you have installed (pyright, typescript-language-server or TypeScript 7's `tsc --lsp`,
  rust-analyzer, gopls, clangd…) are added to the result as `line N, col M: error: …`, and the new
  `find_definition` and `find_references` tools ask the server instead of searching text. `--lsp off`
  turns it off; `"lsp_servers"` in `~/.quark/config.json` adds or changes servers.
- `quark chat --json "..."` runs one turn for a script or CI and prints every step (reply as it
  streams, tool calls and their results, rejected approvals, notices, tokens, cost and time) as one
  JSON object per line. Text piped on stdin is added to the message, `--plan` makes the turn
  read-only, and nothing but JSON ever reaches stdout. See "Scripts and CI" in the docs.
- A GitHub Action (`uses: rmoya81/Quark@vX`) that runs one Quark turn in a workflow and gives the
  reply, cost and exit code as outputs and in the job summary. Read-only by default.
- Hooks in Claude Code's format: commands that run before and after tool calls (`PreToolUse`,
  `PostToolUse`), when you send a message (`UserPromptSubmit`) and when the agent is about to finish
  (`Stop`). They can block a call, change its arguments, skip or force the approval, add context or
  keep the agent going. Yours go in `~/.quark/config.json`; a project's `.quark/hooks.json` only runs
  after `/hooks trust`, and stops running if the file changes. `/hooks` lists them, in the terminal,
  the TUI and the web.
- `--shell-allow-domain` (also `QUARK_SHELL_ALLOW_DOMAINS`, or `shell_allow_domains` in the saved
  config): `run_shell` and Telegram's `/sh` reach only the listed domains and their subdomains,
  through a filtering proxy that Quark runs for each command; other hosts get `403` and the output
  says what was blocked. Presets `@python`, `@node`, `@github`, `@gitlab`, `@rust`, `@go` and `@dev`.
  It runs inside the sandbox (bubblewrap on Linux, Seatbelt on macOS), follows Quark's own
  `HTTPS_PROXY` if there is one, and refuses commands when no sandbox is available.
- **Memory between sessions.** Quark keeps short facts per project (`~/.quark/memory/projects/`) and
  your own preferences for every project (`~/.quark/memory/user.md`), and reads them at the start of
  every session in every front end. The agent changes them with the new `remember` and `forget` tools; `/memory`
  lists them and adds, forgets or clears facts. Secrets are refused, each file is capped at 6,000
  characters, and `--no-memory`, `QUARK_MEMORY=0` or `"memory": false` turn it off.
- Voice notes: a voice note sent to the Telegram bot, or recorded with the new 🎤 button in
  `quark web`, is transcribed on your computer with whisper.cpp and treated as a typed message
  (Telegram shows what it understood; the web puts it in the box to check first). Optional:
  `pip install "quark-ai[voice]"`, then `quark voice setup`. Or any OpenAI-compatible
  transcription endpoint (`"voice"` in `~/.quark/config.json`). `quark voice status` and
  `quark voice transcribe <file>` show what it uses and how long it takes.
- **Scheduled tasks** (`quark schedule add NAME --cron "0 8 * * 1-5" --prompt "..."`): `quark web`
  sends the prompt to the task's own conversation at each time, follows it to the end and pushes
  "Quark finished (scheduled task NAME)" to the phone, or "needs your OK" if it waits for a
  permission. `list`, `log`, `run`, `enable`/`disable`, `remove`. See `docs/schedule.md`.
- **Webhooks** (`quark schedule hook add NAME`): `POST /api/hook/<id>` with the hook's secret (Bearer,
  GitHub's signature or GitLab's token) puts the request in the hook's conversation, marked as outside
  data, and Quark acts on it, read-only (plan mode) unless the hook is added with `--mode build`,
  since anyone who writes in what the service sends speaks to the model. Without the secret: 401;
  a GitHub or GitLab delivery already received isn't run again.
  `GET /api/schedules` and `POST /api/schedules/{run,enable,add,remove}` for apps (a task added
  that way runs only in the folder `quark web` serves).
  data, and Quark acts on it. Without the secret: 401. `GET /api/schedules` and
  `POST /api/schedules/{run,enable,add,remove}` for apps.
- `quark web` installs as an **app on the phone** (PWA): manifest, icons, a service worker and a
  "can't reach the computer" page that tries again by itself. Chrome on Android offers
  **Install** through the HTTPS of `tailscale serve`; the sidebar has an install button too.
- **Web Push** notices for the installed app, beside ntfy: the bell in the sidebar turns them on
  for that browser. Encrypted for that browser only and signed with a key of the computer; needs
  `pip install "quark-ai[push]"` (the `cryptography` package). A revoked device stops getting them. A subscription pointing at this computer or the local
  network (localhost, 192.168.*, 10.*, 169.254.*...) is refused, and nothing is sent to a name that
  resolves there, so a signed-in client can't make Quark send requests to it.
- `quark web --max-answering N` (or `"web_max_answering"`): how many conversations may answer at
  once, 3 by default (each is a process of about 35-40 MB).

### Changed
- `quark web` on a phone: the conversation gets the screen. The header keeps only the
  conversation's name and the context meter; the mode, the model and the effort are small chips
  on one line above the message box, which is now a single line (attach, text, microphone, send).
  An approval shows Deny and Allow, with the other answers one tap away, and when it's out of
  sight (scrolled past, or under the keyboard) a line above the box brings it back. Notices come
  down from under the header instead of covering the box, and "Also open on another screen" is
  now a quiet icon beside the conversation's name instead of a notice. The text follows the
  phone's own font size, as before. The desktop layout doesn't change.
- The docs site is now built with [Zensical](https://zensical.org/), the successor of Material for
  MkDocs (which reaches end of life in May 2027), in its `classic` look: same pages, URLs and
  anchors. The deploy job also fails on any broken internal link or anchor
  (`scripts/check_docs_links.py`), and a dead `#updating` link in the README is fixed.
- ntfy notices no longer name the folder or the task, and their link is an opaque one that only a
  signed-in device turns into the conversation: on a public ntfy server anyone who knows the topic
  reads them. `"web_notify_names": true` in `~/.quark/config.json` brings the names back. Web Push
  notices, encrypted for your own browser, still name them.
- `quark web` uses far less data on a phone: streamed text goes in batches of 60 ms, the event
  stream and the interface's files go gzip'd, and the files are asked again with an ETag (304)
  instead of downloaded on every visit. A long answer: 76 KB before, about 4-7 KB now.
- Pictures bigger than 2,048 px or 1.5 MB are made smaller before they're sent (web and desktop):
  a 20 MB phone photo goes as 1-2 MB instead of being refused for being over 5 MB.
- On a phone the header is one line: Build/Plan is one switch, and the provider is the first line
  of the model's list.
- `quark web`: each phone or browser signs in with a **key of its own**. The QR of "Open on your
  phone" no longer carries the access token: it works once, for 5 minutes. The same window lists
  the devices with **Sign out**, also `quark web --devices` and `--revoke ID`; a revoked device is
  cut off at once, even mid-stream, and a key unused for 90 days stops working by itself
  (`"web_device_days"`, 0 for never). `quark web --pair` prints the one-time link for scripts.
  Apps can pair with `"key": true` and send `Authorization: Bearer`.
- `quark web --notify new|URL|off`: push notices to the phone through ntfy when a task needs your
  OK, finishes or fails and no screen shows it. They say what happened, never what was said.
- Permissions everywhere (TUI, `quark web`, desktop app, Telegram, editors): **Tell it what to do**
  denies and sends your instruction to the model with the refusal (TUI `t`, Telegram ✍️ and your
  next message, web and desktop a box on the card); Telegram gains **Always in this chat**.
  `"approval_deny_after"` (minutes) refuses an unanswered one by itself; by default it waits.
  Telegram no longer denies after 10 minutes unless `"approval_timeout"` is set. A file change
  asked with `--edit-mode ask` shows as a coloured diff on the web card.
- `quark tui` and `quark telegram` follow `quark web`: on a conversation a page has open, they send
  their messages to that page's agent instead of running a second one, so the computer, the phone,
  the terminal and Telegram see the same conversation and no message is lost. `"web_follow": false`
  turns it off.
- `quark web`: a documented HTTP API for phone apps and scripts (`docs/remote-api.md`),
  with `GET /api/cores` and `"api": 2` in `/api/state`.
- Telegram `/web` can turn `quark web` on if it's off (`"web_start"` in `~/.quark/telegram.json`),
  and the new `/weboff` turns it off (`"web_stop"`), asking first if a page is in the middle of a
  task. `/web` also gives the address on the computer itself.
- `quark web` and desktop app: the provider (a profile or the duo) has its own button next to the
  model's, and each opens its own list right under it. With the duo on, the model's lists the
  worker's and the expert's apart.
- Settings has a "Back to the chat" button that stays in sight, and Esc closes it. In the browser,
  Back closes Settings, the picker, the palette or the phone's sidebar instead of leaving Quark.
- Settings says so when Quark was started with `--provider`, `--model` or `--base-url`, which win
  over the provider saved there.
- `quark web`: "Open on your phone" (sidebar and command palette) shows a QR code that opens Quark on
  the phone, signed in. It only appears at `localhost` on the computer itself, and needs the
  address of the proxy: `"web_url"` in `~/.quark/config.json`, or the one Telegram's `/web` uses.
- `quark web` on a phone: pulling down from the header, or from the conversation when it's at the
  top, reloads the page, as in other web sites. It comes back to the same session with the message
  being written, and doesn't reload in the middle of a reply.
- `quark web`: another conversation can be opened, or a new one started, while Quark is answering. The
  reply goes on in the background, up to two at once besides the one on screen; the sidebar marks
  which are answering, need a permission or have finished, and going back shows the reply live.
- `quark web --idle-exit MINUTES`: stop the server after that long without a page open. Off by default.
- `quark web` and desktop app: **Always in this chat** on a permission card allows that kind of
  request for the rest of the conversation. Conversations whose name Quark made up show the start
  of their first message in the list and the header.
- `quark web --new-token`: a new access token, which signs out every browser and phone.
- `quark web`: a reply goes on when its page is closed, reloaded or loses the connection, and the
  page picks it up again where it is (numbered events, `Last-Event-ID`). A conversation open on two
  screens is one agent both follow live, instead of two that overwrote each other's messages.

### Fixed
- `quark web`: a page left open while `quark web` restarted, or whose conversation the server let go
  while the phone slept, said "No core for this page; start one first." and didn't send the message.
  It now starts the conversation again by itself and sends the message, once.
- `quark web` on a phone: the conversation's name keeps room beside a long model name, and the empty
  message box shows a one-line hint without a scroll bar.
- `quark web` no longer reads a large request body before the request shows it's signed in: a
  stranger who can reach the address (a pairing code, a webhook) gets 413 over 1 MB, instead of
  making the server hold up to 64 MB each.
- Security: a permission card no longer takes the keyboard focus. A space or Enter typed into the
  next message used to press Allow and run the command. Ctrl/⌘+Enter allows, Esc denies, and the
  focus goes back to the message box.
- Security: `quark web` sends a Content-Security-Policy like the desktop app's. Images in an answer
  that point to the web are shown as a link and never fetched (one could carry data to any server).
- Security: Telegram `/sh` follows Quark's shell settings: refused with `--shell-mode off`, a Run
  button for every command in `ask`, and run inside `--shell-sandbox` / `--shell-network off`.
  Commands that always ask first now include `rm -r`, `sudo`, `find -delete`, `| sh`, `git push --force`.
- `quark web` and desktop app: text typed right after sending a message is no longer lost.
- Accessibility: stronger contrast for secondary text, keyboard-scrollable code blocks, the
  conversation name is the page heading; the duplicate Build/Plan button in the message box is gone.
- `quark web`: the cookie is `Secure` behind an HTTPS proxy; `HEAD` on the event stream is refused.
- Docs: a broken link to the worker/expert section, and contrast of the site's colors.
- `/equipo` with progressive tools (`"tool_mode": "progressive"`): the roles had no shell, and the
  list of roles said it was off, until the model had used it. They now get it from the start, with
  the same approvals.
- `--profile NAME --model MODEL` ignored the model without saying so.
- On a phone, the session's name sat alone under the buttons and looked like a label of one of them.
  It's now at the top, beside the sidebar button, with the folder; the buttons go under it.
- `quark web`: closing the browser (a phone does it by itself) lost the access and asked for the URL
  with the token again. The browser now keeps it for 30 days after the last visit.
- `quark web` and desktop app: reloading the page, or leaving and coming back, went back to the
  starting provider (or the duo) and model. The last choice is kept in the browser, until the
  profiles or the duo in `~/.quark/config.json` change.
- `quark web` started in a folder that has its own `quark/` (a checkout of Quark, for one) ran that
  code in its cores instead of the installed one.
- With the duo on, choosing a cloud model sent its name to the worker's server. A local server is no
  longer asked for a model it doesn't list.
- With the duo on, changing a model keeps the history within the smaller of the two windows.
- TUI: the header names the profile that is really in use (`strata/qwen`), not the main provider's
  type with the duo worker's model, and follows the duo when the expert answers.

## [0.10.0] - 2026-12-13

### Added
- `/equipo TASK`: a team of role subagents works on the task in turn — `arquitecto` plans,
  `senior` implements, `junior` writes and runs tests, `reviewer` reviews and gives a verdict —
  each in its own isolated copy, merged back before the next. `/equipo` lists the roles and
  `/equipo init` copies the seven templates (also `devops`, `pm`, `researcher`) to
  `.agents/agents/` to edit. Terminal, TUI, `quark web`, desktop app, Telegram and ACP.
- Named subagents: `profile:` runs one on a provider profile from `~/.quark/config.json`, and one
  that lists `Bash` gets the main session's shell (same approval, sandbox and network rules).
  `WebFetch` maps to `web_fetch`.
- Search field in the sidebar (desktop app and `quark web`): finds this folder's sessions, pinned
  and archived included, by name or by the text of their messages, ignoring case and accents.
- Sessions can be pinned (listed first) or archived (out of the way in a folded group, not deleted),
  from a "⋯" menu that also holds Rename and, set apart, Delete. Telegram's `/sessions` follows it.
- Telegram `/web`: a button that opens the bot's current session in `quark web`, at the address in
  `"web_url"` (`~/.quark/telegram.json`). The link doesn't carry the access token.
- `quark web`: `?session=NAME` opens that session.
- `quark web` fits a phone: the sidebar is a drawer, the chat and the message box use the whole
  width, the header stays compact (the session name under the controls), touch targets are larger and nothing depends on hovering.
  On a touch screen Enter starts a new line and the button sends. The desktop app is unchanged.
- Duo: both models are told the real pair (each one's profile, model and where it runs, plus an
  optional `description`) and that no other model is in the conversation, so they don't invent others.
- `quark web --allow-host NAME` (repeatable) and `"web_allow_hosts"` in `~/.quark/config.json`:
  exact host names to accept besides localhost, to reach the web UI through a trusted proxy such
  as `tailscale serve`. None by default; the token and the `Origin` check still apply.
- Attach PDFs and text or code files, not only images, from the paperclip in the desktop app
  and `quark web` (or drop them on the message box). A PDF's text is extracted with pypdf (new
  dependency) and goes into the message with page markers; scanned PDFs without a text layer
  are flagged as such (no OCR). `@file.pdf` mentions are read the same way in every front end.
- Optional OCR: `quark mcp add ocr` adds Quark's own MCP server (`quark ocr-server`, Tesseract +
  Poppler) with an `ocr_file` tool for scanned PDFs and images. Scanned PDFs attached in the app
  are kept in `~/.quark/attachments/` and the agent is told to use the tool, or how to turn it on.
- Reasoning effort: `--effort low|medium|high`, or the Auto/Low/Medium/High chip next to
  Build/Plan in the desktop app and `quark web`. Sent as `reasoning_effort` to OpenAI-compatible
  servers and as `output_config.effort` to Anthropic; a server that rejects it gets the request
  again without it, and the chip shows it isn't applied.
- Desktop app and `quark web`: rename any conversation from the sidebar (pencil icon, or
  double-click its name), not only the open one with `/rename`.
- Setting up provider profiles without editing `config.json`: `/profiles` opens a setup screen
  in the TUI, a "Model profiles" section in the web UI / desktop settings and a guided flow with
  buttons in Telegram (kind of server, URL, model picked from the server's list, context window,
  name, worker/expert). `/provider add|test|remove` and `/duo save` do it from any front end.
  Typed API keys go to `~/.quark/.env`. In WSL, a server on Windows that doesn't answer at
  127.0.0.1 is found on the Windows host, or the test says how to expose it.
- Two models on one conversation (`"duo"` in `~/.quark/config.json`, `--duo`, `/duo`): a worker
  profile (e.g. a local model) does routine turns; an expert profile (e.g. a frontier cloud
  model) takes Plan mode, `/expert` messages and messages with expert keywords, takes over when
  the worker asks (`ask_expert` tool), fails or gets stuck, and reviews the worker's edits,
  which the worker then fixes.
- Provider profiles (`"profiles"` in `~/.quark/config.json`, `--profile`): `/provider` lists
  them and `/provider NAME` switches without restarting, in the TUI, the REPL, `quark web`, the
  desktop app and Telegram. Telegram `fallbacks` can name a profile.
- `/context` shows or changes the context window and compaction point while Quark runs;
  `/rename` renames the open session (forks keep their link; other front ends follow it).
- `quark telegram`: `/new <name>` and a "➕ New session" button under `/sessions` start a new
  session; `/rename`, `/context`, `/provider`, `/duo` and `/expert` work there too.
- `quark web` and the desktop app follow the session on disk: when `quark telegram` or the TUI
  adds messages to the open session, they appear within two seconds without reopening it
  (`quark serve` reloads the file while idle and emits `session_updated`).
- `quark telegram`: `/sessions` lists the workspace's sessions, newest first, with a button
  each; picking one (or `/session <name>`) moves the bot to it, shows its last reply, and is
  remembered across restarts. The mirror follows the session chosen.
- `quark telegram`: `"mirror": true` sends the chat the replies given in `quark tui`, `quark web`
  or the desktop app on the same session, each headed by the question it answers, so the phone
  follows the whole conversation. Final answers only; the bot's own replies aren't repeated.
- `quark telegram`: photos and files sent to the bot are saved in `telegram-uploads/` in the
  workspace (`uploads_dir`) and named in the message to the agent; photos are attached as images.
  Stickers and the like get a short explanation instead of silence.
- `quark telegram`: replies are formatted (bold, inline code, code blocks, lists, links) with
  Telegram's HTML, falling back to plain text if Telegram refuses the markup; "typing…" shows
  while Quark works, and the commands are listed in the "/" menu.
- `quark web` (also `quark serve --web`): the desktop app's interface in the browser, for PCs
  where the app can't be installed or Quark runs in WSL or over SSH. Serves on
  `http://localhost:8765` only, behind a random access token in the printed URL; each tab gets
  its own agent with the options given to `quark web`.
- `quark telegram`: files arrive as attachments. The agent gets a `send_file` tool there (and
  is told the user is on a phone), so "make me a snake game in HTML" ends with `snake.html` in
  the chat as a document instead of pasted code, a local path or a localhost link. Workspace
  and read-only directories only, up to 50 MB.
- The desktop app updates itself: it checks GitHub Releases at start and every few hours, shows
  what's new, and downloads, verifies and installs the update, then restarts. Also from the
  command palette ("Check for updates"). Releases now carry a signed `latest.json` and updater
  signatures (`.sig`) for each installer, plus `.app.tar.gz` for macOS.

### Changed
- Duo: when the worker's server can't be reached, the expert takes over after one 5-second attempt
  (it was four of 30 seconds), and the web UI, the desktop app, Telegram and the TUI say so at
  once instead of after the reply. A worker that is reachable but slow still gets its full timeout.
- Side agents asked for in the same reply run at the same time (up to four) with
  `--subagents-mode auto`, instead of one after another; merges back stay one at a time. Each
  side agent's result now includes its diff, and side agents are told to check expected
  values in the tests they write and to run them before answering.
- `list_dir` takes `depth` (up to 3) to show a project's layout in one call, with dependency,
  cache and VCS folders summarized instead of listed.
- The repeated-call guard no longer cuts off legitimate reruns: `run_shell` gets six identical
  results instead of three (e.g. "run the tests five times"), the count starts over after any
  edit, and the model is warned before the call that would end the turn.
- When a reply spends the whole output budget on reasoning and does nothing, Quark asks the
  model to act instead of ending the turn (up to two times).
- `bench/run.py` keeps each Quark run's session (every tool call and result) in `logs/`.

### Fixed
- The open session can be deleted from the sidebar: Quark moves to the latest other one, or to a
  new chat. It still asks first.
- A session deleted while another front end (e.g. `quark telegram`) had it open came back whole with
  that one's next message. It now starts empty.
- `quark web`: opening the URL with the token from another app (a QR code, a chat) no longer ends
  in "Open the URL that `quark web` printed": the page asks again by itself, which sends the
  `SameSite=Strict` cookie the browser held back.
- Two Quarks renaming sessions to the same name at once could lose one of those conversations
  (one file moved over the other). Renames, saves and pins now take a lock on the sessions folder.
- Renaming a session while another window was answering in it split the conversation in two (the
  answer went back under the old name). That window now follows the new name, during the turn or
  while idle. Deleting it there meanwhile no longer brings it back with that answer: the window says
  so and starts a new conversation.
- A window opening a session just as it was renamed could see it empty and leave a stub with the
  old name. The rename is recorded before the file moves.
- Duo: the models were told the worker's server address. Now only whether it runs locally or
  remotely, and the expert's note on a worker failure leaves out addresses.
- `quark telegram`: a dropped connection was retried every 5 seconds forever with a log line
  each time; it now backs off up to a minute and logs once until it's back. A second program
  polling the same bot (409) is named as such, a revoked token (401) stops the bot instead of
  looping, and a webhook left on the bot is removed at startup.

### Security
- `quark web`: a link from another site to an address with a folder or session (`?workspace=`,
  `?session=`) opened Quark already signed in, there: the page that asks again for the
  `SameSite=Strict` cookie went on by itself. Now such a link shows the folder and session and
  waits for a click. The bare address, the redirect from the token URL (the QR) and Telegram's
  `/web` links (signed with the web's token, valid 7 days) still open at once.

## [0.9.0] - 2026-12-05

### Added
- Named subagents defined in markdown, in the same format as Claude Code and Antigravity CLI
  (`agy`): a file under `.agents/agents/`, `.claude/agents/`, `~/.quark/agents/`,
  `~/.claude/agents/` or `~/.gemini/config/agents/` (`<name>.md` or `<name>/agent.md`) with
  `name`, `description` and optional `tools`, `disallowedTools`, `model` and `maxTurns` in its
  frontmatter, and its instructions as the body. With `--subagents-mode ask`/`auto`,
  `spawn_agent` lists them and takes an `agent` argument to run one: its own instructions, its
  tools (Claude Code's, agy's or Quark's tool names) and its model (`inherit`, `sonnet`/`opus`/
  `haiku`/`fable` on Anthropic, `flash`/`pro` on Gemini, or a full model id).
- `--shell-sandbox` now works on macOS too, using the built-in Seatbelt sandbox (`sandbox-exec`):
  `run_shell` commands can read everything but write only inside the workspace, the temp
  directories and `/dev`. Linux keeps using bubblewrap.
- `--shell-network off` (also `QUARK_SHELL_NETWORK=off`, or `shell_network` in
  `~/.quark/config.json`) cuts the network for `run_shell`: `bwrap --unshare-net` on Linux,
  `(deny network*)` on macOS. It implies `--shell-sandbox`, and where no sandbox can enforce it
  commands are refused instead of run with the network. Default `on`.
- **File checkpoints.** Quark snapshots the workspace before the agent runs any tool that can
  change files, and `/rewind` now puts back the files the dropped messages changed (created
  files are removed, deleted ones come back; files you edited by hand since are left alone).
  New `/undo` undoes the last turn, messages and file changes. `--keep-files` on either rewinds
  only the conversation. Works in `quark tui`, `quark chat`, `quark sessions rewind`, the
  desktop app (including editing an earlier message) and Telegram. Snapshots are kept in a
  private git repository under `~/.quark/checkpoints/`, inside or outside a git project,
  without touching the project's own repository. New `quark checkpoints list|restore <id>`;
  every restore can itself be undone. Off with `--no-checkpoints`, `QUARK_CHECKPOINTS=0` or
  `"checkpoints": false`.
- `quark acp`: Quark as an [Agent Client Protocol](https://agentclientprotocol.com) agent, so
  it runs inside Zed, JetBrains IDEs, Neovim (CodeCompanion, avante.nvim) and any other ACP
  editor. Each editor thread is a Quark session for the opened folder (listable, reloadable
  with its history, and shared with `quark tui`); replies, reasoning and tool calls stream in,
  file edits come with diffs, approvals (`run_shell`, MCP, subagents, plugins) become the
  editor's permission prompts with "always allow in this session", writes go through the
  editor's buffers when it offers that, and Build/Plan modes, the model, `/compact`, `/init`
  and custom commands are available from the editor. MCP servers the editor passes are started
  for the session. Setup for each editor is in `docs/editors.md`.
- `web_fetch` tool: downloads a web page and returns its readable content as Markdown (HTML
  converted with the standard library, JSON pretty-printed, text as-is), up to 2 MB downloaded
  and 40,000 characters per call with an `offset` to continue. Hosts on loopback, private or
  link-local addresses are refused unless `QUARK_WEB_FETCH_ALLOW_PRIVATE=1`. On by default next
  to `web_search`, and part of the `web` topic with `--progressive-tools`.
- OAuth for remote MCP servers, following the MCP authorization spec (2026-07-28):
  `quark mcp login <name>` discovers the authorization server (RFC 9728 Protected Resource
  Metadata, RFC 8414 / OpenID discovery), registers Quark (pre-registered client, Client ID
  Metadata Document, or Dynamic Client Registration), and signs in through the browser with
  PKCE (S256), the RFC 8707 `resource` parameter and RFC 9207 `iss` checks. Tokens are kept in
  `~/.quark/mcp-auth.json` (mode 600), sent on every request and refreshed automatically; a
  `403 insufficient_scope` is remembered so the next login asks for the extra scopes.
  `--port`, `--no-browser` and `--paste` cover remote machines. `quark mcp logout <name>`
  forgets the tokens.
- `quark mcp add <name> --url <url>` adds a remote (HTTP) MCP server that isn't in the catalog.
- Quark's OAuth Client ID Metadata Document, served at
  `https://rmoya81.github.io/Quark/oauth/client-metadata.json` (`docs/oauth/`).

- `bench/`: a reproducible Quark vs [pi](https://github.com/earendil-works/pi) benchmark with four
  coding tasks, hidden tests and a runner (`bench/run.py`) that records pass/fail, requests,
  tool calls and tokens for each agent.
- `packaging/`: a Homebrew formula and cask (for the `rmoya81/quark` tap) and winget manifests
  for `rmoya81.Quark` (`quark.exe`) and `rmoya81.Quark.Desktop` (the desktop app installer).
- README: code signing policy.

## [0.8.1] - 2026-12-05

### Fixed
- OpenAI-compatible providers: an empty assistant message without tool calls (left in a saved
  session by a failed turn) was sent as `"content": null`, which Ollama rejects with a 400
  ("invalid message content type: <nil>") on every later request in that session. It's now
  sent as an empty string.
- `quark telegram`: when Quark can't start (no API key, bad configuration) the bot now says so
  in the chat instead of staying silent, and failed replies are also written to the service log.

## [0.8.0] - 2026-12-05

### Added
- **Quark desktop app** for Windows, macOS and Linux (Tauri + Svelte, in `desktop/`). It runs
  Quark's own core through `quark serve`, one process per window: streaming chat, tool cards,
  inline approvals, the session tree, a model picker, a command palette, `@files`, `/commands`,
  pasted images and a first-run setup screen. The Python core is bundled inside, so nothing
  else needs installing. Every GitHub Release now carries the installers, built and
  launch-checked on each OS: `Quark-<version>-windows-x64-setup.exe` and `.msi`,
  `Quark-<version>-macos-arm64.dmg` and `macos-x64.dmg`, and `Quark-<version>-linux-x86_64`
  `.AppImage`, `.deb` and `.rpm`, each with a `.sha256`. The installers aren't code-signed
  yet, so Windows SmartScreen and macOS Gatekeeper will warn on first launch.
- `quark serve`: the agent over line-delimited JSON on stdin/stdout, for front ends. It builds
  the same agent as `quark tui` (providers, tools, session tree, side agents, plugins, MCP) and
  exposes it as requests and events: streaming turns with tool calls, approvals answered by
  the client, queued messages, cancel, modes, models, fork/clone/rewind/edit-from, compact
  and init.
- `quark telegram`: talk to Quark from Telegram through your own bot. Replies stream into the
  chat, tool calls show as they run, and approvals (`run_shell` in `ask` mode, MCP tools) come
  with ✅/❌ buttons. It's the same core as `quark serve` and the same session as `quark tui`.
  `quark telegram pair` saves the bot token and allows your account with a one-time code; only
  private chats with paired users are served. Commands: `/stop`, `/status`, `/new`, `/plan`,
  `/build`, `/sh <command>` (asks before destructive ones) and your custom slash commands.
  Optional fallback models take over when the main one fails before replying. Long polling
  only: no open port, no new dependency. English and Spanish.

### Changed
- The system prompt now names the model and provider Quark is running on, read on every
  request, so asking "which model are you?" gets a straight answer (and a `/model` switch
  shows up on the next turn) instead of the agent searching config files.
- New demo GIFs for Linux, Windows and macOS (README and docs site), each recorded on that OS
  by the new **Demo GIFs** workflow: a real `run_shell` call in that OS's shell, a side agent
  writing tests and merging them back, `/fork` and `/tree`. `scripts/record_demo.py` now draws
  each OS's own terminal window around the screen and animates the typing.
- `spawn_agent` now merges its changes back automatically outside a git repository too
  (before, only git workspaces did; elsewhere you got a temp copy to merge by hand, which
  is why earlier benchmark rounds lost parallel side agents' work). A second copy of the
  workspace taken at spawn time is the common ancestor, and the merge is the same 3-way
  `git merge-file` per file, with the same conflict markers and the same handling of files
  that can't be merged. Only if `git` isn't installed at all is the copy handed back as before.

### Fixed
- `spawn_agent`: files the side agent created inside a new directory (e.g. a new `tests/`
  folder) were silently dropped instead of merged back — `git status` only listed the
  directory. Every created, changed or deleted file is now listed individually.
- `spawn_agent`: the side agent started from the last commit, so it couldn't see the main
  agent's (or your) uncommitted work, and could redo or undo it. It now starts from the
  workspace as it is right now — uncommitted, new and deleted files included — and that
  snapshot is the common ancestor for the merge back. The worktree is detached, so no
  `quark-agent-*` branch is created, and the snapshot commit disappears with it.
- `spawn_agent` with a workspace that's a subdirectory of the repository: the side agent
  worked at the repository root (outside `--workspace`) and its changes were merged back
  to the wrong paths. It now works in the same subdirectory and merges back there.
- `spawn_agent`: a file that can't be text-merged (a binary file changed on both sides) was
  overwritten with an empty file. It's now left untouched and reported, and the side agent's
  worktree is kept so its version isn't lost. Conflict markers now say `workspace` / `side
  agent` instead of temporary file paths.
- `edit_file`: `edits` sent as a JSON string (common with local models) is now accepted, and a
  malformed `edits` list gets a clear error instead of a Python exception message.

## [0.7.1] - 2026-12-04

### Added
- `THIRD-PARTY-LICENSES.txt` is now attached to every GitHub Release next to
  `quark-windows-x64.exe`: the name, version, declared license and full license text of every
  package the standalone executable bundles, plus the Python runtime's own license. The MIT/BSD
  licenses of Quark's dependencies require those notices to accompany binary copies too.
  `scripts/third_party_licenses.py` generates it from the build environment, and
  `scripts/build_exe.py` runs it after every build.

### Changed
- The copyright holder in `LICENSE` is now `rmoya81`, matching the package's author on PyPI.
- `pyproject.toml` no longer repeats the license as a `License ::` classifier next to
  `license = "MIT"`, as PEP 639 asks.

## [0.7.0] - 2026-12-04

### Added
- Native Windows support, tested in CI on Windows and macOS as well as Linux. On Windows,
  `run_shell` runs commands in Git Bash when Git for Windows is installed (never WSL's
  `bash.exe`), and otherwise in PowerShell; the tool description tells the model which
  one, so it writes the right syntax. Before, commands went to `cmd.exe`, which
  understands neither. Command output is now decoded as UTF-8 on every platform.
- A standalone `quark-windows-x64.exe` (built with PyInstaller, no Python needed) is
  attached to every GitHub Release, with its SHA-256, and `install.ps1` installs it:
  `irm https://raw.githubusercontent.com/rmoya81/Quark/main/install.ps1 | iex`.
- `quark --version`.
- `spawn_agent`'s file changes are now merged back into the real workspace automatically
  when it finishes, in a git workspace, instead of being left behind in an isolated
  worktree for the user to merge by hand. A head-to-head benchmark against pi with a
  local model found this the hard way: the side agent did its job correctly, but its
  result stayed isolated, so the main agent kept re-reading unchanged files in a loop
  until the loop detector stopped it — 0 bugs actually fixed. The merge is per file with
  `git merge-file` (a real 3-way merge against the workspace's HEAD at spawn time as the
  common ancestor), not `git apply`/`git merge`, since those refuse when the real
  workspace's working tree doesn't already match its own index — exactly the case here,
  since the main agent keeps working while the side agent runs. A file that doesn't
  apply cleanly (including a genuine conflict between two sequential side agents) is
  left with normal conflict markers instead of silently failing or being dropped.
- `edit_file` now accepts `edits` (a list of `old_text`/`new_text` pairs) alongside the
  existing single-pair form, applying them to the same file in one call instead of one
  round trip per change — applied in order and atomically (nothing is written if any one
  of them fails to match). Measured against pi head-to-head on the same task: pi's own
  `edit` already batches several changes per call, which is most of why it finished in
  about half the turns Quark needed for an equivalent multi-location edit.
- Full session tree: `/clone <name>` (also `quark sessions clone`) copies a session's whole
  active branch into a new, independent one, alongside the existing `/fork`. Every forked or
  cloned session now records where it came from (parent name, fork vs. clone, and the message
  it branched at), and `/tree` (also `quark sessions tree`) prints that lineage across the
  workspace's saved sessions as a tree, with the current one marked.
- `/rewind <messages-back>` (also `quark sessions rewind`): drops a session's last N messages
  in place instead of switching to a new one, saving them first as `<name>-abandoned` (so
  nothing's lost — `/tree` shows it) and, in `quark tui`/`quark chat`, asking the model for a
  one-line summary of what that abandoned attempt was doing.
- A plugin can now register a provider or an MCP server, not just tools: `Plugin.providers()`
  returns a `{name: factory}` map, making `name` selectable with `--provider`, where `factory`
  takes `(api_key, model, base_url)` the same way `get_provider()`'s built-ins do — a plugin
  provider manages its own credentials (same pattern as `BedrockProvider`), so it's never
  asked for a Quark-managed key. `Plugin.mcp_servers()` returns extra `mcpServers`-shaped
  entries, started by `load_mcp()`'s new `extra_servers` param; the user's own `mcp.json`
  always wins a name collision. Both run while plugins load, in `cli.build_agent()`, before
  the provider is built — plugins are now loaded once, early, and passed into
  `default_registry(plugins=...)` instead of being imported a second time. `--provider` no
  longer restricts its `choices` to the built-in names, since a plugin's name isn't known
  until after plugins load.
- `quark plugin install <source>`: fetches a plugin instead of writing one from scratch — a
  local `*.py` file, an http(s) URL to one, or a git repo (`#path/to/plugin.py` to disambiguate
  one that doesn't have exactly one `*.py` at its root). Validated with `load_plugin()` before
  being kept; a source that doesn't define a working `PLUGIN` is removed again, not left
  half-installed.
- Two intercepting plugin hooks, for when the observation-only ones below aren't enough:
  `Plugin.before_tool_call(name, arguments)` can return `{"arguments": {...}}` to rewrite a
  tool call before it runs, or `{"block": True, "reason": "..."}` to stop it from running at
  all; `Plugin.before_request(messages, tools, system)` can override any of those three before
  they're sent to the provider. Both no-ops by default; `run_before_tool_call_hooks()`/
  `run_before_request_hooks()` chain multiple plugins (each sees the previous one's override)
  and isolate a broken plugin's exception the same way `fire_hook()` does.
- Plugins can now observe a turn as it happens, not just contribute tools or system-prompt
  text: four optional lifecycle hooks on `Plugin` — `on_turn_start(session)`/
  `on_turn_end(session, result)` around each `Agent.step()` call, and
  `on_tool_call(name, arguments)`/`on_tool_result(name, arguments, output)` around each tool
  run inside it. All no-ops by default (existing plugins unaffected); observation only, a hook
  can't change, cancel or replace what's happening. `fire_hook(plugins, hook_name, *args,
  **kwargs)` calls a named hook on every plugin, each in its own try/except, matching the
  existing `tools_from_plugins()`/`system_prompt_from_plugins()` error-isolation style.
- Plugins can now add to the agent's system prompt, not just contribute tools:
  `Plugin.system_prompt(self, workspace) -> str | None` (optional, additive — existing
  plugins with only `tools()` are unaffected). `load_plugins()`/`tools_from_plugins()`
  split out of `build_plugin_tools()` (still there, as a shorthand) so a caller can get
  at the loaded `Plugin` instances; `default_registry()`'s result now exposes them as
  `registry.plugins`.
- 3 more providers: `--provider huggingface` (Hugging Face's Inference Providers router,
  `HUGGINGFACE_API_KEY`) and `--provider moonshot` (Moonshot AI's Kimi models,
  `MOONSHOT_API_KEY`) are both the same `OpenAIProvider`-with-base_url pattern as the other
  OpenAI-compatible providers; `--provider cloudflare` (Cloudflare Workers AI, `CLOUDFLARE_API_KEY`)
  is the same pattern too but, like `custom`, needs `--base-url` (its URL encodes your Cloudflare
  account id, so there's no single default endpoint). 19 providers now.
- `--progressive-tools` now groups its unlockable tools by topic (`files`, `web`, and —
  when enabled — `shell`, `agents`, `skills`, `plugins`) instead of one flat
  `request_more_tools` escape hatch for mutating file tools alone. The new `request_tools(topic)`
  tool's description *is* the index: one line per topic, naming its tools and when to use them,
  so the model sees what exists without paying for every tool's full schema upfront. A topic's
  tools are also built lazily — a plugin isn't imported, a skill isn't read from disk — until its
  topic is actually unlocked. Real (`tiktoken`) baseline cost: 529 tokens (system prompt + 4
  tools) vs. 832 for loading everything upfront; unlocking one topic (e.g. `files`) converges
  back to the same cost as having loaded it directly, never more.
- AWS Bedrock (`--provider bedrock`) and Vertex AI (`--provider vertex`) providers. Both reach
  what those platforms need without actually needing their heavy SDKs (`boto3`, `google-auth`):
  Bedrock is called over HTTPS with a from-scratch AWS SigV4 signer (`hmac`/`hashlib` only)
  against its Converse API, including the `vnd.amazon.eventstream` streaming format decoded by
  hand; Vertex reuses `AnthropicProvider` almost unchanged, since its Anthropic passthrough
  endpoint accepts the same request shape as Anthropic's native API, authenticating with a
  bearer token the user refreshes themselves (`gcloud auth application-default
  print-access-token`) instead of pulling in a token-refreshing SDK. 16 providers now.
- Azure OpenAI (`--provider azure`, its own `AzureOpenAIProvider` — different auth header and
  URL shape than plain OpenAI, so not just a `base_url` swap) and `--provider custom` (an
  `OpenAIProvider` alias with no default endpoint, for any other OpenAI-compatible server —
  already possible via `--provider openai --base-url`, now with a clearer name and no default to
  accidentally fall back to). 14 providers built in now.
- 7 more providers, all the same `OpenAIProvider` pointed at that service's own OpenAI-compatible
  endpoint — no new provider code: `--provider mistral`, `groq`, `xai`, `deepseek`, `fireworks`,
  `together`, `cerebras` (`MISTRAL_API_KEY`, `GROQ_API_KEY`, `XAI_API_KEY`, `DEEPSEEK_API_KEY`,
  `FIREWORKS_API_KEY`, `TOGETHER_API_KEY`, `CEREBRAS_API_KEY`). 12 providers built in now. Offered
  in `quark init`'s provider picker too.
- Documentation site redesign: a real landing page (hero, feature cards, a GIF of the actual
  terminal UI) instead of the README dumped as one long page, split into separate
  Getting started / Configuration & tools / Architecture & development pages (still sourced from
  the README via snippets, so there's still one copy to maintain), plus an original logo/favicon,
  a deep-purple palette, and light/dark mode (already built into Material, now themed).
- `scripts/record_demo.py`: renders real screenshots and a GIF of `quark tui` without a live LLM
  provider — drives the actual app with Textual's headless pilot and a scripted fake provider, so
  the UI, agent loop and `run_shell` call are all genuine, only the model's replies are canned.
  Needs Playwright's Chromium (already used for nothing else in this project) to convert the
  SVG screenshots it captures into PNGs/GIF.

### Changed
- The default system prompt now asks the model to work in as few turns as possible: issue
  every independent tool call at once (unrelated reads, edits to different files), trust file
  paths the user already gave instead of re-listing directories, and verify once near the end
  rather than after every small change. With `--progressive-tools`, it also asks for every tool
  topic the task obviously needs in the first response instead of unlocking them one round trip
  at a time. Together with multi-edit `edit_file` and the `spawn_agent` merge-back above, this
  took Quark from roughly even with pi to 17-39% fewer turns on simple bug-fixing tasks, with a
  local and a cloud model alike (same tests passing on both sides).
- `search` now always reports paths inside the workspace with `/`, also on Windows, so they can
  be passed straight back to the other tools. Paths outside it (`read_dirs`) stay native.
- The test suite runs in CI on macOS and Windows as well as Linux (Python 3.10-3.12 on each),
  and the release workflow also builds `quark-windows-x64.exe` from the new tag, checks that it
  runs and that `install.ps1` installs it, and attaches it to the Release.

## [0.6.0] - 2026-12-03

### Added
- TUI header: a live status readout (context tokens, % of the compaction threshold, and this
  session's estimated cost when the model's price is known), refreshed after every tool call and
  at the end of each reply.
- `quark sessions fork <name> <new-name>` (`--at N`, `--force`): branches a saved session into a
  new, independent one — optionally from an earlier point in it (`--at N` keeps only its first N
  messages). Also available mid-conversation as `/fork <name> [messages-back]` in `quark
  tui`/`quark chat`, which switches to the new branch right away.
- `--provider gemini` and `--provider openrouter`: Google's and OpenRouter's own OpenAI-compatible
  endpoints, the same way `--provider ollama` already worked — no new provider code, just their
  default base URLs and API key env vars (`GEMINI_API_KEY`, `OPENROUTER_API_KEY`). Offered in
  `quark init`'s provider picker too.
- `--shell-sandbox` (also `QUARK_SHELL_SANDBOX`, or `shell_sandbox` in `~/.quark/config.json`):
  confines `run_shell` to writing only inside the workspace, using bubblewrap (`bwrap`) on Linux
  — the rest of the filesystem is bound read-only, network is unaffected. Falls back to
  unsandboxed (with a one-time warning) if `bwrap` isn't installed or the platform isn't Linux.
- Documentation site (MkDocs Material, `pip install -e ".[docs]"` + `mkdocs serve`), rendering
  this README and the changelog as pages with no separate copy to maintain.
  `.github/workflows/docs.yml` deploys it to the `gh-pages` branch on every relevant push to
  `main`; see the README's "Documentation site" section for the one-time GitHub Pages setup.
- README: a "Coming from pi or Claude Code" section mapping concepts for people arriving from
  either tool.
- `docs/demo.tape` + `docs/demo.md`: a [VHS](https://github.com/charmbracelet/vhs) script and
  instructions for recording a short `quark tui` demo GIF.

## [0.5.0] - 2026-12-03

### Added
- `.github/workflows/release.yml`: a version bump merged to `main` now tags the release, cuts the
  GitHub Release (with that version's changelog section as its notes) and triggers the existing
  PyPI publish workflow automatically; publishing a release no longer needs a manual step beyond
  the version bump itself.
- `quark plugin init <name>` (`--user` for `~/.quark/plugins/`, `--force` to overwrite): scaffolds
  a starter plugin file instead of starting from a blank one. `PLUGINS.md` is a plain index for
  community-written plugins to find and copy from.
- `quark mcp list` / `quark mcp add <name> [path]`: a short catalog of the official reference MCP
  servers (filesystem, fetch, git, memory, time, sequential-thinking), so adding one of them to
  `~/.quark/mcp.json` is a one-liner instead of hand-written JSON.
- `quark mcp import <path>`: merges MCP server entries from another tool's config (Claude
  Desktop/Code's `mcpServers`, Cursor's `.cursor/mcp.json`, VS Code's `.vscode/mcp.json`) into
  `~/.quark/mcp.json`, since the per-server shape is already the same one Quark understands.
- README: documented that Quark's `SKILL.md` skills already use the same shape as Agent Skills
  (Claude Code, claude.ai, Claude Cowork plugins) — no conversion needed either direction.
- Custom slash commands: a `<name>.md` file under `.agents/commands/`, `.claude/commands/`,
  `.cursor/commands/` or `~/.quark/commands/` becomes a `/<name>` command in `quark chat`/`quark
  tui`, with `$ARGUMENTS`/`$1`.../`$9` substituted into its body before it's sent as the next
  message — the same file Claude Code or Cursor already run. No mode flag; always on.

## [0.4.0] - 2026-12-03

### Added
- `--mcp-code-mode`: offers MCP tools as a single `run_mcp_code` tool instead of one JSON-schema
  tool per remote MCP tool, cutting context overhead when several MCP servers are configured. The
  model writes a short Python script calling `mcp.<server>.<tool>(...)` as plain functions; each
  call still goes through `--mcp-mode`'s own per-call approval. Off by default.
- Typed Python plugins (`--plugins-mode ask|auto`, off by default): a `*.py` file under `~/.quark/plugins/` or `./.agents/plugins/` defining a module-level `PLUGIN = MyPlugin()` can register its own `Tool` subclasses. `ask` lists candidate files by name and asks once before importing any of them, since a plugin's code runs in Quark's own process the moment it's imported, with no per-call approval possible.
- `scripts/bench_startup.py` and a new README "Startup time" section: real, reproducible numbers for `quark chat`/`quark tui` cold-start cost and the default system prompt's token count (no network, no API key).
- Compaction: an older `read_file`/`list_dir` result is now collapsed outright once the same path is read or listed again later, before falling back to token-threshold trimming or an LLM summary — it's not just redundant, it could be stale.
- `spawn_agent` tool (`--subagents-mode ask|auto`, off by default): delegates a bounded sub-task to a short-lived side agent working alone in its own isolated git worktree (or a plain copy outside a git repo), with no shell, skills, MCP or `spawn_agent` of its own; nothing it does reaches the real workspace until reviewed and merged by hand.
- `quark usage [name]` (also `--all`): cumulative input/output tokens per provider/model for a saved session, with an estimated dollar cost from a small built-in price table (`quark/pricing.py`); unlisted or local (Ollama) models show the token counts with no guessed cost.
- TUI: `@file` now opens a dropdown of fuzzy, ranked matches (↑/↓ to pick, Enter/→ to accept, Esc to dismiss) instead of completing to a single guess.
- `web_search` tool (DuckDuckGo by default; `QUARK_SEARCH_BACKEND=brave` or `searxng`, with `QUARK_BRAVE_API_KEY` for Brave or `QUARK_SEARXNG_URL` for SearXNG): included from a clean start in `progressive` mode and in the default registry, and returns parsed titles, URLs and snippets.
- Retries with backoff for overloaded, rate-limited and dropped requests (honours `retry-after`, never after output has started).
- `--max-tokens` (also `QUARK_MAX_TOKENS`, `max_tokens` in config); Anthropic now allows 32,000 output tokens instead of 4,096.
- Anthropic prompt caching on every request; failed tool results are flagged with `is_error`.
- Ollama: the context size the server really loaded is detected and compaction adapts, with a hint about `OLLAMA_CONTEXT_LENGTH`.
- `read_file` takes a `limit` on lines.
- Tool limits closer to MinAgent: `read_file` continues very long lines with `column`, refuses files over 10 MiB and detects files changing mid-read; `list_dir` takes a `limit` and marks symlinks; `search_files` takes a `limit`, reports columns, and stops after 15 s, 64 MiB or Esc with partial results.
- Image paths written without `@` (including absolute paths outside the workspace) are attached as images; `--no-images` / `QUARK_IMAGES=0` for text-only models.
- TUI: model selector for `/model`, `/exit`, `/` command suggestions, and queued messages keep the mode they were sent in (`Running: Plan` in the header).
- `quark eval --live` reports provider token usage next to the estimates.
- TUI input: multiline (Ctrl+J, pasted text), history with ↑/↓, and messages queued while a reply runs.
- Image input with `@file.png` for models that accept images.
- Model reasoning shown in gray in the TUI; provider-reported token usage in the header.
- `/model` lists the provider's models (TUI and `quark chat`) and adopts the catalog's context window and image support.
- Safer file changes: writes are atomic (temp file + rename, keeping permissions);
  symlinks, special files and hard-linked files are refused; new
  `delete_directory` tool (non-empty folders only after reading every file
  inside). API keys and tokens are masked in search results and tool-output
  previews.
- Read before edit: `edit_file`, `delete_file`, and `write_file` over an
  existing file now require the model to have read that file with
  `read_file` in its current state; overwriting needs a complete read, and
  `edit_file`'s `old_text` must lie in the part that was read. Files
  changed on disk after being read must be read again, and an approved
  `run_shell` command forgets everything read so far. Creating new files
  is unaffected.
- `--shell-mode off|ask|auto` (also `QUARK_SHELL_MODE` and `shell_mode` in
  the saved config) for `run_shell`. `--allow-shell` is `ask`; `auto` runs
  commands without approval.
- `quark tui` asks for approval of each shell command in a dialog instead of
  the terminal prompt, which couldn't work while the TUI owns the terminal.
- Build and Plan modes. Plan offers only `read_file`, `list_dir` and
  `search_files`, refuses any other tool call before it runs, and tells the
  model to propose changes instead of making them. Switch with Tab or
  `/plan`/`/build` in the TUI, `/plan`/`/build` in the REPL, or start with
  `--plan`.
- Loop guards: at most 16 tool calls per response (more are all rejected,
  none run); tool calls with invalid JSON arguments get an error instead of
  crashing the turn, which stops after two corrections; an identical call
  with an identical result is flagged the second time and stops the turn
  the third.
- `--context-window` (also `QUARK_CONTEXT_WINDOW`, `context_window` in the
  saved config): compaction budget derived from the model's real context
  limit, leaving room for the reply.
- Compaction within a turn: older tool results are shortened to their
  beginning and end once the budget is exceeded. Single tool results over
  64,000 characters keep their beginning and end.
- `/compact [focus]` in the TUI steers the summary and reports history and
  total context tokens before and after; the TUI header shows the estimate.
- The TUI shows each tool call inside the reply as it runs, with its
  outcome; Esc stops a streaming reply and keeps the partial answer.
- `@path` attaches workspace files to a message (up to 8, through
  `read_file`), in the TUI and the REPL; the TUI suggests paths as you type.
- `/init [focus]` in the TUI and the REPL: the model investigates the
  workspace read-only and Quark saves the result as `QUARK.md` (or the
  existing `AGENTS.md`), refusing to save if nothing was read or the file
  changed meanwhile.
- Skills: `--skills-mode off|ask|auto` (default off) discovers
  `SKILL.md` folders in `~/.quark/skills`, `skills/` and `.agents/skills/`
  and offers a `load_skill` tool for their instructions and bundled files.
- MCP: `--mcp-mode off|ask|auto` (default off) starts the servers in
  `~/.quark/mcp.json` (stdio or Streamable HTTP) and offers their tools,
  within size limits; executed calls forget read evidence.
- `quark eval --live`: five reproducible tasks (targeted edit, read
  continuation, Plan boundaries, recovery after an external edit, `/init`)
  run against the configured model in temporary workspaces, reported as
  JSON.
- Read-only directories: `--read-dir DIR` (repeatable, also
  `QUARK_READ_DIRS` and `read_dirs` in the saved config) and `/read-dir
  [add|remove PATH]` in the TUI and REPL let the model read, list and search
  files outside the workspace without being able to change them.
- `read_file` accepts an `offset` (1-based line) so long files can be read
  in parts; truncated reads say which offset continues them.

### Security
- A project's `./.env` can now only set API keys and a few harmless
  preferences. Settings that grant capabilities (`QUARK_SHELL_MODE`,
  `QUARK_MCP_MODE`, `QUARK_SKILLS_MODE`, `QUARK_READ_DIRS`) or redirect API
  keys (`QUARK_BASE_URL`) are ignored with a warning; `~/.quark/.env` and the
  real environment are unaffected.

### Fixed
- Sessions load even when saved by a different Quark version: unknown fields are ignored, and unset ones are no longer written.
- The TUI no longer erases text the model wrote before a tool call; it stays above the tool line, in order.
- An error in the middle of a streamed reply is raised instead of being saved as the assistant's answer.
- Truncated replies no longer run half-formed tool calls.
- Compaction keeps images attached to the first kept message, and trimming old tool output no longer rewrites history on every request, which kept invalidating the prompt cache.
- The `quark chat` REPL survives Ctrl+C and provider errors in a turn.
- A `run_shell` timeout killed only the shell, leaving the processes it had
  started running. The whole process group is now killed, and Esc stops a
  running command the same way.
- Model requests gave up after 120 seconds without bytes, too short for slow
  local models. The default is now one hour (`--request-timeout`).
- `--compact-threshold 0` (disable compaction) no longer gets silently
  re-enabled the first time Quark detects the server's real context window.
- `read_file`'s partial-line continuation note could report a character
  range one past the line's own stated length.
- `quark eval --live`'s `init` task always reported zero invalid/repeated
  calls and evidence failures, regardless of what the investigation
  sub-agent actually did.
- The `web_search` CHANGELOG entry documented env vars (`QUARK_WEB_BACKEND`,
  `QUARK_WEB_BRAVE_KEY`) that don't match what the code reads
  (`QUARK_SEARCH_BACKEND`, `QUARK_BRAVE_API_KEY`); corrected below.
- `web_search`'s tool description and error messages were in Spanish,
  inconsistent with the rest of the English-only product.

### Changed
- Sessions are per workspace (`~/.quark/sessions/<folder>-<hash>/`), saved atomically with `600` permissions after every round; a corrupt file is set aside instead of crashing, and session names are validated. Old global sessions are left in place but not listed.
- `run_shell` and MCP servers no longer inherit provider API keys or `.env` values; MCP servers start in parallel; the `run_shell` default timeout is 120 s.
- Default Anthropic model is `claude-sonnet-5-5`.
- The TUI repaints streamed text at most every 80 ms instead of on every token.
- `edit_file` and `write_file` read the file back after writing and only
  report success if it holds exactly the requested content. Files are
  written as UTF-8 regardless of the system locale.
- Compaction counts the system prompt and tool schemas, keeps recent turns
  only while they fit ~20,000 tokens (always the last one), and asks for a
  more structured summary (paths, decisions, preferences, open work,
  verification).
- Turns that stop early (limits, repeated calls, cancellation) now end with
  an assistant message, so the next message keeps a valid history.
- `QUARK.md`/`AGENTS.md` is reread before every request (capped at 64KB)
  instead of once at startup.
- A turn may now take up to 32 rounds of tool calls (was 10), since reading
  before editing needs more of them.
- In `ask` mode with no terminal to ask (piped input, CI), shell commands
  are now rejected instead of silently approved. Use `--shell-mode auto`
  for scripted runs that need the shell.

## [0.3.0] - 2026-10-01

### Added
- `quark` with no subcommand now launches the interactive TUI by default
  (matching how `claude` behaves), falling back to the plain `quark chat`
  REPL if `textual` is somehow missing. `textual` is now a core
  dependency instead of the optional `[tui]` extra, so `pip install
  quark-ai` pulls it in automatically. `quark chat` and `quark tui` keep
  their existing behavior.
- In-session TUI commands: `/model`, `/compact`, and `/new`.
- Per-command approval for `run_shell`, instead of an all-or-nothing switch.
- `search_files` tool: recursive filename/content search confined to the
  workspace, filling the clearest gap against comparable minimal agents
  (no more relying on `read_file`/`list_dir` alone to find things in an
  unfamiliar codebase). Supports `mode` (filename/content/both, default
  both) and case-insensitive matching by default, skips common
  generated/vendor directories (`.git`, `node_modules`, `__pycache__`,
  `venv`, `dist`, `build`, caches, `.idea`, `.vscode`, ...) and symlinks,
  silently skips binary/unreadable files and files over 2MB for content
  search, and caps results at 200 with a truncation marker.
- `quark init`: interactive first-run setup wizard. Asks for provider,
  model (including a picker for locally pulled Ollama models), workspace,
  tool mode, and whether to allow `run_shell`, then saves non-secret
  answers to `~/.quark/config.json`. An entered API key is written to
  `~/.quark/.env` (mode 600) instead, never into the JSON config. Purely
  local file I/O and terminal prompts — no model call, no added token
  overhead.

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
