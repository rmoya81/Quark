from __future__ import annotations

import threading
from contextvars import ContextVar

# Set by Agent.step for the duration of a turn, so a long-running tool (the shell) can
# notice that the user pressed Esc without every tool taking a cancel argument.
current_cancel: ContextVar[threading.Event | None] = ContextVar("quark_cancel", default=None)


def is_cancelled() -> bool:
    event = current_cancel.get()
    return event is not None and event.is_set()


class Cancelled(Exception):
    """The user stopped the turn (Esc). Raised while a reply streams in, to cut it short."""
