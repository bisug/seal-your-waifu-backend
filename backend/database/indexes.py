from __future__ import annotations

import inspect
import logging
import re
from typing import TYPE_CHECKING

from pymongo.errors import OperationFailure

if TYPE_CHECKING:
    from database.connection import Database

LOGGER = logging.getLogger(__name__)


async def _safe_index_information(col) -> dict:
    if not hasattr(col, "index_information"):
        return {}
    getter = col.index_information
    if not callable(getter):
        return {}
    try:
        res = getter()
        if inspect.isawaitable(res):
            return await res
        if isinstance(res, dict):
            return res
        return {}
    except Exception:
        return {}


async def _safe_drop_index(col, index_name: str) -> bool:
    if not hasattr(col, "drop_index"):
        return False
    dropper = col.drop_index
    if not callable(dropper):
        return False
    try:
        res = dropper(index_name)
        if inspect.isawaitable(res):
            await res
        return True
    except OperationFailure as exc:
        if exc.code != 27:  # 27 = IndexNotFound
            LOGGER.warning(
                "Could not drop index %s on %s: %s",
                index_name,
                getattr(col, "name", str(col)),
                exc,
            )
        return False
    except Exception as exc:
        LOGGER.warning(
            "Unexpected error dropping index %s on %s: %s",
            index_name,
            getattr(col, "name", str(col)),
            exc,
        )
        return False


async def _safe_delete_many(col, filter_doc: dict) -> int:
    if not hasattr(col, "delete_many") or not callable(col.delete_many):
        return 0
    try:
        res = col.delete_many(filter_doc)
        if inspect.isawaitable(res):
            res = await res
        return getattr(res, "deleted_count", 0)
    except Exception as exc:
        LOGGER.warning("Error executing delete_many on %s: %s", getattr(col, "name", str(col)), exc)
        return 0


async def _safe_update_one(col, filter_doc: dict, update_doc: dict) -> bool:
    if not hasattr(col, "update_one") or not callable(col.update_one):
        return False
    try:
        res = col.update_one(filter_doc, update_doc)
        if inspect.isawaitable(res):
            await res
        return True
    except Exception as exc:
        LOGGER.warning("Error executing update_one on %s: %s", getattr(col, "name", str(col)), exc)
        return False


async def _safe_aggregate(col, pipeline: list[dict]):
    if not hasattr(col, "aggregate") or not callable(col.aggregate):
        return None
    try:
        res = col.aggregate(pipeline)
        if inspect.isawaitable(res):
            return await res
        return res
    except Exception as exc:
        LOGGER.warning("Error executing aggregate on %s: %s", getattr(col, "name", str(col)), exc)
        return None


async def _deduplicate_spawns(col) -> int:
    try:
        # Purge invalid character spawn documents with null or missing chat_id,
        # but preserve valid pokemon spawns (keyed by _id: pokespawn:*)
        removed = await _safe_delete_many(
            col,
            {
                "_id": {"$not": {"$regex": "^pokespawn:"}},
                "kind": {"$ne": "pokemon"},
                "$or": [{"chat_id": None}, {"chat_id": {"$exists": False}}],
            },
        )
        # Also ensure any pokemon spawns don't retain explicit chat_id: null
        await _safe_update_one(
            col,
            {"_id": {"$regex": "^pokespawn:"}, "chat_id": None},
            {"$unset": {"chat_id": ""}},
        )

        cursor = await _safe_aggregate(
            col,
            [
                {
                    "$match": {
                        "_id": {"$not": {"$regex": "^pokespawn:"}},
                        "chat_id": {"$ne": None},
                    }
                },
                {"$group": {"_id": "$chat_id", "ids": {"$push": "$_id"}, "count": {"$sum": 1}}},
                {"$match": {"count": {"$gt": 1}}},
            ],
        )
        if cursor is not None:
            async for doc in cursor:
                ids = doc.get("ids", [])
                if len(ids) > 1:
                    to_delete = ids[:-1]
                    del_count = await _safe_delete_many(col, {"_id": {"$in": to_delete}})
                    removed += del_count or len(to_delete)
        return removed
    except Exception as exc:
        LOGGER.warning("Error during spawns deduplication: %s", exc)
        return 0


