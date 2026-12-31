from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core import worker


class _AsyncDocs:
    def __init__(self, docs):
        self.docs = docs

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for doc in self.docs:
            yield doc


@pytest.mark.asyncio
async def test_prune_legacy_eggs_batches_writes_and_cache_deletes():
    users = [{"id": 1, "eggs": ["common"]}, {"id": 2, "eggs": ["gold"]}]
    collection = MagicMock()
    collection.find.return_value = _AsyncDocs(users)
    collection.bulk_write = AsyncMock()
    order = []
    collection.bulk_write.side_effect = lambda *a, **k: order.append("bulk")

    worker._legacy_egg_empty_runs = 0
    try:
        with (
            patch.object(worker, "user_collection", collection),
            patch.object(worker, "cache_delete", AsyncMock()) as cache_delete,
        ):
            cache_delete.side_effect = lambda *keys: order.append("cache")
            await worker.prune_legacy_eggs()
    finally:
        worker._legacy_egg_empty_runs = 0

    collection.bulk_write.assert_awaited_once()
    assert len(collection.bulk_write.await_args.args[0]) == 2
    cache_delete.assert_awaited_once_with("user:1", "balance:1", "user:2", "balance:2")
    assert order == ["bulk", "cache"]


@pytest.mark.asyncio
async def test_verify_top_users_batches_writes_before_leaderboard_sync():
    users = [
        {"id": 1, "char_count": 2, "actual_count": 3},
        {"id": 2, "char_count": 5, "actual_count": 5},
    ]
    collection = MagicMock()
    collection.aggregate = AsyncMock(return_value=_AsyncDocs(users))
    collection.bulk_write = AsyncMock()
    order = []
    collection.bulk_write.side_effect = lambda *a, **k: order.append("bulk")

    async def sync(uid):
        order.append(("sync", uid))

    with (
        patch.object(worker, "user_collection", collection),
        patch.object(worker, "sync_user_to_cache", sync),
        patch.object(worker, "cache_delete", AsyncMock()) as cache_delete,
    ):
        cache_delete.side_effect = lambda *keys: order.append("cache")
        await worker.verify_top_users_consistency()

    collection.bulk_write.assert_awaited_once()
    assert len(collection.bulk_write.await_args.args[0]) == 1
    assert order == ["bulk", ("sync", 1), "cache"]
    cache_delete.assert_awaited_once_with("user:1", "balance:1")
