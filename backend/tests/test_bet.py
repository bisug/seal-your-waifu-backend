import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import backend.modules.economy.bet as bet_mod

BALANCE = 1000
STAKE = 500


def _message():
    msg = MagicMock()
    msg.command = ["bet", str(STAKE), "h"]
    msg.from_user.id = 42
    msg.chat.type = "private"
    msg.reply_text = AsyncMock()
    return msg


def _run_bet(staked, balance, coin_result):
    """staked=None models the atomic guard rejecting an unaffordable bet."""
    uc = MagicMock()
    uc.find_one = AsyncMock(return_value={"balance": BALANCE})
    uc.find_one_and_update = AsyncMock(side_effect=[staked, {"balance": balance}])
    # __wrapped__ skips @handle_errors, which would hit the real registration DB.
    with (
        patch.object(bet_mod, "user_collection", uc),
        patch.object(bet_mod.random, "choice", lambda _: coin_result),
        patch.object(bet_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        asyncio.run(bet_mod.bet_cmd.__wrapped__(None, _message()))
    return uc


def test_unaffordable_bet_is_refused_without_staking():
    uc = _run_bet(staked=None, balance=BALANCE, coin_result="t")

    stake_call = uc.find_one_and_update.call_args_list[0]
    # Atomic guard: balance must cover the stake in the same statement as the debit.
    assert stake_call.args[0] == {"id": 42, "balance": {"$gte": STAKE}}
    assert uc.find_one_and_update.call_count == 1


def test_win_credits_double_and_reads_new_balance_atomically():
    uc = _run_bet(staked={"balance": BALANCE - STAKE}, balance=1500, coin_result="h")

    assert uc.find_one_and_update.call_count == 2
    stake, payout = uc.find_one_and_update.call_args_list
    assert stake.args[1] == {"$inc": {"balance": -STAKE}}
    assert payout.args[1] == {"$inc": {"balance": STAKE * 2}}
    assert uc.update_one.call_count == 0


def test_loss_reports_the_post_stake_balance_without_a_second_write():
    uc = _run_bet(staked={"balance": BALANCE - STAKE}, balance=BALANCE - STAKE, coin_result="t")

    assert uc.find_one_and_update.call_count == 1
    assert uc.update_one.call_count == 0


def test_refund_goes_through_when_the_payout_write_fails():
    uc = MagicMock()
    uc.find_one = AsyncMock(return_value={"balance": BALANCE})
    uc.find_one_and_update = AsyncMock(side_effect=[{"balance": BALANCE - STAKE}, RuntimeError])
    uc.update_one = AsyncMock()
    with (
        patch.object(bet_mod, "user_collection", uc),
        patch.object(bet_mod.random, "choice", lambda _: "h"),
        patch.object(bet_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        try:
            asyncio.run(bet_mod.bet_cmd.__wrapped__(None, _message()))
        except RuntimeError:
            pass
        else:
            raise AssertionError("credit failure must still propagate")

    assert uc.update_one.call_args.args == ({"id": 42}, {"$inc": {"balance": STAKE}})
