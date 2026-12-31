"""Copy the live game data into the new database without touching the old one.

Run once from the backend directory:

    python scripts/migrate_database.py

The source database stays intact. The script is idempotent: documents are
upserted by _id, so a rerun resumes or refreshes the copy instead of duplicating
it.
"""

import sys

sys.path.insert(0, ".")

from pymongo import ReplaceOne

BATCH_SIZE = 500

# Obsolete or ephemeral state. Users, characters, inventory, payments, bans,
# sequences and audit history are copied.
SKIP_COLLECTIONS = frozenset({"rarities", "active_spawns", "active_sessions", "deletion_queue"})


def _is_system_collection(name: str) -> bool:
    return name.startswith("system.")


async def _copy_indexes(source, target) -> int:
    created = 0
    cursor = await source.list_indexes()
    async for index in cursor:
        if index.get("name") == "_id_":
            continue
        keys = list(index["key"].items())
        options = {
            key: value
            for key, value in index.items()
            if key not in {"key", "v", "ns"}
        }
        await target.create_index(keys, **options)
        created += 1
    return created


async def _copy_documents(source, target) -> int:
    batch = []
    copied = 0
    async for document in source.find({}):
        batch.append(ReplaceOne({"_id": document["_id"]}, document, upsert=True))
        if len(batch) >= BATCH_SIZE:
            await target.bulk_write(batch, ordered=False)
            copied += len(batch)
            batch.clear()
    if batch:
        await target.bulk_write(batch, ordered=False)
        copied += len(batch)
    return copied


async def _strip_legacy_rarity(new_db) -> None:
    characters = new_db["anime_characterss"]
    await characters.update_many({}, {"$unset": {"rarity": "", "rarity_id": ""}})

    users = new_db["user_collectionsss"]
    await users.update_many(
        {"characters": {"$exists": True}},
        {"$unset": {"characters.$[].rarity": "", "characters.$[].rarity_id": ""}},
    )
    await users.update_many({"harem_mode": {"$exists": True}}, {"$unset": {"harem_mode": ""}})


async def main() -> None:
    from backend.database import seal_db
    from backend.database.connection import DB_NAME, LEGACY_DB_NAME

    await seal_db.ping()
    client = seal_db.client
    old_db = client[LEGACY_DB_NAME]
    new_db = client[DB_NAME]

    old_names = set(await old_db.list_collection_names())
    if not old_names:
        raise RuntimeError(f"Source database {LEGACY_DB_NAME!r} is empty or missing.")

    copied: list[tuple[str, int, int]] = []
    for name in sorted(old_names):
        if name in SKIP_COLLECTIONS or _is_system_collection(name):
            continue
        source = old_db[name]
        target = new_db[name]
        index_count = await _copy_indexes(source, target)
        document_count = await _copy_documents(source, target)
        copied.append((name, document_count, index_count))

    await _strip_legacy_rarity(new_db)

    for name, documents, indexes in copied:
        print(f"{name}: documents={documents} indexes={indexes}")

    # Post-conditions: the old database is untouched and the new one is complete.
    assert set(await old_db.list_collection_names()) >= old_names
    for name, _, _ in copied:
        source_count = await old_db[name].count_documents({})
        target_count = await new_db[name].count_documents({})
        assert target_count >= source_count, (name, source_count, target_count)

    characters = new_db["anime_characterss"]
    assert (
        await characters.count_documents(
            {"$or": [{"rarity": {"$exists": True}}, {"rarity_id": {"$exists": True}}]}
        )
        == 0
    )
    users = new_db["user_collectionsss"]
    assert await users.count_documents({"characters.rarity": {"$exists": True}}) == 0
    assert await users.count_documents({"characters.rarity_id": {"$exists": True}}) == 0
    print(f"OLD DB KEPT: {LEGACY_DB_NAME}")
    print(f"NEW DB READY: {DB_NAME}")
    print("POST-CONDITIONS OK")


if __name__ == "__main__":
    from backend.core.event_loop import run_with_uvloop

    run_with_uvloop(main())
