"""run_shell's sandbox on Windows: low integrity plus per-project denies, no administrator rights.

Linux has bubblewrap and macOS has Seatbelt. Windows has nothing a normal user can switch on
for one command that also cuts the network, so this confines what can be confined without
administrator rights:

- **Writes.** The command runs at *low integrity* (Windows' mandatory integrity control, what
  browsers have used for their sandboxes since Vista). A low-integrity process can't write
  to anything that isn't labelled low, whatever the permissions say: the home folder, other
  projects, Program Files, the registry (HKCU too). Quark labels the workspace and a temp
  folder of its own low, so the command can write there. Reads are not limited.
- **Other projects sandboxed before.** Their folders are labelled low too, so each workspace
  also gets a SID of its own, the command's token is restricted to the user's SIDs plus
  that one (which takes nothing else away), and every sandboxed workspace denies the others'
  SIDs any change.
- **The workspace's .git.** Like the read-only binds on Linux: `.git/hooks` and `.git/config`
  deny the workspace SID any change, and `.git` can't be renamed or deleted, so a command
  can't plant something that git runs later, outside the sandbox.
- **Other windows.** Low integrity already can't send keys or messages to the user's windows.
  On top, the command gets a desktop of its own and runs in a job object with the UI limits
  on (no clipboard, no handles to windows outside the job, no system settings), which also
  ends everything it started when the command ends or is stopped.

Why not a write-restricted token on its own, as Codex's "unelevated" sandbox does: since
Python 3.12.4, `tempfile.mkdtemp()` and pytest's `tmp_path` create folders whose permissions
name only the owner, SYSTEM and Administrators, which a write-restricted token can't write
into (tested on CI: pip failed there, and so did Git Bash, whose pipes name only the user). Integrity labels don't depend on
those permissions.

What can't be done without administrator rights (Codex's write-up reached the same place):
**the network**. Windows Firewall can't tell one process tree of the user's from another,
so `--shell-network off` and `--shell-allow-domain` are refused on Windows rather than
faked. Secrets in the home folder (.ssh, ...) can't be hidden from reads either. Places
Windows itself keeps writable at low integrity (%USERPROFILE%\\AppData\\LocalLow) stay so.

The labels and denies are real entries in the workspace's security descriptors and stay
after Quark exits. Labelling a workspace the first time can take a while on a large tree.
Any other low-integrity program of the user's could also write into a sandboxed workspace.

How it runs: run_shell starts `python -c BOOT` (or the frozen quark.exe with
`WINSANDBOX_FLAG`), which is this module's main(): it sets up the labels, the token, the
desktop and the job, starts the real shell command with CreateProcessAsUserW (allowed
without privileges because the token is a restricted copy of the caller's own), passes
its own stdin/stdout/stderr down, waits, and exits with the command's exit code. If any
step fails it exits 125 with an error and the command never runs unsandboxed."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

WINSANDBOX_FLAG = "__quark_winsandbox__"
SETUP_FAILED = 125

# File access rights.
FILE_READ_DATA = 0x0001
FILE_WRITE_DATA = 0x0002  # FILE_ADD_FILE on a folder
FILE_APPEND_DATA = 0x0004  # FILE_ADD_SUBDIRECTORY on a folder
FILE_WRITE_EA = 0x0010
FILE_DELETE_CHILD = 0x0040
FILE_WRITE_ATTRIBUTES = 0x0100
DELETE = 0x00010000
READ_CONTROL = 0x00020000
WRITE_DAC = 0x00040000
WRITE_OWNER = 0x00080000
FILE_GENERIC_READ = 0x00120089
FILE_GENERIC_WRITE = 0x00120116
FILE_GENERIC_EXECUTE = 0x001200A0
# What it is denied on protected paths: every kind of change, but nothing that reading needs
# (FILE_GENERIC_WRITE also holds SYNCHRONIZE and READ_CONTROL, which a deny would break reads with).
DENY_CHANGE = (
    FILE_WRITE_DATA | FILE_APPEND_DATA | FILE_WRITE_EA | FILE_WRITE_ATTRIBUTES
    | FILE_DELETE_CHILD | DELETE | WRITE_DAC | WRITE_OWNER
)
OBJECT_INHERIT = 0x1
CONTAINER_INHERIT = 0x2

SIDS_FILE = "windows-sandbox-sids.json"


# --- Pieces that don't touch the Windows API (tested on every OS) ---------------------------


def new_sid() -> str:
    """A random SID that belongs to no account, in the form Codex uses too."""
    return "S-1-5-21-" + "-".join(str(secrets.randbelow(2**32)) for _ in range(4))


def workspace_key(workspace: Path) -> str:
    return os.path.normcase(os.path.realpath(workspace))


def workspace_sid(workspace: Path, store_dir: Path) -> str:
    """This workspace's SID, made on first use and kept in store_dir. One per workspace, so a
    command sandboxed in one project can't write into another project that has its own grant."""
    path = store_dir / SIDS_FILE
    try:
        sids = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(sids, dict):
            sids = {}
    except (OSError, ValueError):
        sids = {}
    key = workspace_key(workspace)
    sid = sids.get(key)
    if isinstance(sid, str) and re.fullmatch(r"S-1-5-21(-\d+){4}", sid):
        return sid
    sid = new_sid()
    sids[key] = sid
    store_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(sids, indent=1), encoding="utf-8")
    os.replace(tmp, path)
    return sid


def sandbox_temp_dir(workspace: Path, base: str | None = None) -> Path:
    """The temp folder a sandboxed command gets (TEMP/TMP): its own, per workspace, since it
    can't write to the user's."""
    digest = hashlib.sha256(workspace_key(workspace).encode("utf-8")).hexdigest()[:12]
    return Path(base or tempfile.gettempdir()) / f"quark-sandbox-{digest}"


_ACE = re.compile(r"\((A|D);([^;]*);([^;]*);[^;]*;[^;]*;([^)]*)\)")
# SDDL's letter forms of the rights in WORKSPACE_GRANT / DENY_CHANGE.
_SDDL_RIGHTS = {
    "GA": 0x1F01FF, "GR": FILE_GENERIC_READ, "GW": FILE_GENERIC_WRITE, "GX": FILE_GENERIC_EXECUTE,
    "FA": 0x1F01FF, "FR": FILE_GENERIC_READ, "FW": FILE_GENERIC_WRITE, "FX": FILE_GENERIC_EXECUTE,
    "SD": DELETE, "RC": READ_CONTROL, "WD": WRITE_DAC, "WO": WRITE_OWNER,
    "CC": 0x1, "DC": 0x2, "LC": 0x4, "SW": 0x8, "RP": 0x10, "WP": 0x20, "DT": 0x40, "LO": 0x80, "CR": 0x100,
}


