"""Knowing when a newer Quark is out, and updating to it.

What is asked, and when: at most once a day (the answer is kept in ~/.quark/update-check.json),
in the background, Quark asks PyPI for the latest version of `quark-ai`
(https://pypi.org/pypi/quark-ai/json), or GitHub for the latest release when it runs as the
Windows `quark.exe`. The request carries no data of yours, only `quark/<version>` as its
User-Agent. It never delays the start and a failure (no network, a proxy) is silent: it just
tries again the next day. Turn it off with `"update_check": false` in ~/.quark/config.json or
QUARK_UPDATE_CHECK=0; `quark update --check` still asks when you run it yourself.

How to update depends on how Quark was installed (see `detect_install`): pipx, uv, pip in a
virtual environment, Homebrew, the standalone `quark.exe` (replaced in place, after checking
its SHA-256) or a git checkout (pulled, only when it is on its default branch with no changes). The server
packages in deploy/ set QUARK_UPDATE_COMMAND: Quark then only says how to update.
`quark update` does it from the terminal; `quark web` does it from the browser with
`WebUpdates`, waiting for running tasks to finish, then restarting itself into the new version.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


from . import __version__, config
from .i18n import is_yes, say as echo, tr, yes_no

PACKAGE = "quark-ai"
REPO = "rmoya81/Quark"
PYPI_URL = f"https://pypi.org/pypi/{PACKAGE}/json"
LATEST_RELEASE_URL = f"https://github.com/{REPO}/releases/latest"
RELEASE_PAGE = f"https://github.com/{REPO}/releases/tag/v{{version}}"
EXE_ASSET = "quark-windows-x64.exe"
EXE_URL = f"https://github.com/{REPO}/releases/download/v{{version}}/{EXE_ASSET}"
CHECK_EVERY = 24 * 60 * 60  # seconds between two automatic checks
TIMEOUT = 5.0
OFF = {"0", "false", "no", "off"}


def cache_path() -> Path:
    return config.CONFIG_DIR / "update-check.json"


def enabled() -> bool:
    """Whether Quark may check by itself (a check the user asks for is always allowed)."""
    env = os.environ.get("QUARK_UPDATE_CHECK")
    if env is not None:
        return env.strip().lower() not in OFF
    return config.load_saved_config().get("update_check", True) is not False


# -- versions


def parse_version(text: str) -> tuple:
    """"0.10.0" -> (0, 10, 0, 1); a pre-release ("0.11.0rc1", "0.11.0-beta") sorts before its release."""
    match = re.match(r"v?(\d+(?:\.\d+)*)(.*)", (text or "").strip())
    if not match:
        return ()
    numbers = [int(part) for part in match.group(1).split(".")]
    while len(numbers) < 3:
        numbers.append(0)
    return (*numbers, 0 if match.group(2).strip(".-+ ") else 1)


def is_newer(latest: str | None, current: str = __version__) -> bool:
    if not latest:
        return False
    new, old = parse_version(latest), parse_version(current)
    return bool(new) and bool(old) and new > old


# -- how Quark was installed


@dataclass
class Install:
    """How this Quark was installed and how to update it."""

    kind: str  # pipx | uv | pip | brew | exe | winget | source | managed | unknown
    steps: list[list[str]] = field(default_factory=list)  # commands that update it
    automatic: bool = False  # Quark can run the steps itself
    note: str = ""  # why it can't, or what to keep in mind
    root: Path | None = None  # the checkout, for kind "source"

    @property
    def command(self) -> str:
        """The steps as one line to copy into a terminal."""
        if self.kind == "exe":
            return "quark update"
        return " && ".join(" ".join(_quote(part) for part in step) for step in self.steps)

    @property
    def source(self) -> str:
        """Where the latest version is looked up: the Windows .exe follows GitHub releases."""
        return "github" if self.kind in ("exe", "winget") else "pypi"


def _quote(part: str) -> str:
    return f'"{part}"' if (" " in part or not part) else part


def _direct_url() -> dict:
    """pip's record of where quark-ai was installed from (a folder, editable or not), if any."""
    # Next to the package, where pip puts it: much quicker than importlib.metadata, which
    # takes longer to import than the rest of this check (and runs on every start).
    record = Path(__file__).resolve().parent.parent / f"{PACKAGE.replace('-', '_')}-{__version__}.dist-info"
    if record.is_dir():
        try:
            return json.loads((record / "direct_url.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}  # installed from PyPI
        except (OSError, ValueError):
            pass
    try:
        from importlib.metadata import distribution

        text = distribution(PACKAGE).read_text("direct_url.json")
        return json.loads(text) if text else {}
    except Exception:  # not installed as a distribution (run from a checkout), or a broken record
        return {}


def _git(root: Path, *args: str) -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(root), *args], capture_output=True, text=True, timeout=10,
            env=config.subprocess_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def _source_install(root: Path) -> Install:
    pull = ["git", "-C", str(root), "pull", "--ff-only"]
    steps = [pull]
    has_pip = _has_pip()
    if has_pip:  # new dependencies, and the version pip records
        steps.append([sys.executable, "-m", "pip", "install", "--quiet", "--editable", str(root)])
    if shutil.which("git") is None:
        return Install("source", steps, False, "Quark runs from a git checkout, but git isn't installed.", root)
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    upstream = _git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    default = _git(root, "rev-parse", "--abbrev-ref", "origin/HEAD") or "origin/main"
    if not branch or branch == "HEAD" or not upstream:
        note = f"Quark runs from the git checkout in {root}, which isn't on a branch that follows the remote."
        return Install("source", steps, False, note, root)
    if upstream != default:
        note = f"Quark runs from the git checkout in {root}, on branch {branch}: switch to {default.split('/', 1)[-1]} to update it."
        return Install("source", steps, False, note, root)
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        note = f"Quark runs from the git checkout in {root}, which has changes of yours: commit or stash them first."
        return Install("source", steps, False, note, root)
    note = "" if has_pip else "pip isn't available here: if the new version needs a new package, install it by hand."
    return Install("source", steps, True, note, root)


def _has_pip() -> bool:
    try:
        from importlib.util import find_spec

        return find_spec("pip") is not None
    except (ImportError, ValueError):
        return False


def _pipx_command() -> list[str] | None:
    found = shutil.which("pipx") or next(
        (str(p) for p in (Path.home() / ".local/bin/pipx", Path("/usr/bin/pipx")) if p.is_file()), None
    )
    return [found] if found else None


def detect_install() -> Install:
    # The server packages (deploy/: Docker image, systemd service) set this: their files are
    # replaced from outside (a new image, a root-owned venv), never by Quark itself.
    managed = os.environ.get("QUARK_UPDATE_COMMAND", "").strip()
    if managed:
        return Install("managed", [], False, f"This Quark runs as a server package: update it on the server with `{managed}`.")
    prefix = Path(sys.prefix)
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        if sys.platform != "win32":
            return Install("unknown", [], False, f"Download the new version from {LATEST_RELEASE_URL}.")
        if "winget" in str(exe).lower():
            return Install(
                "winget", [["winget", "upgrade", "--id", "rmoya81.Quark"]], False,
                "Installed with winget: close Quark, then run this in a terminal.",
            )
        return Install("exe", [], True, "Quark downloads the new quark.exe from GitHub and checks its SHA-256.")
    direct = _direct_url()
    package_root = Path(__file__).resolve().parent.parent
    editable = bool(direct.get("dir_info", {}).get("editable"))
    from_folder = str(direct.get("url", "")).startswith("file:")
    if editable or (not direct and (package_root / ".git").exists() and (package_root / "pyproject.toml").is_file()):
        return _source_install(package_root)
    if (prefix / "pipx_metadata.json").is_file() or ("pipx" in prefix.parts and "venvs" in prefix.parts):
        pipx = _pipx_command()
        if from_folder:
            return Install("pipx", [["pipx", "install", "--force", PACKAGE]], False,
                           "Installed with pipx from a folder: this command switches it to the PyPI release.")
        if pipx is None:
            return Install("pipx", [["pipx", "upgrade", PACKAGE]], False, "pipx isn't on the PATH here.")
        return Install("pipx", [[*pipx, "upgrade", PACKAGE]], True)
    if (prefix / "uv-receipt.toml").is_file():
        uv = shutil.which("uv")
        return Install("uv", [[uv or "uv", "tool", "upgrade", PACKAGE]], uv is not None,
                       "" if uv else "uv isn't on the PATH here.")
    if "Cellar" in prefix.parts or ("homebrew" in str(prefix).lower() and "libexec" in prefix.parts):
        brew = shutil.which("brew")
        return Install("brew", [[brew or "brew", "upgrade", "quark"]], brew is not None,
                       "" if brew else "brew isn't on the PATH here.")
    if from_folder:
        return Install("pip", [[sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE]], False,
                       "Installed from a folder: this command switches it to the PyPI release.")
    step = [sys.executable, "-m", "pip", "install", "--upgrade", PACKAGE]
    in_venv = sys.prefix != getattr(sys, "base_prefix", sys.prefix)
    location = Path(__file__).resolve().parent.parent
    if not in_venv:
        import site

        user_site = site.getusersitepackages() if hasattr(site, "getusersitepackages") else ""
        if user_site and str(location).startswith(str(user_site)):
            step.insert(4, "--user")
    if not _has_pip():
        return Install("pip", [step], False, "pip isn't available in the Python that runs Quark.")
    if not os.access(location, os.W_OK):
        return Install("pip", [step], False, "Quark's folder isn't writable by this user (a system install?).")
    return Install("pip", [step], True)


# -- asking for the latest version


def fetch_latest(source: str = "pypi", timeout: float = TIMEOUT, transport=None) -> str:
    """The latest released version, from PyPI or from GitHub releases. Raises on any failure."""
    import httpx

    headers = {"User-Agent": f"quark/{__version__}"}
    with httpx.Client(timeout=timeout, headers=headers, follow_redirects=False, transport=transport) as client:
        if source == "github":
            # The release page redirects to .../releases/tag/vX.Y.Z: no API call, no rate limit.
            location = client.get(LATEST_RELEASE_URL).headers.get("location", "")
            match = re.search(r"/tag/v?([^/?#]+)$", location)
            if not match:
                raise ValueError(f"unexpected answer from GitHub: {location or 'no redirect'}")
            return match.group(1)
        res = client.get(PYPI_URL)
        res.raise_for_status()
        version = res.json()["info"]["version"]
        if not isinstance(version, str) or not parse_version(version):
            raise ValueError(f"unexpected version from PyPI: {version!r}")
        return version


def _read_cache() -> dict:
    try:
        data = json.loads(cache_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(data: dict) -> None:
    try:
        path = cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


@dataclass
class Check:
    current: str
    latest: str | None
    checked_at: float | None
    error: str | None = None

    @property
    def available(self) -> bool:
        return is_newer(self.latest, self.current)


def cached(source: str | None = None) -> Check:
    """What the last check found, without asking anyone."""
    data = _read_cache()
    latest = data.get("latest") if (source is None or data.get("source") == source) else None
    return Check(__version__, latest if isinstance(latest, str) else None, data.get("checked_at"))


_lock = threading.Lock()


def check(force: bool = False, source: str | None = None, timeout: float = TIMEOUT) -> Check:
    """The latest version: from the cache while it's less than a day old, else asked again. Never raises."""
    source = source or detect_install().source
    with _lock:
        known = cached(source)
        fresh = known.checked_at and time.time() - float(known.checked_at) < CHECK_EVERY
        if fresh and not force:
            return known
        try:
            latest = fetch_latest(source, timeout)
        except Exception as exc:  # offline, a proxy, a changed answer: try again another day
            # Remember the attempt so an offline machine doesn't ask on every start.
            if not force:
                _write_cache({"source": source, "latest": known.latest, "checked_at": time.time()})
            return Check(__version__, known.latest, known.checked_at, error=str(exc) or type(exc).__name__)
        now = time.time()
        _write_cache({"source": source, "latest": latest, "checked_at": now})
        return Check(__version__, latest, now)


def check_in_background(on_result: Callable[[Check], None] | None = None) -> threading.Thread | None:
    """Starts an automatic check (if allowed) without waiting for it; `on_result` gets what it found."""
    if not enabled():
        return None
    _clean_old_executable()

    def run() -> None:
        found = check()
        if on_result is not None:
            try:
                on_result(found)
            except Exception:
                pass

    thread = threading.Thread(target=run, name="quark-update-check", daemon=True)
    thread.start()
    return thread


def notice(found: Check | None = None) -> str | None:
    """One line for the terminal when a newer version is known, else None."""
    found = found or cached()
    if not found.available:
        return None
    return f"Quark {found.latest} is available (you have {found.current}). Run `quark update` to update."


def startup_notice() -> str | None:
    """For the start of an interactive session: what the cache already knows (instant), and a
    background check for next time."""
    if not enabled():
        return None
    check_in_background()
    return notice(cached(detect_install().source))


# -- updating


def _clean_old_executable() -> None:
    """The previous quark.exe, renamed during an update while it was running, can go now."""
    if not getattr(sys, "frozen", False) or sys.platform != "win32":
        return
    for old in Path(sys.executable).parent.glob("quark.old*.exe"):
        try:
            old.unlink()
        except OSError:
            pass


def replace_executable(version: str, exe: Path | None = None, client=None,
                       say: Callable[[str], None] = print) -> None:
    """Downloads quark.exe `version` from its GitHub release, checks it against the release's
    .sha256 and puts it where the running one is (Windows lets a running .exe be renamed)."""
    import httpx

    exe = exe or Path(sys.executable)
    url = EXE_URL.format(version=version)
    own = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True, headers={"User-Agent": f"quark/{__version__}"})
    download = exe.with_name(exe.name + ".download")
    try:
        say(f"Downloading {url}")
        expected = client.get(url + ".sha256")
        expected.raise_for_status()
        want = expected.text.split()[0].strip().lower() if expected.text.split() else ""
        if not re.fullmatch(r"[0-9a-f]{64}", want):
            raise RuntimeError("the release's .sha256 file doesn't hold a SHA-256")
        digest = hashlib.sha256()
        with client.stream("GET", url) as res:
            res.raise_for_status()
            with open(download, "wb") as fh:
                for chunk in res.iter_bytes():
                    digest.update(chunk)
                    fh.write(chunk)
        if digest.hexdigest() != want:
            raise RuntimeError("the downloaded quark.exe doesn't match the release's SHA-256: nothing was changed")
        old = exe.with_name(f"quark.old-{int(time.time())}.exe")
        os.replace(exe, old)
        try:
            os.replace(download, exe)
        except OSError:
            os.replace(old, exe)  # put the old one back
            raise
        _clean_old_executable()
    finally:
        if own:
            client.close()
        try:
            download.unlink()
        except OSError:
            pass


def run_steps(install: Install, latest: str, say: Callable[[str], None] = print) -> tuple[bool, str]:
    """Updates Quark. Returns whether it worked and the output (the end of it on failure)."""
    if install.kind == "exe":
        try:
            replace_executable(latest, say=say)
        except Exception as exc:
            return False, f"The update failed: {exc}"
        return True, f"quark.exe is now {latest}."
    output: list[str] = []
    for step in install.steps:
        say("$ " + " ".join(_quote(p) for p in step))
        try:
            done = subprocess.run(
                step, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=900,
                stdin=subprocess.DEVNULL, env=config.subprocess_env(),
            )
        except (OSError, subprocess.SubprocessError) as exc:
            output.append(str(exc))
            return False, "\n".join(output)[-4000:]
        output.append(done.stdout.strip())
        if done.stdout.strip():
            say(done.stdout.rstrip())
        if done.returncode != 0:
            return False, "\n".join(output)[-4000:]
    return True, "\n".join(o for o in output if o)[-4000:]


def installed_version(install: Install) -> str | None:
    """The version now on disk (after an update the running process still has the old one loaded)."""
    if install.kind == "exe":
        return None
    try:
        root = install.root or Path(__file__).resolve().parent.parent
        text = (root / "quark" / "__init__.py").read_text(encoding="utf-8")
        match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
        return match.group(1) if match else None
    except OSError:
        return None


def cli_update(args) -> int:
    """`quark update`: check now and, if there's a newer version, install it (asks first unless --yes)."""
    install = detect_install()
    found = check(force=True, source=install.source)
    if found.latest is None:
        echo(f"Couldn't check for updates: {found.error or 'no answer'}.", file=sys.stderr)
        return 1
    if not found.available:
        echo(f"Quark {__version__} is up to date (latest: {found.latest}).")
        return 0
    echo(f"Quark {found.latest} is available (you have {__version__}). What's new: {RELEASE_PAGE.format(version=found.latest)}")
    if getattr(args, "check", False):
        echo(f"To update: {install.command}" if install.steps or install.kind == "exe" else install.note)
        return 0
    if not install.automatic:
        if install.note:
            echo(install.note)
        if install.steps:
            echo(f"To update, run: {install.command}")
        return 1
    if not getattr(args, "yes", False):
        if not sys.stdin.isatty():
            echo("Run `quark update --yes` to update without being asked.", file=sys.stderr)
            return 1
        shown = install.command if install.kind != "exe" else "download the new quark.exe and replace this one"
        try:
            question = f"Update now? This will {('run: ' + shown) if install.kind != 'exe' else shown}"
            answer = input(f"{tr(question)} {yes_no(default=True)} ")
        except (EOFError, KeyboardInterrupt):
            print()
            return 1
        if not is_yes(answer, default=True):
            return 1
    ok, output = run_steps(install, found.latest)
    if not ok:
        print(output, file=sys.stderr)
        echo("The update failed; Quark is unchanged.", file=sys.stderr)
        return 1
    now = installed_version(install)
    echo(f"Updated to Quark {now or found.latest}. Restart Quark (and `quark web` or the Telegram bot, if they're running) to use it.")
    return 0


def add_parser(subparsers) -> None:
    parser = subparsers.add_parser(
        "update",
        help="Check for a newer Quark and install it the way this one was installed (pipx, pip, uv, "
        "Homebrew, quark.exe or a git checkout).",
    )
    parser.add_argument("--check", action="store_true", help="Only say whether there is a newer version.")
    parser.add_argument("--yes", "-y", action="store_true", help="Don't ask before updating.")


# -- quark web


class WebUpdates:
    """The update button of `quark web`: waits for every running task to finish, updates, then
    asks the server to restart into the new version (`serve_web` calls `restart`)."""

    POLL = 2.0

    def __init__(self, busy: Callable[[], bool], shutdown: Callable[[], None]):
        self.busy = busy
        self.shutdown = shutdown
        self.install = detect_install()
        self.state = "idle"  # idle | waiting | installing | restarting | failed
        self.error = ""
        self.target: str | None = None
        self.restart = False
        self.lock = threading.Lock()
        self._cancel = threading.Event()

    @property
    def locked(self) -> bool:
        """New tasks are refused while the files are being replaced."""
        return self.state in ("installing", "restarting")

    def status(self, force: bool = False) -> dict:
        if force:
            found = check(force=True, source=self.install.source)
        else:
            found = cached(self.install.source)
            stale = not found.checked_at or time.time() - float(found.checked_at) >= CHECK_EVERY
            if stale and enabled():
                check_in_background()
        latest = found.latest
        return {
            "current": __version__,
            "latest": latest,
            "available": found.available,
            "notes": RELEASE_PAGE.format(version=latest) if latest else None,
            "method": self.install.kind,
            "command": self.install.command if (self.install.steps or self.install.kind == "exe") else "",
            "automatic": self.install.automatic,
            "note": self.install.note,
            "state": self.state,
            "error": self.error or found.error or "",
            "checked_at": found.checked_at,
            "enabled": enabled(),
        }

    def start(self) -> dict:
        with self.lock:
            if self.state in ("waiting", "installing", "restarting"):
                return self.status()
            found = cached(self.install.source)
            if not found.available:
                found = check(force=True, source=self.install.source)
            if not found.available:
                raise ValueError(f"Quark {__version__} is already the latest version.")
            if not self.install.automatic:
                raise ValueError(self.install.note or "Quark can't update itself here.")
            self.target, self.error, self.state = found.latest, "", "waiting"
            self._cancel.clear()
        threading.Thread(target=self._run, name="quark-update", daemon=True).start()
        return self.status()

    def cancel(self) -> dict:
        with self.lock:
            if self.state == "waiting":
                self._cancel.set()
                self.state = "idle"
        return self.status()

    def _run(self) -> None:
        while self.busy():  # never cut a task: wait until every conversation is idle
            if self._cancel.wait(self.POLL):
                return
        with self.lock:
            if self._cancel.is_set():
                return
            self.state = "installing"
        echo(f"Updating Quark to {self.target} ...", file=sys.stderr)
        ok, output = run_steps(self.install, self.target or "", say=lambda line: print(line, file=sys.stderr))
        if not ok:
            with self.lock:
                self.state, self.error = "failed", output.strip()[-1500:] or "The update failed."
            echo("The update failed; Quark is unchanged.", file=sys.stderr)
            return
        with self.lock:
            self.state, self.restart = "restarting", True
        echo(f"Updated to {installed_version(self.install) or self.target}: restarting quark web.", file=sys.stderr)
        time.sleep(0.5)  # lets the pages read "restarting"
        self.shutdown()


def restart_argv(argv: list[str] | None = None) -> list[str]:
    """The command that starts this same `quark web` again, from the code now on disk."""
    from .webui import CORE_BOOTSTRAP

    args = [a for a in (sys.argv[1:] if argv is None else argv) if a not in ("--new-token", "--open")]
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-c", CORE_BOOTSTRAP, str(Path(__file__).resolve().parent.parent), *args]


def restart(argv: list[str] | None = None) -> None:
    """Replaces this process with the updated Quark (same PID, so a service manager keeps
    following it). Windows has no real exec: it starts the new one and this one exits."""
    command = restart_argv(argv)
    sys.stderr.flush()
    sys.stdout.flush()
    if sys.platform == "win32":
        subprocess.Popen(command)
        return
    os.execv(command[0], command)
