"""Mark legacy custom-uploaded characters as premium.

Run on the server:

    python backend/scripts/promote_legacy_premium.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


async def main() -> None:
    from backend.database import collection, seal_db
    from backend.services.waifu import PREMIUM_SOURCE, shop_character_filter

    await seal_db.ping()
    await collection.create_index([("source", 1), ("retired", 1)])

    result = await collection.update_many(
        {"$or": [{"source": {"$exists": False}}, {"source": None}], "retired": True},
        {"$set": {"source": PREMIUM_SOURCE}, "$unset": {"retired": ""}},
    )
    print(f"promoted: {result.modified_count}")
    print(f"premium total: {await collection.count_documents(shop_character_filter())}")
    print("PROMOTE OK")


if __name__ == "__main__":
    from backend.core.event_loop import run_with_uvloop

    run_with_uvloop(main())
