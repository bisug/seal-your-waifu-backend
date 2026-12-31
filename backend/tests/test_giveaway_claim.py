from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.modules.admin import giveaway


@pytest.mark.asyncio
async def test_giveaway_code_is_random_and_unique():
    with (
        patch.object(giveaway.secrets, "token_urlsafe", side_effect=["taken", "AbCdEf"]) as token,
        patch.object(giveaway, "get_session", AsyncMock(side_effect=[{"quantity": 1}, None])),
    ):
        assert await giveaway.generate_unique_code() == "AbCdEf"

    assert all(call.args == (6,) for call in token.call_args_list)


@pytest.mark.asyncio
async def test_claim_takes_one_copy_with_atomic_guard():
    waifu = {"id": "c1", "name": "Hero"}
    result = {"data": {"quantity": 0, "claimed_by": [42], "waifu": waifu}}
    with (
        patch.object(
            giveaway.sessions_collection, "find_one_and_update", AsyncMock(return_value=result)
        ) as update,
        patch.object(giveaway, "cache_delete", AsyncMock()),
        patch.object(giveaway, "add_char_to_user", AsyncMock()) as grant,
        patch.object(giveaway, "sync_user_to_cache", AsyncMock()),
    ):
        client = SimpleNamespace(send_message=AsyncMock())
        ok, claimed = await giveaway.process_core_claim(
            client, SimpleNamespace(id=42, first_name="Fan"), "AbCdEf"
        )

    assert ok is True
    assert claimed == waifu
    grant.assert_awaited_once_with(42, waifu)
    query, update_doc = update.await_args.args
    assert query["data.quantity"] == {"$gt": 0}
    assert query["data.claimed_by"] == {"$ne": 42}
    assert update_doc["$inc"]["data.quantity"] == -1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("details", "expected"),
    [
        ({"quantity": 0, "claimed_by": [42]}, "already claimed"),
        ({"quantity": 0, "claimed_by": []}, "claim limit"),
    ],
)
async def test_claim_explains_why_it_was_refused(details, expected):
    with (
        patch.object(
            giveaway.sessions_collection, "find_one_and_update", AsyncMock(return_value=None)
        ),
        patch.object(giveaway, "get_session", AsyncMock(return_value=details)),
    ):
        ok, message = await giveaway.process_core_claim(
            SimpleNamespace(), SimpleNamespace(id=42, first_name="Fan"), "code"
        )

    assert ok is False
    assert expected in message.lower()
