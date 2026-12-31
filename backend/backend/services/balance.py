from pymongo.results import UpdateResult

from backend.core.cache import get_cached_balance, invalidate_user_cache, set_cached_balance
from backend.database import user_collection
from backend.services.user import add_user_set_on_insert, get_user_filter


async def get_user_balance(user_id: int) -> int:

    cached = await get_cached_balance(user_id)
    if cached is not None:
        return cached
    user = await user_collection.find_one(get_user_filter(user_id), {"balance": 1})
    balance = user.get("balance", 0) if user else 0
    await set_cached_balance(user_id, balance)
    return balance


async def update_user_balance(user_id: int, amount: int):

    await user_collection.update_one(
        get_user_filter(user_id),
        add_user_set_on_insert({"$inc": {"balance": amount}}, user_id),
        upsert=True,
    )
    await invalidate_user_cache(user_id)


async def atomic_balance_update(
    user_id: int,
    amount: int,
    *,
    extra_filter: dict | None = None,
    extra_inc: dict | None = None,
    extra_ops: dict | None = None,
    session=None,
    invalidate: bool = True,
) -> UpdateResult:
    """Single atomic balance change with caller-supplied guards and side writes."""
    query_filter = {**get_user_filter(user_id), **(extra_filter or {})}
    if amount < 0 and "balance" not in query_filter:
        query_filter["balance"] = {"$gte": -amount}
    update = {"$inc": {"balance": amount, **(extra_inc or {})}, **(extra_ops or {})}
    result = await user_collection.update_one(query_filter, update, session=session)
    if invalidate and result.modified_count > 0:
        await invalidate_user_cache(user_id)
    return result


async def check_and_deduct(user_id: int, amount: int) -> bool:

    result = await atomic_balance_update(user_id, -amount)
    return result.modified_count > 0
