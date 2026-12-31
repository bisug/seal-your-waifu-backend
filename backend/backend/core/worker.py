import asyncio

from pymongo import UpdateOne

from backend.core.cache import _cache, cache_delete
from backend.core.logging import get_logger
from backend.core.utils import get_now_utc, get_user_id_query
from backend.database import user_collection
from backend.services.eggs import get_egg_tier_info
from backend.services.leaderboard import (
    consume_leaderboard_dirty,
    get_total_ranked_users,
    mark_leaderboard_dirty,
    rebuild_leaderboard,
    sync_user_to_cache,
)

LOGGER = get_logger(__name__)


async def background_maintenance():

    LOGGER.info("Persistence Worker: Starting background maintenance.")
    while True:
        try:
            await prune_legacy_eggs()

            await verify_top_users_consistency()

            from backend.services.audit import _prune_audit

            pruned = await _prune_audit()
            if pruned:
                LOGGER.info(f"Persistence Worker: Pruned {pruned} audit log records.")

            if _cache:
                deleted = 0
                async for key in _cache.scan_iter(match="rate_limit:*", count=100):
                    ttl = await _cache.ttl(key)
                    if ttl == -1:
                        await _cache.delete(key)
                        deleted += 1
                if deleted:
                    LOGGER.info(
                        f"Persistence Worker: Cleaned up {deleted} rate limit keys without TTL."
                    )
        except Exception as e:
            LOGGER.error(f"Persistence Worker Error: {e}")

        await asyncio.sleep(6 * 3600)


_legacy_egg_empty_runs = 0
_LEGACY_EGG_SKIP_AFTER = 3


async def prune_legacy_eggs():

    global _legacy_egg_empty_runs

    if _legacy_egg_empty_runs >= _LEGACY_EGG_SKIP_AFTER:
        return
    cursor = user_collection.find({"eggs": {"$elemMatch": {"$type": "string"}}})
    count = 0
    updates: list[UpdateOne] = []
    cache_keys: list[str] = []
    async for user in cursor:
        uid = user["id"]
        eggs = user.get("eggs", [])
        new_eggs = []
        modified = False
        for idx, egg in enumerate(eggs):
            if isinstance(egg, str):
                now = get_now_utc()
                tier, tier_info = get_egg_tier_info(egg)
                new_eggs.append(
                    {
                        "id": f"mig_{int(now.timestamp())}_{idx}",
                        "tier": tier,
                        "name": tier_info["name"],
                        "status": "fresh",
                        "is_corrupted": False,
                        "obtained_at": user.get("created_at") or now,
                    }
                )
                modified = True
            else:
                new_eggs.append(egg)
        if modified:
            updates.append(UpdateOne(get_user_id_query(uid), {"$set": {"eggs": new_eggs}}))
            cache_keys.extend((f"user:{uid}", f"balance:{uid}"))
            count += 1
    if updates:
        await user_collection.bulk_write(updates, ordered=False)
        await cache_delete(*cache_keys)
    if count > 0:
        _legacy_egg_empty_runs = 0
        LOGGER.info(f"Persistence Worker: Pruned legacy eggs for {count} users.")
    else:
        _legacy_egg_empty_runs += 1
        if _legacy_egg_empty_runs >= _LEGACY_EGG_SKIP_AFTER:
            LOGGER.info(
                "Persistence Worker: no legacy eggs for %d consecutive runs; disabling scan.",
                _LEGACY_EGG_SKIP_AFTER,
            )


async def verify_top_users_consistency():

    cursor = await user_collection.aggregate(
        [
            {"$match": {"char_count": {"$exists": True}}},
            {"$sort": {"char_count": -1}},
            {"$limit": 50},
            {
                "$project": {
                    "id": 1,
                    "char_count": 1,
                    "actual_count": {"$size": {"$ifNull": ["$characters", []]}},
                }
            },
        ]
    )
    fixes: list[tuple[int, int]] = []
    async for user in cursor:
        actual_count = user.get("actual_count", 0)
        stored_count = user.get("char_count", 0)
        if actual_count != stored_count:
            fixes.append((user["id"], actual_count))
    if fixes:
        await user_collection.bulk_write(
            [
                UpdateOne(get_user_id_query(uid), {"$set": {"char_count": actual}})
                for uid, actual in fixes
            ],
            ordered=False,
        )
        for uid, _ in fixes:
            await sync_user_to_cache(uid)
        await cache_delete(*(key for uid, _ in fixes for key in (f"user:{uid}", f"balance:{uid}")))
    fixed = len(fixes)
    if fixed > 0:
        LOGGER.info(f"Persistence Worker: Fixed char_count drift for {fixed} users.")


async def pass_payment_reconciliation_loop():
    """Continuously recover paid pass orders interrupted during fulfillment."""
    from backend.services.pass_payments import reconcile_stuck_pass_payments

    while True:
        try:
            recovered = await reconcile_stuck_pass_payments()
            if recovered:
                LOGGER.warning("Recovered %s interrupted pass payment(s)", recovered)
        except Exception:
            LOGGER.exception("Pass payment reconciliation failed")
        await asyncio.sleep(60)


async def sync_leaderboard_periodic():

    await asyncio.sleep(60)
    metrics = ["level", "harem", "shards", "guesses"]
    while True:
        for metric in metrics:
            try:
                dirty = consume_leaderboard_dirty(metric)
                empty = (await get_total_ranked_users(metric)) == 0
                if not dirty and not empty:
                    continue
                await rebuild_leaderboard(user_collection, metric=metric)
                await asyncio.sleep(2)
            except Exception as e:
                LOGGER.exception(f"Error in periodic leaderboard sync [{metric}]: {e}")
                mark_leaderboard_dirty([metric])

        await asyncio.sleep(3600)
