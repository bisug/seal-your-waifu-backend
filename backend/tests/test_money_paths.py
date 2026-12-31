from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.modules.economy import balance, transfer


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
        from_user=SimpleNamespace(id=1),
        data="pay:c:session1",
        answer=AsyncMock(),
        message=SimpleNamespace(edit_text=AsyncMock()),
    )


@pytest.mark.asyncio
async def test_pay_confirm_replay_is_rejected():
    query = _query()
    info = {"sender": "1", "recipient": "2", "amount": 100}
    with (
        patch.object(balance, "get_session", AsyncMock(return_value=info)),
        patch.object(balance, "consume_session", AsyncMock(return_value=None)),
        patch.object(balance, "check_and_deduct", AsyncMock()) as deduct,
    ):
        await balance.pay_callback_handler(None, query)

    deduct.assert_not_awaited()
    query.answer.assert_awaited_once()
    assert "already handled" in query.answer.await_args.args[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("refund_result", "expected"),
    [
        (None, "were returned"),
        (RuntimeError("refund failed"), "were not returned"),
    ],
)
async def test_pay_credit_failure_reports_refund_status(refund_result, expected):
    query = _query()
    info = {"sender": "1", "recipient": "2", "amount": 100}
    credit = AsyncMock(side_effect=[RuntimeError("credit failed"), refund_result])
    with (
        patch.object(balance, "get_session", AsyncMock(return_value=info)),
        patch.object(balance, "consume_session", AsyncMock(return_value=info)),
        patch.object(balance, "check_and_deduct", AsyncMock(return_value=True)),
        patch.object(balance, "update_user_balance", credit),
    ):
        await balance.pay_callback_handler(None, query)

    assert expected in query.answer.await_args.args[0]
    assert credit.await_count == 2


@pytest.mark.asyncio
async def test_transfer_aborts_when_sender_version_changed():
    with (
        patch.object(transfer, "client", _Client()),
        patch.object(transfer, "user_collection") as users,
    ):
        users.find_one = AsyncMock(return_value={"characters": [{"id": "c1"}], "version": 4})
        users.update_one = AsyncMock(
            side_effect=[MagicMock(modified_count=1), MagicMock(modified_count=0)]
        )
        with pytest.raises(ValueError, match="changed during transfer"):
            await transfer._execute_transfer(1, 2)

    sender_filter = users.update_one.await_args_list[1].args[0]
    assert sender_filter["version"] == 4
