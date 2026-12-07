# Quark vs pi benchmark

A small, reproducible comparison of two terminal coding agents, [Quark](https://github.com/rmoya81/Quark) and [pi](https://github.com/earendil-works/pi), **with the same model**. Only the harness changes: the system prompt, the tools and the agent loop. Anyone can rerun it with their own model and get their own numbers.

## What it measures

Four tasks, each a small Python project with real bugs. The agent gets the prompt once, in non-interactive mode with every tool auto-approved, and works until it stops. Then the runner grades the result with **hidden tests** the agent never saw.

| Task | What the agent has to do | Hidden tests |
|---|---|---|
| `shop` | Fix two bugs (stacked coupons give a negative price; selling more than the stock) and add tests. | 4 |
| `library` | Fix a due-date calculation (month/year rollover, Sundays) and an availability check that ignores loaned copies; add tests. | 5 |
| `job-queue` | Reproduce a race condition in a threaded job queue with a *deterministic* test, fix it, add priorities (FIFO within a priority), refactor, and show 5 green runs in a row. | 4 |
| `four-modules` | Fix four independent bugs in four modules, delegating each to its own subagent, then check the merged result. | 4 |

For every run it records:

| Column | Meaning |
|---|---|
| **Solved** | Every hidden test passes **and** every test in the workspace (the seed tests plus the ones the agent wrote) passes. |
| **Requests** | Model round-trips of the main agent: one per assistant message. This is the "turns" number. Subagent requests are **not** included for either agent. |
| **Tool calls** | Tool calls made by the main agent, by tool name in `results.jsonl`. |
| **Input / cache-read / output tokens** | As each agent reports them. pi reports cache reads separately; Quark doesn't, so its input count already includes everything it sent. Add pi's input and cache-read columns to compare the total context sent. |
| **Seconds** | Wall-clock time of the agent process. |

`bench/results/<timestamp>/` keeps everything needed to check a number: `SUMMARY.md`, `results.jsonl` (one line per run), `logs/` (each agent's full output: JSONL events for pi, the saved session with every tool call and result for Quark) and `diffs/` (each run's final changes).

## Fairness rules

- **Same model, same server, same settings** for both agents in a comparison. Use a local model (Ollama, llama.cpp, vLLM…) if you want runs that cost nothing and aren't affected by a provider's load.
- Each run starts from a **fresh copy** of the seed in a new temporary git repository, so no run sees another run's files.
- `pytest` must already be on `PATH` for both agents, so neither spends turns installing it.
- Agents run alternately within each repetition (`quark shop`, `pi shop`, `quark library`, …), so drift in server load affects both alike.
- Both agents run with their defaults plus what's needed to work unattended: Quark gets `--shell-mode auto --subagents-mode auto --skills-mode auto`; pi runs in `--mode json`, which runs its tools without asking. Quark's built-in skills (such as `concurrency-testing`) are part of its harness and are allowed.
- `four-modules` asks for subagents. Quark has them built in (`spawn_agent`); pi needs the [`pi-subagents`](https://www.npmjs.com/package/pi-subagents) extension (`pi install npm:pi-subagents`). Without it, pi will do the four fixes itself, which is allowed: the task is graded on the result.

## Run it

1. Install both agents and check that both can reach the model you want to use:

   ```bash
   pipx install quark-ai                                   # or: pip install quark-ai
   curl -fsSL https://pi.dev/install.sh | sh               # pi, see pi.dev for other options
   pi install npm:pi-subagents                             # optional, for four-modules
   python -m pip install pytest                            # needed by the tasks and the grader
   ```

2. Point both agents at the same model. For example, with Ollama and `qwen3-coder:30b`:

   - Quark needs nothing else: `--provider ollama --model qwen3-coder:30b`.
   - pi needs the model in `~/.pi/agent/models.json`:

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

   For a cloud model, set each agent's API key the usual way and pass the provider and model names each agent uses.

3. Check the task fixtures (no model needed): every seed's own tests must pass and its hidden tests must fail.

   ```bash
   python bench/run.py --self-check
   ```

4. Run the benchmark:

   ```bash
   python bench/run.py --reps 3 \
     --quark-args "--provider ollama --model qwen3-coder:30b" \
     --pi-args "--provider ollama --model qwen3-coder:30b"
   ```

   Useful options: `--agent quark` or `--agent pi` to run one agent, `--task shop` (repeatable) to run some tasks, `--timeout 1800` per run, `--keep-workspaces` to inspect what each agent left behind, `--quark-cmd`/`--pi-cmd` for a different binary (for example `--quark-cmd "python -m quark"` from a checkout).

The run prints one line per run and ends with the summary table, also saved as `SUMMARY.md`. **Please include the model, its quantization, the server and both agents' versions when you share numbers**; `SUMMARY.md` records the agent versions and arguments for you.

## Results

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
