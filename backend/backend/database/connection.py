from __future__ import annotations

import inspect
import logging
from typing import NamedTuple

from pymongo import AsyncMongoClient

from backend.core.memory import memory as r
from config import config

LOGGER = logging.getLogger(__name__)

__all__ = ["COLLECTIONS", "DB_NAME", "LEGACY_DB_NAME", "Database", "r", "seal_db"]

DB_NAME = "sealyourwaifu"
LEGACY_DB_NAME = "Character_catchers"


class CollectionSpec(NamedTuple):
    """One COLLECTIONS entry: the real Mongo name and its backend.database alias."""

    mongo_name: str
    export_alias: str


# Single source of truth for every collection. Database attributes are keyed by
# the dict key; backend.database re-exports each under export_alias (which also
# feeds __all__). Adding a collection = one line here.
# NOTE: never rename mongo_name values to look tidier — production data lives
# under them (e.g. "message" holds message counts, "user_collectionsss" holds
# users). The alias "collection" (= anime_characters) is historical too.
COLLECTIONS: dict[str, CollectionSpec] = {
    "anime_characters": CollectionSpec("anime_characterss", "collection"),
    "groups": CollectionSpec("total_groups", "group_collection"),
    "message_counts": CollectionSpec("message", "message_counts_collection"),
    "users": CollectionSpec("user_collectionsss", "user_collection"),
    "group_user_totals": CollectionSpec("group_user_totals", "group_user_totals_collection"),
    "total_pm_users": CollectionSpec("total_pm_users", "total_pm_users"),
    "sudo_users": CollectionSpec("sudos", "sudo_collection"),
    "spawns": CollectionSpec("active_spawns", "spawns_collection"),
    "sessions": CollectionSpec("active_sessions", "sessions_collection"),
    "quiz_questions": CollectionSpec("quiz_questions", "quiz_questions_collection"),
    "deletion_queue": CollectionSpec("deletion_queue", "deletion_queue_collection"),
    "daily_shop": CollectionSpec("daily_shop_inventory", "daily_shop_collection"),
    "star_orders": CollectionSpec("star_orders", "star_orders_collection"),
    "global_user_bans": CollectionSpec("global_user_bans", "global_user_bans_collection"),
    "global_group_bans": CollectionSpec("global_group_bans", "global_group_bans_collection"),
    "sequences": CollectionSpec("sequences", "sequence_collection"),
    "takedown_log": CollectionSpec("takedown_log", "takedown_log_collection"),
    "pokemon_catalog": CollectionSpec("pokemon_catalog", "pokemon_catalog_collection"),
    "audit_log": CollectionSpec("audit_log", "audit_collection"),
}


class Database:
    def __init__(self, uri: str) -> None:

        self.client = AsyncMongoClient(
            uri,
            appname="seal-bot",
            connectTimeoutMS=5000,
            serverSelectionTimeoutMS=5000,
            socketTimeoutMS=60000,
            maxIdleTimeMS=45000,
            waitQueueTimeoutMS=5000,
            maxPoolSize=100,
            minPoolSize=0,
        )
        self.db = self.client[DB_NAME]

        for _attr, _spec in COLLECTIONS.items():
            setattr(self, _attr, self.db[_spec.mongo_name])

    async def ping(self) -> None:

        await self.client.admin.command("ping")

    async def close(self) -> None:

        result = self.client.close()
        if inspect.isawaitable(result):
            await result


try:
    seal_db = Database(config.MONGO_URL or "mongodb://localhost:27017")
except Exception:
    LOGGER.exception("Failed to initialize MongoDB client")
    raise
