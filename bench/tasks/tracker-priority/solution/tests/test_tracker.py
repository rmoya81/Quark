import json
from datetime import date

import pytest

from tracker import StorageError, Task, load, save
from tracker.cli import main
from tracker.render import format_task


def run(tmp_path, capsys, *argv):
    code = main(["--file", str(tmp_path / "tasks.json"), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_task_validation():
    with pytest.raises(ValueError):
        Task(id=1, title="  ")
    assert Task(id=1, title="x", tags=["B", "a", "b"]).tags == ["a", "b"]


def test_round_trip(tmp_path):
    path = tmp_path / "t.json"
    save(path, [Task(id=1, title="Pay rent", due=date(2027, 1, 5), tags=["home"])])
    [task] = load(path)
    assert task.title == "Pay rent" and task.due == date(2027, 1, 5) and task.tags == ["home"]
    assert json.loads(path.read_text())["version"] == 2


def test_bad_file(tmp_path):
    path = tmp_path / "t.json"
    path.write_text("[1, 2]")
    with pytest.raises(StorageError):
        load(path)


def test_render():
    assert format_task(Task(id=3, title="Pay rent", due=date(2027, 1, 5), tags=["home"])) == "[ ] 3 Pay rent (due 2027-01-05) #home"
    assert format_task(Task(id=4, title="Call", done=True)) == "[x] 4 Call"
    assert format_task(Task(id=4, title="Call", priority="high")) == "[ ] ! 4 Call"


def test_priority_rules(tmp_path, capsys):
    with pytest.raises(ValueError):
        Task(id=1, title="x", priority="urgent")
    path = tmp_path / "tasks.json"
    path.write_text(json.dumps({"version": 1, "tasks": [{"id": 1, "title": "old", "done": False, "tags": [], "due": None}]}))
    assert load(path)[0].priority == "normal"
    run(tmp_path, capsys, "add", "new", "-p", "high")
    run(tmp_path, capsys, "prio", "1", "low")
    assert run(tmp_path, capsys, "list")[1].splitlines() == ["[ ] ! 2 new", "[ ] 1 old"]
    assert run(tmp_path, capsys, "list", "--priority", "low")[1].splitlines() == ["[ ] 1 old"]
    assert run(tmp_path, capsys, "prio", "9", "low")[2].strip() == "error: no task 9"
    path.write_text(json.dumps({"version": 3, "tasks": []}))
    with pytest.raises(StorageError):
        load(path)


def test_cli_flow(tmp_path, capsys):
    assert run(tmp_path, capsys, "add", "B", "--due", "2027-02-01")[0] == 0
    assert run(tmp_path, capsys, "add", "A", "--due", "2027-01-01", "--tag", "home")[0] == 0
    run(tmp_path, capsys, "add", "C")
    code, out, _ = run(tmp_path, capsys, "list")
    assert out.splitlines() == [
        "[ ] 2 A (due 2027-01-01) #home",
        "[ ] 1 B (due 2027-02-01)",
        "[ ] 3 C",
    ]
    run(tmp_path, capsys, "done", "2")
    assert run(tmp_path, capsys, "list")[1].splitlines() == ["[ ] 1 B (due 2027-02-01)", "[ ] 3 C"]
    assert run(tmp_path, capsys, "list", "--tag", "home", "--all")[1].splitlines() == ["[x] 2 A (due 2027-01-01) #home"]
    code, _, err = run(tmp_path, capsys, "done", "9")
    assert code == 1 and err.strip() == "error: no task 9"