def _rights(text: str) -> int:
    if text.lower().startswith("0x"):
        return int(text, 16)
    mask = 0
    for i in range(0, len(text), 2):
        mask |= _SDDL_RIGHTS.get(text[i : i + 2], 0)
    return mask


def dacl_has(sddl: str, sid: str, kind: str, mask: int, inherit: bool) -> bool:
    """Whether an SDDL DACL already holds an explicit `kind` ("A" allow, "D" deny) entry for
    `sid` covering `mask`, inheritable to files and folders when `inherit`."""
    for ace_type, flags, rights, trustee in _ACE.findall(sddl):
        if ace_type != kind or trustee.upper() != sid.upper() or "ID" in flags:
            continue
        if inherit and not ("OI" in flags and "CI" in flags):
            continue
        if "IO" in flags:
            continue
        if _rights(rights) & mask == mask:
            return True
    return False


LOW_LABEL = "(ML;OICI;NW;;;LW)"  # low integrity, inherited by files and folders, no write up
LOW_LABEL_FILE = "(ML;;NW;;;LW)"
# What a folder without a label behaves as: medium integrity. Put back on a granted path after
# its command, in place of the low label it had for that command.
MEDIUM_LABEL = "(ML;OICI;NW;;;ME)"
MEDIUM_LABEL_FILE = "(ML;;NW;;;ME)"


def final_path_matches(final: str, approved: str) -> bool:
    r"""Whether Windows' own name for an opened path (GetFinalPathNameByHandle, with its
    \\?\ or \\?\UNC\ prefix) is the approved path, compared as Windows compares names."""
    long_prefix = "\\\\?\\"
    unc_prefix = long_prefix + "UNC\\"
    if final.startswith(unc_prefix):
        final = "\\\\" + final[len(unc_prefix):]
    elif final.startswith(long_prefix):
        final = final[len(long_prefix):]

    def norm(path: str) -> str:
        return path.replace("/", "\\").rstrip("\\").lower()

    return norm(final) == norm(approved)


def has_low_label(sddl: str) -> bool:
    """Whether an SDDL SACL holds an explicit, inheritable low-integrity label."""
    return LOW_LABEL in sddl


def command_line(argv: list[str] | str) -> str:
    """The command line CreateProcess gets for what WindowsShell.argv gives: a list, or a bare
    string for cmd.exe, which subprocess would have run as COMSPEC /c "string"."""
    if isinstance(argv, str):
        comspec = os.environ.get("COMSPEC", "cmd.exe")
        return f'{comspec} /c "{argv}"'
    return subprocess.list2cmdline(argv)


def git_tls_env(environ) -> dict[str, str]:
    """Git's HTTPS through OpenSSL instead of Windows' own TLS (schannel, Git for Windows'
    default), which fails inside the sandbox ("AcquireCredentialsHandle failed:
    SEC_E_NO_CREDENTIALS"): GIT_CONFIG_COUNT entries, after any already set."""
    try:
        count = int(environ.get("GIT_CONFIG_COUNT", "0"))
    except ValueError:
        return {}
    for i in range(count):
        if environ.get(f"GIT_CONFIG_KEY_{i}", "").lower() == "http.sslbackend":
            return {}
    return {f"GIT_CONFIG_KEY_{count}": "http.sslBackend", f"GIT_CONFIG_VALUE_{count}": "openssl", "GIT_CONFIG_COUNT": str(count + 1)}


def launcher_argv(
    workspace: Path, inner: list[str] | str, grants: list[str] | tuple = (), network: str = "on"
) -> list[str]:
    """The argv run_shell starts: this module's main() in a fresh process, given the
    workspace, the paths the user approved for this one command (pathgrants.py), and the
    command line to run sandboxed."""
    args = ["--workspace", str(workspace)]
    for path in grants:
        args += ["--grant", str(path)]
    if network != "on":
        args += ["--network", network]  # "off", or "proxy:PORT" (winusers.py)
    args += ["--", command_line(inner)]
    return _python_argv(args)


def _python_argv(args: list[str]) -> list[str]:
    """This module's main() in a fresh process, with `args`."""
    if getattr(sys, "frozen", False):  # quark.exe built by PyInstaller
        return [sys.executable, WINSANDBOX_FLAG, *args]
    # Not `-m`: that puts the current folder (the workspace, which the sandboxed commands can
    # write to) first on sys.path, and this process runs unsandboxed. `-c` adds it too, so the
    # first thing BOOT does is replace it with the folder that holds this copy of Quark.
    package_parent = str(Path(__file__).resolve().parent.parent.parent)
    boot = (
        f"import sys; sys.path[0] = {package_parent!r}; "
        "from quark.tools.winsandbox import main; sys.exit(main(sys.argv[1:]))"
    )
    return [sys.executable, "-c", boot, *args]


# --- The Windows side ------------------------------------------------------------------------


