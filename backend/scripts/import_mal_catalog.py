"""Add MyAnimeList characters to the game catalog.

mal_catalog stores MyAnimeList characters per anime. This script copies the
unique characters into anime_characterss with fresh numeric IDs, marks the old
catalog entries retired, and leaves owned harem entries untouched.

Run from any directory:

    python backend/scripts/import_mal_catalog.py
"""

import sys
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pymongo import ReturnDocument, UpdateOne

BATCH_SIZE = 500


async def _max_existing_id(collection) -> int:
    max_id = 0
    async for doc in collection.find({"numeric_id": {"$exists": True}}, {"numeric_id": 1}):
        try:
            max_id = max(max_id, int(doc["numeric_id"]))
        except (TypeError, ValueError):
            continue
    return max_id


async def _allocate_ids(sequence_collection, collection, count: int) -> list[int]:
    if count <= 0:
        return []
    max_id = await _max_existing_id(collection)
    await sequence_collection.update_one(
        {"_id": "character_id"},
        {"$max": {"sequence_value": max_id}},
        upsert=True,
    )
    updated = await sequence_collection.find_one_and_update(
        {"_id": "character_id"},
        {"$inc": {"sequence_value": count}},
        return_document=ReturnDocument.AFTER,
    )
    end = int(updated["sequence_value"])
    return list(range(end - count + 1, end + 1))


def _collect_mal_characters(catalog_docs: list[dict]) -> dict[str, dict]:
    characters: dict[str, dict] = {}
    for anime in catalog_docs:
        anime_title = str(anime.get("mal_title") or anime.get("title") or "").strip()
        anime_id = anime.get("mal_anime_id")
        for character in anime.get("characters") or []:
            if not isinstance(character, dict):
                continue
            mal_id = str(character.get("mal_id") or "").strip()
            name = str(character.get("name") or "").strip()
            image = str(character.get("image") or "").strip()
            if not mal_id or not name or not image:
                continue
            entry = characters.setdefault(
                mal_id,
                {
                    "mal_id": mal_id,
                    "name": name,
                    "image": image,
                    "anime_titles": set(),
                },
            )
            if anime_title:
                entry["anime_titles"].add(anime_title)
            if entry.get("mal_anime_id") is None and anime_id is not None:
                entry["mal_anime_id"] = int(anime_id)
    return characters


async def import_mal_catalog(*, dry_run: bool = False) -> dict:
    from backend.database import collection, seal_db, sequence_collection
    from backend.services.waifu import MAL_SOURCE, active_character_filter

    db = seal_db.db
    mal_catalog = db["mal_catalog"]

    catalog_docs = []
    cursor = mal_catalog.find({"characters": {"$exists": True, "$ne": []}}).sort("mal_anime_id", 1)
    async for document in cursor:
        catalog_docs.append(document)

    mal_characters = _collect_mal_characters(catalog_docs)
    existing_mal_ids = {
        str(document["mal_id"])
        async for document in collection.find(
            {"mal_id": {"$exists": True}}, {"mal_id": 1}
        )
    }
    new_entries = [
        (mal_id, entry)
        for mal_id, entry in mal_characters.items()
        if mal_id not in existing_mal_ids
    ]

    legacy_before = await collection.count_documents({"source": {"$ne": MAL_SOURCE}})
    report = {
        "mal_catalog_anime": len(catalog_docs),
        "unique_mal_characters": len(mal_characters),
        "already_imported": len(existing_mal_ids),
        "new_characters": len(new_entries),
        "legacy_before": legacy_before,
        "legacy_after": legacy_before,
        "inserted": 0,
        "dry_run": dry_run,
    }
    if dry_run:
        return report

    await collection.create_index("mal_id", unique=True, sparse=True)
    await collection.create_index([("source", 1), ("retired", 1)])

    ids = await _allocate_ids(sequence_collection, collection, len(new_entries))
    now = datetime.now(UTC)
    operations = []
    for (mal_id, entry), numeric_id in zip(new_entries, ids, strict=True):
        anime_titles = sorted(entry["anime_titles"])
        document = {
            "id": str(numeric_id).zfill(4),
            "numeric_id": numeric_id,
            "name": entry["name"],
            "anime": anime_titles[0] if anime_titles else "Unknown",
            "anime_titles": anime_titles,
            "img_url": entry["image"],
            "mal_id": mal_id,
            "mal_anime_id": entry.get("mal_anime_id"),
            "source": MAL_SOURCE,
            "imported_at": now,
        }
        operations.append(
            UpdateOne({"mal_id": mal_id}, {"$setOnInsert": document}, upsert=True)
        )

    inserted = 0
    for start in range(0, len(operations), BATCH_SIZE):
        result = await collection.bulk_write(
            operations[start : start + BATCH_SIZE], ordered=False
        )
        inserted += int(result.upserted_count)

    await collection.update_many(
        {"source": {"$ne": MAL_SOURCE}}, {"$set": {"retired": True}}
    )

    report["inserted"] = inserted
    report["legacy_after"] = await collection.count_documents({"source": {"$ne": MAL_SOURCE}})
    report["active_characters"] = await collection.count_documents(active_character_filter())
    assert report["legacy_after"] == legacy_before, "Legacy catalog entries must not be deleted."
    assert report["active_characters"] >= len(mal_characters)
    return report


async def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    report = await import_mal_catalog(dry_run=args.dry_run)
    for key, value in report.items():
        print(f"{key}: {value}")
    print("IMPORT OK")


if __name__ == "__main__":
    from backend.core.event_loop import run_with_uvloop

    run_with_uvloop(main())
