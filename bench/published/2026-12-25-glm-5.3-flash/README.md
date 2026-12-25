# glm-5.3-flash, six agents, December 2026

The raw data behind the "glm-5.3-flash on Ollama's cloud" results in [bench/README.md](../../README.md#results).

- `results.jsonl`: one line per run (174 runs). `solved` is the verdict at the time of the run;
  six expr-eval runs of batch A were graded before the hidden tests accepted a second reading of
  `* 3` (see below). `proxy` holds the requests and tokens the recording proxy saw during that run.
- `diffs/`: every run's change to its workspace (`<agent>-<task>-<rep>.diff`), failed runs
  included. Hidden tests are not in the diffs.
- `proxy.jsonl`: every request the proxy forwarded (time, API, status, tokens, stop reason; no
  prompts or replies). It has 16 more requests than the runs add up to: connection checks before
  the runs and one pi run that was thrown away (see below).
- `SUMMARY.md`, `meta.json`: what `run.py` wrote, with verdicts as they were at the time.

Check the verdicts yourself, with the current hidden tests:

```bash
python bench/regrade.py bench/published/2026-12-25-glm-5.3-flash
```

It applies each diff to a fresh copy of the task and grades it as `run.py` does. It reports the
six expr-eval runs whose verdict changed, and the table in bench/README.md.

Things to know:

- **Two batches.** Batch A: 5 tasks × 3 repetitions × 6 agents. Batch B: repetitions 4 to 10 of
  expr-eval and query-engine only, the two tasks that separated the agents. Same setup, same
  prompts, same agent versions.
- **One run thrown away.** In batch A, a program pi wrote during expr-eval run 3 used about 47 GB
  of memory and stopped the machine. That run was discarded and run again from scratch under a
  16 GB memory limit, which then applied to every following run.
- **Hidden test changed after batch A.** expr-eval asks for the position `len(text)` "for a
  missing operand or `)` at the end". Six runs by four agents read that as also covering `* 3`
  (operand missing at the start); the test expected the position of `*`. Both readings are fair,
  so the test now accepts both. The prompt didn't change, so batch B ran under the same words.
- **Quark build.** `quark-next` and `quark-momentum-next` are Quark 0.13.0 plus commit 4515353
  (120 model requests per turn instead of 32; shell edits count as progress), which shipped in
  0.14.0 as 5d0f12a. That change was made after a short trial run on these same tasks.
- **Codex** doesn't report its request count, so its `requests` field is empty; the proxy's count
  is in `proxy.requests`.