def _win():  # pragma: no cover - Windows only
    """ctypes bindings, loaded only on Windows."""
    import ctypes
    from ctypes import wintypes as w

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user = ctypes.WinDLL("user32", use_last_error=True)

    class SID_AND_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", w.DWORD)]

    class TRUSTEE_W(ctypes.Structure):
        _fields_ = [
            ("pMultipleTrustee", ctypes.c_void_p),
            ("MultipleTrusteeOperation", ctypes.c_int),
            ("TrusteeForm", ctypes.c_int),
            ("TrusteeType", ctypes.c_int),
            ("ptstrName", ctypes.c_void_p),
        ]

    class EXPLICIT_ACCESS_W(ctypes.Structure):
        _fields_ = [
            ("grfAccessPermissions", w.DWORD),
            ("grfAccessMode", ctypes.c_int),
            ("grfInheritance", w.DWORD),
            ("Trustee", TRUSTEE_W),
        ]

    class SECURITY_ATTRIBUTES(ctypes.Structure):
        _fields_ = [("nLength", w.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", w.BOOL)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [
            ("cb", w.DWORD), ("lpReserved", w.LPWSTR), ("lpDesktop", w.LPWSTR), ("lpTitle", w.LPWSTR),
            ("dwX", w.DWORD), ("dwY", w.DWORD), ("dwXSize", w.DWORD), ("dwYSize", w.DWORD),
            ("dwXCountChars", w.DWORD), ("dwYCountChars", w.DWORD), ("dwFillAttribute", w.DWORD),
            ("dwFlags", w.DWORD), ("wShowWindow", w.WORD), ("cbReserved2", w.WORD),
            ("lpReserved2", ctypes.c_void_p), ("hStdInput", w.HANDLE), ("hStdOutput", w.HANDLE),
            ("hStdError", w.HANDLE),
        ]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", w.HANDLE), ("hThread", w.HANDLE), ("dwProcessId", w.DWORD), ("dwThreadId", w.DWORD)]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(name, ctypes.c_ulonglong) for name in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
            ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
            ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD), ("SchedulingClass", w.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [(name, w.DWORD) for name in (
            "dwFileAttributes", "ftCreationLow", "ftCreationHigh", "ftAccessLow", "ftAccessHigh",
            "ftWriteLow", "ftWriteHigh", "dwVolumeSerialNumber", "nFileSizeHigh", "nFileSizeLow",
            "nNumberOfLinks", "nFileIndexHigh", "nFileIndexLow")]

    def fn(dll, name, restype, *argtypes):
        f = getattr(dll, name)
        f.restype = restype
        f.argtypes = list(argtypes)
        return f

    P = ctypes.c_void_p
    api = {
        "ConvertStringSidToSidW": fn(advapi, "ConvertStringSidToSidW", w.BOOL, w.LPCWSTR, ctypes.POINTER(P)),
        "ConvertSidToStringSidW": fn(advapi, "ConvertSidToStringSidW", w.BOOL, P, ctypes.POINTER(w.LPWSTR)),
        "CreateWellKnownSid": fn(advapi, "CreateWellKnownSid", w.BOOL, ctypes.c_int, P, P, ctypes.POINTER(w.DWORD)),
        "OpenProcessToken": fn(advapi, "OpenProcessToken", w.BOOL, w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)),
        "GetTokenInformation": fn(advapi, "GetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int, P, w.DWORD, ctypes.POINTER(w.DWORD)),
        "SetTokenInformation": fn(advapi, "SetTokenInformation", w.BOOL, w.HANDLE, ctypes.c_int, P, w.DWORD),
        "CreateRestrictedToken": fn(
            advapi, "CreateRestrictedToken", w.BOOL, w.HANDLE, w.DWORD, w.DWORD, P, w.DWORD, P, w.DWORD,
            ctypes.POINTER(SID_AND_ATTRIBUTES), ctypes.POINTER(w.HANDLE)),
        "SetEntriesInAclW": fn(advapi, "SetEntriesInAclW", w.DWORD, w.ULONG, ctypes.POINTER(EXPLICIT_ACCESS_W), P, ctypes.POINTER(P)),
        "GetNamedSecurityInfoW": fn(
            advapi, "GetNamedSecurityInfoW", w.DWORD, w.LPCWSTR, ctypes.c_int, w.DWORD,
            P, P, ctypes.POINTER(P), P, ctypes.POINTER(P)),
        "SetNamedSecurityInfoW": fn(
            advapi, "SetNamedSecurityInfoW", w.DWORD, w.LPWSTR, ctypes.c_int, w.DWORD, P, P, P, P),
        "ConvertSecurityDescriptorToStringSecurityDescriptorW": fn(
            advapi, "ConvertSecurityDescriptorToStringSecurityDescriptorW", w.BOOL, P, w.DWORD, w.DWORD,
            ctypes.POINTER(w.LPWSTR), P),
        "ConvertStringSecurityDescriptorToSecurityDescriptorW": fn(
            advapi, "ConvertStringSecurityDescriptorToSecurityDescriptorW", w.BOOL, w.LPCWSTR, w.DWORD,
            ctypes.POINTER(P), P),
        "CreateProcessAsUserW": fn(
            advapi, "CreateProcessAsUserW", w.BOOL, w.HANDLE, w.LPCWSTR, w.LPWSTR, P, P, w.BOOL, w.DWORD,
            P, w.LPCWSTR, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)),
        "GetSecurityDescriptorSacl": fn(advapi, "GetSecurityDescriptorSacl", w.BOOL, P, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(P), ctypes.POINTER(ctypes.c_int)),
        "GetSecurityDescriptorDacl": fn(advapi, "GetSecurityDescriptorDacl", w.BOOL, P, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(P), ctypes.POINTER(ctypes.c_int)),
        "GetCurrentProcess": fn(kernel, "GetCurrentProcess", w.HANDLE),
        "CloseHandle": fn(kernel, "CloseHandle", w.BOOL, w.HANDLE),
        "LocalFree": fn(kernel, "LocalFree", P, P),
        "GetStdHandle": fn(kernel, "GetStdHandle", w.HANDLE, w.DWORD),
        "SetHandleInformation": fn(kernel, "SetHandleInformation", w.BOOL, w.HANDLE, w.DWORD, w.DWORD),
        "CreateJobObjectW": fn(kernel, "CreateJobObjectW", w.HANDLE, P, w.LPCWSTR),
        "SetInformationJobObject": fn(kernel, "SetInformationJobObject", w.BOOL, w.HANDLE, ctypes.c_int, P, w.DWORD),
        "AssignProcessToJobObject": fn(kernel, "AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE),
        "ResumeThread": fn(kernel, "ResumeThread", w.DWORD, w.HANDLE),
        "TerminateProcess": fn(kernel, "TerminateProcess", w.BOOL, w.HANDLE, w.UINT),
        "WaitForSingleObject": fn(kernel, "WaitForSingleObject", w.DWORD, w.HANDLE, w.DWORD),
        "GetExitCodeProcess": fn(kernel, "GetExitCodeProcess", w.BOOL, w.HANDLE, ctypes.POINTER(w.DWORD)),
        "GetProcessWindowStation": fn(user, "GetProcessWindowStation", w.HANDLE),
        "GetUserObjectInformationW": fn(user, "GetUserObjectInformationW", w.BOOL, w.HANDLE, ctypes.c_int, P, w.DWORD, ctypes.POINTER(w.DWORD)),
        "CreateDesktopW": fn(user, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, P, w.DWORD, w.DWORD, ctypes.POINTER(SECURITY_ATTRIBUTES)),
        "CloseDesktop": fn(user, "CloseDesktop", w.BOOL, w.HANDLE),
        "CreateProcessWithLogonW": fn(
            advapi, "CreateProcessWithLogonW", w.BOOL, w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.DWORD, w.LPCWSTR,
            w.LPWSTR, w.DWORD, P, w.LPCWSTR, ctypes.POINTER(STARTUPINFOW), ctypes.POINTER(PROCESS_INFORMATION)),
        "GetUserProfileDirectoryW": fn(
            ctypes.WinDLL("userenv", use_last_error=True), "GetUserProfileDirectoryW", w.BOOL, w.HANDLE, w.LPWSTR,
            ctypes.POINTER(w.DWORD)),
        "CreateFileW": fn(kernel, "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, P, w.DWORD, w.DWORD, w.HANDLE),
        "GetFileInformationByHandle": fn(
            kernel, "GetFileInformationByHandle", w.BOOL, w.HANDLE, ctypes.POINTER(BY_HANDLE_FILE_INFORMATION)),
        "GetFinalPathNameByHandleW": fn(kernel, "GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD),
    }
    types = {
        "SID_AND_ATTRIBUTES": SID_AND_ATTRIBUTES, "TRUSTEE_W": TRUSTEE_W, "EXPLICIT_ACCESS_W": EXPLICIT_ACCESS_W,
        "SECURITY_ATTRIBUTES": SECURITY_ATTRIBUTES, "STARTUPINFOW": STARTUPINFOW,
        "PROCESS_INFORMATION": PROCESS_INFORMATION,
        "JOBOBJECT_EXTENDED_LIMIT_INFORMATION": JOBOBJECT_EXTENDED_LIMIT_INFORMATION,
        "BY_HANDLE_FILE_INFORMATION": BY_HANDLE_FILE_INFORMATION,
    }
    return ctypes, w, api, types


class SandboxError(Exception):
    pass


class _Windows:  # pragma: no cover - Windows only
    SE_FILE_OBJECT = 1
    DACL_SECURITY_INFORMATION = 0x4
    LABEL_SECURITY_INFORMATION = 0x10
    TokenIntegrityLevel = 25
    SE_GROUP_ENABLED, SE_GROUP_USE_FOR_DENY_ONLY, SE_GROUP_INTEGRITY = 0x4, 0x10, 0x20
    LOW_INTEGRITY_SID = "S-1-16-4096"
    GRANT_ACCESS, DENY_ACCESS, REVOKE_ACCESS = 1, 3, 4
    TOKEN_QUERY, TOKEN_DUPLICATE, TOKEN_ASSIGN_PRIMARY, TOKEN_ADJUST_DEFAULT = 0x8, 0x2, 0x1, 0x80
    TokenGroups, TokenDefaultDacl = 2, 6
    SE_GROUP_LOGON_ID = 0xC0000000
    DISABLE_MAX_PRIVILEGE = 0x1

    def __init__(self):
        self.ctypes, self.w, self.api, self.t = _win()

    def check(self, ok, what: str):
        if not ok:
            raise SandboxError(f"{what} failed (Windows error {self.ctypes.get_last_error()})")
        return ok

    # SIDs
    def sid(self, text: str):
        ptr = self.ctypes.c_void_p()
        self.check(self.api["ConvertStringSidToSidW"](text, self.ctypes.byref(ptr)), f"ConvertStringSidToSid({text})")
        return ptr  # LocalFree'd never: a few bytes for a process that lives one command

    def sid_text(self, ptr) -> str:
        out = self.w.LPWSTR()
        self.check(self.api["ConvertSidToStringSidW"](ptr, self.ctypes.byref(out)), "ConvertSidToStringSid")
        return out.value

    # ACLs
    def sddl(self, path: str, info: int) -> str:
        sd = self.ctypes.c_void_p()
        err = self.api["GetNamedSecurityInfoW"](
            path, self.SE_FILE_OBJECT, info, None, None, None, None, self.ctypes.byref(sd))
        if err:
            raise SandboxError(f"reading the permissions of {path} failed (Windows error {err})")
        out = self.w.LPWSTR()
        self.check(self.api["ConvertSecurityDescriptorToStringSecurityDescriptorW"](
            sd, 1, info, self.ctypes.byref(out), None), "ConvertSecurityDescriptorToString")
        text = out.value or ""
        self.api["LocalFree"](sd)
        self.api["LocalFree"](self.ctypes.cast(out, self.ctypes.c_void_p))
        return text

    def dacl_sddl(self, path: str) -> str:
        return self.sddl(path, self.DACL_SECURITY_INFORMATION)

    def label_low(self, path: Path) -> bool:
        """Give `path` (and, through inheritance, everything in it) a low-integrity label, so
        a low-integrity command can write there. False when it already had one."""
        current = self.sddl(str(path), self.LABEL_SECURITY_INFORMATION)
        if has_low_label(current) or (not os.path.isdir(path) and LOW_LABEL_FILE in current):
            return False
        self.set_label(path, LOW_LABEL if os.path.isdir(path) else LOW_LABEL_FILE)
        return True

    def set_label(self, path: Path, ace: str) -> None:
        c = self.ctypes
        sd = self.security_descriptor("S:" + ace)
        present, sacl, defaulted = c.c_int(), c.c_void_p(), c.c_int()
        self.check(self.api["GetSecurityDescriptorSacl"](sd, c.byref(present), c.byref(sacl), c.byref(defaulted)),
                   "GetSecurityDescriptorSacl")
        err = self.api["SetNamedSecurityInfoW"](
            str(path), self.SE_FILE_OBJECT, self.LABEL_SECURITY_INFORMATION, None, None, None, sacl)
        self.api["LocalFree"](sd)
        if err:
            raise SandboxError(f"labelling {path} for the sandbox failed (Windows error {err})")

    def pin(self, path: str):
        """Opens an approved path so it can't be moved or deleted while the command runs (no
        delete sharing; Windows also refuses to rename a folder above an open one), and checks
        it is still that path: not a link or junction, and Windows' own name for it is the
        approved one. Returns the handle, closed after the command."""
        c, w = self.ctypes, self.w
        handle = self.api["CreateFileW"](
            path, READ_CONTROL, 0x1 | 0x2, None, 3,  # FILE_SHARE_READ | FILE_SHARE_WRITE, OPEN_EXISTING
            0x02000000 | 0x00200000, None)  # FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT
        if not handle or handle == w.HANDLE(-1).value:
            raise SandboxError(f"opening {path} failed (Windows error {c.get_last_error()})")
        try:
            info = self.t["BY_HANDLE_FILE_INFORMATION"]()
            self.check(self.api["GetFileInformationByHandle"](handle, c.byref(info)), "GetFileInformationByHandle")
            if info.dwFileAttributes & 0x400:  # FILE_ATTRIBUTE_REPARSE_POINT
                raise SandboxError(f"{path} is now a link or junction, not the approved folder")
            buffer = c.create_unicode_buffer(32768)
            self.check(self.api["GetFinalPathNameByHandleW"](handle, buffer, 32768, 0), "GetFinalPathNameByHandle")
            if not final_path_matches(buffer.value, path):
                raise SandboxError(f"{path} now leads to {buffer.value}, not the approved path")
        except BaseException:
            self.api["CloseHandle"](handle)
            raise
        return handle

    def add_ace(self, path: str, sid_text: str, mode: int, mask: int, inherit: int):
        dacl, sd = self.ctypes.c_void_p(), self.ctypes.c_void_p()
        err = self.api["GetNamedSecurityInfoW"](
            path, self.SE_FILE_OBJECT, self.DACL_SECURITY_INFORMATION, None, None,
            self.ctypes.byref(dacl), None, self.ctypes.byref(sd))
        if err:
            raise SandboxError(f"reading the permissions of {path} failed (Windows error {err})")
        sid = self.sid(sid_text)
        entry = self.t["EXPLICIT_ACCESS_W"]()
        entry.grfAccessPermissions = mask
        entry.grfAccessMode = mode
        entry.grfInheritance = inherit
        entry.Trustee.TrusteeForm = 0  # TRUSTEE_IS_SID
        entry.Trustee.ptstrName = sid
        new = self.ctypes.c_void_p()
        err = self.api["SetEntriesInAclW"](1, self.ctypes.byref(entry), dacl, self.ctypes.byref(new))
        if err:
            raise SandboxError(f"SetEntriesInAcl failed for {path} (Windows error {err})")
        # SetNamedSecurityInfo also hands an inheritable entry down to everything below.
        err = self.api["SetNamedSecurityInfoW"](
            path, self.SE_FILE_OBJECT, self.DACL_SECURITY_INFORMATION, None, None, new, None)
        self.api["LocalFree"](new)
        self.api["LocalFree"](sd)
        if err:
            raise SandboxError(f"changing the permissions of {path} failed (Windows error {err})")

    def grant(self, path: Path, sid_text: str, mask: int, inherit: int) -> bool:
        """An allow entry for `sid_text`, unless one covering `mask` is already there."""
        if dacl_has(self.dacl_sddl(str(path)), sid_text, "A", mask, inherit=bool(inherit)):
            return False
        self.add_ace(str(path), sid_text, self.GRANT_ACCESS, mask, inherit)
        return True

    def revoke(self, path: Path, sid_text: str) -> None:
        """Takes every explicit entry for `sid_text` off `path`."""
        self.add_ace(str(path), sid_text, self.REVOKE_ACCESS, 0, 0)

    def deny_change(self, path: Path, sid_text: str, mask: int = DENY_CHANGE, inherit: bool = False):
        flags = OBJECT_INHERIT | CONTAINER_INHERIT if inherit else 0
        if not dacl_has(self.dacl_sddl(str(path)), sid_text, "D", mask, inherit=inherit):
            self.add_ace(str(path), sid_text, self.DENY_ACCESS, mask, flags)

    # Token
    def groups(self, token):
        """The token's groups as (SID text, attributes)."""
        c, w = self.ctypes, self.w
        size = w.DWORD(0)
        self.api["GetTokenInformation"](token, self.TokenGroups, None, 0, c.byref(size))
        buffer = c.create_string_buffer(size.value)
        self.check(self.api["GetTokenInformation"](token, self.TokenGroups, buffer, size, c.byref(size)), "GetTokenInformation")
        count = w.DWORD.from_buffer(buffer).value
        offset = c.sizeof(c.c_void_p)  # GroupCount, padded to pointer alignment
        entries = (self.t["SID_AND_ATTRIBUTES"] * count).from_buffer(buffer, offset)
        return [(self.sid_text(entry.Sid), entry.Attributes) for entry in entries]

    def sandbox_token(self, workspace_sid: str):
        """The command's token: the user's own, at low integrity, without privileges, and
        restricted to the user's own SIDs plus this workspace's. The low integrity is
        what confines writes (to low-labelled places: this workspace, its temp folder). The
        restriction is only there so that deny entries for the workspace SID apply (.git,
        other workspaces); with the user's SIDs in the list it takes nothing else away."""
        c, w = self.ctypes, self.w
        token = w.HANDLE()
        access = self.TOKEN_QUERY | self.TOKEN_DUPLICATE | self.TOKEN_ASSIGN_PRIMARY | self.TOKEN_ADJUST_DEFAULT
        self.check(self.api["OpenProcessToken"](self.api["GetCurrentProcess"](), access, c.byref(token)), "OpenProcessToken")
        user_sid = self.current_user_sid()
        logon_text = None
        restricting = [user_sid, workspace_sid]
        for sid, attributes in self.groups(token):
            if attributes & self.SE_GROUP_LOGON_ID == self.SE_GROUP_LOGON_ID:
                logon_text = sid
            if attributes & self.SE_GROUP_INTEGRITY or not attributes & self.SE_GROUP_ENABLED:
                continue
            restricting.append(sid)
        pointers = [self.sid(sid) for sid in dict.fromkeys(restricting)]
        entries = (self.t["SID_AND_ATTRIBUTES"] * len(pointers))()
        for i, sid in enumerate(pointers):
            entries[i].Sid = sid
            entries[i].Attributes = 0
        restricted = w.HANDLE()
        # Restricted for every kind of access, not only writes (WRITE_RESTRICTED): deleting and
        # renaming aren't "writes" to Windows, so only a full restriction makes the workspace
        # SID's deny entries stop them too.
        flags = self.DISABLE_MAX_PRIVILEGE
        self.check(self.api["CreateRestrictedToken"](
            token, flags, 0, None, 0, None, len(pointers), entries, c.byref(restricted)), "CreateRestrictedToken")
        self.api["CloseHandle"](token)
        label = self.t["SID_AND_ATTRIBUTES"]()
        label.Sid = self.sid(self.LOW_INTEGRITY_SID)
        label.Attributes = self.SE_GROUP_INTEGRITY
        self.check(self.api["SetTokenInformation"](
            restricted, self.TokenIntegrityLevel, c.byref(label), c.sizeof(label)), "SetTokenInformation(TokenIntegrityLevel)")
        # New objects the command makes without saying who may open them (its processes,
        # threads, pipes): open to the user and this workspace, low-labelled by Windows itself.
        aces = f"(A;;GA;;;{user_sid})(A;;GA;;;{workspace_sid})(A;;GA;;;SY)"
        if logon_text:
            aces += f"(A;;GA;;;{logon_text})"
        self.set_default_dacl(restricted, "D:" + aces)
        return restricted, user_sid

    def security_descriptor(self, sddl: str):
        sd = self.ctypes.c_void_p()
        self.check(self.api["ConvertStringSecurityDescriptorToSecurityDescriptorW"](
            sddl, 1, self.ctypes.byref(sd), None), "ConvertStringSecurityDescriptorToSecurityDescriptor")
        return sd

    def set_default_dacl(self, token, sddl: str):
        c = self.ctypes
        sd = self.security_descriptor(sddl)
        present, dacl, defaulted = c.c_int(), c.c_void_p(), c.c_int()
        self.check(self.api["GetSecurityDescriptorDacl"](sd, c.byref(present), c.byref(dacl), c.byref(defaulted)), "GetSecurityDescriptorDacl")
        info = c.c_void_p(dacl.value)
        self.check(self.api["SetTokenInformation"](token, self.TokenDefaultDacl, c.byref(info), c.sizeof(info)),
                   "SetTokenInformation(TokenDefaultDacl)")

    # Desktop and job
    def private_desktop(self, user_sid: str, workspace_sid: str):
        c, w = self.ctypes, self.w
        station = self.api["GetProcessWindowStation"]()
        needed = w.DWORD(0)
        self.api["GetUserObjectInformationW"](station, 2, None, 0, c.byref(needed))
        name = c.create_unicode_buffer(needed.value // 2 + 1)
        self.check(self.api["GetUserObjectInformationW"](station, 2, name, needed, c.byref(needed)), "GetUserObjectInformation")
        desktop_name = f"QuarkSandbox-{secrets.token_hex(8)}"
        # Everything but deleting it, changing its permissions or switching to it.
        participant = 0x000000FF | READ_CONTROL
        sa = self.t["SECURITY_ATTRIBUTES"]()
        sa.nLength = c.sizeof(sa)
        # Low-labelled, or a low-integrity command couldn't use it.
        sa.lpSecurityDescriptor = self.security_descriptor(
            f"D:P(A;;GA;;;SY)(A;;0x{participant:x};;;{user_sid})(A;;0x{participant:x};;;{workspace_sid})S:(ML;;NW;;;LW)"
        )
        sa.bInheritHandle = False
        desktop = self.api["CreateDesktopW"](desktop_name, None, None, 0, 0x10000000, c.byref(sa))
        self.check(desktop, "CreateDesktop")
        return desktop, f"{name.value}\\{desktop_name}"

    def current_user_sid(self) -> str:
        c, w = self.ctypes, self.w
        token = w.HANDLE()
        self.check(self.api["OpenProcessToken"](self.api["GetCurrentProcess"](), self.TOKEN_QUERY, c.byref(token)), "OpenProcessToken")
        size = w.DWORD(0)
        self.api["GetTokenInformation"](token, 1, None, 0, c.byref(size))  # TokenUser
        buffer = c.create_string_buffer(size.value)
        self.check(self.api["GetTokenInformation"](token, 1, buffer, size, c.byref(size)), "GetTokenInformation(TokenUser)")
        self.api["CloseHandle"](token)
        sid = self.t["SID_AND_ATTRIBUTES"].from_buffer(buffer).Sid
        return self.sid_text(sid)

    def job(self, ui_limits: bool = True):
        c = self.ctypes
        job = self.api["CreateJobObjectW"](None, None)
        self.check(job, "CreateJobObject")
        limits = self.t["JOBOBJECT_EXTENDED_LIMIT_INFORMATION"]()
        limits.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE (no breakaway allowed)
        self.check(self.api["SetInformationJobObject"](job, 9, c.byref(limits), c.sizeof(limits)), "SetInformationJobObject(limits)")
        # UI limits: handles, both clipboards, system parameters, display settings, global
        # atoms, desktops, exiting Windows.
        if not ui_limits:
            return job
        ui = c.c_uint32(0xFF)
        self.check(self.api["SetInformationJobObject"](job, 4, c.byref(ui), c.sizeof(ui)), "SetInformationJobObject(UI)")
        return job


def protect(win: "_Windows", workspace: Path, sid: str, store_dir: Path) -> None:  # pragma: no cover - Windows only
    """Make the workspace and its temp folder writable for the sandbox (low label), keep .git's
    hooks, config and the folder itself out of reach, and keep other sandboxed workspaces
    out of each other's reach."""
    temp = sandbox_temp_dir(workspace)
    temp.mkdir(parents=True, exist_ok=True)
    fresh = False
    for root in (workspace, temp):
        fresh = win.label_low(root) or fresh
    if fresh:
        # Every workspace labelled low is writable at low integrity, so a command sandboxed in
        # one could write into another: deny each workspace's SID on all the others.
        for other_key, other_sid in _known_workspaces(store_dir).items():
            if other_sid == sid or not os.path.isdir(other_key):
                continue
            other = Path(other_key)
            for root in (workspace, temp):
                win.deny_change(root, other_sid, inherit=True)
            for root in (other, sandbox_temp_dir(other)):
                if root.is_dir():
                    win.deny_change(root, sid, inherit=True)
    git = workspace / ".git"
    if git.is_dir() and not git.is_symlink():
        # .git itself: not renamed away (a fresh one could carry hooks) or deleted. Renaming
        # or deleting a child is allowed by either DELETE on the child or FILE_DELETE_CHILD on
        # its folder, so both go: the workspace root and .git lose FILE_DELETE_CHILD (their
        # ordinary children keep their own DELETE, so they can still be removed).
        win.deny_change(workspace, sid, mask=FILE_DELETE_CHILD)
        win.deny_change(git, sid, mask=DELETE | FILE_DELETE_CHILD | WRITE_DAC | WRITE_OWNER)
        hooks = git / "hooks"
        hooks.mkdir(exist_ok=True)  # so the command can't make one either
        win.deny_change(hooks, sid, inherit=True)
        config = git / "config"
        if config.is_file():
            win.deny_change(config, sid)
        # The same in submodules' and linked worktrees' folders, and the files that make git read
        # its config from elsewhere; a new one of those is undone after the command (gitguard.py).
        from .gitguard import REDIRECTS, _git_folders, linked_git_files

        for folder in _git_folders(git)[1:]:
            if (folder / "hooks").is_dir():
                win.deny_change(folder / "hooks", sid, inherit=True)
            for name in ("config", *REDIRECTS):
                if (folder / name).is_file():
                    win.deny_change(folder / name, sid)
        for name in REDIRECTS:
            if (git / name).is_file():
                win.deny_change(git / name, sid)
        for path in linked_git_files(workspace):
            win.deny_change(path, sid)  # a worktree's or submodule's .git file: where git reads


def _known_workspaces(store_dir: Path) -> dict[str, str]:
    try:
        sids = json.loads((store_dir / SIDS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {key: sid for key, sid in sids.items() if isinstance(key, str) and isinstance(sid, str)} if isinstance(sids, dict) else {}


def run(workspace: Path, command: str, grants: list[str] | tuple = (), network: str = "on") -> int:  # pragma: no cover - Windows only
    """Sets up the sandbox and runs `command`. Each granted path is pinned (opened, checked)
    and labelled low only for this command: its label is put back afterwards. With the
    accounts of `quark sandbox setup` (winusers.py) the command runs as one of them;
    without them, a network cut or filter can't be enforced and the command isn't run."""
    from . import winusers

    store = winusers.load_store()
    if store is None and network != "on":
        raise SandboxError(winusers.NOT_SET_UP)
    if network != "on" and not winusers.network_usable(store):
        raise SandboxError(winusers.FIREWALL_IGNORED)
    os.environ.update(git_tls_env(os.environ))
    win = _Windows()
    account = winusers.account_for(store, network) if store is not None else None
    handles = []
    relabel = []
    granted = []
    try:
        for path in grants:
            handles.append(win.pin(path))
        for path in grants:
            if win.label_low(Path(path)):
                relabel.append(path)
            if account is not None:
                inherit = OBJECT_INHERIT | CONTAINER_INHERIT if os.path.isdir(path) else 0
                if win.grant(Path(path), account["sid"], winusers.WRITE_GRANT, inherit):
                    granted.append(path)
        if account is not None:
            return _run_as_account(win, workspace, command, store, account, network)
        return _run(win, workspace, command)
    finally:
        for path in granted:
            try:
                win.revoke(Path(path), account["sid"])
            except SandboxError as exc:
                print(f"Warning: could not take back the sandbox's access to {path}: {exc}", file=sys.stderr)
        for path in relabel:
            try:
                win.set_label(Path(path), MEDIUM_LABEL if os.path.isdir(path) else MEDIUM_LABEL_FILE)
            except SandboxError as exc:
                print(f"Warning: could not restore the label of {path}: {exc}", file=sys.stderr)
        for handle in handles:
            win.api["CloseHandle"](handle)


def _std_startup(win: "_Windows", desktop_name: str | None):  # pragma: no cover - Windows only
    c = win.ctypes
    startup = win.t["STARTUPINFOW"]()
    startup.cb = c.sizeof(startup)
    if desktop_name:
        startup.lpDesktop = desktop_name
    startup.dwFlags = 0x100  # STARTF_USESTDHANDLES
    handles = []
    for which in (-10, -11, -12):  # stdin, stdout, stderr
        handle = win.api["GetStdHandle"](which)
        if handle and handle != win.w.HANDLE(-1).value:
            win.api["SetHandleInformation"](handle, 1, 1)  # inheritable
        handles.append(handle)
    startup.hStdInput, startup.hStdOutput, startup.hStdError = handles
    return startup


def _wait_in_job(win: "_Windows", info, job) -> int:  # pragma: no cover - Windows only
    """Puts a suspended process in `job`, lets it run, waits, and returns its exit code."""
    c = win.ctypes
    if not win.api["AssignProcessToJobObject"](job, info.hProcess):
        error = c.get_last_error()
        win.api["TerminateProcess"](info.hProcess, SETUP_FAILED)
        win.api["CloseHandle"](info.hThread)
        win.api["CloseHandle"](info.hProcess)
        raise SandboxError(f"AssignProcessToJobObject failed (Windows error {error})")
    win.api["ResumeThread"](info.hThread)
    win.api["CloseHandle"](info.hThread)
    win.api["WaitForSingleObject"](info.hProcess, 0xFFFFFFFF)
    code = win.w.DWORD()
    win.api["GetExitCodeProcess"](info.hProcess, c.byref(code))
    win.api["CloseHandle"](info.hProcess)
    return code.value


def _launch(win: "_Windows", workspace: Path, command: str, sid: str, desktop_required: bool = True) -> int:  # pragma: no cover - Windows only
    """Runs `command` from this process's own token, sandboxed: restricted to its own SIDs
    plus the workspace SID, at low integrity, on a desktop of its own, in a job."""
    c = win.ctypes
    token, user_sid = win.sandbox_token(sid)
    desktop, desktop_name = None, None
    try:
        desktop, desktop_name = win.private_desktop(user_sid, sid)
    except SandboxError:
        if desktop_required:
            raise
        # As a sandbox account, Windows may not let it make a desktop on yours. Low integrity
        # still keeps it from sending keys or messages to your windows.
    job = win.job()
    startup = _std_startup(win, desktop_name)
    info = win.t["PROCESS_INFORMATION"]()
    flags = 0x4 | 0x400 | 0x08000000  # CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
    line = c.create_unicode_buffer(command)
    win.check(win.api["CreateProcessAsUserW"](
        token, None, line, None, None, True, flags, None, str(workspace), c.byref(startup), c.byref(info)),
        "CreateProcessAsUser")
    try:
        return _wait_in_job(win, info, job)
    finally:
        win.api["CloseHandle"](job)  # ends anything the command left running
        if desktop:
            win.api["CloseDesktop"](desktop)
        win.api["CloseHandle"](token)


def _run(win: "_Windows", workspace: Path, command: str) -> int:  # pragma: no cover - Windows only
    from ..config import CONFIG_DIR

    store_dir = CONFIG_DIR / "sandbox"
    sid = workspace_sid(workspace, store_dir)
    protect(win, workspace, sid, store_dir)
    os.environ["TEMP"] = os.environ["TMP"] = str(sandbox_temp_dir(workspace))
    return _launch(win, workspace, command, sid)


def _run_as_account(win: "_Windows", workspace: Path, command: str, store: dict, account: dict, network: str) -> int:  # pragma: no cover - Windows only
    """Runs the second stage of the launcher as the sandbox account (CreateProcessWithLogonW),
    which then runs `command` the way _launch does. This process waits, holding it in a job
    so that stopping this process stops it too."""
    from ..config import CONFIG_DIR
    from . import winusers
    from .netfilter import proxy_env

    c = win.ctypes
    store_dir = CONFIG_DIR / "sandbox"
    sid = workspace_sid(workspace, store_dir)
    protect(win, workspace, sid, store_dir)
    temp = sandbox_temp_dir(workspace)
    inherit = OBJECT_INHERIT | CONTAINER_INHERIT
    for root in (workspace, temp):
        win.grant(root, account["sid"], winusers.WRITE_GRANT, inherit)
    _refresh_reads(win, store, store_dir)
    if winusers.grant_ancestors(store, [workspace, temp]):
        try:
            (store_dir / winusers.STORE_FILE).write_text(json.dumps(store, indent=1), encoding="utf-8")
        except OSError:
            pass

    extra = {}
    if network.startswith("proxy:"):
        extra.update(proxy_env(f"http://127.0.0.1:{int(network.split(':', 1)[1])}"))
    gitconfig = Path.home() / ".gitconfig"
    if gitconfig.is_file():
        extra["GIT_CONFIG_GLOBAL"] = str(gitconfig)
    # The account's own profile folder replaces these in the second stage; until then they
    # point at the sandbox temp folder (Python won't even start without a home folder).
    extra.setdefault("USERPROFILE", str(temp))
    extra.setdefault("HOME", str(temp))
    env = winusers.sandbox_environment(dict(os.environ), str(temp), extra)
    block = c.create_unicode_buffer(winusers.environment_block(env))

    stage2 = _python_argv([winusers.STAGE2_FLAG, "--workspace", str(workspace), "--sid", sid, "--", command])
    line = c.create_unicode_buffer(subprocess.list2cmdline(stage2))
    password = winusers.unprotect_secret(account["password"])
    job = win.job(ui_limits=False)
    startup = _std_startup(win, None)
    info = win.t["PROCESS_INFORMATION"]()
    flags = 0x4 | 0x400 | 0x08000000  # CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT | CREATE_NO_WINDOW
    win.check(win.api["CreateProcessWithLogonW"](
        account["name"], ".", password, 1, None, line, flags, c.cast(block, c.c_void_p), str(workspace),
        c.byref(startup), c.byref(info)),
        f"starting the command as {account['name']} (CreateProcessWithLogonW)")
    try:
        return _wait_in_job(win, info, job)
    finally:
        win.api["CloseHandle"](job)


def _refresh_reads(win: "_Windows", store: dict, store_dir: Path) -> None:  # pragma: no cover - Windows only
    """Opens to the sandbox accounts any program folder that appeared on PATH since setup."""
    from . import winusers

    known = {os.path.normcase(path) for path in store.get("read_grants", [])}
    new = [path for path in winusers.read_paths() if os.path.normcase(path) not in known]
    # Each run, not only at setup: a `cargo login` since then made a credentials file that
    # inherits the folder's read entry.
    winusers.deny_secret_reads(store, [*store.get("read_grants", []), *new])
    if not new:
        return
    failed = winusers.grant_reads(store, new)
    store["read_grants"] = [*store.get("read_grants", []), *(path for path in new if path not in failed)]
    try:
        (store_dir / winusers.STORE_FILE).write_text(json.dumps(store, indent=1), encoding="utf-8")
    except OSError:
        pass


def run_stage2(workspace: Path, sid: str, command: str) -> int:  # pragma: no cover - Windows only
    """Runs as the sandbox account: fills in the account's own profile variables, then
    runs `command` like _launch."""
    win = _Windows()
    c, w = win.ctypes, win.w
    token = w.HANDLE()
    win.check(win.api["OpenProcessToken"](win.api["GetCurrentProcess"](), win.TOKEN_QUERY, c.byref(token)), "OpenProcessToken")
    size = w.DWORD(32768)
    buffer = c.create_unicode_buffer(size.value)
    if win.api["GetUserProfileDirectoryW"](token, buffer, c.byref(size)):
        profile = buffer.value
        os.environ["USERPROFILE"] = os.environ["HOME"] = profile
        os.environ["APPDATA"] = os.path.join(profile, "AppData", "Roaming")
        os.environ["LOCALAPPDATA"] = os.path.join(profile, "AppData", "Local")
        drive, rest = os.path.splitdrive(profile)
        os.environ["HOMEDRIVE"], os.environ["HOMEPATH"] = drive, rest or "\\"
    win.api["CloseHandle"](token)
    name = c.create_unicode_buffer(257)
    length = w.DWORD(257)
    get_user_name = c.WinDLL("advapi32", use_last_error=True).GetUserNameW
    get_user_name.argtypes = [w.LPWSTR, c.POINTER(w.DWORD)]
    get_user_name.restype = w.BOOL
    if get_user_name(name, c.byref(length)):
        os.environ["USERNAME"] = name.value
    if "APPDATA" in os.environ:
        # Commands run at low integrity, which can't write to the account's own AppData:
        # caches and settings (npm, pip…) go to folders under AppData\LocalLow, which they can.
        low = os.path.join(os.environ["USERPROFILE"], "AppData", "LocalLow", "Quark")
        for variable, folder in (("APPDATA", "Roaming"), ("LOCALAPPDATA", "Local")):
            path = os.path.join(low, folder)
            try:
                os.makedirs(path, exist_ok=True)
                os.environ[variable] = path
            except OSError:
                pass
    for variable in [v for v in os.environ if v.upper().startswith(("_PYI", "_MEIPASS"))]:
        del os.environ[variable]
    return _launch(win, workspace, command, sid, desktop_required=False)


def parse_args(argv: list[str]) -> tuple[Path, list[str], str, str]:
    """--workspace PATH [--grant PATH ...] [--network off|proxy:PORT] -- COMMANDLINE.
    Raises ValueError."""
    try:
        cut = argv.index("--")
        options, rest = argv[:cut], argv[cut + 1 :]
        (command,) = rest
    except (ValueError, IndexError):
        raise ValueError("bad arguments") from None
    workspace, grants, network = None, [], "on"
    i = 0
    while i < len(options):
        if options[i] in ("--workspace", "--grant", "--network") and i + 1 < len(options):
            if options[i] == "--workspace":
                workspace = Path(options[i + 1])
            elif options[i] == "--grant":
                grants.append(options[i + 1])
            else:
                network = options[i + 1]
                if network not in ("on", "off") and not re.fullmatch(r"proxy:\d{1,5}", network):
                    raise ValueError(f"bad network {network}")
            i += 2
        else:
            raise ValueError(f"unknown option {options[i]}")
    if workspace is None:
        raise ValueError("no workspace")
    return workspace, grants, command, network


def parse_stage2(argv: list[str]) -> tuple[Path, str, str]:
    """--workspace PATH --sid SID -- COMMANDLINE (after STAGE2_FLAG). Raises ValueError."""
    cut = argv.index("--")
    options, rest = argv[:cut], argv[cut + 1 :]
    (command,) = rest
    if len(options) != 4 or options[0] != "--workspace" or options[2] != "--sid":
        raise ValueError("bad arguments")
    if not re.fullmatch(r"S-1-5-21(-\d+){4}", options[3]):
        raise ValueError("bad sid")
    return Path(options[1]), options[3], command


def main(argv: list[str]) -> int:
    """`launcher_argv`'s entry point: --workspace PATH [--grant PATH ...] [--network ...] -- COMMANDLINE.
    The second stage (as the sandbox account) starts with winusers.STAGE2_FLAG."""
    from .winusers import STAGE2_FLAG

    stage2 = argv[:1] == [STAGE2_FLAG]
    try:
        if stage2:
            workspace, sid, command = parse_stage2(argv[1:])
        else:
            workspace, grants, command, network = parse_args(argv)
    except ValueError:
        print("usage: --workspace PATH [--grant PATH ...] [--network off|proxy:PORT] -- COMMANDLINE", file=sys.stderr)
        return 2
    if os.name != "nt":
        print("Error: the Windows sandbox only runs on Windows.", file=sys.stderr)
        return SETUP_FAILED
    try:
        if stage2:
            return run_stage2(workspace, sid, command)
        return run(workspace, command, grants, network)
    except (SandboxError, OSError) as exc:
        print(f"Error: command not run: the Windows sandbox could not be set up: {exc}", file=sys.stderr)
        return SETUP_FAILED
