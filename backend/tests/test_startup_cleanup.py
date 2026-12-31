from unittest.mock import AsyncMock, patch

import pytest

import runner


@pytest.mark.asyncio
async def test_startup_failure_cleanup_keeps_shared_connections_open():
    with (
        patch("core.resources.stop_resource_monitor", AsyncMock()) as stop_monitor,
        patch("core.tasks.cancel_background_tasks", AsyncMock()) as cancel_tasks,
        patch.object(runner, "_stop_started_bots", AsyncMock()) as stop_bots,
        patch("database.close_connections", AsyncMock()) as close_connections,
    ):
        await runner._cleanup_startup_failure(["bot"])

    stop_monitor.assert_awaited_once()
    cancel_tasks.assert_awaited_once()
    stop_bots.assert_awaited_once_with(["bot"])
    # The web app still serves HTTP requests, so startup cleanup must not close
    # the shared Mongo/cache clients.
    close_connections.assert_not_awaited()
