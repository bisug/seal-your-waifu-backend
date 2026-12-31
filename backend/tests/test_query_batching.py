from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.modules.collection import manage as manage_mod
from backend.modules.info import privacy as privacy_mod


class FakeUser:
    def __init__(self, user_id: int):
        self.id = user_id
        self.first_name = "Tester"


class FakeMessage:
    def __init__(self, user_id: int, command: list[str]):
        self.command = command
        self.from_user = FakeUser(user_id)
        self.reply_text = AsyncMock()


@pytest.mark.asyncio
async def test_wishlist_list_fetches_catalog_in_one_query():
    message = FakeMessage(7804972365, ["wishlist", "list"])
    user = {"wishlist": ["0003", "0001", "9999"], "characters": [{"id": "0001"}]}
    cursor = MagicMock()
    cursor.to_list = AsyncMock(
        return_value=[
            {"id": "0003", "name": "Charlie"},
            {"id": "0001", "name": "Alice"},
        ]
    )
    collection = MagicMock()
    collection.find = MagicMock(return_value=cursor)

    with (
        patch.object(manage_mod, "get_user_data", AsyncMock(return_value=user)),
        patch.object(manage_mod, "collection", collection),
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
    ):
        await manage_mod.wishlist_handler(None, message)

    collection.find.assert_called_once_with(
        {"id": {"$in": user["wishlist"]}}, {"_id": 0, "id": 1, "name": 1}
    )
    cursor.to_list.assert_awaited_once_with(length=3)

    text = message.reply_text.await_args.args[0]
    assert "Wishlist (1/2 owned)" in text
    assert text.index("Charlie") < text.index("Alice")
    assert "9999" not in text


@pytest.mark.asyncio
async def test_gdpr_cancel_button_cancels_without_deleting():
    query = MagicMock()
    query.data = "gdpr:cancel"
    query.from_user = FakeUser(7804972365)
    query.message.edit_text = AsyncMock()
    query.answer = AsyncMock()

    users = MagicMock()
    users.delete_many = AsyncMock()

    with (
        patch.object(privacy_mod, "user_collection", users),
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
    ):
        await privacy_mod.gdpr_callback(None, query)

    query.message.edit_text.assert_awaited_once_with("Deletion cancelled.")
    query.answer.assert_awaited_once()
    users.delete_many.assert_not_awaited()


@pytest.mark.asyncio
async def test_gdpr_delete_unlinks_referrers_with_one_update_many():
    user_id = 7804972365
    query = MagicMock()
    query.data = f"gdpr:confirm:{user_id}"
    query.from_user = FakeUser(user_id)
    query.message.edit_text = AsyncMock()
    query.answer = AsyncMock()

    user_collection = MagicMock()
    user_collection.delete_many = AsyncMock()
    user_collection.update_many = AsyncMock()
    sessions_collection = MagicMock()
    sessions_collection.delete_many = AsyncMock()
    misc_collections = MagicMock()
    misc_collections.delete_one = AsyncMock()
    misc_collections.delete_many = AsyncMock()

    with (
        patch.object(privacy_mod, "user_collection", user_collection),
        patch.object(privacy_mod, "sessions_collection", sessions_collection),
        patch.object(privacy_mod, "total_pm_users", misc_collections),
        patch.object(privacy_mod, "group_user_totals_collection", misc_collections),
        patch.object(privacy_mod, "cache_delete", AsyncMock()),
        patch.object(privacy_mod, "invalidate_user_cache", AsyncMock()),
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
    ):
        await privacy_mod.gdpr_callback(None, query)

    user_collection.update_many.assert_awaited_once_with(
        {"referrals": user_id}, {"$pull": {"referrals": user_id}}
    )
    user_collection.delete_many.assert_awaited_once_with({"id": user_id})