async def _deduplicate_group_user_totals(col) -> int:
    try:
        # First, purge any invalid documents with null or missing group_id or user_id
        removed = await _safe_delete_many(
            col,
            {
                "$or": [
                    {"group_id": None},
                    {"user_id": None},
                    {"group_id": {"$exists": False}},
                    {"user_id": {"$exists": False}},
                ]
            },
        )

        cursor = await _safe_aggregate(
            col,
            [
                {
                    "$group": {
                        "_id": {"group_id": "$group_id", "user_id": "$user_id"},
                        "ids": {"$push": "$_id"},
                        "total_count": {"$sum": "$count"},
                        "count": {"$sum": 1},
                    }
                },
                {"$match": {"count": {"$gt": 1}}},
            ],
        )
        if cursor is not None:
            async for doc in cursor:
                ids = doc.get("ids", [])
                if len(ids) > 1:
                    keep_id = ids[0]
                    to_delete = ids[1:]
                    total = doc.get("total_count", 0)
                    await _safe_update_one(col, {"_id": keep_id}, {"$set": {"count": total}})
                    del_count = await _safe_delete_many(col, {"_id": {"$in": to_delete}})
                    removed += del_count or len(to_delete)
        return removed
    except Exception as exc:
        LOGGER.warning("Error during group_user_totals deduplication: %s", exc)
        return 0


async def _upgrade_index_to_unique(
    col, index_name: str, deduplicate_fn=None, require_sparse: bool = False
) -> None:
    existing_indexes = await _safe_index_information(col)
    existing = existing_indexes.get(index_name)
    if existing:
        is_unique = existing.get("unique", False)
        is_sparse = existing.get("sparse", False)
        needs_upgrade = (not is_unique) or (require_sparse and not is_sparse)
        if needs_upgrade:
            col_name = getattr(col, "name", str(col))
            LOGGER.info(
                "Upgrading index %s on %s (unique=%s, sparse=%s)",
                index_name,
                col_name,
                is_unique,
                is_sparse,
            )
            if deduplicate_fn:
                dups = await deduplicate_fn(col)
                if dups:
                    LOGGER.info(
                        "Deduplicated %d duplicate records in %s prior to unique index build",
                        dups,
                        col_name,
                    )
            await _safe_drop_index(col, index_name)


