from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.services import spawns


@pytest.mark.asyncio
async def test_pending_increments_leave_count_to_cache_flush():
    spawns._pending_increments.clear()
    with patch.object(
        spawns.message_counts_collection, "bulk_write", AsyncMock()
    ) as bulk_write:
        spawns._record_pending_increment(123, 7)
        await spawns.flush_pending_message_increments()

    ops = bulk_write.await_args.args[0]
    assert len(ops) == 1
    inc = ops[0]._doc["$inc"]
    assert inc == {"users.7": 1}
    assert "count" not in inc


@pytest.mark.asyncio
async def test_spawn_reservation_blocks_concurrent_calls_and_releases():
    cache = SimpleNamespace(set=AsyncMock(side_effect=[True, None]), delete=AsyncMock())
    with patch.object(spawns, "_cache", cache):
        assert await spawns._reserve_spawn(-100, "character") is True
        assert await spawns._reserve_spawn(-100, "character") is False
        await spawns._release_spawn_reservation(-100, "character")

    key = spawns._reservation_key(-100, "character")
    assert cache.set.await_args_list[0].args == (key, "1")
    assert cache.set.await_args_list[0].kwargs["nx"] is True
    cache.delete.assert_awaited_once_with(key)
