from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.services import spawns


class _AsyncContext:
    def __init__(self, value=None):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *args):
        return False


class _Session:
    async def start_transaction(self):
        return _AsyncContext()


class _Client:
    def start_session(self):
        return _AsyncContext(_Session())


@pytest.mark.asyncio
async def test_claim_active_character_grants_in_one_transaction():
    character = {"id": "c1", "name": "Hero"}
    with (
        patch.object(spawns, "client", _Client()),
        patch.object(spawns, "spawns_collection") as spawn_col,
        patch.object(spawns, "user_collection") as user_col,
        patch.object(spawns, "group_user_totals_collection") as totals,
        patch.object(spawns, "invalidate_user_cache", AsyncMock()),
        patch.object(spawns, "_cache", None),
    ):
        spawn_col.find_one = AsyncMock(return_value={"last_character": character})
        spawn_col.update_one = AsyncMock(return_value=MagicMock(modified_count=1))
        user_col.update_one = AsyncMock()
        totals.update_one = AsyncMock()

        status, claimed = await spawns.claim_active_character(-100, 42)

    assert (status, claimed) == ("won", character)
    user_col.update_one.assert_awaited_once()
    totals.update_one.assert_awaited_once()
    assert user_col.update_one.await_args.kwargs["session"] is not None
    assert spawn_col.update_one.await_args.kwargs["session"] is not None


@pytest.mark.asyncio
async def test_claim_active_character_does_not_grant_when_claim_lost():
    with (
        patch.object(spawns, "client", _Client()),
        patch.object(spawns, "spawns_collection") as spawn_col,
        patch.object(spawns, "user_collection") as user_col,
        patch.object(spawns, "_cache", None),
    ):
        spawn_col.find_one = AsyncMock(return_value={"last_character": {"id": "c1"}})
        spawn_col.update_one = AsyncMock(return_value=MagicMock(modified_count=0))
        user_col.update_one = AsyncMock()

        status, claimed = await spawns.claim_active_character(-100, 42)

    assert (status, claimed) == ("already_guessed", None)
    user_col.update_one.assert_not_awaited()
