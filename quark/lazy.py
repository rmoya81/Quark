"""Import a heavy package on first use instead of at start.

`httpx` alone takes about a third of Quark's start (it pulls in ssl, email, http.client and
more), yet `quark --version`, `quark sessions` or the TUI's first paint never send a request.
Modules on the start path write

    httpx = lazy_import("httpx")

and use `httpx.Client`, `except httpx.HTTPError` and so on as before: the real package is
imported the first time any of its names is read. `importlib.import_module` holds the import
lock, so two threads reaching it at once get the same, fully loaded module.

`scripts/footprint.py --check` fails if one of these packages is imported at start again.
"""

from __future__ import annotations

import importlib
from types import ModuleType


class LazyModule:
    """Stands in for a module until one of its attributes is read."""

    def __init__(self, name: str):
        self.__name = name

    def __getattr__(self, attr: str):
        # Only called for names this object doesn't have itself: everything but the module name.
        module: ModuleType = importlib.import_module(self.__name)
        return getattr(module, attr)

    def __repr__(self) -> str:
        return f"<lazy module {self.__name!r}>"


def lazy_import(name: str) -> LazyModule:
    return LazyModule(name)
