"""In-process cache store with the small Cache command subset the app uses.

Backed by cachetools.TLRUCache so growth stays capped and per-key expiry is
handled by the cache itself. Mongo remains the durable source of truth for
sessions, leaderboards and spawn state; this store only holds short-lived hot
copies. The app runs as a single process, so no cross-process coordination.
"""

from __future__ import annotations

import asyncio
import fnmatch
import math
import time
from collections.abc import AsyncGenerator
from typing import Any

from cachetools import TLRUCache

_MAX_KEYS = 200_000


def _entry_expiry(_key: str, entry: tuple[float, Any], _now: float) -> float:
    return entry[0]


class _Pipeline:
    def __init__(self, store: MemoryStore) -> None:
        self._store = store
        self._ops: list[tuple[str, tuple, dict]] = []

    def _queue(self, name: str, *args, **kwargs) -> _Pipeline:
        self._ops.append((name, args, kwargs))
        return self

    def set(self, *args, **kwargs):
        return self._queue("set", *args, **kwargs)

    def get(self, *args, **kwargs):
        return self._queue("get", *args, **kwargs)

    def getdel(self, *args, **kwargs):
        return self._queue("getdel", *args, **kwargs)

    def delete(self, *args, **kwargs):
        return self._queue("delete", *args, **kwargs)

    def mget(self, *args, **kwargs):
        return self._queue("mget", *args, **kwargs)

    def incr(self, *args, **kwargs):
        return self._queue("incr", *args, **kwargs)

    def incrby(self, *args, **kwargs):
        return self._queue("incrby", *args, **kwargs)

    def expire(self, *args, **kwargs):
        return self._queue("expire", *args, **kwargs)

    def ttl(self, *args, **kwargs):
        return self._queue("ttl", *args, **kwargs)

    def hset(self, *args, **kwargs):
        return self._queue("hset", *args, **kwargs)

    def hget(self, *args, **kwargs):
        return self._queue("hget", *args, **kwargs)

    def hgetall(self, *args, **kwargs):
        return self._queue("hgetall", *args, **kwargs)

    def hdel(self, *args, **kwargs):
        return self._queue("hdel", *args, **kwargs)

    def lpush(self, *args, **kwargs):
        return self._queue("lpush", *args, **kwargs)

    def ltrim(self, *args, **kwargs):
        return self._queue("ltrim", *args, **kwargs)

    def lrange(self, *args, **kwargs):
        return self._queue("lrange", *args, **kwargs)

    def zadd(self, *args, **kwargs):
        return self._queue("zadd", *args, **kwargs)

    def zcard(self, *args, **kwargs):
        return self._queue("zcard", *args, **kwargs)

    def zrevrank(self, *args, **kwargs):
        return self._queue("zrevrank", *args, **kwargs)

    def zrevrange(self, *args, **kwargs):
        return self._queue("zrevrange", *args, **kwargs)

    def zremrangebyrank(self, *args, **kwargs):
        return self._queue("zremrangebyrank", *args, **kwargs)

    def zremrangebyscore(self, *args, **kwargs):
        return self._queue("zremrangebyscore", *args, **kwargs)

    def rename(self, *args, **kwargs):
        return self._queue("rename", *args, **kwargs)

    async def execute(self) -> list[Any]:
        results = []
        for name, args, kwargs in self._ops:
            results.append(await getattr(self._store, name)(*args, **kwargs))
        self._ops.clear()
        return results

    async def __aenter__(self) -> _Pipeline:
        return self

    async def __aexit__(self, *exc) -> None:
        return None


class _PubSub:
    def __init__(self, broker: _Broker) -> None:
        self._broker = broker
        self._queue: asyncio.Queue[dict] = asyncio.Queue()
        self._channels: set[str] = set()

    async def subscribe(self, channel: str) -> None:
        self._channels.add(channel)
        self._broker.subscribe(channel, self._queue)

    async def unsubscribe(self, channel: str) -> None:
        self._channels.discard(channel)
        self._broker.unsubscribe(channel, self._queue)

    async def aclose(self) -> None:
        for channel in list(self._channels):
            self._broker.unsubscribe(channel, self._queue)
        self._channels.clear()

    async def listen(self) -> AsyncGenerator[dict]:
        while True:
            yield await self._queue.get()


