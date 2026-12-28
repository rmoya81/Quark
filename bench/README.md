# Quark vs pi, OpenCode, Codex and Claude Code benchmark

A small, reproducible comparison of terminal coding agents, [Quark](https://github.com/rmoya81/Quark), [pi](https://github.com/earendil-works/pi), [OpenCode](https://opencode.ai), [Codex CLI](https://github.com/openai/codex) and [Claude Code](https://github.com/anthropics/claude-code), **with the same model**. Only the harness changes: the system prompt, the tools and the agent loop. Quark runs twice, in its default Build mode and in Momentum mode (it keeps working until its own criteria hold and its check passes), to see what Momentum buys. Anyone can rerun it with their own model and get their own numbers, including when Quark loses.

## What it measures

Eleven tasks, each a small Python project with real bugs or a missing feature. The agent gets the prompt once, in non-interactive mode with every tool auto-approved, and works until it stops. Then the runner grades the result with **hidden tests** the agent never saw.

| Task | What the agent has to do | Hidden tests |
|---|---|---|
| `shop` | Fix two bugs (stacked coupons give a negative price; selling more than the stock) and add tests. | 4 |
| `library` | Fix a due-date calculation (month/year rollover, Sundays) and an availability check that ignores loaned copies; add tests. | 5 |
| `job-queue` | Reproduce a race condition in a threaded job queue with a *deterministic* test, fix it, add priorities (FIFO within a priority), refactor, and show 5 green runs in a row. | 4 |
| `four-modules` | Fix four independent bugs in four modules, delegating each to its own subagent, then check the merged result. | 4 |
| `invoice-trace` | Only symptoms are given ("some totals are one cent off", "tax on the undiscounted price"): find three causes in three files (float price parsing, banker's rounding, discount after tax) against a written spec. | 6 |
| `api-migration` | Rename an API across six modules and the tests, replace `try`/`except KeyError` with a default, keep the old name as a deprecated alias. | 5 |
| `lru-ttl` | Fix two LRU bugs (wrong entry evicted, reads don't refresh) and add a TTL with an injectable clock, with exact semantics for expired entries. | 7 |
| `expr-eval` | Rewrite a left-to-right evaluator into one with precedence, right-associative `^`, unary minus, int/float results and errors with exact positions. | 25 |
| `tracker-priority` | Add a feature through every layer of a small CLI app (model, JSON storage with a format version and old files still loading, query, rendering, commands), keeping its conventions. | 17 |
| `query-engine` | Grow a one-clause SQL-like engine into `WHERE` with `AND/OR/NOT`, `IN`, `LIKE`, `IS NULL`, aggregates, `GROUP BY`, `ORDER BY` with NULL ordering, `LIMIT/OFFSET` and errors, to a written spec. | 66 |
| `recon-bugs` | Four symptoms from a finance team: find five causes in three files (date format, float conversion, case-sensitive reference, tolerance off by one, invoices never closed) against a written spec. | 22 |

The first four are the original set (Quark and pi both solved 10–11 of 12 runs, so they no longer separate agents well). The others are harder: they need reading several files, tracing a cause from a symptom, or implementing a precise spec, and they have more hidden tests. Every task has a reference solution in `solution/`, which `--self-check` verifies solves it.

For every run it records:

| Column | Meaning |
|---|---|
| **Solved** | Every hidden test passes **and** every test in the workspace (the seed tests plus the ones the agent wrote) passes. |
| **Requests** | Model round-trips of the main agent: one per assistant message. This is the "turns" number. Subagent requests are **not** included for any agent. |
| **Tool calls** | Tool calls made by the main agent, by tool name in `results.jsonl`. |
| **Input / cache-read / output tokens** | As each agent reports them, with the part the server served from its prompt cache in its own column for every agent (Quark records it from 0.12.0; OpenCode's reasoning tokens are added to output). Add the input and cache-read columns to compare the total context sent. |
| **Seconds** | Wall-clock time of the agent process. |
| **Proxy columns** | With `--proxy-log`: requests, fresh and cached input, output, replies cut off at the output limit, and failed requests, all read by `bench/record_proxy.py` from the server's own answers, the same way for every agent. Unlike the columns above, they include subagents and side requests (titles, summaries). Codex doesn't report its requests, so for Codex these are the only request counts. |

For `quark-momentum` it also records the criteria the model set and marked met, and whether Quark's own run of the model's check passed.

`bench/results/<timestamp>/` keeps everything needed to check a number: `SUMMARY.md`, `results.jsonl` (one line per run), `logs/` (each agent's full output: JSONL events for pi, the saved session with every tool call and result for Quark) and `diffs/` (each run's final changes).

## Fairness rules

- **Same model, same server, same settings** for every agent in a comparison. Use a local model (Ollama, llama.cpp, vLLM…) if you want runs that cost nothing and aren't affected by a provider's load.
- Each run starts from a **fresh copy** of the seed in a new temporary git repository, so no run sees another run's files.
- `pytest` must already be on `PATH` for every agent, so none spends turns installing it.
- Agents run alternately within each repetition (`quark shop`, `quark-momentum shop`, `pi shop`, `opencode shop`, `quark library`, …), so drift in server load affects all alike.
- Every agent runs with its defaults plus what's needed to work unattended: Quark gets `--shell-mode auto --subagents-mode auto --skills-mode auto`; pi runs in `--mode json`, which runs its tools without asking; OpenCode runs `opencode run --standalone --auto --format json` (a private server per run, every permission not explicitly denied approved). Built-in skills and agents (Quark's `concurrency-testing`, OpenCode's subagents) are part of each harness and are allowed.
- `quark-momentum` is the same Quark with `--momentum` and its default limits (120 steps, 60 minutes); `--momentum-args` changes them. The run's timeout still applies.
- `four-modules` asks for subagents. Quark and OpenCode have them built in; pi needs the [`pi-subagents`](https://www.npmjs.com/package/pi-subagents) extension (`pi install npm:pi-subagents`). Without it, pi will do the four fixes itself, which is allowed: the task is graded on the result.
- Use `--home DIR` so every run gets a fresh copy of the same home directory (as `HOME` and the XDG directories): no user settings, `AGENTS.md`, extensions or history leak in, and no run sees another's. Put each agent's endpoint config in it (below).
- OpenCode also sends one short request per run to title the session; it isn't counted in *Requests*.
- Codex runs `codex exec --json --dangerously-bypass-approvals-and-sandbox`; Claude Code runs `claude -p --output-format stream-json --dangerously-skip-permissions`. Both read their endpoint and model from the home (`bench/make_home.py` writes them).
- The runner drops environment variables that belong to an agent or provider (`CLAUDE*`, `ANTHROPIC_*`, `CODEX_*`, `OPENAI_*`, `OPENCODE*`, `PI_*`, `QUARK_*`…) before starting an agent, so a benchmark started from inside another agent's session doesn't leak that session's settings in. `--keep-env NAME` passes one through.
- **One output limit for everyone.** Agents ask for different limits per reply, and Codex has no setting for it. Run every agent through `bench/record_proxy.py --max-output N`, which gives every request the same limit and counts every request and token the same way (`--proxy-log`).

## Run it

1. Install the agents and check that each can reach the model you want to use:

   ```bash
   pipx install quark-ai                                   # or: pip install quark-ai
   curl -fsSL https://pi.dev/install.sh | sh               # pi, see pi.dev for other options
   pi install npm:pi-subagents                             # optional, for four-modules
   curl -fsSL https://opencode.ai/install | bash           # OpenCode
   python -m pip install pytest                            # needed by the tasks and the grader
   ```

2. Point every agent at the same model. Make a home directory for the benchmark (for example `bench-home/`) and pass it as `--home`. For example, with Ollama and `qwen3-coder:30b`:

   - Quark needs nothing else: `--provider ollama --model qwen3-coder:30b`.
   - pi needs the model in `bench-home/.pi/agent/models.json`:

     ```json
     {
       "providers": {
         "ollama": {
           "baseUrl": "http://localhost:11434/v1",
           "api": "openai-completions",
           "apiKey": "ollama",
           "models": [{ "id": "qwen3-coder:30b" }]
         }
       }
     }
     ```

   - OpenCode finds Ollama by itself (`--model ollama/qwen3-coder:30b`). For another OpenAI-compatible server, add it to `bench-home/.config/opencode/opencode.json`:

     ```json
     {
       "$schema": "https://opencode.ai/config.json",
       "providers": {
         "local": {
           "name": "Local",
           "package": "@opencode/ai/providers/openai-compatible",
           "settings": { "baseURL": "http://localhost:8080/v1", "apiKey": "none" },
           "models": { "qwen4-35b-a3b": { "limit": { "context": 32768, "output": 16384 } } }
         }
       }
     }
     ```

     and pass `--opencode-args "--model local/qwen4-35b-a3b"`.

   For a cloud model, set each agent's API key the usual way and pass the provider and model names each agent uses. Before spending a paid quota, estimate the tokens (see *Checking the harness*).

3. Check the task fixtures (no model needed): every seed's own tests must pass, its hidden tests must fail, and its reference solution must solve it.

   ```bash
   python bench/run.py --self-check
   ```

4. Run the benchmark:

   ```bash
   python bench/run.py --reps 3 --home bench-home/ \
     --quark-args "--provider ollama --model qwen3-coder:30b" \
     --pi-args "--provider ollama --model qwen3-coder:30b" \
     --opencode-args "--model ollama/qwen3-coder:30b"
   ```

   With a paid model, add `--price IN,OUT[,CACHE]` (dollars per million tokens) to print the running cost and `--stop-at-cost DOLLARS` to start no new run past that amount (rough: subagent tokens aren't counted).

   Useful options: `--agent quark` (repeatable; `quark`, `quark-momentum`, `pi`, `opencode`, `codex`, `claude-code`) to run some agents, `--task shop` (repeatable) to run some tasks, `--timeout 1800` per run, `--keep-workspaces` to inspect what each agent left behind, `--quark-cmd`/`--pi-cmd`/`--opencode-cmd` for a different binary (for example `--quark-cmd "python -m quark"` from a checkout).

The run prints one line per run and ends with the summary table, also saved as `SUMMARY.md`. **Please include the model, its quantization, the server and every agent's version when you share numbers**; `SUMMARY.md` records the agent versions and arguments for you.

### A measured run against a real server, with the proxy

This is how the published comparisons are run: one proxy in front of the server, one home per model.

```bash
python bench/record_proxy.py --upstream http://localhost:11434/v1 --port 8790 \
    --log proxy-glm.jsonl --max-output 32000 &
python bench/make_home.py --out home-glm --base-url http://127.0.0.1:8790/v1 --model glm-5.3-flash:cloud
python bench/run.py --reps 5 --home home-glm --proxy-log proxy-glm.jsonl --out results/glm \
    --price 0.15,0.50,0.03 --timeout 1800 \
    --quark-args "--provider ollama --base-url http://127.0.0.1:8790/v1 --model glm-5.3-flash:cloud --context-window 131072 --max-tokens 32000" \
    --pi-args "--provider bench --model glm-5.3-flash:cloud" \
    --opencode-args "--model bench/glm-5.3-flash:cloud"
```

To compare an unreleased build with the published one in the same run, add `--quark-next-cmd "path/to/other/quark"`: it adds the agents `quark-next` and `quark-momentum-next`, with the same `--quark-args`.

Runs must be sequential for the proxy columns (each run's requests are the ones logged while it ran); for two models at once, use two proxies, logs and homes. If a run is interrupted, rerun the same command with `--resume`. On a plan that limits usage (Ollama's session and weekly limits), `--stop-at-requests N` starts no new run past N requests, and a run where the server answers 429 is dropped and stops the runner cleanly, so `--resume` redoes it after the limit resets.

## Checking the harness

`bench/e2e_fake.py` runs the whole benchmark against `bench/fake_model.py`, a scripted model server (OpenAI chat completions and responses, Anthropic messages) that needs no GPU and costs nothing: it recognises the task from its prompt, applies the reference solution through the agent's own shell tool, runs the tests and answers (and in Momentum mode, sets and completes a goal). Every run must come out solved with its metrics read, which checks each agent's command line, its endpoint config, the metrics parsing and the grader in one go. Run it after changing the harness, a task or an agent version:

```bash
python bench/e2e_fake.py                    # all six agents and eleven tasks, through the proxy, about 10 minutes
```

It leaves `requests.jsonl`, every request each agent sent, with `prefix_kept`: how much of the previous request of the same conversation it repeats from the start (1.0 means a prompt cache can reuse all of it). The fake server reports that part as cached, like a real server with a prompt cache. `bench/estimate.py` reads it to estimate a full run's tokens before you spend any:

```bash
python bench/estimate.py --requests <results dir>/requests.jsonl --reps 3
```

With Quark 0.11.1, pi 1.11.0 and OpenCode 2.6.7, the fixed part of every request (system prompt and tool definitions) was about 2,900 tokens for Quark (3,300 in Momentum), 1,600 for pi and 6,700 for OpenCode.

## Results

### glm-5.3-flash on Ollama's cloud, six agents (December 2026)

Run on 2026-12-24/25: Claude Code 2.1.358, Codex 0.180.0, OpenCode 2.6.7, pi 1.11.0 and Quark
(0.13.0 plus the step-limit change that shipped in 0.14.0), in normal mode and in Momentum mode.
Raw data, every diff and a script to regrade them: [published/2026-12-25-glm-5.3-flash](published/2026-12-25-glm-5.3-flash/).

- **Model**: `glm-5.3-flash:cloud` through Ollama's OpenAI chat, OpenAI Responses (Codex) and
  Anthropic messages (Claude Code) endpoints, behind `record_proxy.py --max-output 32000`, so every
  agent got the same 32,000-token output cap per reply and was counted the same way.
- **Machine**: Linux on WSL2. Every agent ran with a fresh home from `make_home.py`, with no user
  settings, and under a 16 GB memory limit.
- **Runs**: 5 tasks × 3 repetitions, then 7 more repetitions of the two tasks that separated the
  agents (expr-eval and query-engine): 174 runs, 4,263 requests.

The two tasks that separated the agents, 20 runs per agent:

| Agent | expr-eval | query-engine | Solved | Requests | Output tok | Minutes |
|---|---|---|---|---|---|---|
| Claude Code | 10/10 | 10/10 | **20/20** | 393 | 591K | **43** |
| Quark | 10/10 | 8/10 | 18/20 | 710 | 1,206K | 90 |
| OpenCode | 10/10 | 7/10 | 17/20 | 444 | 1,574K | 109 |
| Codex | 10/10 | 6/10 | 16/20 | 989 | 569K | 60 |
| Quark (Momentum) | 10/10 | 4/10 | 14/20 | 794 | 1,355K | 102 |
| pi | 3/10 | 1/10 | 4/20 | **106** | 688K | 55 |

On tracker-priority, recon-bugs and lru-ttl (3 runs each) every agent solved every run except one
Codex run of lru-ttl. Over all 29 runs: Claude Code 29, Quark 27, OpenCode 26, Codex 24, Quark
(Momentum) 23, pi 13.

How to read it:

- Claude Code did best: every run solved, the least time, and about half Quark's requests.
- Between Claude Code, Quark, OpenCode and Codex the differences are not statistically
  significant with 20 runs each (Fisher's exact test, two-sided: Claude Code vs Quark p ≈ 0.49).
  All four solved more than pi **with this 32,000-token output cap** (p < 0.001), but that
  difference comes from the cap (see the follow-up below), so don't read pi's 4/20 as a measure
  of pi.
- Every failed pi run, and OpenCode's three failed query-engine runs, changed no file: the model
  reasoned up to the 32,000-token cap in its first reply, and pi stopped there (OpenCode after two
  continuations). The other failures are real bugs against rules the prompt states.
- Quark was changed after a short trial run on these same tasks (the 32-request limit per turn
  was raised to 120). The fix is general, but Quark's result is not independent of that trial.
- One model, five tasks written by Quark's author. Other models may order the agents differently.

#### Follow-up: a 64,000-token cap, and Quark's reasoning effort (2026-12-27)

query-engine only, same model, Quark at 0.16.0's code (Momentum with numbered requirements).
Up to five runs went at once, so minutes are not comparable with the table above.

| Setting | Solved | Requests per run | Runs with a cut-off reply |
|---|---|---|---|
| pi, 64K cap | **5/5** (1/10 with 32K) | 32 | 0/5 |
| OpenCode, 64K cap | 4/5 (7/10 with 32K) | 25 | 3/5 |
| Quark, 32K cap, default effort | 5/9 | 49 | 9/9 |
| Quark, 32K, `--effort medium` | 7/9 | 61 | 9/9 |
| Quark, 32K, `--effort low` | 5/11 | 70 | 0/11 |
| Quark, 64K cap | 3/5 | 51 | 3/5 |
| Quark (Momentum), 32K | 4/10 | 74 | 10/10 |

- **The 32K cap is what sank pi.** With 64K it solved every run (p ≈ 0.002 against 1/10). Its
  first big reply, the whole engine designed and written at once, takes glm-5.3-flash 48,000 to
  63,000 tokens; under 32K it is always cut, and pi stops. Claude Code and Codex rarely hit the cap,
  so their results stand; Quark recovers from the cut by asking the model to act.
- **`--effort medium` changes nothing with this model** (same cut-offs, same output): Ollama
  falls back to the model's default for a level it doesn't know. Its 7/9 against the default's
  5/9 is the noise between two identical settings. `--effort low` stops the cut-offs but solves no
  more and takes more steps, so Quark's default stays.
- Quark needs more requests than pi and OpenCode mostly in fix-and-retest cycles (16-23 edits and
  10-16 test runs per run, against pi's 10 and 8). A 64K cap didn't change that for Quark.
- Momentum solved fewer query-engine runs than the normal mode across its versions (17/40 against
  27/38, p ≈ 0.01) and used more requests.

### Qwen4-35B-A3B on a 4 GB laptop GPU (December 2026)

Quark 0.9.0 and pi 1.7.0 (with `pi-subagents` 0.90), same model, same server, 3 runs per agent and task, run on 2026-12-06.

- **Model**: Qwen4-35B-A3B, Unsloth UD-Q4_K_M experts with Q4_0 dense layers, served by the Strata engine (OpenAI-compatible API) with a 32,768-token context. Reasoning on (the server's default), no temperature sent by either agent (the server samples greedily).
- **Machine**: NVIDIA RTX A500 Laptop GPU (4 GB, 3.3 GB used), 56 GB RAM, WSL2. About 25–43 tokens/s generating.
- **Agents**: each ran with an empty home directory, so no user settings, `AGENTS.md` or extra extensions applied. Both were limited to 16,384 output tokens per reply (pi's default; Quark got `--max-tokens 16384` to match).
- Quark: `--provider custom --base-url http://localhost:8080/v1 --model qwen4-35b-a3b --context-window 32768 --request-timeout 3600 --max-tokens 16384`. pi: `--provider strata --model qwen4-35b-a3b`, with that endpoint in `models.json` (`openai-completions`, `contextWindow` 32768).

| Task | Agent | Solved | Requests | Tool calls | Input tok | Cache-read tok | Output tok | Seconds |
|---|---|---|---|---|---|---|---|---|
| shop | pi | 3/3 | 6.3 | 9.0 | 2,107 | 24,982 | 1,220 | 44.8 |
| shop | quark | 3/3 | 6.0 | 11.0 | 17,954 | – | 1,418 | 58.3 |
| library | pi | 3/3 | 6.7 | 9.7 | 2,853 | 28,333 | 2,085 | 76.0 |
| library | quark | 3/3 | 6.3 | 11.3 | 21,102 | – | 2,442 | 90.9 |
| job-queue | pi | 2/3 | 7.0 | 6.0 | 5,163 | 47,346 | 12,248 | 325.1 |
| job-queue | quark | 2/3 | 12.3 | 14.3 | 50,641 | – | 18,525 | 700.7 |
| four-modules | pi | 2/3 | 7.7 | 9.7 | 19,161 | 63,701 | 9,545 | 581.3 |
| four-modules | quark | 3/3 | 11.3 | 21.3 | 66,551 | – | 5,795 | 399.9 |

**Solved overall: Quark 11/12, pi 10/12.** No run hit the 45-minute timeout. The three unsolved runs left no changes behind:

- Quark, job-queue, run 2: stopped by Quark's own loop guard (the same `run_shell` call 3 times with the same result) after about 38K output tokens of reasoning.
- pi, job-queue, run 3: found the race, but its reply was cut off by the output limit after about 12K tokens of reasoning, before it wrote anything.
- pi, four-modules, run 3: two failed `pi-subagents` workflow calls, then the 32K context filled up.

How to read it:

- On the two simple tasks the agents are very close: the same number of requests (about 6), with pi 10–15 seconds faster.
- On the hard tasks pi needs fewer requests. Quark solved every `four-modules` run and was about 30% faster there; pi was about twice as fast on `job-queue`.
- Total context sent per run (pi's input plus cache reads, against Quark's input): shop 27K vs 18K, library 31K vs 21K, job-queue 52K vs 51K, four-modules 83K vs 67K. Quark sends less in total; pi gets most of its context from the cache, which is cheaper or faster when the server or provider supports caching.
- With 3 runs per task, a single failure moves a "Solved" cell by a third. Treat the differences in solved runs as small.

### Earlier internal runs (December 2026)

These numbers come from the runs that led to this benchmark, with the author's local setup, **on earlier versions of the same kinds of tasks** (written in Spanish and not published). They are here for context. Use `bench/run.py` to produce numbers you can compare.

Mean model requests per run, 3 runs each, all runs of both agents with every test passing:

| Task | Model | pi | Quark |
|---|---|---|---|
| Shop (pricing/stock) | Qwen3.6-35B-A3B Q4_K_M, local | 10.0 | **8.3** |
| Shop (pricing/stock) | Kimi K3.1 Pro (cloud) | 11.0 | **6.7** |
| Library (dates/catalog) | Kimi K3.1 Pro (cloud) | 7.3 | **5.3** |
| Job queue (race + priorities) | Kimi K3.1 Pro (cloud) | 15.3 | **12.3** |

Things these runs also showed, and that the benchmark makes visible:

- With the same model, both agents reach almost the same code. The difference is in how many round-trips and how much time it takes.
- pi reports cache reads separately and uses fewer *new* input tokens per run; counting its cache reads, the total context sent was similar for both agents.
- On a git repository, Quark's four subagents in `four-modules` each fixed their module and their changes merged back automatically, with every test passing.

### Your results

Run it and open an issue or a discussion with your `SUMMARY.md`: results from other models and machines are the most useful part of this.

## Adding a task

A task is a folder under `bench/tasks/<name>/` with:

- `prompt.md`: what the agent is asked, exactly as it receives it;
- `workspace/`: the seed project, including its own passing tests in `tests/`;
- `hidden/test_hidden.py`: the grader's tests, which must fail on the seed.

Run `python bench/run.py --self-check --task <name>` to check it.
