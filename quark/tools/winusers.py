"""The stronger Windows sandbox: two local accounts made once with administrator rights.

The default Windows sandbox (winsandbox.py) needs no administrator rights, and so it can't
cut the network or hide anything from reads: the command still runs as you. `quark sandbox
setup` asks for administrator rights once (the usual Windows prompt) and creates two local
accounts that only Quark uses:

- **QuarkSandboxOff**: a Windows Firewall rule blocks all of its outbound traffic. Commands
  run as it when the network is cut (`--shell-network off`) or limited to some domains
  (`--shell-allow-domain`, through Quark's filtering proxy on 127.0.0.1, which the rule
  doesn't touch: Windows never filters loopback).
- **QuarkSandboxOn**: no rule, for commands with the network on.

Either way the command runs as an account that isn't yours, so your home folder is closed to
it: `.ssh`, browser profiles, documents, other projects. Quark opens only what commands need:
the workspace (read and write), the folders on your PATH and Quark's own Python that live
inside your home folder, and `~/.gitconfig` (read only). Everything the default sandbox does
still applies on top (low integrity, the workspace SID's denies for .git and other projects,
a job object), run by a second copy of the launcher that starts as the sandbox account.

The passwords are random, never shown, and kept encrypted with your Windows login (DPAPI) in
~/.quark/sandbox, so the sandbox accounts can't read them. The accounts are hidden from the
sign-in screen. `quark sandbox remove` takes everything away again (with the same prompt).

What it still can't do: DNS lookups go through Windows' own resolver, so a command can still
resolve names (and leak a little through them); and loopback is never filtered, so a command
can reach services listening on 127.0.0.1 (quark web among them, which asks for its token)."""

from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import site
import subprocess
import sys
import tempfile
from pathlib import Path

OFFLINE_NAME = "QuarkSandboxOff"
ONLINE_NAME = "QuarkSandboxOn"
FIREWALL_RULE = "QuarkSandboxOffline"
STORE_FILE = "windows-users.json"
STAGE2_FLAG = "--as-sandbox-user"

FILE_GENERIC_READ = 0x00120089
FILE_GENERIC_WRITE = 0x00120116
FILE_GENERIC_EXECUTE = 0x001200A0
DELETE = 0x00010000
READ_GRANT = FILE_GENERIC_READ | FILE_GENERIC_EXECUTE
# Read, write, run, delete: what the workspace gives the sandbox accounts. Not
# FILE_DELETE_CHILD (it would let a folder's children go whatever their own entries say).
WRITE_GRANT = FILE_GENERIC_READ | FILE_GENERIC_WRITE | FILE_GENERIC_EXECUTE | DELETE

# On every folder above the workspace and its temp folder: see that it is there (its
# attributes) and pass through it, not list it. Git and PowerShell look at the folders above
# where they run and stop with "permission denied" otherwise, since the workspace is usually
# inside your home folder, which the sandbox accounts can't open.
FILE_READ_ATTRIBUTES = 0x0080
FILE_TRAVERSE = 0x0020
SYNCHRONIZE = 0x00100000
ANCESTOR_GRANT = FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE

# Environment variables that point into the real user's profile: the sandbox account gets
# its own in their place.
PROFILE_VARIABLES = (
    "USERPROFILE", "HOME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "USERNAME",
    "USERDOMAIN", "USERDOMAIN_ROAMINGPROFILE", "ONEDRIVE", "ONEDRIVECONSUMER", "ONEDRIVECOMMERCIAL",
    "TEMP", "TMP",
)

# Whether the firewall rule really cuts the offline account's network: a managed PC's group
# policy can tell Windows Firewall to ignore rules made on the PC itself, and then the rule
# is there but does nothing. A connection refused with WSAEACCES (10013) is the rule at work.
PROBE_HOST, PROBE_PORT = "1.1.1.1", 443
PROBE_SCRIPT = (
    "$c = New-Object System.Net.Sockets.TcpClient; "
    "try { if ($c.ConnectAsync('%s', %d).Wait(8000)) { 'OPEN' } else { 'UNKNOWN timeout' } } "
    "catch { $e = $_.Exception; while ($e.InnerException) { $e = $e.InnerException }; "
    "if ($e.NativeErrorCode -eq 10013) { 'BLOCKED' } else { 'UNKNOWN ' + $e.NativeErrorCode } } "
    "finally { $c.Close() }"
) % (PROBE_HOST, PROBE_PORT)
FIREWALL_IGNORED = (
    "The firewall rule that cuts the sandbox's network is there but Windows doesn't apply it "
    "(on a managed PC, group policy can tell Windows Firewall to ignore rules made on the PC). "
    "So --shell-network off and --shell-allow-domain stay refused on Windows; run "
    "`quark sandbox status` to check again."
)

