import json
from datetime import date

import pytest

from tracker import StorageError, Task, load, save
from tracker.cli import main
from tracker.render import format_task


def run(path, capsys, *argv):
    code = main(["--file", str(path), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


# Rule 1
def test_priority_default_and_values():
    assert Task(id=1, title="x").priority == "normal"
    for level in ("low", "normal", "high"):
        assert Task(id=1, title="x", priority=level).priority == level


@pytest.mark.parametrize("bad", ["urgent", "", "HIGHEST", None, 3])
def test_priority_invalid(bad):
    with pytest.raises(ValueError):
        Task(id=1, title="x", priority=bad)


# Rule 2
def test_saved_with_priority_and_version_2(tmp_path):
    path = tmp_path / "t.json"
    save(path, [Task(id=1, title="a", priority="high"), Task(id=2, title="b")])
    data = json.loads(path.read_text())
    assert data["version"] == 2
    assert [t["priority"] for t in data["tasks"]] == ["high", "normal"]
    assert [t.priority for t in load(path)] == ["high", "normal"]


def test_version_1_files_still_load(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"version": 1, "tasks": [
        {"id": 1, "title": "old", "done": False, "tags": ["home"], "due": "2027-01-05"},
        {"id": 2, "title": "older", "done": True, "tags": [], "due": None},
    ]}))
    tasks = load(path)
    assert [t.priority for t in tasks] == ["normal", "normal"]
    assert tasks[0].due == date(2027, 1, 5) and tasks[1].done


def test_newer_version_refused(tmp_path):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"version": 3, "tasks": []}))
    with pytest.raises(StorageError):
        load(path)


def test_old_file_upgraded_on_save(tmp_path, capsys):
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"version": 1, "tasks": [{"id": 1, "title": "old", "done": False, "tags": [], "due": None}]}))
    assert run(path, capsys, "add", "new", "-p", "low")[0] == 0
    data = json.loads(path.read_text())
    assert data["version"] == 2
    assert [t["priority"] for t in data["tasks"]] == ["normal", "low"]


# Rule 3
def test_add_with_priority(tmp_path, capsys):
    path = tmp_path / "t.json"
    assert run(path, capsys, "add", "a", "--priority", "high")[1].strip() == "added 1"
    run(path, capsys, "add", "b", "-p", "low")
    run(path, capsys, "add", "c")
    assert [t.priority for t in load(path)] == ["high", "low", "normal"]


def test_add_bad_priority_is_usage_error(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--file", str(tmp_path / "t.json"), "add", "a", "--priority", "urgent"])
    assert exc.value.code == 2


def test_prio_command(tmp_path, capsys):
    path = tmp_path / "t.json"
    run(path, capsys, "add", "a")
    code, out, _ = run(path, capsys, "prio", "1", "high")
    assert code == 0 and out.strip() == "updated 1"
    assert load(path)[0].priority == "high"
    code, out, err = run(path, capsys, "prio", "7", "low")
    assert code == 1 and err.strip() == "error: no task 7"
    with pytest.raises(SystemExit) as exc:
        main(["--file", str(path), "prio", "1", "urgent"])
    assert exc.value.code == 2
    assert load(path)[0].priority == "high"


# Rule 4
def test_list_order(tmp_path, capsys):
    path = tmp_path / "t.json"
    run(path, capsys, "add", "n-late", "--due", "2027-03-01")
    run(path, capsys, "add", "low-early", "--due", "2027-01-01", "-p", "low")
    run(path, capsys, "add", "h-none", "-p", "high")
    run(path, capsys, "add", "n-early", "--due", "2027-02-01")
    run(path, capsys, "add", "h-early", "--due", "2027-02-15", "-p", "high")
    run(path, capsys, "add", "n-none")
    assert run(path, capsys, "list")[1].splitlines() == [
        "[ ] ! 5 h-early (due 2027-02-15)",
        "[ ] ! 3 h-none",
        "[ ] 4 n-early (due 2027-02-01)",
        "[ ] 1 n-late (due 2027-03-01)",
        "[ ] 6 n-none",
        "[ ] 2 low-early (due 2027-01-01)",
    ]


def test_list_filter(tmp_path, capsys):
    path = tmp_path / "t.json"
    run(path, capsys, "add", "a", "-p", "high", "--tag", "home")
    run(path, capsys, "add", "b", "-p", "high")
    run(path, capsys, "add", "c", "--tag", "home")
    run(path, capsys, "done", "1")
    assert run(path, capsys, "list", "--priority", "high")[1].splitlines() == ["[ ] ! 2 b"]
    assert run(path, capsys, "list", "--priority", "high", "--all")[1].splitlines() == ["[x] ! 1 a #home", "[ ] ! 2 b"]
    assert run(path, capsys, "list", "--priority", "high", "--tag", "home", "--all")[1].splitlines() == ["[x] ! 1 a #home"]
    assert run(path, capsys, "list", "--priority", "normal", "--tag", "home")[1].splitlines() == ["[ ] 3 c #home"]
    assert run(path, capsys, "list", "--priority", "low")[1] == ""


# Rule 5
def test_render_marks_only_high():
    assert format_task(Task(id=3, title="Pay rent", due=date(2027, 1, 5), tags=["home"], priority="high")) == "[ ] ! 3 Pay rent (due 2027-01-05) #home"
    assert format_task(Task(id=3, title="Pay rent", due=date(2027, 1, 5), tags=["home"], priority="low")) == "[ ] 3 Pay rent (due 2027-01-05) #home"
    assert format_task(Task(id=4, title="Call", done=True, priority="high")) == "[x] ! 4 Call"


# Existing behaviour kept
def test_existing_behaviour(tmp_path, capsys):
    path = tmp_path / "t.json"
    run(path, capsys, "add", "B", "--due", "2027-02-01")
    run(path, capsys, "add", "A", "--due", "2027-01-01", "--tag", "home")
    run(path, capsys, "tag", "1", "Work")
    assert run(path, capsys, "list")[1].splitlines() == ["[ ] 2 A (due 2027-01-01) #home", "[ ] 1 B (due 2027-02-01) #work"]
    assert run(path, capsys, "done", "9")[2].strip() == "error: no task 9"
