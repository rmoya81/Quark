"""Which shell run_shell uses on Windows.

cmd.exe understands neither the bash the models write by default nor PowerShell, so
on Windows run_shell prefers Git Bash when it's installed and falls back to PowerShell.
The bash.exe in System32 (and the WindowsApps alias) is WSL's launcher, not a shell for
Windows paths, so it's never picked."""

from __future__ import annotations

import ntpath
import os
import shutil
from dataclasses import dataclass
from typing import Callable, Mapping

# PowerShell 5.1 writes to a pipe in the console's legacy code page unless told otherwise;
# run_shell decodes output as UTF-8.
_POWERSHELL_UTF8 = "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "


@dataclass(frozen=True)
class WindowsShell:
    name: str
    path: str | None

    def argv(self, command: str) -> list[str] | str:
        if self.name == "Git Bash":
            return [self.path, "-c", command]
        if self.name == "PowerShell":
            return [self.path, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", _POWERSHELL_UTF8 + command]
        return command

    @property
    def description(self) -> str:
        if self.name == "Git Bash":
            return " Commands run in Git Bash on Windows: use bash syntax; write Windows paths as C:/dir/file."
        if self.name == "PowerShell":
            return " Commands run in Windows PowerShell: use PowerShell syntax, not bash."
        return " Commands run in Windows cmd.exe: use cmd syntax, not bash."


def _is_wsl_launcher(path: str) -> bool:
    lowered = ntpath.normcase(path)
    return "\\system32\\" in lowered or "\\windowsapps\\" in lowered


def find_git_bash(
    environ: Mapping[str, str] = os.environ,
    which: Callable[[str], str | None] = shutil.which,
    is_file: Callable[[str], bool] = os.path.isfile,
) -> str | None:
    candidates: list[str] = []
    for var in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
        if environ.get(var):
            candidates.append(ntpath.join(environ[var], "Git", "bin", "bash.exe"))
    if environ.get("LOCALAPPDATA"):
        candidates.append(ntpath.join(environ["LOCALAPPDATA"], "Programs", "Git", "bin", "bash.exe"))
    git = which("git")
    if git:
        # git.exe is at <Git>\cmd\ or <Git>\mingw64\bin\; bash.exe is at <Git>\bin\.
        folder = ntpath.dirname(git)
        for _ in range(3):
            folder = ntpath.dirname(folder)
            candidates.append(ntpath.join(folder, "bin", "bash.exe"))
    bash = which("bash")
    if bash and not _is_wsl_launcher(bash):
        candidates.append(bash)
    return next((path for path in candidates if is_file(path)), None)


def find_windows_shell(
    environ: Mapping[str, str] = os.environ,
    which: Callable[[str], str | None] = shutil.which,
    is_file: Callable[[str], bool] = os.path.isfile,
) -> WindowsShell:
    bash = find_git_bash(environ, which, is_file)
    if bash:
        return WindowsShell("Git Bash", bash)
    powershell = which("pwsh") or which("powershell")
    if powershell:
        return WindowsShell("PowerShell", powershell)
    return WindowsShell("cmd", None)
