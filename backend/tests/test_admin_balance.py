from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.modules.admin import balance_admin


def _query(action: str = "take") -> SimpleNamespace:
    return SimpleNamespace(
        from_user=SimpleNamespace(id=99),
        data=f"admin_coin_{action}_123_100",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_reply_markup=AsyncMock(), edit_text=AsyncMock()),
    )


@pytest.mark.asyncio
async def test_take_coin_refuses_when_balance_too_low():
    query = _query()
    with (
        patch.object(balance_admin, "sudo_users", [99]),
        patch.object(
            balance_admin,
            "atomic_balance_update",
            AsyncMock(return_value=MagicMock(modified_count=0)),
        ) as atomic,
        patch.object(balance_admin, "update_user_balance", AsyncMock()) as plain,
    ):
        await balance_admin.admin_coin_callback(None, query)

    atomic.assert_awaited_once_with(123, -100)
    plain.assert_not_awaited()
    query.answer.assert_awaited_once()
    assert "insufficient" in query.answer.await_args.args[0].lower()


@pytest.mark.asyncio
async def test_take_coin_uses_atomic_guard_on_success():
    query = _query()
    with (
        patch.object(balance_admin, "sudo_users", [99]),
        patch.object(
            balance_admin,
            "atomic_balance_update",
            AsyncMock(return_value=MagicMock(modified_count=1)),
        ) as atomic,
        patch.object(balance_admin, "sync_user_to_cache", AsyncMock()),
        patch.object(
            balance_admin.user_collection,
            "find_one",
            AsyncMock(return_value={"balance": 50, "first_name": "Fan"}),
        ),
        patch("backend.services.audit.audit_record", AsyncMock()),
    ):
        await balance_admin.admin_coin_callback(None, query)

    atomic.assert_awaited_once_with(123, -100)
    assert "Removed" in query.message.edit_text.await_args.args[0]
