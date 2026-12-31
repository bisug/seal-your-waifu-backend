from datetime import UTC, datetime, timedelta
from typing import Any

from cachetools import TTLCache

from core.cache import cache_delete, cache_get_json, cache_set_json
from core.utils import get_now_utc, parse_user_id
from database import global_group_bans_collection, global_user_bans_collection

CACHE_TTL = 300  # longer negative cache; ban/unban invalidates immediately
DEFAULT_GBAN_DAYS = 30
MAX_GBAN_CACHE_SIZE = 5000

_user_cache: TTLCache[int, dict[str, Any] | None] = TTLCache(
    maxsize=MAX_GBAN_CACHE_SIZE, ttl=CACHE_TTL
)
_group_cache: TTLCache[int, dict[str, Any] | None] = TTLCache(
    maxsize=MAX_GBAN_CACHE_SIZE, ttl=CACHE_TTL
)


def _normalize_id(value: Any) -> int | None:
    return parse_user_id(value) or None


def _strip_mongo_id(doc: dict[str, Any] | None):
    if not doc:
        return None
    cleaned = dict(doc)
    cleaned.pop("_id", None)
    return cleaned


def _coerce_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


def _is_expired(doc: dict[str, Any] | None) -> bool:
    expires_at = _coerce_datetime(doc.get("expires_at_dt") if doc else None)
    return bool(expires_at and expires_at <= get_now_utc())


def _expiry_after_days(days: int = DEFAULT_GBAN_DAYS) -> datetime:
    return get_now_utc() + timedelta(days=days)


async def _get_gban(entity_id, cache, prefix, collection, id_field, invalidate):
    uid = _normalize_id(entity_id)
    if uid is None:
        return None

    if uid in cache:
        return cache[uid]

    cache_key = f"gban:{prefix}:{uid}"
    payload = await cache_get_json(cache_key)
    if isinstance(payload, dict):
        doc = payload.get("doc") if payload.get("banned") else None
        if _is_expired(doc):
            await collection.delete_one({id_field: uid})
            await invalidate(uid)
            return None
        cache[uid] = doc
        return doc

    doc = _strip_mongo_id(await collection.find_one({id_field: uid}))
    if _is_expired(doc):
        await collection.delete_one({id_field: uid})
        await invalidate(uid)
        return None
    await cache_set_json(cache_key, {"banned": bool(doc), "doc": doc}, CACHE_TTL)
    cache[uid] = doc
    return doc


async def get_user_gban(user_id: int | str):
    return await _get_gban(
        user_id,
        _user_cache,
        "user",
        global_user_bans_collection,
        "user_id",
        invalidate_user_gban,
    )


async def get_group_gban(chat_id: int | str):
    return await _get_gban(
        chat_id,
        _group_cache,
        "group",
        global_group_bans_collection,
        "chat_id",
        invalidate_group_gban,
    )


async def invalidate_user_gban(user_id: int | str):
    uid = _normalize_id(user_id)
    if uid is None:
        return
    _user_cache.pop(uid, None)
    await cache_delete(f"gban:user:{uid}")


async def invalidate_group_gban(chat_id: int | str):
    cid = _normalize_id(chat_id)
    if cid is None:
        return
    _group_cache.pop(cid, None)
    await cache_delete(f"gban:group:{cid}")


async def add_user_gban(
    user_id: int,
    *,
    reason: str,
    banned_by: int,
    user_name: str | None = None,
    duration_days: int = DEFAULT_GBAN_DAYS,
):
    doc = {
        "user_id": user_id,
        "user_name": user_name,
        "reason": reason,
        "banned_by": banned_by,
        "created_at": get_now_utc(),
        "expires_at_dt": _expiry_after_days(duration_days),
    }
    await global_user_bans_collection.update_one(
        {"user_id": user_id},
        {"$set": doc},
        upsert=True,
    )
    await invalidate_user_gban(user_id)
    return doc


async def remove_user_gban(user_id: int) -> bool:
    result = await global_user_bans_collection.delete_one({"user_id": user_id})
    await invalidate_user_gban(user_id)
    return result.deleted_count > 0


async def add_group_gban(
    chat_id: int,
    *,
    reason: str,
    banned_by: int,
    chat_title: str | None = None,
    duration_days: int = DEFAULT_GBAN_DAYS,
):
    doc = {
        "chat_id": chat_id,
        "chat_title": chat_title,
        "reason": reason,
        "banned_by": banned_by,
        "created_at": get_now_utc(),
        "expires_at_dt": _expiry_after_days(duration_days),
    }
    await global_group_bans_collection.update_one(
        {"chat_id": chat_id},
        {"$set": doc},
        upsert=True,
    )
    await invalidate_group_gban(chat_id)
    return doc


async def remove_group_gban(chat_id: int) -> bool:
    result = await global_group_bans_collection.delete_one({"chat_id": chat_id})
    await invalidate_group_gban(chat_id)
    return result.deleted_count > 0
