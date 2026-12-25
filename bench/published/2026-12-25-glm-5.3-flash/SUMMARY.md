# Benchmark results

- Date (UTC): 2026-12-25 02:32
- Platform: Linux 6.18.58.1-microsoft-standard-WSL2 (x86_64), Python 3.12.3
- quark-next: `quark 0.13.0` — args `--provider ollama --base-url http://127.0.0.1:8790/v1 --model glm-5.3-flash:cloud --context-window 131072 --max-tokens 32000 --request-timeout 600`
- claude-code: `2.1.358 (Claude Code)` — args ``
- codex: `codex-cli 0.180.0` — args ``
- opencode: `opencode v2.6.7` — args `--model bench/glm-5.3-flash:cloud`
- pi: `1.11.0` — args `--provider bench --model glm-5.3-flash:cloud`
- quark-momentum-next: `quark 0.13.0` — args `--provider ollama --base-url http://127.0.0.1:8790/v1 --model glm-5.3-flash:cloud --context-window 131072 --max-tokens 32000 --request-timeout 600 --momentum`
- Repetitions per agent and task: 10
- Each run's home: a fresh copy of `~/quark-bench2/home-m1`

Means per agent and task. *Solved* = every hidden test and every test in the workspace passes.
*Requests* = model round-trips of the main agent (subagent work is not included for any agent).
*Input tok* excludes the tokens the server served from its prompt cache (next column); '–' = not reported.

| Task | Agent | Solved | Requests | Tool calls | Input tok | Cache-read tok | Output tok | Seconds |
|---|---|---|---|---|---|---|---|---|
| expr-eval | claude-code | 8/10 | 15.1 | 21.2 | 32,378 | 301,594 | 13,860 | 83.4 |
| expr-eval | codex | 8/10 | – | 30.8 | 41,101 | 685,030 | 14,821 | 113.1 |
| expr-eval | opencode | 9/10 | 11.2 | 14.3 | 34,067 | 191,917 | 51,558 | 216.9 |
| expr-eval | pi | 2/10 | 5.3 | 8.2 | 14,424 | 74,822 | 32,973 | 151.2 |
| expr-eval | quark-momentum-next | 10/10 | 23.3 | 27.5 | 15,252 | 201,734 | 44,531 | 200.6 |
| expr-eval | quark-next | 10/10 | 11.6 | 15.5 | 10,146 | 70,246 | 31,778 | 138.2 |
| lru-ttl | claude-code | 3/3 | 11.7 | 13.7 | 22,535 | 179,243 | 7,667 | 36.7 |
| lru-ttl | codex | 2/3 | – | 28.7 | 35,319 | 493,184 | 12,104 | 74.4 |
| lru-ttl | opencode | 3/3 | 9.0 | 10.3 | 32,593 | 164,245 | 24,617 | 116.9 |
| lru-ttl | pi | 3/3 | 9.3 | 10.3 | 25,545 | 124,907 | 21,829 | 100.3 |
| lru-ttl | quark-momentum-next | 3/3 | 8.7 | 12.0 | 10,050 | 50,176 | 18,267 | 81.4 |
| lru-ttl | quark-next | 3/3 | 11.7 | 14.7 | 9,590 | 70,891 | 14,785 | 67.2 |
| query-engine | claude-code | 10/10 | 24.2 | 33.7 | 67,735 | 1,113,318 | 45,214 | 175.2 |
| query-engine | codex | 6/10 | – | 66.0 | 112,015 | 3,549,178 | 42,068 | 244.9 |
| query-engine | opencode | 7/10 | 30.9 | 36.6 | 51,194 | 1,197,709 | 104,951 | 437.8 |
| query-engine | pi | 1/10 | 5.3 | 7.4 | 12,316 | 127,418 | 35,784 | 175.9 |
| query-engine | quark-momentum-next | 4/10 | 56.1 | 59.4 | 54,546 | 1,666,189 | 90,980 | 414.1 |
| query-engine | quark-next | 8/10 | 59.4 | 63.9 | 51,244 | 1,758,547 | 88,808 | 401.4 |
| recon-bugs | claude-code | 3/3 | 10.3 | 18.7 | 21,989 | 156,011 | 6,164 | 30.2 |
| recon-bugs | codex | 3/3 | – | 14.7 | 28,476 | 226,688 | 9,327 | 63.6 |
| recon-bugs | opencode | 3/3 | 14.0 | 20.0 | 23,043 | 184,277 | 11,739 | 56.2 |
| recon-bugs | pi | 3/3 | 14.7 | 19.7 | 23,874 | 185,088 | 16,527 | 91.2 |
| recon-bugs | quark-momentum-next | 3/3 | 10.3 | 19.7 | 9,358 | 56,256 | 12,785 | 67.8 |
| recon-bugs | quark-next | 3/3 | 12.3 | 23.3 | 12,885 | 95,851 | 22,750 | 103.4 |
| tracker-priority | claude-code | 3/3 | 21.3 | 30.7 | 28,879 | 402,240 | 9,020 | 42.9 |
| tracker-priority | codex | 3/3 | – | 19.0 | 31,176 | 332,245 | 9,966 | 65.0 |
| tracker-priority | opencode | 3/3 | 18.0 | 28.7 | 28,923 | 320,085 | 15,509 | 59.7 |
| tracker-priority | pi | 3/3 | 14.3 | 20.0 | 22,909 | 202,795 | 16,081 | 91.1 |
| tracker-priority | quark-momentum-next | 3/3 | 27.0 | 39.7 | 22,259 | 356,117 | 26,204 | 136.9 |
| tracker-priority | quark-next | 3/3 | 14.7 | 26.3 | 13,642 | 122,048 | 15,255 | 64.2 |

