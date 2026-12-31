import asyncio
import json
import time
from typing import Any

from cachetools import TLRUCache

from backend.core.logging import get_logger
from backend.database import r as _cache
from config import config

LOGGER = get_logger(__name__)
r = _cache

TTL_USER = 60
TTL_LEADERBOARD = 300
TTL_SESSION = 1800
TTL_DAILY = 86400
TTL_WEEKLY = 604800
VOLATILE_CACHE_PATTERNS = ("user:*", "balance:*", "lb:*", "rank:*")


async def cache_get(key: str) -> str | None:

    if not _cache:
        return None
    try:
        return await asyncio.wait_for(
            _cache.get(key), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
        )
    except TimeoutError:
        LOGGER.warning(f"Cache GET timeout [{key}]")
        return None
    except Exception as e:
        LOGGER.warning(f"Cache GET error [{key}]: {e}")
        return None


async def cache_set(key: str, value: str, ttl: int):

    if not _cache:
        return
    try:
        await asyncio.wait_for(
            _cache.set(key, value, ex=ttl), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
        )
    except TimeoutError:
        LOGGER.warning(f"Cache SET timeout [{key}]")
    except Exception as e:
        LOGGER.warning(f"Cache SET error [{key}]: {e}")


async def _scan_cache_keys(pattern: str) -> list:

    if not _cache:
        return []
    keys = []
    try:
        async for key in _cache.scan_iter(match=pattern, count=100):
            keys.append(key)
    except Exception as e:
        LOGGER.warning(f"Cache SCAN error [{pattern}]: {e}")
    return keys


async def purge_volatile_caches(
    *,
    max_keys: int | None = None,
    patterns: tuple[str, ...] = VOLATILE_CACHE_PATTERNS,
) -> int:

    if not _cache:
        return 0
    limit = max_keys if max_keys and max_keys > 0 else config.RESOURCE_CACHE_PURGE_BATCH_SIZE
    deleted = 0
    batch: list[str] = []

    async def flush_batch() -> None:
        nonlocal deleted, batch
        if not batch:
            return
        try:
            deleted += int(
                await asyncio.wait_for(
                    _cache.delete(*batch), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
                )
            )
        except Exception as e:
            LOGGER.warning(f"Cache volatile purge delete failed: {e}")
        finally:
            batch = []

    try:
        for pattern in patterns:
            async for key in _cache.scan_iter(match=pattern, count=100):
                batch.append(key)
                if len(batch) >= 50 or deleted + len(batch) >= limit:
                    await flush_batch()
                if deleted >= limit:
                    return deleted
        await flush_batch()
    except Exception as e:
        LOGGER.warning(f"Cache volatile purge scan failed: {e}")
    return deleted


async def cache_delete(*keys: str):

    if not _cache or not keys:
        return
    try:
        await asyncio.wait_for(_cache.delete(*keys), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS)
    except Exception as e:
        LOGGER.warning(f"Cache DEL error {keys}: {e}")


async def cache_list_get(key: str, *, label: str, subject: object) -> list:

    if not _cache:
        return []
    try:
        values = await _cache.lrange(key, 0, -1)
        return [v.decode() if isinstance(v, bytes) else str(v) for v in values]
    except Exception as e:
        LOGGER.debug(f"{label} read failed for {subject}: {e}")
        return []


async def cache_list_push(
    key: str, value: str, *, limit: int, ttl: int, label: str, subject: object
) -> None:

    if not _cache:
        return
    try:
        async with _cache.pipeline(transaction=False) as pipe:
            pipe.lpush(key, value)
            pipe.ltrim(key, 0, limit - 1)
            pipe.expire(key, ttl)
            await pipe.execute()
    except Exception as e:
        LOGGER.debug(f"{label} write failed for {subject}: {e}")


async def cache_get_json(key: str) -> Any | None:
    raw = await cache_get(key)
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


async def cache_set_json(key: str, value: Any, ttl: int):
    try:
        await cache_set(key, json.dumps(value, default=str), ttl)
    except Exception as e:
        LOGGER.warning(f"Cache SET_JSON error [{key}]: {e}")


_MAX_FALLBACK_COOLDOWNS = 5000
_fallback_cooldowns: TLRUCache[str, float] = TLRUCache(
    maxsize=_MAX_FALLBACK_COOLDOWNS, ttu=lambda _key, expires, _now: expires
)


def _check_fallback_cooldown(key: str, duration: int) -> tuple[bool, int]:
    now = time.monotonic()
    expires_at = _fallback_cooldowns.get(key)
    if expires_at:
        return True, max(1, int(expires_at - now))
    _fallback_cooldowns[key] = now + duration
    return False, 0


def _cooldown_key(domain: str, user_id: int) -> str:
    return f"cooldown:{domain}:{user_id}"


async def is_on_cooldown(domain: str, user_id: int, duration: int) -> tuple[bool, int]:

    key = _cooldown_key(domain, user_id)
    if not _cache:
        return _check_fallback_cooldown(key, duration)
    try:
        result = await asyncio.wait_for(
            _cache.set(key, "1", ex=duration, nx=True),
            timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS,
        )
        if result:
            return False, 0
    except Exception as e:
        LOGGER.warning(f"Cache cooldown issue [{key}]: {e}. Using in-memory fallback.")
        return _check_fallback_cooldown(key, duration)

    # Key already exists in Cache -> user is confirmed on cooldown.
    try:
        ttl = await asyncio.wait_for(
            _cache.ttl(key), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
        )
        return True, max(1, ttl)
    except Exception as e:
        LOGGER.warning(f"Cache TTL read issue [{key}]: {e}. Returning safe duration.")
        return True, duration


def _lb_key(metric: str, limit: int = 10) -> str:
    return f"lb:{metric}:{limit}"


async def get_cached_leaderboard(metric: str, limit: int = 10) -> list | None:
    return await cache_get_json(_lb_key(metric, limit))


async def set_cached_leaderboard(metric: str, data: list, limit: int = 10):
    await cache_set_json(_lb_key(metric, limit), data, TTL_LEADERBOARD)


async def invalidate_user_cache(user_id: int | str):

    if not _cache:
        return
    uid = str(user_id)
    await cache_delete(f"user:{uid}", f"balance:{uid}")


async def get_cached_user(user_id: int) -> dict | None:

    return await cache_get_json(f"user:{user_id}")


async def set_cached_user(user_id: int, user_data: dict):
    await cache_set_json(f"user:{user_id}", user_data, TTL_USER)


async def get_cached_balance(user_id: int) -> int | None:
    return await cache_get_json(f"balance:{user_id}")


async def set_cached_balance(user_id: int, balance: int):
    await cache_set_json(f"balance:{user_id}", balance, TTL_USER)


async def get_daily_date(user_id: int) -> str | None:
    return await cache_get(f"daily:{user_id}")


async def set_daily_date(user_id: int, date_str: str):
    await cache_set(f"daily:{user_id}", date_str, TTL_DAILY)


async def get_weekly_date(user_id: int) -> str | None:
    return await cache_get(f"weekly:{user_id}")


async def set_weekly_date(user_id: int, date_str: str):
    await cache_set(f"weekly:{user_id}", date_str, TTL_WEEKLY)


async def invalidate_leaderboard_cache(metric: str | None = None):

    if not _cache:
        return
    if metric:
        await cache_delete(_lb_key(metric, 10))
    else:
        keys = await _scan_cache_keys("lb:*")
        if keys:
            await cache_delete(*keys)
