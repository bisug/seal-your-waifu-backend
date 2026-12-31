from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.services import global_bans


@pytest.mark.asyncio
async def test_get_user_gban_uses_user_collection_and_cache_key():
    doc = {"user_id": 42, "expires_at_dt": datetime.now(UTC) + timedelta(days=1)}
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value={**doc, "_id": "mongo"})
    global_bans._user_cache.clear()
    try:
        with (
            patch.object(global_bans, "global_user_bans_collection", collection),
            patch.object(global_bans, "cache_get_json", AsyncMock(return_value=None)) as cache_get,
            patch.object(global_bans, "cache_set_json", AsyncMock()) as cache_set,
        ):
            result = await global_bans.get_user_gban("42")
        assert result == doc
        cache_get.assert_awaited_once_with("gban:user:42")
        collection.find_one.assert_awaited_once_with({"user_id": 42})
        cache_set.assert_awaited_once()
        assert global_bans._user_cache[42] == doc
    finally:
        global_bans._user_cache.clear()


@pytest.mark.asyncio
async def test_get_group_gban_uses_group_collection_and_cache_key():
    doc = {"chat_id": -100, "expires_at_dt": datetime.now(UTC) + timedelta(days=1)}
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value=doc)
    global_bans._group_cache.clear()
    try:
        with (
            patch.object(global_bans, "global_group_bans_collection", collection),
            patch.object(global_bans, "cache_get_json", AsyncMock(return_value=None)) as cache_get,
            patch.object(global_bans, "cache_set_json", AsyncMock()),
        ):
            result = await global_bans.get_group_gban(-100)
        assert result == doc
        cache_get.assert_awaited_once_with("gban:group:-100")
        collection.find_one.assert_awaited_once_with({"chat_id": -100})
    finally:
        global_bans._group_cache.clear()


@pytest.mark.asyncio
async def test_get_gban_prunes_expired_doc_and_invalidates():
    doc = {"user_id": 7, "expires_at_dt": datetime.now(UTC) - timedelta(seconds=1)}
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value=doc)
    collection.delete_one = AsyncMock()
    global_bans._user_cache.clear()
    with (
        patch.object(global_bans, "global_user_bans_collection", collection),
        patch.object(global_bans, "cache_get_json", AsyncMock(return_value=None)),
        patch.object(global_bans, "invalidate_user_gban", AsyncMock()) as invalidate,
    ):
        result = await global_bans.get_user_gban(7)
    assert result is None
    collection.delete_one.assert_awaited_once_with({"user_id": 7})
    invalidate.assert_awaited_once_with(7)
