import asyncio
from typing import Any

from pymongo import ReturnDocument

from backend.core.cache import (
    cache_get,
    cache_set,
    get_cached_user,
    invalidate_user_cache,
    set_cached_user,
)
from backend.core.logging import get_logger
from backend.core.tasks import run_background_task
from backend.core.utils import get_user_id_query as get_user_filter
from backend.core.utils import normalize_user_id as get_user_id
from backend.database import user_collection
from backend.services.leaderboard import (
    get_total_ranked_users,
    get_user_rank,
    rebuild_leaderboard,
    update_user_rank,
)
from backend.services.pass_config import CURRENT_PASS_SEASON

LOGGER = get_logger(__name__)


def _top_level_updated_fields(update_query: dict) -> set[str]:

    fields: set[str] = set()
    for operator, changes in update_query.items():
        if operator == "$setOnInsert" or not isinstance(changes, dict):
            continue
        for field in changes:
            fields.add(str(field).split(".", 1)[0])
    return fields


def build_user_set_on_insert(
    user_id: Any,
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    username: str | None = None,
) -> dict:

    uid = get_user_id(user_id)
    if uid <= 0:
        raise ValueError(f"Invalid Telegram user id: {user_id!r}")

    data = {
        "id": uid,
        "first_name": first_name or "User",
        "balance": 0,
        "char_count": 0,
        "xp": 0,
        "pass_type": "free",
        "claimed_levels": [],
        "season": CURRENT_PASS_SEASON,
    }
    if last_name:
        data["last_name"] = last_name
    if username:
        data["username"] = username
    return data


def add_user_set_on_insert(
    update_query: dict,
    user_id: Any,
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    username: str | None = None,
) -> dict:

    defaults = build_user_set_on_insert(
        user_id,
        first_name=first_name,
        last_name=last_name,
        username=username,
    )
    for field in _top_level_updated_fields(update_query):
        defaults.pop(field, None)

    existing = update_query.setdefault("$setOnInsert", {})
    defaults.update(existing)
    existing.clear()
    existing.update(defaults)
    return update_query


async def ensure_user_document(
    user_id: Any,
    *,
    first_name: str | None = None,
    last_name: str | None = None,
    username: str | None = None,
) -> None:

    updates: dict = {}
    profile_updates = {}
    if first_name:
        profile_updates["first_name"] = first_name
    if last_name:
        profile_updates["last_name"] = last_name
    if username:
        profile_updates["username"] = username
    if profile_updates:
        updates["$set"] = profile_updates
    add_user_set_on_insert(
        updates, user_id, first_name=first_name, last_name=last_name, username=username
    )
    await user_collection.update_one(get_user_filter(user_id), updates, upsert=True)
    await invalidate_user_cache(get_user_id(user_id))


async def get_user_data(user_id: int) -> dict | None:

    cached = await get_cached_user(user_id)
    if cached is not None:
        return cached
    user = await user_collection.find_one(get_user_filter(user_id))
    if user:
        await set_cached_user(user_id, user)
    return user


async def update_user(user_id: int, update_query: dict):

    if "$inc" not in update_query:
        update_query["$inc"] = {}
    update_query["$inc"]["version"] = 1
    add_user_set_on_insert(update_query, user_id)
    await user_collection.update_one(get_user_filter(user_id), update_query, upsert=True)
    await invalidate_user_cache(user_id)


async def get_user_rank_with_fallback(user_id: int, user_xp: int) -> tuple[int, int, float]:

    total_users_str = await cache_get("total_app_users")
    if total_users_str:
        total_users = int(total_users_str)
    else:
        total_users = await user_collection.estimated_document_count()
        await cache_set("total_app_users", str(total_users), 3600)

    rank = await get_user_rank(user_id)
    if rank is None:
        LOGGER.info(f"Leaderboard ZSET miss for user {user_id}, falling back to Mongo count.")
        rank = await user_collection.count_documents({"xp": {"$gt": user_xp}}) + 1
        await update_user_rank(user_id, user_xp)
        if total_users > 0 and (await get_total_ranked_users()) == 0:
            run_background_task(rebuild_leaderboard(user_collection))

    percentile = round((1 - (rank / max(total_users, 1))) * 100, 1)
    return rank, total_users, percentile


async def add_char_to_user(user_id: int, character: dict):

    if not isinstance(character, dict) or "id" not in character:
        LOGGER.error(f"Refusing to add invalid character to {user_id}'s harem: {character!r}")
        return

    user_doc = await user_collection.find_one_and_update(
        get_user_filter(user_id),
        add_user_set_on_insert(
            {
                "$push": {"characters": character},
                "$inc": {"char_count": 1, "version": 1},
            },
            user_id,
        ),
        upsert=True,
        projection={"char_count": 1},
        return_document=ReturnDocument.AFTER,
    )
    new_count = user_doc.get("char_count", 1) if user_doc else 1
    await update_user_rank(user_id, new_count, metric="harem")
    await invalidate_user_cache(user_id)


async def remove_char_from_user(user_id: int, char_id: str) -> bool:

    max_retries = 3
    for _ in range(max_retries):
        user = await user_collection.find_one(get_user_filter(user_id))
        if not user or "characters" not in user:
            return False

        chars = user["characters"]
        version = user.get("version")

        idx_to_remove = -1
        for i, c in enumerate(chars):
            if str(c.get("id")) == str(char_id):
                idx_to_remove = i
                break

        if idx_to_remove == -1:
            return False

        new_chars = chars[:idx_to_remove] + chars[idx_to_remove + 1 :]

        filt = get_user_filter(user_id)
        if version is None:
            filt["version"] = {"$exists": False}
        else:
            filt["version"] = version

        res = await user_collection.update_one(
            filt, {"$set": {"characters": new_chars}, "$inc": {"char_count": -1, "version": 1}}
        )

        if res.modified_count > 0:
            await update_user_rank(user_id, len(new_chars), metric="harem")
            await invalidate_user_cache(user_id)
            return True

        await asyncio.sleep(0.1)

    return False
