import itertools
from unittest.mock import AsyncMock, patch

import pytest

from backend.core.constants import EGG_TIERS
from backend.services.eggs import (
    _NEXT_EGG_TIER,
    EGG_PURIFY_PRICES,
    EGG_SELL_PRICES,
    EGG_TIER_ORDER,
    TIER_MAP,
    find_egg,
    get_egg_purify_price,
    get_egg_sell_price,
    get_next_egg_tier,
    normalize_egg_tier,
)


def test_find_egg_matches_by_id_and_ignores_non_dicts():
    eggs = [{"id": "e2", "tier": "gold"}, "legacy-egg", {"id": "e1"}]

    assert find_egg(eggs, "e2") == {"id": "e2", "tier": "gold"}
    assert find_egg(eggs, "e1") == {"id": "e1"}
    assert find_egg(eggs, "missing") is None


def test_every_tier_has_prices():
    for tier in EGG_TIER_ORDER:
        assert EGG_SELL_PRICES[tier] > 0
        assert EGG_PURIFY_PRICES[tier] > 0


def test_prices_increase_with_tier():
    for cheaper, pricier in itertools.pairwise(EGG_TIER_ORDER):
        assert EGG_SELL_PRICES[pricier] > EGG_SELL_PRICES[cheaper]
        assert EGG_PURIFY_PRICES[pricier] >= EGG_PURIFY_PRICES[cheaper]


def test_price_helpers_normalize_legacy_tiers():

    assert get_egg_sell_price("1") == EGG_SELL_PRICES["gold"]
    assert get_egg_purify_price("bogus") == EGG_PURIFY_PRICES["common"]
    assert normalize_egg_tier(None) == "common"


def test_fusion_ladder_is_exhaustive():
    for tier in EGG_TIER_ORDER[:-1]:
        nxt = get_next_egg_tier(tier)
        assert nxt is not None
        assert EGG_TIERS[nxt]["rank"] == EGG_TIERS[tier]["rank"] + 1

    assert get_next_egg_tier("celestial") is None


def test_fusion_is_better_value_than_selling():

    for tier in EGG_TIER_ORDER[:-1]:
        nxt = get_next_egg_tier(tier)
        assert EGG_SELL_PRICES[nxt] > EGG_SELL_PRICES[tier] * 3


def test_immutable_lookup_tables_are_frozen():
    # PEP 814: these tables are frozendict so no caller can mutate the shared
    # constant in place. Mutation must raise, not silently corrupt every reader.
    import builtins

    for table in (
        EGG_TIERS,
        EGG_SELL_PRICES,
        EGG_PURIFY_PRICES,
        TIER_MAP,
        _NEXT_EGG_TIER,
    ):
        assert isinstance(table, builtins.frozendict)

    for tier in EGG_TIER_ORDER:
        # read paths used by the bot still work on a frozendict
        assert EGG_TIERS[tier]["name"]
        assert EGG_SELL_PRICES[tier] > 0
        assert EGG_PURIFY_PRICES[tier] > 0

    try:
        EGG_SELL_PRICES["common"] = 0
    except TypeError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("EGG_SELL_PRICES is mutable; expected frozendict")
    assert EGG_SELL_PRICES["common"] == 50


@pytest.mark.asyncio
async def test_fusion_ignores_corrupted_and_legacy_tiered_eggs():
    from backend.modules.economy import hunt as hunt_mod

    eggs = [
        {"id": "corrupt", "tier": "gold", "status": "fresh", "is_corrupted": True},
        {"id": "legacy", "tier": "1", "status": "fresh"},
        {"id": "gold1", "tier": "gold", "status": "fresh"},
        {"id": "gold2", "tier": "gold", "status": "fresh"},
        {"id": "gold3", "tier": "gold", "status": "fresh"},
    ]
    collection = AsyncMock()
    collection.find_one = AsyncMock(return_value={"eggs": eggs})
    collection.update_one = AsyncMock(return_value=AsyncMock(modified_count=1))

    with (
        patch.object(hunt_mod, "user_collection", collection),
        patch.object(hunt_mod, "sync_user_to_cache", new=AsyncMock()),
        patch.object(hunt_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        ok, message = await hunt_mod.process_egg_fusion(1, "gold")

    assert ok is True
    assert "Void Egg" in message
    update = collection.update_one.await_args.args[1]
    pulled = update["$pull"]["eggs"]["id"]["$in"]
    assert sorted(pulled) == ["gold1", "gold2", "legacy"]
