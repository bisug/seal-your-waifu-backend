from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend import runner


@pytest.mark.asyncio
async def test_game_bot_failure_keeps_main_bot_running():
    game_bot = MagicMock()
    game_bot.start = AsyncMock(side_effect=RuntimeError("token expired"))
    game_bot.is_connected = False
    status: dict = {}
    started_bots: list = []

    with patch.object(runner, "game_bot", game_bot):
        started = await runner._start_game_bot(status, started_bots)

    assert started is False
    assert started_bots == []
    assert status["game_bot"]["state"] == "failed:RuntimeError"


@pytest.mark.asyncio
async def test_startup_failure_cleanup_keeps_shared_connections_open():
    with (
        patch("backend.core.resources.stop_resource_monitor", AsyncMock()) as stop_monitor,
        patch("backend.core.tasks.cancel_background_tasks", AsyncMock()) as cancel_tasks,
        patch.object(runner, "_stop_started_bots", AsyncMock()) as stop_bots,
        patch("backend.database.close_connections", AsyncMock()) as close_connections,
    ):
        await runner._cleanup_startup_failure(["bot"])

    stop_monitor.assert_awaited_once()
    cancel_tasks.assert_awaited_once()
    stop_bots.assert_awaited_once_with(["bot"])
    # The web app still serves HTTP requests, so startup cleanup must not close
    # the shared Mongo/cache clients.
    close_connections.assert_not_awaited()