class _Broker:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, channel: str, queue: asyncio.Queue) -> None:
        self._subscribers.setdefault(channel, set()).add(queue)

    def unsubscribe(self, channel: str, queue: asyncio.Queue) -> None:
        queues = self._subscribers.get(channel)
        if queues:
            queues.discard(queue)
            if not queues:
                self._subscribers.pop(channel, None)

    async def publish(self, channel: str, payload: Any) -> int:
        queues = list(self._subscribers.get(channel, ()))
        for queue in queues:
            queue.put_nowait({"type": "message", "channel": channel, "data": payload})
        return len(queues)


class MemoryStore:
    """Async, dict-like cache exposing the Cache subset used across the app."""

    def __init__(self, max_keys: int = _MAX_KEYS) -> None:
        self._data: TLRUCache[str, tuple[float, Any]] = TLRUCache(
            maxsize=max_keys, ttu=_entry_expiry
        )
        self._broker = _Broker()

    def _live(self, key: str) -> tuple[float, Any] | None:
        return self._data.get(key)

    def _value(self, key: str, default: Any = None) -> Any:
        entry = self._live(key)
        return default if entry is None else entry[1]

    def _store(self, key: str, value: Any, expires_at: float) -> None:
        self._data[key] = (expires_at, value)

    @staticmethod
    def _list(value: Any) -> list[str]:
        return value if isinstance(value, list) else []

    @staticmethod
    def _hash(value: Any) -> dict[str, str]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _zset(value: Any) -> dict[str, float]:
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _slice_index(index: int, length: int) -> int:
        if index < 0:
            return max(0, length + index)
        return min(index, length)

    @classmethod
    def _range_bounds(cls, start: int, end: int, length: int) -> tuple[int, int]:
        begin = cls._slice_index(start, length)
        stop = cls._slice_index(end + 1 if end >= 0 else length + end + 1, length)
        return begin, max(begin, stop)

    async def set(
        self, key: str, value: Any, ex: int | float | None = None, nx: bool = False
    ) -> bool | None:
        if nx and self._live(key) is not None:
            return None
        expires_at = time.monotonic() + ex if ex else math.inf
        self._store(key, str(value), expires_at)
        return True

    async def get(self, key: str) -> str | None:
        value = self._value(key)
        return value if isinstance(value, str) else None

    async def getdel(self, key: str) -> str | None:
        value = await self.get(key)
        self._data.pop(key, None)
        return value

    async def delete(self, *keys: str) -> int:
        removed = 0
        for key in keys:
            if self._data.pop(key, None) is not None:
                removed += 1
        return removed

    async def mget(self, *keys: str) -> list[str | None]:
        return [await self.get(key) for key in keys]

    async def _incr(self, key: str, amount: int) -> int:
        entry = self._live(key)
        current = 0
        if entry is not None and isinstance(entry[1], str):
            try:
                current = int(entry[1])
            except ValueError:
                current = 0
        new = current + amount
        self._store(key, str(new), entry[0] if entry else math.inf)
        return new

    async def incr(self, key: str) -> int:
        return await self._incr(key, 1)

    async def incrby(self, key: str, amount: int) -> int:
        return await self._incr(key, int(amount))

    async def expire(self, key: str, seconds: int | float) -> bool:
        entry = self._live(key)
        if entry is None:
            return False
        self._store(key, entry[1], time.monotonic() + seconds)
        return True

    async def ttl(self, key: str) -> int:
        entry = self._live(key)
        if entry is None:
            return -2
        expires_at, _ = entry
        if expires_at == math.inf:
            return -1
        return max(0, math.ceil(expires_at - time.monotonic()))

    async def scan_iter(self, match: str | None = None, count: int = 100) -> AsyncGenerator[str]:
        self._data.expire()
        for key in list(self._data.keys()):
            if match is None or fnmatch.fnmatchcase(key, match):
                yield key

    async def hset(
        self, key: str, field: str | None = None, value: Any = None, mapping: dict | None = None
    ) -> int:
        entry = self._live(key)
        stored = dict(self._hash(entry[1] if entry else None))
        pairs = dict(mapping or {})
        if field is not None:
            pairs[field] = value
        added = 0
        for name, item in pairs.items():
            if name not in stored:
                added += 1
            stored[name] = str(item)
        self._store(key, stored, entry[0] if entry else math.inf)
        return added

    async def hget(self, key: str, field: str) -> str | None:
        return self._hash(self._value(key)).get(field)

    async def hgetall(self, key: str) -> dict[str, str]:
        return dict(self._hash(self._value(key)))

    async def hdel(self, key: str, *fields: str) -> int:
        entry = self._live(key)
        if entry is None:
            return 0
        stored = self._hash(entry[1])
        removed = 0
        for field in fields:
            if stored.pop(field, None) is not None:
                removed += 1
        self._store(key, stored, entry[0])
        return removed

    async def lpush(self, key: str, *values: Any) -> int:
        entry = self._live(key)
        stored = self._list(entry[1] if entry else None)
        for value in values:
            stored.insert(0, str(value))
        self._store(key, stored, entry[0] if entry else math.inf)
        return len(stored)

    async def lrange(self, key: str, start: int, end: int) -> list[str]:
        stored = self._list(self._value(key))
        if not stored:
            return []
        begin, stop = self._range_bounds(start, end, len(stored))
        return stored[begin:stop]

    async def ltrim(self, key: str, start: int, end: int) -> bool:
        entry = self._live(key)
        if entry is None:
            return True
        trimmed = await self.lrange(key, start, end)
        self._store(key, trimmed, entry[0])
        return True

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        entry = self._live(key)
        stored = dict(self._zset(entry[1] if entry else None))
        added = 0
        for member, score in mapping.items():
            if str(member) not in stored:
                added += 1
            stored[str(member)] = float(score)
        self._store(key, stored, entry[0] if entry else math.inf)
        return added

    @staticmethod
    def _ranked(zset: dict[str, float]) -> list[tuple[str, float]]:
        return sorted(zset.items(), key=lambda item: (-item[1], item[0]))

    async def zrevrank(self, key: str, member: str) -> int | None:
        member = str(member)
        for index, (name, _) in enumerate(self._ranked(self._zset(self._value(key)))):
            if name == member:
                return index
        return None

    async def zcard(self, key: str) -> int:
        return len(self._zset(self._value(key)))

    async def zrevrange(
        self, key: str, start: int, end: int, withscores: bool = False
    ) -> list[tuple[str, float]] | list[str]:
        ranked = self._ranked(self._zset(self._value(key)))
        begin, stop = self._range_bounds(start, end, len(ranked))
        selected = ranked[begin:stop]
        if withscores:
            return selected
        return [name for name, _ in selected]

    async def zremrangebyrank(self, key: str, start: int, end: int) -> int:
        entry = self._live(key)
        if entry is None:
            return 0
        stored = self._zset(entry[1])
        ranked = self._ranked(stored)
        begin, stop = self._range_bounds(start, end, len(ranked))
        removing = {name for name, _ in ranked[begin:stop]}
        for name in removing:
            stored.pop(name, None)
        self._store(key, stored, entry[0])
        return len(removing)

    async def zremrangebyscore(self, key: str, minimum: Any, maximum: Any) -> int:
        entry = self._live(key)
        if entry is None:
            return 0
        stored = self._zset(entry[1])
        low = float("-inf") if str(minimum).lower() in {"-inf", "-infinity"} else float(minimum)
        high = (
            float("inf") if str(maximum).lower() in {"inf", "+inf", "infinity"} else float(maximum)
        )
        removing = {name for name, score in stored.items() if low <= score <= high}
        for name in removing:
            stored.pop(name, None)
        self._store(key, stored, entry[0])
        return len(removing)

    async def rename(self, src: str, dst: str) -> bool:
        entry = self._live(src)
        if entry is None:
            raise KeyError(src)
        self._store(dst, entry[1], entry[0])
        self._data.pop(src, None)
        return True

    async def publish(self, channel: str, payload: Any) -> int:
        return await self._broker.publish(channel, payload)

    def pubsub(self) -> _PubSub:
        return _PubSub(self._broker)

    async def ping(self) -> bool:
        return True

    async def info(self, section: str = "memory") -> dict[str, int]:
        self._data.expire()
        used = sum(len(str(entry[1])) for _, entry in self._data.items())
        return {"used_memory": used}

    def pipeline(self, transaction: bool = True) -> _Pipeline:
        return _Pipeline(self)

    async def aclose(self) -> None:
        self._data.clear()
        self._broker = _Broker()


memory = MemoryStore()
