"""quark/updates.py: knowing a newer Quark is out, and updating the way it was installed."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

from quark import __version__, updates
from quark.cli import build_parser, main


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.delenv("QUARK_UPDATE_CHECK", raising=False)


def test_versions_compare_as_numbers():
    assert updates.is_newer("0.10.0", "0.9.9")
    assert updates.is_newer("1.0", "0.10.0")
    assert not updates.is_newer("0.10.0", "0.10.0")
    assert not updates.is_newer("0.9.0", "0.10.0")
    assert not updates.is_newer("0.11.0rc1", "0.11.0")
    assert updates.is_newer("0.11.0", "0.11.0rc1")
    assert not updates.is_newer(None, "0.10.0")
    assert not updates.is_newer("garbage", "0.10.0")


def test_it_can_be_turned_off(monkeypatch, allowed):
    from quark import config

    assert updates.enabled()
    config.save_config({"update_check": False})
    assert not updates.enabled()
    monkeypatch.setenv("QUARK_UPDATE_CHECK", "1")
    assert updates.enabled()  # the variable wins over the file
    monkeypatch.setenv("QUARK_UPDATE_CHECK", "off")
    assert not updates.enabled()


def test_nothing_starts_when_turned_off(monkeypatch):
    monkeypatch.setattr(updates, "fetch_latest", lambda *a, **k: pytest.fail("asked the network"))
    assert updates.check_in_background() is None
    assert updates.startup_notice() is None


def test_a_fresh_answer_is_reused_for_a_day(monkeypatch):
    calls = []
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: calls.append(source) or "99.0.0")
    assert updates.check(source="pypi").latest == "99.0.0"
    assert updates.check(source="pypi").latest == "99.0.0"
    assert calls == ["pypi"]
    data = json.loads(updates.cache_path().read_text())
    data["checked_at"] = time.time() - updates.CHECK_EVERY - 1
    updates.cache_path().write_text(json.dumps(data))
    updates.check(source="pypi")
    assert calls == ["pypi", "pypi"]
    updates.check(force=True, source="pypi")
    assert len(calls) == 3


def test_offline_is_silent_and_not_retried_on_every_start(monkeypatch):
    calls = []

    def offline(source, timeout):
        calls.append(1)
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(updates, "fetch_latest", offline)
    found = updates.check(source="pypi")
    assert found.latest is None and not found.available and "no network" in found.error
    updates.check(source="pypi")
    assert len(calls) == 1


def test_the_answer_from_another_source_is_not_used(monkeypatch):
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: "99.0.0")
    updates.check(source="github")
    assert updates.cached("pypi").latest is None
    assert updates.cached("github").latest == "99.0.0"


def test_the_background_check_reports_without_blocking(monkeypatch, allowed):
    gate = threading.Event()

    def slow(source, timeout):
        gate.wait(5)
        return "99.0.0"

    monkeypatch.setattr(updates, "fetch_latest", slow)
    got = []
    started = time.monotonic()
    thread = updates.check_in_background(got.append)
    assert time.monotonic() - started < 0.5 and not got
    gate.set()
    thread.join(5)
    assert got[0].available
    assert "99.0.0" in updates.notice(got[0]) and "quark update" in updates.notice(got[0])


def test_startup_notice_uses_only_what_is_known(monkeypatch, allowed):
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("pip", [["pip"]], True))
    asked = threading.Event()

    def fetch_latest(source, timeout):  # the background check answers only after the first notice
        asked.wait(5)
        return "99.0.0"

    monkeypatch.setattr(updates, "fetch_latest", fetch_latest)
    assert updates.startup_notice() is None  # nothing cached yet: no waiting for the network
    asked.set()
    deadline = time.time() + 5
    while updates.cached("pypi").latest is None and time.time() < deadline:
        time.sleep(0.05)
    assert "99.0.0" in updates.startup_notice()


def test_fetch_from_pypi_and_github():
    def answer(request):
        if request.url.host == "pypi.org":
            assert request.headers["user-agent"] == f"quark/{__version__}"
            return httpx.Response(200, json={"info": {"version": "0.12.1"}})
        return httpx.Response(302, headers={"location": "https://github.com/rmoya81/Quark/releases/tag/v0.12.2"})

    transport = httpx.MockTransport(answer)
    assert updates.fetch_latest("pypi", transport=transport) == "0.12.1"
    assert updates.fetch_latest("github", transport=transport) == "0.12.2"
    bad = httpx.MockTransport(lambda r: httpx.Response(200, text="hello"))
    with pytest.raises(Exception):
        updates.fetch_latest("github", transport=bad)


# -- how it was installed


def _fake_prefix(monkeypatch, tmp_path, marker=None, direct=None):
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    if marker:
        (prefix / marker).write_text("{}")
    monkeypatch.setattr(sys, "prefix", str(prefix))
    monkeypatch.setattr(updates, "_direct_url", lambda: direct or {})
    monkeypatch.setattr(updates.Path, "exists", _no_git(Path.exists))
    return prefix


def _no_git(exists):
    def patched(self):
        return False if self.name == ".git" else exists(self)

    return patched


def test_pipx(monkeypatch, tmp_path):
    _fake_prefix(monkeypatch, tmp_path, "pipx_metadata.json")
    monkeypatch.setattr(updates.shutil, "which", lambda name: "/usr/bin/pipx" if name == "pipx" else None)
    install = updates.detect_install()
    assert install.kind == "pipx" and install.automatic
    assert install.steps == [["/usr/bin/pipx", "upgrade", "quark-ai"]]
    assert install.source == "pypi"


def test_pipx_from_a_folder_is_left_to_the_user(monkeypatch, tmp_path):
    _fake_prefix(monkeypatch, tmp_path, "pipx_metadata.json", {"url": "file:///home/me/quark", "dir_info": {}})
    install = updates.detect_install()
    assert install.kind == "pipx" and not install.automatic and "folder" in install.note


def test_uv_and_brew(monkeypatch, tmp_path):
    _fake_prefix(monkeypatch, tmp_path, "uv-receipt.toml")
    monkeypatch.setattr(updates.shutil, "which", lambda name: f"/bin/{name}")
    assert updates.detect_install().steps == [["/bin/uv", "tool", "upgrade", "quark-ai"]]
    cellar = tmp_path / "opt" / "Cellar" / "quark" / "0.10.0" / "libexec"
    cellar.mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(cellar))
    assert updates.detect_install().steps == [["/bin/brew", "upgrade", "quark"]]


def test_pip_in_a_virtual_environment(monkeypatch, tmp_path):
    _fake_prefix(monkeypatch, tmp_path)
    monkeypatch.setattr(sys, "base_prefix", "/usr")
    monkeypatch.setattr(updates, "_has_pip", lambda: True)
    install = updates.detect_install()
    assert install.kind == "pip"
    assert install.steps == [[sys.executable, "-m", "pip", "install", "--upgrade", "quark-ai"]]
    monkeypatch.setattr(updates, "_has_pip", lambda: False)
    assert not updates.detect_install().automatic


def test_the_windows_exe(monkeypatch):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "executable", r"C:\Users\me\AppData\Local\Programs\Quark\quark.exe")
    install = updates.detect_install()
    assert install.kind == "exe" and install.automatic and install.source == "github"
    monkeypatch.setattr(sys, "executable", r"C:\Users\me\AppData\Local\Microsoft\WinGet\Packages\rmoya81.Quark\quark.exe")
    install = updates.detect_install()
    assert install.kind == "winget" and not install.automatic and "winget upgrade" in install.command


def _git(*args, cwd):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(cwd), "PATH": "/usr/bin:/bin"})


@pytest.fixture
def checkout(tmp_path):
    remote = tmp_path / "remote.git"
    _git("init", "--bare", "-b", "main", str(remote), cwd=tmp_path)
    root = tmp_path / "clone"
    _git("clone", str(remote), str(root), cwd=tmp_path)
    (root / "a.txt").write_text("a")
    _git("add", ".", cwd=root)
    _git("-c", "commit.gpgsign=false", "commit", "-m", "a", cwd=root)
    _git("push", "-u", "origin", "main", cwd=root)
    _git("remote", "set-head", "origin", "main", cwd=root)
    return root


def test_a_clean_checkout_on_main_updates_itself(checkout, monkeypatch):
    monkeypatch.setattr(updates, "_has_pip", lambda: True)
    install = updates._source_install(checkout)
    assert install.kind == "source" and install.automatic, install.note
    assert install.steps[0] == ["git", "-C", str(checkout), "pull", "--ff-only"]
    assert install.steps[1][-2:] == ["--editable", str(checkout)]


def test_a_checkout_with_changes_or_on_another_branch_is_left_alone(checkout):
    (checkout / "a.txt").write_text("changed")
    install = updates._source_install(checkout)
    assert not install.automatic and "changes" in install.note
    _git("checkout", "-q", "--", "a.txt", cwd=checkout)
    _git("checkout", "-q", "-b", "feature", cwd=checkout)
    install = updates._source_install(checkout)
    assert not install.automatic


def test_editable_install_is_a_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(updates, "_direct_url", lambda: {"url": "file:///x", "dir_info": {"editable": True}})
    monkeypatch.setattr(updates, "_source_install", lambda root: updates.Install("source", [], False, root=root))
    assert updates.detect_install().kind == "source"


# -- replacing quark.exe


def _release(body: bytes, digest: str | None = None):
    digest = digest or hashlib.sha256(body).hexdigest()

    def answer(request):
        assert "/releases/download/v0.12.0/quark-windows-x64.exe" in str(request.url)
        if str(request.url).endswith(".sha256"):
            return httpx.Response(200, text=f"{digest}  quark-windows-x64.exe")
        return httpx.Response(200, content=body)

    return httpx.Client(transport=httpx.MockTransport(answer))


def test_the_exe_is_replaced_after_checking_its_hash(tmp_path):
    exe = tmp_path / "quark.exe"
    exe.write_bytes(b"old")
    updates.replace_executable("0.12.0", exe, _release(b"new"), say=lambda _: None)
    assert exe.read_bytes() == b"new"
    assert not list(tmp_path.glob("*.download"))


def test_a_download_that_does_not_match_changes_nothing(tmp_path):
    exe = tmp_path / "quark.exe"
    exe.write_bytes(b"old")
    with pytest.raises(RuntimeError, match="SHA-256"):
        updates.replace_executable("0.12.0", exe, _release(b"evil", "0" * 64), say=lambda _: None)
    assert exe.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["quark.exe"]


# -- quark update


def _install(monkeypatch, install, latest="99.0.0"):
    monkeypatch.setattr(updates, "detect_install", lambda: install)
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: latest)


def test_quark_update_when_up_to_date(monkeypatch, capsys):
    _install(monkeypatch, updates.Install("pip", [["pip"]], True), latest=__version__)
    assert main(["update"]) == 0
    assert "up to date" in capsys.readouterr().out


def test_quark_update_check_only_says_how(monkeypatch, capsys):
    _install(monkeypatch, updates.Install("pipx", [["pipx", "upgrade", "quark-ai"]], True))
    monkeypatch.setattr(updates, "run_steps", lambda *a, **k: pytest.fail("updated"))
    assert main(["update", "--check"]) == 0
    out = capsys.readouterr().out
    assert "99.0.0 is available" in out and "pipx upgrade quark-ai" in out


def test_quark_update_yes_runs_the_steps(monkeypatch, capsys):
    _install(monkeypatch, updates.Install("pip", [["true"]], True))
    ran = []
    monkeypatch.setattr(updates, "run_steps", lambda install, latest, **k: ran.append(latest) or (True, ""))
    assert main(["update", "--yes"]) == 0
    assert ran == ["99.0.0"] and "Updated" in capsys.readouterr().out


def test_quark_update_prints_the_command_when_it_cannot(monkeypatch, capsys):
    _install(monkeypatch, updates.Install("winget", [["winget", "upgrade", "--id", "rmoya81.Quark"]], False, "close Quark"))
    assert main(["update", "--yes"]) == 1
    out = capsys.readouterr().out
    assert "close Quark" in out and "winget upgrade --id rmoya81.Quark" in out


def test_a_failed_step_is_reported(monkeypatch):
    install = updates.Install("pip", [[sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"]], True)
    ok, output = updates.run_steps(install, "99.0.0", say=lambda _: None)
    assert not ok and "boom" in output


def test_offline_quark_update_says_so(monkeypatch, capsys):
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("pip", [["pip"]], True))

    def offline(source, timeout):
        raise httpx.ConnectError("no network")

    monkeypatch.setattr(updates, "fetch_latest", offline)
    assert main(["update"]) == 1
    assert "Couldn't check" in capsys.readouterr().err


def test_the_parser_knows_update():
    args = build_parser().parse_args(["update", "--check"])
    assert args.command == "update" and args.check


# -- quark web


def test_web_update_waits_for_running_tasks(monkeypatch):
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("pip", [["true"]], True))
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: "99.0.0")
    monkeypatch.setattr(updates.WebUpdates, "POLL", 0.05)
    busy = threading.Event()
    busy.set()
    stopped = threading.Event()
    ran = []
    monkeypatch.setattr(updates, "run_steps", lambda install, latest, **k: ran.append(latest) or (True, ""))
    web = updates.WebUpdates(busy=busy.is_set, shutdown=stopped.set)
    assert web.status()["available"] is False  # nothing known yet, and nothing asked: checks are off
    assert web.status(force=True)["available"]
    assert web.start()["state"] == "waiting"
    time.sleep(0.3)
    assert not ran and web.state == "waiting" and not web.locked
    busy.clear()
    assert stopped.wait(5)
    assert ran == ["99.0.0"] and web.restart and web.state == "restarting" and web.locked


def test_web_update_can_be_cancelled_while_waiting(monkeypatch):
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("pip", [["true"]], True))
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: "99.0.0")
    monkeypatch.setattr(updates.WebUpdates, "POLL", 0.05)
    monkeypatch.setattr(updates, "run_steps", lambda *a, **k: pytest.fail("updated"))
    web = updates.WebUpdates(busy=lambda: True, shutdown=lambda: pytest.fail("restarted"))
    web.start()
    assert web.cancel()["state"] == "idle"
    time.sleep(0.2)


def test_web_update_failure_keeps_quark_running(monkeypatch):
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("pip", [["x"]], True))
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: "99.0.0")
    monkeypatch.setattr(updates, "run_steps", lambda *a, **k: (False, "ERROR: no space left"))
    web = updates.WebUpdates(busy=lambda: False, shutdown=lambda: pytest.fail("restarted"))
    web.start()
    deadline = time.time() + 5
    while web.state != "failed" and time.time() < deadline:
        time.sleep(0.05)
    assert web.state == "failed" and "no space" in web.status()["error"] and not web.restart


def test_web_update_refuses_when_there_is_nothing_newer_or_it_cannot(monkeypatch):
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: __version__)
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("pip", [["x"]], True))
    with pytest.raises(ValueError, match="latest"):
        updates.WebUpdates(lambda: False, lambda: None).start()
    monkeypatch.setattr(updates, "fetch_latest", lambda source, timeout: "99.0.0")
    monkeypatch.setattr(updates, "detect_install", lambda: updates.Install("source", [["git"]], False, "on branch x"))
    with pytest.raises(ValueError, match="branch x"):
        updates.WebUpdates(lambda: False, lambda: None).start()


def test_restart_keeps_the_options_but_not_a_new_token():
    argv = updates.restart_argv(["web", "--new-token", "--port", "9000", "--open", "--allow-host", "pc.ts.net"])
    assert argv[0] == sys.executable
    assert argv[-5:] == ["web", "--port", "9000", "--allow-host", "pc.ts.net"]
    assert "--new-token" not in argv and "--open" not in argv


def test_server_package_is_updated_from_outside(monkeypatch, tmp_path):
    """deploy/ (Docker image, systemd service) sets QUARK_UPDATE_COMMAND: Quark never replaces
    its own files there, it only says what to run on the server."""
    _fake_prefix(monkeypatch, tmp_path, "pipx_metadata.json")
    monkeypatch.setenv("QUARK_UPDATE_COMMAND", "docker compose up -d --build")
    install = updates.detect_install()
    assert install.kind == "managed" and not install.automatic and install.steps == []
    assert "docker compose up -d --build" in install.note
    web = updates.WebUpdates(busy=lambda: False, shutdown=lambda: None)
    monkeypatch.setattr(updates, "cached", lambda source=None: updates.Check(current="0.1.0", latest="99.0.0", checked_at=1.0))
    with pytest.raises(ValueError, match="server package"):
        web.start()