NOT_SET_UP = (
    "The stronger Windows sandbox isn't set up. Run `quark sandbox setup` once (it asks for "
    "administrator rights) to cut or filter the network of run_shell commands and hide your "
    "home folder from them."
)


def store_dir() -> Path:
    from ..config import CONFIG_DIR

    return CONFIG_DIR / "sandbox"


def load_store(directory: Path | None = None) -> dict | None:
    """The saved accounts, or None when the setup hasn't been done (or the file is damaged)."""
    path = (directory or store_dir()) / STORE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    for key in ("offline", "online"):
        entry = data.get(key)
        if not (isinstance(entry, dict) and all(isinstance(entry.get(k), str) and entry.get(k) for k in ("name", "sid", "password"))):
            return None
    return data


def configured() -> bool:
    return os.name == "nt" and load_store() is not None


def account_for(store: dict, network: str) -> dict:
    """Which account runs a command: the offline one unless the network is fully on."""
    return store["online"] if network == "on" else store["offline"]


def new_password() -> str:
    # Long, random, and with every character class Windows' complexity rules may ask for.
    return "Qk!7a" + secrets.token_urlsafe(30)


def sandbox_environment(environ: dict[str, str], temp: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    """The environment handed to the sandbox account: yours without the variables that point
    into your profile (the account's own profile fills them in), TEMP/TMP on the workspace's
    sandbox temp folder, and `extra` (proxy settings, GIT_CONFIG_GLOBAL)."""
    upper = {name.upper() for name in PROFILE_VARIABLES}
    env = {name: value for name, value in environ.items() if name.upper() not in upper and not _frozen_variable(name)}
    env["TEMP"] = env["TMP"] = temp
    # Quark's own quark.exe (PyInstaller) unpacks itself in your temp folder and tells the
    # copies it starts to use that one, which the sandbox account can't open: each copy
    # unpacks its own instead.
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    # Rust's toolchain lives in your home folder; without these the account would look for
    # it in its own (empty) one. They are opened to it for reading (read_paths).
    home = environ.get("USERPROFILE") or str(Path.home())
    for name, folder in (("RUSTUP_HOME", ".rustup"), ("CARGO_HOME", ".cargo")):
        if name not in env and os.path.isdir(os.path.join(home, folder)):
            env[name] = os.path.join(home, folder)
    env.update(extra or {})
    return env


def _frozen_variable(name: str) -> bool:
    """PyInstaller's own variables (quark.exe's unpacked copy): never passed on."""
    upper = name.upper()
    return upper.startswith("_PYI") or upper.startswith("_MEIPASS")


def environment_block(env: dict[str, str]) -> str:
    """CreateProcess's Unicode environment block: NAME=value entries, each ended by a NUL, the
    whole ended by another, sorted the way Windows expects (case-insensitively)."""
    entries = sorted(env.items(), key=lambda item: item[0].upper())
    return "".join(f"{name}={value}\0" for name, value in entries if name and "=" not in name[1:]) + "\0"


def under(path: str, folder: str) -> bool:
    try:
        return os.path.commonpath([os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(folder))]) == os.path.normcase(os.path.abspath(folder))
    except ValueError:  # different drives
        return False


