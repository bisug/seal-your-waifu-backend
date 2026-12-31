"""Regression tests for the uvloop integration (backend.core.event_loop)."""

from __future__ import annotations

import asyncio
import sys

import pytest

from backend.core import event_loop


def test_uvloop_available_matches_platform_and_install():
    if sys.platform == "win32":
        assert event_loop.uvloop_available() is False
    else:
        pytest.importorskip("uvloop")
        assert event_loop.uvloop_available() is True


def test_running_loop_name_without_running_loop():
    assert event_loop.running_loop_name() == "no-running-loop"


def test_running_loop_name_reports_stock_asyncio_loop():
    async def _probe() -> str:
        return event_loop.running_loop_name()

    name = asyncio.run(_probe())
    assert "Loop" in name
    assert "uvloop" not in name


@pytest.mark.skipif(sys.platform == "win32", reason="uvloop is POSIX-only")
def test_run_with_uvloop_uses_uvloop_loop():
    uvloop = pytest.importorskip("uvloop")

    async def _probe() -> str:
        return event_loop.running_loop_name()

    assert event_loop.run_with_uvloop(_probe()) == "uvloop.Loop"
    assert uvloop.__version__  # sanity: real uvloop package resolved


def test_run_with_uvloop_falls_back_to_asyncio(monkeypatch):
    monkeypatch.setattr(event_loop, "uvloop_available", lambda: False)

    async def _probe() -> str:
        return event_loop.running_loop_name()

    name = event_loop.run_with_uvloop(_probe())
    assert "uvloop" not in name
    assert "Loop" in name


def test_run_with_uvloop_returns_coro_result():
    async def _value() -> int:
        await asyncio.sleep(0)
        return 42

    assert event_loop.run_with_uvloop(_value()) == 42
