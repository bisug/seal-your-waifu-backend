import asyncio
import json
from datetime import timedelta

from backend.core.cache import cache_delete, cache_get_json
from backend.core.logging import get_logger
from backend.core.utils import get_now_utc
from backend.database import r as _cache
from backend.database import sessions_collection
from config import config

LOGGER = get_logger(__name__)

TTL_SESSION = 1800

__all__ = ["consume_session", "create_session", "delete_session", "get_session"]


def _session_key(session_id: str) -> str:
    return f"session:{session_id}"


async def _store_session_mongo(key: str, data: dict, ttl: int):
    await sessions_collection.update_one(
        {"_id": key},
        {
            "$set": {
                "data": data,
                "expires_at_dt": get_now_utc() + timedelta(seconds=ttl),
            }
        },
        upsert=True,
    )


async def create_session(session_id: str, data: dict, ttl: int = TTL_SESSION):
    key = _session_key(session_id)
    cache_written = False
    if _cache:
        try:
            await asyncio.wait_for(
                _cache.set(key, json.dumps(data, default=str), ex=ttl),
                timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS,
            )
            cache_written = True
        except Exception as e:
            LOGGER.warning(f"Cache session SET error [{key}], using Mongo fallback: {e}")
    try:
        await _store_session_mongo(key, data, ttl)
    except Exception as e:
        if cache_written:
            LOGGER.warning(
                f"Mongo session fallback write failed [{key}]; Cache session is active: {e}"
            )
            return
        raise


def _live_session_filter(key: str) -> dict:
    return {
        "_id": key,
        "$or": [
            {"expires_at_dt": {"$exists": False}},
            {"expires_at_dt": {"$gt": get_now_utc()}},
        ],
    }


async def get_session(session_id: str) -> dict | None:

    key = _session_key(session_id)
    if _cache:
        data = await cache_get_json(key)
        if data is not None:
            return data
    doc = await sessions_collection.find_one(_live_session_filter(key))
    return doc.get("data") if doc else None


async def delete_session(session_id: str):

    key = _session_key(session_id)
    await cache_delete(key)
    await sessions_collection.delete_one({"_id": key})


async def consume_session(session_id: str) -> dict | None:

    key = _session_key(session_id)
    if _cache:
        try:
            raw = await asyncio.wait_for(
                _cache.getdel(key), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
            )
            if raw is not None:
                try:
                    await sessions_collection.delete_one({"_id": key})
                except Exception as e:
                    LOGGER.warning(f"Mongo session cleanup failed after Cache consume [{key}]: {e}")
                return json.loads(raw)
        except Exception as e:
            LOGGER.warning(f"Cache GETDEL error [{key}]: {e}")

    doc = await sessions_collection.find_one_and_delete(_live_session_filter(key))
    return doc.get("data") if doc else None