def read_paths(environ: dict[str, str] | None = None, home: str | None = None) -> list[str]:
    """What the sandbox accounts need to read inside your home folder: the folders on PATH
    (programs installed per user), Quark's own Python and packages, and ~/.gitconfig.
    Folders outside the home folder are left alone (Windows lets every user read those)."""
    environ = os.environ if environ is None else environ
    home = home or str(Path.home())
    candidates: list[str] = []
    for entry in environ.get("PATH", "").split(os.pathsep):
        entry = entry.strip().strip('"')
        if entry and "windowsapps" not in entry.lower():
            candidates.append(entry)
    try:
        user_site = site.getusersitepackages()
    except (AttributeError, OSError):
        user_site = ""
    candidates += [
        sys.prefix, sys.base_prefix, os.path.dirname(sys.executable),
        str(Path(__file__).resolve().parent.parent.parent),  # where quark itself is
        user_site,
    ]
    gitconfig = os.path.join(home, ".gitconfig")
    if os.path.isfile(gitconfig):
        candidates.append(gitconfig)
    for toolchain in (".rustup", ".cargo"):  # Rust: rustup's proxies on PATH need both
        if os.path.isdir(os.path.join(home, toolchain)):
            candidates.insert(0, os.path.join(home, toolchain))
    # Quark's own Python and packages wherever they are: the launcher's second stage runs
    # there as the sandbox account. (Outside the home folder they are usually readable
    # already, and the grant may simply be refused there.)
    own = {os.path.normcase(os.path.abspath(p)) for p in candidates[-5:] if p}
    # quark.exe's unpacked copy: a different temporary folder each run, never worth opening.
    unpacked = getattr(sys, "_MEIPASS", None)
    found: list[str] = []
    seen: set[str] = set()
    for path in candidates:
        if not path or not os.path.exists(path):
            continue
        if unpacked and under(path, unpacked):
            continue
        if not under(path, home) and os.path.normcase(os.path.abspath(path)) not in own:
            continue
        if os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(home)):
            continue  # never the whole home folder
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen:
            seen.add(key)
            found.append(os.path.abspath(path))
    return found


# --- Setup and removal (PowerShell, run elevated) --------------------------------------------

SETUP_SCRIPT = r"""
# Started from PowerShell 7 (or anything it started), PSModulePath points at 7's modules,
# which Windows PowerShell 5.1 can't load: go back to 5.1's own.
$env:PSModulePath = (@([Environment]::GetEnvironmentVariable('PSModulePath', 'Machine'), "$PSHOME\Modules") -join ';')
$ErrorActionPreference = 'Stop'
$work = $args[0]
$in = Get-Content -Raw -Path (Join-Path $work 'input.json') | ConvertFrom-Json
Remove-Item -Force (Join-Path $work 'input.json')
$result = @{}
$hide = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'
try {
  foreach ($kind in 'offline', 'online') {
    $u = $in.$kind
    $pw = ConvertTo-SecureString $u.password -AsPlainText -Force
    if (Get-LocalUser -Name $u.name -ErrorAction SilentlyContinue) {
      Set-LocalUser -Name $u.name -Password $pw -PasswordNeverExpires $true -AccountNeverExpires
      Enable-LocalUser -Name $u.name
    } else {
      New-LocalUser -Name $u.name -Password $pw -PasswordNeverExpires -AccountNeverExpires -UserMayNotChangePassword -Description 'Quark: runs sandboxed shell commands' | Out-Null
    }
    $users = Get-LocalGroup -SID 'S-1-5-32-545'
    if (-not (Get-LocalGroupMember -Group $users -Member $u.name -ErrorAction SilentlyContinue)) {
      Add-LocalGroupMember -Group $users -Member $u.name
    }
    if (-not (Test-Path $hide)) { New-Item -Path $hide -Force | Out-Null }
    New-ItemProperty -Path $hide -Name $u.name -Value 0 -PropertyType DWord -Force | Out-Null
    $result[$kind] = (Get-LocalUser -Name $u.name).SID.Value
  }
  Remove-NetFirewallRule -Name $in.rule -ErrorAction SilentlyContinue
  New-NetFirewallRule -Name $in.rule -DisplayName 'Quark sandbox: no network' -Description 'Blocks all outbound traffic of the account Quark runs offline shell commands as.' -Direction Outbound -Action Block -LocalUser ('D:(A;;CC;;;' + $result['offline'] + ')') | Out-Null
  $result['ok'] = $true
} catch {
  $result['ok'] = $false
  $result['error'] = $_.Exception.Message
}
$result | ConvertTo-Json | Set-Content -Encoding UTF8 -Path (Join-Path $work 'result.json')
"""

REMOVE_SCRIPT = r"""
# Started from PowerShell 7 (or anything it started), PSModulePath points at 7's modules,
# which Windows PowerShell 5.1 can't load: go back to 5.1's own.
$env:PSModulePath = (@([Environment]::GetEnvironmentVariable('PSModulePath', 'Machine'), "$PSHOME\Modules") -join ';')
$ErrorActionPreference = 'Continue'
$work = $args[0]
$in = Get-Content -Raw -Path (Join-Path $work 'input.json') | ConvertFrom-Json
$hide = 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon\SpecialAccounts\UserList'
Remove-NetFirewallRule -Name $in.rule -ErrorAction SilentlyContinue
foreach ($name in $in.names) {
  $user = Get-LocalUser -Name $name -ErrorAction SilentlyContinue
  if ($user) {
    Get-CimInstance Win32_UserProfile | Where-Object { $_.SID -eq $user.SID.Value } | Remove-CimInstance -ErrorAction SilentlyContinue
    Remove-LocalUser -Name $name
  }
  Remove-ItemProperty -Path $hide -Name $name -ErrorAction SilentlyContinue
}
@{ ok = $true } | ConvertTo-Json | Set-Content -Encoding UTF8 -Path (Join-Path $work 'result.json')
"""


