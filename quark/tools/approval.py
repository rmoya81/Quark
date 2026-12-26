from __future__ import annotations

import sys
from typing import Callable

ApprovalCallback = Callable[[str], bool]


def approve_all(detail: str) -> bool:
    return True


def stdin_approver(question: str, auto_flag: str) -> ApprovalCallback:
    """Asks on the terminal. Without a tty there's nobody to ask, so the request is
    rejected and the message names the flag that allows it without asking."""

    def confirm(detail: str) -> bool:
        from ..i18n import is_yes, tr, yes_no

        if not sys.stdin.isatty():
            print(
                tr(f"{question} `{detail}`: no terminal to approve it; rejected (use {auto_flag} to allow it)."),
                file=sys.stderr,
            )
            return False
        return is_yes(input(f"{tr(question)} `{detail}` {yes_no()} "))

    return confirm
