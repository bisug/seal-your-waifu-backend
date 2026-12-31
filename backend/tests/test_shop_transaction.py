from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from modules.economy import shop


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


def _query() -> SimpleNamespace:
    return SimpleNamespace(
        from_user=SimpleNamespace(id=42),
        data="confirm_buy_char_c1_42",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_caption=AsyncMock()),
    )


def _patches(stack: ExitStack, char) -> None:
    for target in (
        patch.object(shop, "client", _Client()),
        patch.object(shop, "get_daily_shop_characters", AsyncMock(return_value=[char])),
        patch.object(shop.collection, "find_one", AsyncMock(return_value=char)),
        patch.object(shop.user_collection, "find_one", AsyncMock(return_value={"balance": 100})),
        patch.object(shop, "shop_price", MagicMock(return_value=5)),
        patch.object(shop, "update_quest_progress", AsyncMock()),
        patch.object(shop, "check_achievements", AsyncMock()),
        patch.object(shop, "sync_user_to_cache", AsyncMock()),
        patch.object(shop, "invalidate_user_cache", AsyncMock()),
    ):
        stack.enter_context(target)


@pytest.mark.asyncio
async def test_bot_purchase_writes_stock_and_debit_in_one_transaction():
    char = {"id": "c1", "name": "Hero", "anime": "A", "img_url": "x.jpg"}
    query = _query()
    with ExitStack() as stack:
        _patches(stack, char)
        stock = stack.enter_context(
            patch.object(
                shop.collection, "update_one", AsyncMock(return_value=MagicMock(modified_count=1))
            )
        )
        debit = stack.enter_context(
            patch.object(
                shop.user_collection,
                "update_one",
                AsyncMock(return_value=MagicMock(modified_count=1)),
            )
        )
        await shop.buy_character(None, query)

    assert stock.await_args.kwargs["session"] is not None
    assert debit.await_args.kwargs["session"] is not None
    assert "Purchase Successful" in query.message.edit_caption.await_args.args[0]


@pytest.mark.asyncio
async def test_bot_purchase_rolls_back_when_debit_fails():
    char = {"id": "c1", "name": "Hero", "anime": "A", "img_url": "x.jpg"}
    query = _query()
    with ExitStack() as stack:
        _patches(stack, char)
        stock = stack.enter_context(
            patch.object(
                shop.collection, "update_one", AsyncMock(return_value=MagicMock(modified_count=1))
            )
        )
        stack.enter_context(
            patch.object(
                shop.user_collection,
                "update_one",
                AsyncMock(return_value=MagicMock(modified_count=0)),
            )
        )
        await shop.buy_character(None, query)

    stock.assert_awaited_once()
    query.answer.assert_awaited_once()
    assert "failed" in query.answer.await_args.args[0].lower()


class _BrokenTxSession:
    async def start_transaction(self):
        raise RuntimeError("Transaction numbers are only allowed on a replica set member or mongos")


class _BrokenTxClient:
    def start_session(self):
        return _AsyncContext(_BrokenTxSession())


@pytest.mark.asyncio
async def test_bot_purchase_falls_back_without_transactions():
    char = {"id": "c1", "name": "Hero", "anime": "A", "img_url": "x.jpg"}
    query = _query()
    with ExitStack() as stack:
        _patches(stack, char)
        stack.enter_context(patch.object(shop, "client", _BrokenTxClient()))
        stock = stack.enter_context(
            patch.object(
                shop.collection, "update_one", AsyncMock(return_value=MagicMock(modified_count=1))
            )
        )
        debit = stack.enter_context(
            patch.object(
                shop.user_collection,
                "update_one",
                AsyncMock(return_value=MagicMock(modified_count=1)),
            )
        )
        await shop.buy_character(None, query)

    # fallback path: no session
    assert stock.await_args.kwargs.get("session") is None
    assert debit.await_args.kwargs.get("session") is None
    assert "Purchase Successful" in query.message.edit_caption.await_args.args[0]