def _powershell() -> str:
    root = os.environ.get("SystemRoot", r"C:\Windows")
    path = os.path.join(root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    return path if os.path.isfile(path) else (shutil.which("powershell") or "powershell")


def _run_script(script: str, payload: dict) -> dict:  # pragma: no cover - Windows only
    """Runs a PowerShell script with administrator rights (asking for them if this process
    doesn't have them) and returns the JSON it leaves in result.json."""
    # Not mkdtemp: on Python 3.12.4+ its folder lets in only SYSTEM, Administrators and the
    # owner of each file, and the files the elevated script writes belong to Administrators
    # (or to whoever typed their password in the prompt), so this process couldn't read
    # result.json back. A plain folder inherits ~/.quark's entries, which name you.
    base = store_dir() if store_dir().is_dir() else Path(tempfile.gettempdir())
    work = base / f"setup-{secrets.token_hex(8)}"
    work.mkdir()
    try:
        (work / "script.ps1").write_text(script, encoding="utf-8-sig")
        (work / "input.json").write_text(json.dumps(payload), encoding="utf-8")
        args = ["-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(work / "script.ps1"), str(work)]
        if is_admin():
            env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
            subprocess.run([_powershell(), *args], check=False, capture_output=True, env=env)
        else:
            code = run_elevated(_powershell(), subprocess.list2cmdline(args))
            if code is None:
                return {"ok": False, "error": "administrator rights were not granted"}
        try:
            return json.loads((work / "result.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return {"ok": False, "error": "the setup script left no result"}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def is_admin() -> bool:  # pragma: no cover - Windows only
    import ctypes

    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def run_elevated(program: str, parameters: str) -> int | None:  # pragma: no cover - Windows only
    """Starts `program` through the Windows "run as administrator" prompt and waits. None if
    the prompt was refused."""
    import ctypes
    from ctypes import wintypes as w

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", w.DWORD), ("fMask", w.ULONG), ("hwnd", w.HWND), ("lpVerb", w.LPCWSTR),
            ("lpFile", w.LPCWSTR), ("lpParameters", w.LPCWSTR), ("lpDirectory", w.LPCWSTR),
            ("nShow", ctypes.c_int), ("hInstApp", w.HINSTANCE), ("lpIDList", ctypes.c_void_p),
            ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY), ("dwHotKey", w.DWORD),
            ("hIconOrMonitor", w.HANDLE), ("hProcess", w.HANDLE),
        ]

    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x40 | 0x400  # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = "runas"
    info.lpFile = program
    info.lpParameters = parameters
    info.nShow = 0  # SW_HIDE
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = w.BOOL
    if not shell32.ShellExecuteExW(ctypes.byref(info)) or not info.hProcess:
        return None
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    code = w.DWORD()
    kernel.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    kernel.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.CloseHandle(info.hProcess)
    return code.value


# --- DPAPI -----------------------------------------------------------------------------------


def _blob_api():  # pragma: no cover - Windows only
    import ctypes
    from ctypes import wintypes as w

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", w.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    for name in ("CryptProtectData", "CryptUnprotectData"):
        fn = getattr(crypt32, name)
        fn.restype = w.BOOL
        fn.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                       ctypes.c_void_p, w.DWORD, ctypes.POINTER(DATA_BLOB)]
    return ctypes, DATA_BLOB, crypt32, kernel


def protect_secret(text: str) -> str:  # pragma: no cover - Windows only
    ctypes, DATA_BLOB, crypt32, kernel = _blob_api()
    data = text.encode("utf-8")
    buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(blob_in), None, None, None, None, 1, ctypes.byref(blob_out)):
        raise OSError(f"CryptProtectData failed (Windows error {ctypes.get_last_error()})")
    try:
        return base64.b64encode(ctypes.string_at(blob_out.pbData, blob_out.cbData)).decode("ascii")
    finally:
        kernel.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def unprotect_secret(token: str) -> str:  # pragma: no cover - Windows only
    ctypes, DATA_BLOB, crypt32, kernel = _blob_api()
    data = base64.b64decode(token)
    buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 1, ctypes.byref(blob_out)):
        raise OSError(f"CryptUnprotectData failed (Windows error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8")
    finally:
        kernel.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


