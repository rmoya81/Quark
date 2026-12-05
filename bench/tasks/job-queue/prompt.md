`jobqueue/` is a small multi-threaded job queue (tests in `tests/`). Users report that after a batch finishes, `JobQueue.completed` is sometimes lower than the number of jobs that actually ran.

1. Write a test that reproduces this race condition **deterministically** (it must fail every time on the current code, not just sometimes).
2. Fix the race.
3. Add priorities: `submit(fn, priority=0)`; higher priority jobs run first, and jobs with the same priority run in submission order (FIFO). Existing calls to `submit(fn)` must keep working.
4. Refactor where it helps readability, without changing the public API.
5. Show the suite is not flaky: run `python -m pytest -q` five times in a row and make sure it passes every time.
