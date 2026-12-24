`tracker/` is a small to-do tracker: tasks are stored in a JSON file and used from the command line (`python -m tracker`, tests in `tests/`). Add task priorities, following these rules exactly:

1. `Task` gets a `priority` field: one of `"low"`, `"normal"`, `"high"`, default `"normal"`. Any other value raises `ValueError` when the task is created.
2. Storage keeps the priority of each task under the key `"priority"`. Files are now written with `"version": 2`. Files written by the current version (`"version": 1`, no `"priority"` keys) still load, with every task at `"normal"`. Loading a file whose version is higher than 2 raises `StorageError`.
3. `add` takes `--priority {low,normal,high}` (also `-p`). A new command `prio ID LEVEL` sets the priority of an existing task and prints `updated ID`, like `done` and `tag`; an unknown id prints `error: no task ID` to stderr and returns 1, like they do. In `add --priority`, `prio` and `list --priority`, a level other than the three is a usage error: argparse prints it and exits with code 2.
4. `list` shows high-priority tasks first, then normal, then low; within a priority, the current order (due date, tasks without one last, then id). `list --priority LEVEL` shows only tasks with that priority, and combines with `--tag` and `--all`.
5. A high-priority task is shown with `!` between the checkbox and the id: `[ ] ! 3 Pay rent (due 2027-01-05) #home`. Normal and low tasks look exactly as they do now.

Keep the existing behaviour and public names (`Task`, `load`, `save`, `StorageError`, `tracker.cli.main`, `tracker.render.format_task`). Add tests for every rule in `tests/`, run `python -m pytest -q` and make sure everything passes.
