from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter

from backend.core.utils import normalize_user_id
from backend.database import collection, user_collection
from backend.services.progression import get_level_from_xp
from backend.services.roles import ROLE_META, format_role_benefits, get_sudo_records
from backend.webapp.auth import SudoUser

router = APIRouter()

UPLOAD_SOURCE_KEYS = ("web_character", "bot_character")
UPLOAD_DETAIL_LIMIT = 50


def _iso_datetime(value: Any) -> str | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value
    return None


async def _load_user_docs(user_ids: list[int]) -> dict[int, dict[str, Any]]:
    projection = {
        "_id": 0,
        "id": 1,
        "first_name": 1,
        "last_name": 1,
        "username": 1,
        "avatar": 1,
        "balance": 1,
        "xp": 1,
        "upload_count": 1,
        "role_upload_counts": 1,
        "created_at": 1,
    }
    docs = await user_collection.find({"id": {"$in": user_ids}}, projection).to_list(length=None)
    return {
        normalize_user_id(doc.get("id")): doc for doc in docs if normalize_user_id(doc.get("id"))
    }


def _display_name(user_id: int, user_doc: dict[str, Any] | None) -> str:
    if not user_doc:
        return f"User {str(user_id)[-4:]}"
    first_name = str(user_doc.get("first_name") or "").strip()
    last_name = str(user_doc.get("last_name") or "").strip()
    full_name = f"{first_name} {last_name}".strip()
    if full_name and full_name.lower() != "user":
        return full_name
    username = str(user_doc.get("username") or "").strip()
    return username or f"User {str(user_id)[-4:]}"


def _source_counts(user_doc: dict[str, Any] | None) -> dict[str, int]:
    raw_counts = (user_doc or {}).get("role_upload_counts") or {}
    return {key: normalize_user_id(raw_counts.get(key)) for key in UPLOAD_SOURCE_KEYS}


def _character_upload_item(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "character",
        "id": item.get("id"),
        "name": item.get("name") or "Unknown Character",
        "subtitle": item.get("anime") or "Character",
        "image": (
            item.get("img_url")
            or item.get("image_url")
            or item.get("image")
            or item.get("url")
            or item.get("img")
        ),
        "uploaded_at": _iso_datetime(item.get("uploaded_at")),
    }


async def _get_uploads(user_id: int) -> tuple[int, list[dict[str, Any]]]:
    character_filter = {"added_by_id": user_id}

    character_count = await collection.count_documents(character_filter)

    characters = (
        await collection.find(
            character_filter,
            {
                "_id": 0,
                "id": 1,
                "name": 1,
                "anime": 1,
                "img_url": 1,
                "image_url": 1,
                "image": 1,
                "url": 1,
                "img": 1,
                "uploaded_at": 1,
            },
        )
        .sort([("uploaded_at", -1), ("id", -1)])
        .to_list(length=UPLOAD_DETAIL_LIMIT)
    )

    return (
        character_count,
        [_character_upload_item(item) for item in characters],
    )


@router.get("/admin/sudos/contributions")
async def get_sudo_contributions(user_id: SudoUser):
    records = await get_sudo_records()
    user_docs = await _load_user_docs([record["user_id"] for record in records])

    staff = []
    summary = {
        "total_staff": len(records),
        "total_uploads": 0,
        "character_uploads": 0,
        "persisted_character_uploads": 0,
    }

    for record in records:
        target_id = record["user_id"]
        role = record["role"]
        meta = ROLE_META[role]
        user_doc = user_docs.get(target_id) or {}
        source_counts = _source_counts(user_doc)
        character_source_count = source_counts["web_character"] + source_counts["bot_character"]
        persisted_character_count, character_uploads_list = await _get_uploads(target_id)

        character_uploads = max(character_source_count, persisted_character_count)
        total_uploads = max(normalize_user_id(user_doc.get("upload_count")), character_uploads)

        summary["total_uploads"] += total_uploads
        summary["character_uploads"] += character_uploads
        summary["persisted_character_uploads"] += persisted_character_count

        staff.append(
            {
                "id": target_id,
                "first_name": user_doc.get("first_name") or _display_name(target_id, user_doc),
                "display_name": _display_name(target_id, user_doc),
                "username": user_doc.get("username"),
                "avatar": user_doc.get("avatar"),
                "role": role,
                "role_label": meta["label"],
                "role_tag": meta["tag"],
                "role_symbol": meta["symbol"],
                "role_source": record["source"],
                "is_owner": bool(record.get("is_owner")),
                "can_upload": bool(meta["can_upload"]),
                "can_edit_character": bool(meta["can_edit_character"]),
                "upload_reward": dict(meta["upload_reward"]),
                "role_benefits": format_role_benefits(meta.get("perks")),
                "stats": {
                    "balance": normalize_user_id(user_doc.get("balance")),
                    "xp": normalize_user_id(user_doc.get("xp")),
                    "level": get_level_from_xp(normalize_user_id(user_doc.get("xp"))),
                    "member_since": _iso_datetime(user_doc.get("created_at")),
                },
                "contributions": {
                    "total_uploads": total_uploads,
                    "character_uploads": character_uploads,
                    "persisted_character_uploads": persisted_character_count,
                    "sources": source_counts,
                },
                "uploads": {
                    "characters": character_uploads_list,
                    "limit": UPLOAD_DETAIL_LIMIT,
                    "truncated": persisted_character_count > len(character_uploads_list),
                },
                "recent_uploads": {
                    "characters": character_uploads_list[:8],
                },
            }
        )

    return {
        "viewer_id": user_id,
        "summary": summary,
        "staff": staff,
    }
