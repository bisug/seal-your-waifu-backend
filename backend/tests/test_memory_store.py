import asyncio

import pytest

from core.memory import MemoryStore


@pytest.mark.asyncio
async def test_set_get_delete_and_ttl():
    store = MemoryStore()
    assert await store.set("a", "1", ex=60) is True
    assert await store.get("a") == "1"
    assert await store.ttl("a") > 0
    assert await store.set("a", "2", nx=True) is None
    assert await store.get("a") == "1"
    assert await store.delete("a") == 1
    assert await store.get("a") is None
    assert await store.ttl("a") == -2


@pytest.mark.asyncio
async def test_expiry_removes_entry_on_read():
    store = MemoryStore()
    await store.set("a", "1", ex=0.01)
    await asyncio.sleep(0.02)
    assert await store.get("a") is None
    assert await store.delete("a") == 0


@pytest.mark.asyncio
async def test_scan_skips_expired_keys_and_persistent_keys_have_no_ttl():
    store = MemoryStore()
    await store.set("temp:1", "x", ex=0.01)
    await store.set("keep:1", "y")
    assert await store.ttl("keep:1") == -1
    await asyncio.sleep(0.02)
    assert [key async for key in store.scan_iter(match="temp:*")] == []
    assert [key async for key in store.scan_iter(match="keep:*")] == ["keep:1"]


@pytest.mark.asyncio
async def test_counters_and_expire():
    store = MemoryStore()
    assert await store.incr("n") == 1
    assert await store.incrby("n", 5) == 6
    assert await store.expire("n", 10) is True
    assert await store.ttl("n") > 0
    assert await store.mget("n", "missing") == ["6", None]
    assert await store.getdel("n") == "6"
    assert await store.get("n") is None


@pytest.mark.asyncio
async def test_hash_operations():
    store = MemoryStore()
    assert await store.hset("h", mapping={"a": "1", "b": "2"}) == 2
    assert await store.hset("h", "a", "9") == 0
    assert await store.hget("h", "a") == "9"
    assert await store.hgetall("h") == {"a": "9", "b": "2"}
    assert await store.hdel("h", "a", "missing") == 1
    assert await store.hgetall("h") == {"b": "2"}


@pytest.mark.asyncio
async def test_list_operations():
    store = MemoryStore()
    assert await store.lpush("l", "a", "b") == 2
    await store.lpush("l", "c")
    assert await store.lrange("l", 0, -1) == ["c", "b", "a"]
    await store.ltrim("l", 0, 1)
    assert await store.lrange("l", 0, -1) == ["c", "b"]


@pytest.mark.asyncio
async def test_sorted_set_operations():
    store = MemoryStore()
    assert await store.zadd("z", {"a": 1, "b": 3, "c": 2}) == 3
    assert await store.zcard("z") == 3
    assert await store.zrevrank("z", "b") == 0
    assert await store.zrevrange("z", 0, -1, withscores=True) == [
        ("b", 3.0),
        ("c", 2.0),
        ("a", 1.0),
    ]
    assert await store.zrevrange("z", 0, 0) == ["b"]
    assert await store.zremrangebyrank("z", 0, -2) == 2
    assert await store.zcard("z") == 1
    assert await store.zremrangebyscore("z", "-inf", 5) == 1
    assert await store.zcard("z") == 0


@pytest.mark.asyncio
async def test_rename_and_scan():
    store = MemoryStore()
    await store.set("user:1", "a")
    await store.set("user:2", "b")
    await store.set("other:1", "c")
    assert await store.rename("user:1", "user:3") is True
    keys = [key async for key in store.scan_iter(match="user:*")]
    assert sorted(keys) == ["user:2", "user:3"]


@pytest.mark.asyncio
async def test_pipeline_queues_and_executes_in_order():
    store = MemoryStore()
    async with store.pipeline(transaction=False) as pipe:
        pipe.set("k", "0")
        pipe.incr("k")
        pipe.get("k")
        results = await pipe.execute()
    assert results == [True, 1, "1"]
    assert await store.get("k") == "1"


@pytest.mark.asyncio
async def test_pubsub_broadcasts_to_subscriber():
    store = MemoryStore()
    sub = store.pubsub()
    await sub.subscribe("leaderboard_updates")
    assert await store.publish("leaderboard_updates", "payload") == 1
    listener = sub.listen()
    assert (await anext(listener))["data"] == "payload"
    await sub.aclose()
    await listener.aclose()