# --- Checking the network cut ----------------------------------------------------------------


def parse_probe(output: str) -> str:
    """"blocked", "open" or "unknown", from what PROBE_SCRIPT printed."""
    for line in reversed(output.strip().splitlines()):
        word = line.strip().split(" ", 1)[0].upper()
        if word in ("BLOCKED", "OPEN", "UNKNOWN"):
            return word.lower()
    return "unknown"


def probe_network() -> tuple[str, str]:  # pragma: no cover - Windows only
    """Runs PROBE_SCRIPT as the offline account, the way run_shell runs a command with the
    network off, and says whether the connection was refused by the firewall rule."""
    from .winsandbox import launcher_argv

    workspace = store_dir() / "probe"
    workspace.mkdir(parents=True, exist_ok=True)
    inner = [_powershell(), "-NoProfile", "-NonInteractive", "-Command", PROBE_SCRIPT]
    try:
        result = subprocess.run(
            launcher_argv(workspace, inner, network="off"), cwd=workspace, capture_output=True,
            text=True, encoding="utf-8", errors="replace", timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return "unknown", str(exc)
    output = (result.stdout or "") + (result.stderr or "")
    return parse_probe(result.stdout or ""), output.strip()


def network_usable(store: dict | None) -> bool:
    """False only when the last check saw the offline account get through."""
    return not (store and store.get("network_check") == "open")


def check_network(store: dict, out=print) -> str:  # pragma: no cover - Windows only
    """Checks the network cut, saves the answer in the store and says it."""
    verdict, detail = probe_network()
    store["network_check"] = verdict
    try:
        (store_dir() / STORE_FILE).write_text(json.dumps(store, indent=1), encoding="utf-8")
    except OSError:
        pass
    if verdict == "blocked":
        out("Checked: the sandbox account's connections are refused by the firewall rule.")
    elif verdict == "open":
        out(FIREWALL_IGNORED)
    else:
        out("Could not check the network cut (no internet here?): " + (detail.splitlines()[-1] if detail else "no answer"))
    return verdict


# --- The commands ----------------------------------------------------------------------------


def grant_ancestors(store: dict, roots: list[Path]) -> bool:  # pragma: no cover - Windows only
    """ANCESTOR_GRANT for both accounts on every folder above `roots` that doesn't have it yet
    (remembered in the store, so `quark sandbox remove` takes them back). True if any was new."""
    from .winsandbox import SandboxError, _Windows

    win = _Windows()
    known = {os.path.normcase(path) for path in store.get("ancestor_grants", [])}
    added = []
    for root in roots:
        for parent in Path(root).resolve().parents:
            key = os.path.normcase(str(parent))
            if key in known or parent == Path(parent.anchor):
                continue
            known.add(key)
            try:
                for kind in ("offline", "online"):
                    win.grant(parent, store[kind]["sid"], ANCESTOR_GRANT, 0)
                added.append(str(parent))
            except (SandboxError, OSError):
                pass
    if added:
        store["ancestor_grants"] = [*store.get("ancestor_grants", []), *added]
    return bool(added)


# Files inside folders opened for reading that hold credentials: kept closed to the sandbox
# accounts with a deny entry, which wins over the folder's inherited allow. ~/.cargo is opened
# so cargo finds its toolchain, but credentials.toml holds the crates.io token, which a
# sandboxed command must not read (and send anywhere with the network on).
SECRET_NAMES = ("credentials.toml", "credentials", ".credentials.toml", ".git-credentials", ".npmrc", ".pypirc", ".netrc")


def secret_files(paths: list[str]) -> list[str]:
    """The credential files (SECRET_NAMES) directly inside the folders in `paths`, and inside a
    `.cargo` among them, that exist now."""
    found = []
    for path in paths:
        if not os.path.isdir(path):
            continue
        for name in SECRET_NAMES:
            candidate = os.path.join(path, name)
            if os.path.isfile(candidate) and candidate not in found:
                found.append(candidate)
    return found


def deny_secret_reads(store: dict, paths: list[str]) -> None:  # pragma: no cover - Windows only
    """A deny-read entry for both accounts on each credential file in `paths` (idempotent)."""
    from .winsandbox import SandboxError, _Windows

    win = _Windows()
    for path in secret_files(paths):
        for kind in ("offline", "online"):
            try:
                win.deny_change(Path(path), store[kind]["sid"], READ_GRANT)
            except (SandboxError, OSError):
                pass


def grant_reads(store: dict, paths: list[str]) -> list[str]:  # pragma: no cover - Windows only
    """Lets both sandbox accounts read (and run) `paths`. Returns the ones it couldn't."""
    from .winsandbox import OBJECT_INHERIT, CONTAINER_INHERIT, SandboxError, _Windows

    win = _Windows()
    failed = []
    for path in paths:
        inherit = OBJECT_INHERIT | CONTAINER_INHERIT if os.path.isdir(path) else 0
        for kind in ("offline", "online"):
            try:
                win.grant(Path(path), store[kind]["sid"], READ_GRANT, inherit)
            except (SandboxError, OSError):
                failed.append(path)
                break
    deny_secret_reads(store, [path for path in paths if path not in failed])
    return failed


def setup(out=print) -> int:  # pragma: no cover - Windows only
    if os.name != "nt":
        out("`quark sandbox setup` is for Windows. On Linux and macOS the sandbox needs no setup.")
        return 1
    passwords = {"offline": new_password(), "online": new_password()}
    payload = {
        "offline": {"name": OFFLINE_NAME, "password": passwords["offline"]},
        "online": {"name": ONLINE_NAME, "password": passwords["online"]},
        "rule": FIREWALL_RULE,
    }
    out("Creating the sandbox accounts (Windows asks for administrator rights)...")
    store_dir().mkdir(parents=True, exist_ok=True)
    result = _run_script(SETUP_SCRIPT, payload)
    if not result.get("ok"):
        out(f"Setup failed: {result.get('error', 'unknown error')}")
        return 1
    store = {
        "offline": {"name": OFFLINE_NAME, "sid": result["offline"], "password": protect_secret(passwords["offline"])},
        "online": {"name": ONLINE_NAME, "sid": result["online"], "password": protect_secret(passwords["online"])},
        "rule": FIREWALL_RULE,
    }
    paths = read_paths()
    out(f"Letting the sandbox accounts read {len(paths)} folder(s) of programs in your home folder...")
    failed = grant_reads(store, paths)
    store["read_grants"] = [path for path in paths if path not in failed]
    (store_dir() / STORE_FILE).write_text(json.dumps(store, indent=1), encoding="utf-8")
    home = str(Path.home())
    for path in failed:
        if under(path, home):
            out(f"  could not open {path} to them; programs there won't run sandboxed")
    verdict = check_network(store, out)
    out(
        "Done. With --shell-sandbox, run_shell commands now run as a separate account that can't "
        "read your home folder"
        + (", and --shell-network off / --shell-allow-domain work on Windows." if verdict != "open" else ".")
    )
    return 0


def remove(out=print) -> int:  # pragma: no cover - Windows only
    if os.name != "nt":
        out("Nothing to remove: `quark sandbox setup` is for Windows.")
        return 1
    store = load_store()
    if store is not None:
        from .winsandbox import _Windows

        win = _Windows()
        grants = store.get("read_grants", [])
        # The deny entries on credential files go too (revoke takes every entry for the SID).
        for path in [*grants, *store.get("ancestor_grants", []), *secret_files(grants)]:
            for kind in ("offline", "online"):
                try:
                    win.revoke(Path(path), store[kind]["sid"])
                except Exception:  # noqa: BLE001 - best effort, the account goes anyway
                    pass
    out("Removing the sandbox accounts (Windows asks for administrator rights)...")
    result = _run_script(REMOVE_SCRIPT, {"names": [OFFLINE_NAME, ONLINE_NAME], "rule": FIREWALL_RULE})
    if not result.get("ok"):
        out(f"Removal failed: {result.get('error', 'unknown error')}")
        return 1
    try:
        (store_dir() / STORE_FILE).unlink()
    except OSError:
        pass
    out("Done. run_shell's Windows sandbox is back to the one that needs no administrator rights.")
    return 0


def status(out=print) -> int:
    if os.name != "nt":
        out("The stronger sandbox is Windows only; nothing to set up here.")
        return 0
    store = load_store()
    if store is None:
        out(NOT_SET_UP)
        return 0
    out(f"Set up: {store['offline']['name']} (no network) and {store['online']['name']} (network on).")
    out(f"Folders opened to them for reading: {len(store.get('read_grants', []))}.")
    check_network(store, out)
    return 0


def command(args) -> int:
    action = getattr(args, "sandbox_command", None) or "status"
    if action == "setup":
        return setup()
    if action == "remove":
        return remove()
    return status()
