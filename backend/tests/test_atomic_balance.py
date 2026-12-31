from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.services import balance


@pytest.mark.asyncio
async def test_atomic_balance_update_adds_balance_guard_and_merges_ops():
    result = MagicMock()
    result.modified_count = 1
    collection = MagicMock()
    collection.update_one = AsyncMock(return_value=result)

    with (
        patch.object(balance, "user_collection", collection),
        patch.object(balance, "invalidate_user_cache", AsyncMock()) as invalidate,
    ):
        returned = await balance.atomic_balance_update(
            42,
            -100,
            extra_filter={"xp": 7},
            extra_inc={"version": 1},
            extra_ops={"$set": {"tag": "x"}},
        )

    assert returned is result
    query_filter, update = collection.update_one.await_args.args
    assert query_filter == {"id": 42, "xp": 7, "balance": {"$gte": 100}}
    assert update == {
        "$inc": {"balance": -100, "version": 1},
        "$set": {"tag": "x"},
    }
    invalidate.assert_awaited_once_with(42)


@pytest.mark.asyncio
async def test_atomic_balance_update_can_skip_invalidation_inside_transaction():
    result = MagicMock()
    result.modified_count = 1
    collection = MagicMock()
    collection.update_one = AsyncMock(return_value=result)

    with (
        patch.object(balance, "user_collection", collection),
        patch.object(balance, "invalidate_user_cache", AsyncMock()) as invalidate,
    ):
        await balance.atomic_balance_update(42, 5, invalidate=False)

    invalidate.assert_not_awaited()


@pytest.mark.asyncio
async def test_check_and_deduct_uses_the_shared_atomic_path():
    result = MagicMock()
    result.modified_count = 0
    with patch.object(balance, "atomic_balance_update", AsyncMock(return_value=result)) as helper:
        assert await balance.check_and_deduct(9, 3) is False
    helper.assert_awaited_once_with(9, -3)
