"""Central uvloop integration.

Preferred uvloop protocol (uvloop>=0.18, Python 3.12+) is ``uvloop.run()``,
which forwards to ``asyncio.run(..., loop_factory=uvloop.new_event_loop)``.
The legacy ``uvloop.install()`` / global ``EventLoopPolicy`` swap is
deprecated upstream and touches global process state, so this module avoids
it entirely.

Usage in standalone entrypoints (``python -m backend``, ``scripts/*``)::

    from backend.core.event_loop import run_with_uvloop

    run_with_uvloop(main())

Uvicorn (the web app) is configured with ``--loop uvloop --http httptools``,
so no code change is needed there — this module is only a shared runner for
the non-uvicorn entrypoints. All helpers degrade gracefully to stock
``asyncio`` when uvloop is unavailable (Windows, missing wheel, ...).
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Coroutine
from typing import Any


def uvloop_available() -> bool:
    """Return ``True`` when the uvloop loop factory can be used here."""
    if sys.platform == "win32":
        return False
    try:
        import uvloop  # noqa: F401
    except Exception:
        return False
    return True


def run_with_uvloop[T](main_coro: Coroutine[Any, Any, T], **run_kwargs: Any) -> T:
    """Run *main_coro*, preferring uvloop, falling back to stock asyncio.

    Extra keyword args (e.g. ``debug=True``) are forwarded to
    ``asyncio.run`` / ``uvloop.run``.
    """
    if uvloop_available():
        import uvloop

        return uvloop.run(main_coro, **run_kwargs)
    return asyncio.run(main_coro, **run_kwargs)


def running_loop_name() -> str:
    """Best-effort name of the running loop implementation (for logs/health)."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return "no-running-loop"
    module = type(loop).__module__
    name = type(loop).__name__
    return f"{module}.{name}" if module and module != "asyncio" else name
