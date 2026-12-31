import math

from backend.core.cache import invalidate_user_cache
from backend.core.constants import LEVEL_BUY_SHARD_COST
from backend.core.logging import get_logger
from backend.database import client, user_collection
from backend.services.balance import atomic_balance_update
from backend.services.pass_config import (
    CURRENT_PASS_SEASON,
    MAX_PASS_LEVEL,
    get_active_pass_type,
    get_pass_claimed_levels,
)
from backend.services.user import add_user_set_on_insert, get_user_filter

LOGGER = get_logger(__name__)
LEVEL_CAP = MAX_PASS_LEVEL


def get_level_from_xp(xp: int) -> int:

    if xp <= 0:
        return 0

    level = int((-1 + math.sqrt(1 + xp / 12.5)) / 2)
    return min(level, LEVEL_CAP)


def get_xp_for_level(level: int) -> int:
    """Return the total XP required to reach ``level``."""
    return 50 * max(0, level) * (max(0, level) + 1)


def get_xp_to_reach_level(current_xp: int, target_level: int) -> int:
    """Return the XP still required to reach ``target_level``."""
    if target_level > LEVEL_CAP:
        return 0
    return max(0, get_xp_for_level(target_level) - max(0, current_xp))


def get_xp_for_next_level(current_level: int) -> int:
    if current_level >= LEVEL_CAP:
        return 0
    return 100 * (current_level + 1)


def get_progress_bar(current: int, total: int, length: int = 10) -> str:

    if total == 0:
        return "[" + "░" * length + "]"
    filled = int((current / total) * length)
    empty = length - filled
    return "[" + "█" * filled + "░" * empty + "]"


async def add_xp(
    user_id: int,
    amount: int,
    source: str = "unknown",
    *,
    session=None,
    sync_rank: bool = True,
):

    user = await user_collection.find_one_and_update(
        get_user_filter(user_id),
        add_user_set_on_insert(
            {
                "$inc": {"xp": amount, "version": 1},
                "$setOnInsert": {
                    "pass_type": "free",
                    "claimed_levels": [],
                    "season": CURRENT_PASS_SEASON,
                },
            },
            user_id,
        ),
        upsert=True,
        return_document=True,
        session=session,
    )
    if not user:
        return
    new_xp = user.get("xp", 0)

    if sync_rank:
        from backend.services.leaderboard import update_user_rank

        await update_user_rank(user_id, new_xp)
    old_xp = new_xp - amount
    old_level = get_level_from_xp(old_xp)
    new_level = get_level_from_xp(new_xp)
    LOGGER.info(
        f"User {user_id} gained {amount} XP from {source}. Level: {old_level} -> {new_level}"
    )
    if new_level > old_level:
        LOGGER.info(
            "User %s reached pass level %s; rewards are available to claim",
            user_id,
            new_level,
        )
    await invalidate_user_cache(user_id)
    return new_xp


async def purchase_pass_levels(user_id: int, levels: int) -> dict:
    """Atomically charge Coins and grant exactly the requested pass levels."""
    if levels < 1:
        raise ValueError("levels must be positive")

    async with client.start_session() as mongo_session:
        async with await mongo_session.start_transaction():
            user = await user_collection.find_one(get_user_filter(user_id), session=mongo_session)
            if not user:
                raise ValueError("User not found")

            current_xp = int(user.get("xp", 0) or 0)
            current_level = get_level_from_xp(current_xp)
            target_level = current_level + levels
            if target_level > LEVEL_CAP:
                raise ValueError(f"Only {LEVEL_CAP - current_level} level(s) remain")
            if current_level >= LEVEL_CAP:
                raise ValueError("Pass is already at maximum level")

            xp_to_grant = get_xp_to_reach_level(current_xp, target_level)
            cost = levels * LEVEL_BUY_SHARD_COST
            if int(user.get("balance", 0) or 0) < cost:
                raise ValueError(f"Insufficient Coins (Need {cost})")

            result = await atomic_balance_update(
                user_id,
                -cost,
                extra_filter={"xp": current_xp},
                extra_inc={"xp": xp_to_grant, "version": 1},
                session=mongo_session,
                invalidate=False,  # caller invalidates after the transaction commits
            )
            if result.modified_count == 0:
                raise ValueError("Pass level purchase changed concurrently; retry")

            new_xp = current_xp + xp_to_grant

    await invalidate_user_cache(user_id)
    return {
        "cost": cost,
        "xp_granted": xp_to_grant,
        "new_xp": new_xp,
        "previous_level": current_level,
        "level": get_level_from_xp(new_xp),
    }


async def get_user_progress(user_id: int, user_data: dict | None = None) -> dict:

    if user_data is None:
        user = await user_collection.find_one(get_user_filter(user_id))
    else:
        user = user_data
    if not user:
        return {
            "level": 0,
            "xp": 0,
            "xp_current": 0,
            "xp_needed": 100,
            "pass_type": "free",
            "season": CURRENT_PASS_SEASON,
            "claimed_levels": [],
        }
    total_xp = user.get("xp", 0)
    level = get_level_from_xp(total_xp)
    xp_needed = get_xp_for_next_level(level)

    xp_current = max(0, total_xp - get_xp_for_level(level))
    return {
        "level": level,
        "xp": total_xp,
        "xp_current": xp_current,
        "xp_needed": xp_needed,
        "pass_type": get_active_pass_type(user),
        "season": user.get("season", CURRENT_PASS_SEASON),
        "claimed_levels": get_pass_claimed_levels(user),
    }
