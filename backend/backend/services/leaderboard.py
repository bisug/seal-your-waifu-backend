import asyncio
import json
import time

from backend.core.constants import METRICS
from backend.core.logging import get_logger
from backend.database import r as _cache
from config import config

LOGGER = get_logger(__name__)


def _zset_key(metric: str) -> str:

    name = "xp" if metric == "level" else metric
    return f"user_{name}_leaderboard"


_ALL_LB_METRICS = ("level", "harem", "shards", "guesses")
_lb_dirty_metrics: set[str] = set()


def mark_leaderboard_dirty(metrics=None):

    if metrics is None:
        _lb_dirty_metrics.update(_ALL_LB_METRICS)
    else:
        _lb_dirty_metrics.update(metrics)


def consume_leaderboard_dirty(metric: str) -> bool:

    if metric in _lb_dirty_metrics:
        _lb_dirty_metrics.discard(metric)
        return True
    return False


async def update_user_rank(user_id: int, score: int, metric: str = "level"):

    if not _cache:
        return
    key = _zset_key(metric)
    try:
        # Pipeline the write with the cap trim so the hot rank-update path
        # costs a single round-trip instead of two.
        pipe = _cache.pipeline(transaction=False)
        pipe.zadd(key, {str(user_id): score})
        pipe.zremrangebyrank(key, 0, -1001)
        await pipe.execute()
    except Exception as e:
        LOGGER.warning(f"Cache ZSET update error [{metric}]: {e}")


async def get_user_rank(user_id: int, metric: str = "level") -> int | None:

    if not _cache:
        return None
    key = _zset_key(metric)
    try:
        rank = await _cache.zrevrank(key, str(user_id))
        return (rank + 1) if rank is not None else None
    except Exception:
        return None


async def get_total_ranked_users(metric: str = "level") -> int:

    if not _cache:
        return 0
    key = _zset_key(metric)
    try:
        return await _cache.zcard(key)
    except Exception:
        return 0


_rebuild_lock = asyncio.Lock()


async def rebuild_leaderboard(user_collection, metric: str = "level"):

    async with _rebuild_lock:
        if not _cache:
            return
        key = _zset_key(metric)
        temp_key = f"temp:{key}"

        field = METRICS.get(metric, METRICS["level"])["field"]
        try:
            LOGGER.info(f"Rebuilding {metric} ZSET from MongoDB.")

            await _cache.delete(temp_key)

            cursor = (
                user_collection.find({field: {"$gt": 0}}, {"id": 1, field: 1})
                .sort(field, -1)
                .limit(1000)
            )
            batch = {}
            count = 0
            async for user in cursor:
                uid = str(user.get("id"))
                score = user.get(field, 0)
                if uid and score:
                    batch[uid] = score
                    count += 1
                if len(batch) >= 100:
                    await _cache.zadd(temp_key, batch)
                    batch = {}
            if batch:
                await _cache.zadd(temp_key, batch)

            if count > 0:
                await _cache.rename(temp_key, key)
            else:
                await _cache.delete(key)
                await _cache.delete(temp_key)

            LOGGER.info(f"{metric} ZSET rebuild complete. Synchronized {count} top users.")
            await publish_leaderboard_update()
        except Exception as e:
            LOGGER.error(f"Failed to rebuild {metric} ZSET: {e}")

            try:
                await _cache.delete(temp_key)
            except Exception:
                pass


_lb_publish_throttle = 0.0


async def publish_leaderboard_update():

    global _lb_publish_throttle
    if not _cache:
        return
    now = time.monotonic()
    if now - _lb_publish_throttle < 15:
        return
    _lb_publish_throttle = now
    try:
        payload = json.dumps({"type": "leaderboard_update", "ts": int(time.time())})
        await asyncio.wait_for(
            _cache.publish("leaderboard_updates", payload),
            timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS,
        )
    except Exception:
        pass


async def sync_user_to_cache(user_id: int, user_doc: dict | None = None):

    if not _cache:
        return
    if not user_doc:
        from backend.core.utils import get_user_id_query
        from backend.database import user_collection

        user_doc = await user_collection.find_one(
            get_user_id_query(user_id),
            {"xp": 1, "char_count": 1, "balance": 1, "guess_count": 1},
        )
    if not user_doc:
        return
    uid_str = str(user_id)
    try:
        pipe = _cache.pipeline()
        pipe.zadd(_zset_key("level"), {uid_str: user_doc.get("xp", 0)})
        pipe.zadd(_zset_key("harem"), {uid_str: user_doc.get("char_count", 0)})
        pipe.zadd(_zset_key("shards"), {uid_str: user_doc.get("balance", 0)})
        pipe.zadd(_zset_key("guesses"), {uid_str: user_doc.get("guess_count", 0)})
        pipe.delete(f"user:{uid_str}", f"balance:{uid_str}")
        await pipe.execute()
        await publish_leaderboard_update()
    except Exception as e:
        LOGGER.warning(f"Failed to sync user {user_id} to Cache: {e}")

        mark_leaderboard_dirty()