async def ensure_indexes(seal_db: Database) -> None:

    try:
        await seal_db.star_orders.drop_index("expires_at_dt_1")
    except OperationFailure as exc:
        if exc.code != 27:
            LOGGER.warning("Could not remove pass-order TTL index: %s", exc)

    # Clean up null/invalid records and duplicates prior to unique index builds
    await _deduplicate_spawns(seal_db.spawns)
    await _deduplicate_group_user_totals(seal_db.group_user_totals)

    # Upgrade pre-existing non-unique or non-sparse indexes (resolves MongoDB IndexKeySpecsConflict code 86)
    await _upgrade_index_to_unique(seal_db.spawns, "chat_id_1", require_sparse=True)
    await _upgrade_index_to_unique(seal_db.group_user_totals, "group_id_1_user_id_1")

    indexes = [
        (seal_db.users, lambda c: c.create_index("id", unique=True, sparse=True)),
        (seal_db.anime_characters, lambda c: c.create_index("id", unique=True, sparse=True)),
        (seal_db.anime_characters, lambda c: c.create_index("name")),
        (seal_db.anime_characters, lambda c: c.create_index("mal_id", unique=True, sparse=True)),
        (seal_db.anime_characters, lambda c: c.create_index([("source", 1), ("retired", 1)])),
        (seal_db.spawns, lambda c: c.create_index("chat_id", unique=True, sparse=True)),
        (
            seal_db.spawns,
            lambda c: c.create_index([("chat_id", 1), ("message_id", 1)], sparse=True),
        ),
        (seal_db.message_counts, lambda c: c.create_index("chat_id")),
        (seal_db.deletion_queue, lambda c: c.create_index("delete_at")),
        (
            seal_db.group_user_totals,
            lambda c: c.create_index([("group_id", 1), ("user_id", 1)], unique=True),
        ),
        (seal_db.group_user_totals, lambda c: c.create_index([("group_id", 1), ("count", -1)])),
        (seal_db.groups, lambda c: c.create_index("group_id", unique=True)),
        (seal_db.sudo_users, lambda c: c.create_index("user_id", unique=True)),
        (seal_db.quiz_questions, lambda c: c.create_index("question", unique=True)),
        (seal_db.users, lambda c: c.create_index("characters.id")),
        (seal_db.users, lambda c: c.create_index([("id", 1), ("characters.id", 1)])),
        (seal_db.anime_characters, lambda c: c.create_index("numeric_id", sparse=True)),
        (
            seal_db.anime_characters,
            lambda c: c.create_index([("added_by_id", 1), ("uploaded_at", -1)], sparse=True),
        ),
        (seal_db.users, lambda c: c.create_index("char_count", sparse=True)),
        (seal_db.users, lambda c: c.create_index("xp", sparse=True)),
        (seal_db.users, lambda c: c.create_index("balance", sparse=True)),
        (seal_db.users, lambda c: c.create_index("guess_count", sparse=True)),
        (
            seal_db.users,
            lambda c: c.create_index([("id", 1), ("characters.name", 1)]),
        ),
        (seal_db.users, lambda c: c.create_index([("id", 1), ("characters.anime", 1)])),
        (seal_db.sessions, lambda c: c.create_index("expires_at_dt", expireAfterSeconds=0)),
        (seal_db.sessions, lambda c: c.create_index([("id", 1), ("type", 1), ("status", 1)])),
        (
            seal_db.sessions,
            lambda c: c.create_index([("type", 1), ("sender_id", 1), ("status", 1)]),
        ),
        (seal_db.daily_shop, lambda c: c.create_index("date", unique=True)),
        (seal_db.star_orders, lambda c: c.create_index("order_id", unique=True)),
        (seal_db.star_orders, lambda c: c.create_index("payload", unique=True)),
        (
            seal_db.star_orders,
            lambda c: c.create_index("telegram_payment_charge_id", unique=True, sparse=True),
        ),
        (
            seal_db.star_orders,
            lambda c: c.create_index([("user_id", 1), ("status", 1), ("created_at", -1)]),
        ),
        (seal_db.star_orders, lambda c: c.create_index([("status", 1), ("created_at", 1)])),
        (seal_db.star_orders, lambda c: c.create_index([("status", 1), ("paid_at", 1)])),
        (seal_db.global_user_bans, lambda c: c.create_index("user_id", unique=True)),
        (seal_db.global_user_bans, lambda c: c.create_index("expires_at_dt", expireAfterSeconds=0)),
        (seal_db.global_group_bans, lambda c: c.create_index("chat_id", unique=True)),
        (
            seal_db.global_group_bans,
            lambda c: c.create_index("expires_at_dt", expireAfterSeconds=0),
        ),
        (seal_db.pokemon_catalog, lambda c: c.create_index("dex", unique=True)),
        (seal_db.pokemon_catalog, lambda c: c.create_index([("enabled", 1), ("sort_order", 1)])),
        (seal_db.pokemon_catalog, lambda c: c.create_index([("enabled", 1), ("name", 1)])),
        (seal_db.pokemon_catalog, lambda c: c.create_index("types")),
        (seal_db.audit_log, lambda c: c.create_index("ts")),
        (seal_db.audit_log, lambda c: c.create_index([("actor_id", 1), ("ts", -1)])),
        (seal_db.audit_log, lambda c: c.create_index([("action", 1), ("ts", -1)])),
    ]
    failed = 0
    for col, idx_fn in indexes:
        try:
            await idx_fn(col)
        except OperationFailure as exc:
            if exc.code == 86:
                # IndexKeySpecsConflict: an existing index exists with differing options.
                matches = re.findall(r'name:\s*"([^"]+)"', str(exc))
                conflicting_name = matches[-1] if matches else None
                if not conflicting_name:
                    info = await _safe_index_information(col)
                    conflicting_name = next((k for k in info if k != "_id_"), None)

                if conflicting_name:
                    col_name = getattr(col, "name", str(col))
                    LOGGER.info(
                        "Attempting recovery on %s by dropping conflicting index %s and retrying",
                        col_name,
                        conflicting_name,
                    )
                    if col_name == "active_spawns":
                        await _deduplicate_spawns(col)
                    elif col_name == "group_user_totals":
                        await _deduplicate_group_user_totals(col)
                    await _safe_drop_index(col, conflicting_name)
                    try:
                        await idx_fn(col)
                        LOGGER.info(
                            "Recreated index on %s after dropping %s",
                            col_name,
                            conflicting_name,
                        )
                        continue
                    except Exception as retry_exc:
                        failed += 1
                        LOGGER.warning(
                            "Index recreation failed on %s: %s",
                            col_name,
                            retry_exc,
                        )
                        continue

            elif exc.code == 11000:
                # DuplicateKey: duplicate documents prevent unique index creation.
                col_name = getattr(col, "name", str(col))
                LOGGER.info("Resolving DuplicateKey on %s via deduplication and retrying", col_name)
                if col_name == "active_spawns":
                    await _deduplicate_spawns(col)
                elif col_name == "group_user_totals":
                    await _deduplicate_group_user_totals(col)
                try:
                    await idx_fn(col)
                    LOGGER.info("Recreated index on %s after deduplication", col_name)
                    continue
                except Exception as retry_exc:
                    failed += 1
                    LOGGER.warning(
                        "Index creation failed on %s after deduplication: %s", col_name, retry_exc
                    )
                    continue

            failed += 1
            LOGGER.warning("Index skipped on %s: %s", getattr(col, "name", str(col)), exc)
        except Exception as e:
            failed += 1
            LOGGER.warning("Index skipped on %s: %s", getattr(col, "name", str(col)), e)
    if failed:
        LOGGER.warning(f"DB index setup: {failed} index(es) skipped (see above).")
    else:
        LOGGER.info("Database indexes ensured.")