| Agent | Solved overall | Timeouts |
|---|---|---|
| claude-code | 27/29 | 0 |
| codex | 22/29 | 0 |
| opencode | 25/29 | 0 |
| pi | 12/29 | 0 |
| quark-momentum-next | 23/29 | 0 |
| quark-next | 27/29 | 0 |

Measured at the proxy, the same way for every agent: all requests of the run, subagents' and
side requests included. *Fresh in* = prompt tokens not served from the cache; *Cut off* =
replies that hit the output limit; *Errors* = requests the server refused or failed.

| Task | Agent | Requests | Fresh in | Cached in | Output | Cut off | Errors |
|---|---|---|---|---|---|---|---|
| expr-eval | claude-code | 15.1 | 32,378 | 301,594 | 13,860 | 0 | 0 |
| expr-eval | codex | 31.8 | 41,101 | 685,030 | 14,821 | 0 | 0 |
| expr-eval | opencode | 12.2 | 34,854 | 191,942 | 51,732 | 10 | 63 |
| expr-eval | pi | 5.3 | 14,424 | 74,822 | 32,973 | 7 | 0 |
| expr-eval | quark-momentum-next | 23.3 | 15,252 | 201,734 | 44,531 | 5 | 10 |
| expr-eval | quark-next | 11.6 | 10,146 | 70,246 | 31,778 | 1 | 5 |
| lru-ttl | claude-code | 11.7 | 22,535 | 179,243 | 7,667 | 0 | 0 |
| lru-ttl | codex | 29.7 | 35,319 | 493,184 | 12,104 | 0 | 0 |
| lru-ttl | opencode | 10.0 | 33,359 | 164,245 | 24,741 | 0 | 11 |
| lru-ttl | pi | 9.3 | 25,545 | 124,907 | 21,829 | 0 | 0 |
| lru-ttl | quark-momentum-next | 8.7 | 10,050 | 50,176 | 18,267 | 0 | 0 |
| lru-ttl | quark-next | 11.7 | 9,590 | 70,891 | 14,785 | 0 | 2 |
| query-engine | claude-code | 24.2 | 67,735 | 1,113,318 | 45,214 | 1 | 0 |
| query-engine | codex | 67.1 | 112,015 | 3,549,178 | 42,068 | 0 | 0 |
| query-engine | opencode | 32.2 | 52,579 | 1,214,989 | 105,714 | 24 | 169 |
| query-engine | pi | 5.3 | 12,316 | 127,418 | 35,784 | 9 | 0 |
| query-engine | quark-momentum-next | 56.1 | 54,546 | 1,666,189 | 90,980 | 10 | 44 |
| query-engine | quark-next | 59.4 | 51,244 | 1,758,547 | 88,808 | 12 | 40 |
| recon-bugs | claude-code | 10.3 | 21,989 | 156,011 | 6,164 | 0 | 0 |
| recon-bugs | codex | 15.7 | 28,476 | 226,688 | 9,327 | 0 | 0 |
| recon-bugs | opencode | 15.0 | 23,648 | 184,277 | 11,798 | 0 | 15 |
| recon-bugs | pi | 14.7 | 23,874 | 185,088 | 16,527 | 0 | 0 |
| recon-bugs | quark-momentum-next | 10.3 | 9,358 | 56,256 | 12,785 | 0 | 3 |
| recon-bugs | quark-next | 12.3 | 12,885 | 95,851 | 22,750 | 0 | 3 |
| tracker-priority | claude-code | 21.3 | 28,879 | 402,240 | 9,020 | 0 | 0 |
| tracker-priority | codex | 20.0 | 31,176 | 332,245 | 9,966 | 0 | 0 |
| tracker-priority | opencode | 19.0 | 29,720 | 320,171 | 15,704 | 0 | 19 |
| tracker-priority | pi | 14.3 | 22,909 | 202,795 | 16,081 | 0 | 0 |
| tracker-priority | quark-momentum-next | 27.0 | 22,259 | 356,117 | 26,204 | 0 | 5 |
| tracker-priority | quark-next | 14.7 | 13,642 | 122,048 | 15,255 | 0 | 2 |

| Agent | Runs | Requests | Fresh in | Cached in | Output | Cut off | Errors |
|---|---|---|---|---|---|---|---|
| claude-code | 29 | 523 | 1,221,341 | 16,361,600 | 659,286 | 1 | 0 |
| codex | 29 | 1,185 | 1,816,070 | 45,498,432 | 663,076 | 0 | 0 |
| opencode | 29 | 576 | 1,134,515 | 16,075,392 | 1,731,196 | 34 | 277 |
| pi | 29 | 221 | 484,379 | 3,560,768 | 850,875 | 16 | 0 |
| quark-momentum-next | 29 | 932 | 822,982 | 20,066,880 | 1,526,872 | 15 | 62 |
| quark-next | 29 | 826 | 722,248 | 19,154,304 | 1,364,224 | 13 | 52 |

Momentum runs: criteria the model set and marked met, and Quark's own run of the model's check.

| Task | Runs with a goal | Criteria met | Check passed |
|---|---|---|---|
| expr-eval | 10 | 47/47 | 8/10 |
| lru-ttl | 3 | 13/13 | 3/3 |
| query-engine | 10 | 44/44 | 6/10 |
| recon-bugs | 3 | 14/14 | 3/3 |
| tracker-priority | 3 | 16/16 | 3/3 |

Per-run data: `results.jsonl`; agent output: `logs/` (Quark's full conversation in `logs/*.session.json`); final changes: `diffs/`.
