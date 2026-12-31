from __future__ import annotations

import logging

from backend.database.connection import COLLECTIONS, Database, r, seal_db
from backend.database.indexes import ensure_indexes

LOGGER = logging.getLogger(__name__)


client = seal_db.client
db = seal_db.db


# Generated from the registry in connection.py — to add or rename a collection,
# edit COLLECTIONS there; Database attribute, export alias, and __all__ follow.
for _attr, _spec in COLLECTIONS.items():
    globals()[_spec.export_alias] = getattr(seal_db, _attr)

COLLECTION_ALIASES = tuple(_spec.export_alias for _spec in COLLECTIONS.values())


async def close_connections() -> None:

    if r:
        try:
            await r.aclose()
        except Exception as e:
            LOGGER.warning(f"Cache close failed: {e}")
    try:
        await seal_db.close()
    except Exception as e:
        LOGGER.warning(f"MongoDB close failed: {e}")


__all__ = [
    "Database",
    "seal_db",
    "r",
    "client",
    "db",
    "ensure_indexes",
    "close_connections",
    *COLLECTION_ALIASES,
]
