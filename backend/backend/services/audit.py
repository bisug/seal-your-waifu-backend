from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from backend.core.logging import get_logger

MAX_AUDIT_RECORDS = 5000
AUDIT_RETENTION_DAYS = 180

LOGGER = get_logger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


def _sanitize_metadata(metadata: dict[str, Any] | None) -> dict[str, Any] | None:

    if not metadata:
        return None
    clean: dict[str, Any] = {}
    for key, value in metadata.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            clean[key] = value
        elif isinstance(value, datetime):
            clean[key] = value.isoformat()
        else:
            clean[key] = str(value)
    return clean or None


async def audit_record(
    *,
    actor_id: int | str,
    action: str,
    target_type: str | None = None,
    target_id: str | None = None,
    summary: str,
    metadata: dict[str, Any] | None = None,
    surface: str = "bot",
) -> bool:

    try:
        from backend.database import audit_collection

        doc = {
            "ts": _now(),
            "actor_id": int(actor_id) if str(actor_id).lstrip("-").isdigit() else actor_id,
            "action": str(action)[:120],
            "target_type": str(target_type)[:100] if target_type else None,
            "target_id": str(target_id)[:200] if target_id else None,
            "summary": str(summary)[:500],
            "metadata": _sanitize_metadata(metadata),
            "surface": str(surface)[:20],
        }
        await audit_collection.insert_one(doc)
        return True
    except Exception as e:
        LOGGER.error(f"audit_record failed (action={action}): {e}")
        raise RuntimeError("Audit log write failed") from e


async def _prune_audit() -> int:

    try:
        from backend.database import audit_collection

        cutoff = _now() - timedelta(days=AUDIT_RETENTION_DAYS)
        res = await audit_collection.delete_many({"ts": {"$lt": cutoff}})
        total = await audit_collection.count_documents({})
        if total > MAX_AUDIT_RECORDS:
            overflow = total - MAX_AUDIT_RECORDS
            cursor = audit_collection.find({}, {"_id": 1}).sort("ts", 1).limit(overflow)
            ids = [doc["_id"] async for doc in cursor]
            if ids:
                await audit_collection.delete_many({"_id": {"$in": ids}})
        return res.deleted_count
    except Exception as e:
        LOGGER.warning(f"audit prune failed: {e}")
        return 0
