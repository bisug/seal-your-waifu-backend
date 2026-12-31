from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.services import pass_config, pass_payments, progression
from backend.webapp.routes import shop as shop_route


def test_pass_level_purchase_xp_matches_requested_levels():
    assert progression.get_level_from_xp(95) == 0
    assert progression.get_xp_to_reach_level(95, 1) == 5
    assert progression.get_xp_to_reach_level(100, 2) == 200
    assert progression.get_xp_to_reach_level(100, 4) == 900


def test_old_season_entitlement_does_not_leak_into_current_season():
    user = {
        "season": "s0",
        "pass_type": "elite",
        "pass_entitlements": {"s0": {"tier": "elite"}},
        "claimed_levels": [1, 2, 3],
        "pass_bank": {"shards": 999},
    }
    assert pass_config.get_active_pass_type(user) == "free"
    assert pass_config.get_pass_claimed_levels(user) == []
    assert pass_config.get_pass_bank(user) == {"shards": 0}


@pytest.mark.asyncio
async def test_claim_level_banks_locked_paid_rewards_atomically():
    level = 5
    reward = pass_config.PASS_TRACKS[level]
    user = {
        "id": 7,
        "season": pass_config.CURRENT_PASS_SEASON,
        "pass_type": "free",
        "xp": progression.get_xp_for_level(level),
        "pass_claims": {pass_config.CURRENT_PASS_SEASON: []},
    }
    update_result = SimpleNamespace(modified_count=1)
    with (
        patch.object(shop_route.user_collection, "find_one", AsyncMock(return_value=user)),
        patch.object(
            shop_route.user_collection, "update_one", AsyncMock(return_value=update_result)
        ) as update,
        patch.object(shop_route, "sync_user_to_cache", AsyncMock()),
        patch.object(shop_route, "invalidate_user_cache", AsyncMock()),
    ):
        result = await shop_route.claim_pass_level(level, 7)

    assert result["status"] == "success"
    query = update.await_args.args[0]
    assert query["pass_claims.s1"] == {"$ne": level}
    changes = update.await_args.args[1]
    assert changes["$addToSet"]["pass_claims.s1"] == level
    assert changes["$inc"]["pass_bank_by_season.s1.shards"] > 0
    assert changes["$inc"]["balance"] == reward["free"]["amount"]


@pytest.mark.asyncio
async def test_reconcile_stuck_payment_activates_and_finalizes_order():
    order = {
        "order_id": "po_test",
        "user_id": 9,
        "tier": "premium",
        "amount": 24,
        "currency": "XTR",
        "telegram_payment_charge_id": "charge_1",
    }

    class Cursor:
        def limit(self, _limit):
            return self

        async def __aiter__(self):
            yield order

    with (
        patch.object(pass_payments.star_orders_collection, "find", return_value=Cursor()),
        patch.object(
            pass_payments, "_activate_pass_tier", AsyncMock(return_value=True)
        ) as activate,
        patch.object(pass_payments.user_collection, "update_one", AsyncMock()),
        patch.object(pass_payments.star_orders_collection, "update_one", AsyncMock()) as update,
    ):
        assert await pass_payments.reconcile_stuck_pass_payments() == 1

    activate.assert_awaited_once()
    assert update.await_args.args[1]["$set"]["status"] == "fulfilled"
    assert update.await_args.args[1]["$set"]["activated"] is True
