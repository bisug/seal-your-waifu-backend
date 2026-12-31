import asyncio
import json
from collections import Counter
from typing import Annotated

from cachetools import TTLCache
from fastapi import APIRouter, Body, HTTPException, Query

from backend.core.cache import invalidate_user_cache
from backend.core.utils import get_user_id_query, normalize_user_id, safe_numeric_id
from backend.database import collection, user_collection
from backend.modules.economy.sell import get_sell_price
from backend.services.character_search import build_character_search_filter
from backend.services.leaderboard import sync_user_to_cache
from backend.services.user import get_user_data
from backend.services.waifu import active_character_filter, normalize_character_doc
from backend.webapp.auth import CurrentUser
from backend.webapp.schemas import PaginatedResponse

router = APIRouter()


GALLERY_COUNT_TTL = 60
_gallery_count_cache: TTLCache[str, int] = TTLCache(maxsize=200, ttl=GALLERY_COUNT_TTL)


async def _cached_gallery_count(match_query: dict) -> int:
    cache_key = json.dumps(match_query, sort_keys=True, default=str)
    hit = _gallery_count_cache.get(cache_key)
    if hit is not None:
        return hit
    total = await collection.count_documents(match_query)
    _gallery_count_cache[cache_key] = total
    return total


@router.get("/character/{char_id}")
async def get_character(char_id: str, user_id: CurrentUser):
    numeric_id = safe_numeric_id(char_id)
    ids = [char_id] if numeric_id is None else [char_id, numeric_id]
    char_filter = {"id": {"$in": ids}}
    char = await collection.find_one(char_filter)
    if not char:
        raise HTTPException(status_code=404, detail="Character not found")
    char["_id"] = str(char["_id"])
    normalize_character_doc(char)
    return char


@router.get("/harem", response_model=PaginatedResponse)
async def get_harem(
    user_id: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
    search: str | None = None,
):
    pipeline = [{"$match": get_user_id_query(user_id)}, {"$unwind": "$characters"}]

    search_filter = build_character_search_filter(search, field_prefix="characters.")
    if search_filter:
        pipeline.append({"$match": search_filter})

    pipeline.extend(
        [
            {
                "$group": {
                    "_id": "$characters.id",
                    "doc": {"$first": "$characters"},
                    "count": {"$sum": 1},
                }
            },
            {"$replaceRoot": {"newRoot": {"$mergeObjects": ["$doc", {"count": "$count"}]}}},
            {"$sort": {"name": 1}},
        ]
    )

    skip = (page - 1) * limit
    facet = {"metadata": [{"$count": "total"}], "data": [{"$skip": skip}, {"$limit": limit}]}
    pipeline.append({"$facet": facet})

    cursor = await user_collection.aggregate(pipeline)
    result = await cursor.to_list(length=1)

    total = 0
    paginated = []
    if result and result[0].get("metadata"):
        total = result[0]["metadata"][0]["total"]
        paginated = result[0]["data"]
        for item in paginated:
            normalize_character_doc(item)

    return {"total": total, "page": page, "items": paginated}


@router.get("/harem/{target_id}", response_model=PaginatedResponse)
async def get_public_harem(
    target_id: int,
    user_id: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
):

    target = await user_collection.find_one(get_user_id_query(target_id), {"characters": 1})
    if not target:
        raise HTTPException(status_code=404, detail="User not found")

    seen: dict[str, dict] = {}
    for char in target.get("characters", []):
        cid = char.get("id")
        if cid is None:
            continue
        cid_str = str(cid)
        if cid_str in seen:
            continue
        norm = normalize_character_doc(dict(char))
        seen[cid_str] = {
            "id": cid_str,
            "name": norm.get("name", "Unknown"),
            "anime": norm.get("anime", ""),
            "img_url": norm.get("img_url", ""),
            "count": 1,
            "owned": False,
        }

    items = sorted(seen.values(), key=lambda c: c["name"])
    total = len(items)
    start = (page - 1) * limit
    return {"total": total, "page": page, "items": items[start : start + limit]}


@router.post("/recycle/preview")
async def recycle_preview(
    user_id: CurrentUser,
    char_ids: Annotated[list[str], Body()],
):
    user = await user_collection.find_one(
        get_user_id_query(user_id), {"characters": 1, "locked": 1, "tier": 1}
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    owned_chars = user.get("characters", [])
    current_counts = Counter(str(c.get("id")) for c in owned_chars if c.get("id") is not None)

    locked = {str(i) for i in (user.get("locked") or [])}
    total_reward = 0
    char_map = {str(c["id"]): c for c in owned_chars if c.get("id") is not None}

    for rid in char_ids:
        rid_str = str(rid)
        if rid_str in locked:
            raise HTTPException(
                status_code=400,
                detail=f"Character ID {rid_str} is locked. Unlock it before recycling.",
            )
        if current_counts.get(rid_str, 0) > 0:
            if char_map.get(rid_str):
                total_reward += get_sell_price(user_id)
                current_counts[rid_str] -= 1
        else:
            raise HTTPException(
                status_code=400,
                detail=f"Character ID {rid_str} not owned or insufficient duplicates",
            )

    return {"reward": total_reward, "count": len(char_ids)}


@router.post("/character/sell/{char_id}")
async def sell_character_api(char_id: str, user_id: CurrentUser):
    from backend.modules.economy.sell import sell_character_from_user

    user = await user_collection.find_one(
        get_user_id_query(user_id), {"characters": 1, "locked": 1}
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    char = next((c for c in user.get("characters", []) if str(c.get("id")) == str(char_id)), None)
    if not char:
        raise HTTPException(status_code=404, detail="Character not found in harem")

    if str(char_id) in {str(i) for i in (user.get("locked") or [])}:
        raise HTTPException(
            status_code=400, detail="This character is locked. Unlock it before selling."
        )

    sale = await sell_character_from_user(user_id, char_id)
    if not sale:
        raise HTTPException(status_code=400, detail="Failed to sell character")
    _, price, _ = sale
    await invalidate_user_cache(user_id)
    return {"status": "success", "reward": price, "currency": "Coins"}


@router.post("/recycle")
async def recycle_characters(
    user_id: CurrentUser,
    char_ids: Annotated[list[str], Body()],
):
    user = await user_collection.find_one(
        get_user_id_query(user_id),
        {"characters": 1, "locked": 1, "char_count": 1, "version": 1, "id": 1, "tier": 1},
    )
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    owned_chars = user.get("characters", [])
    if not owned_chars:
        raise HTTPException(status_code=400, detail="Harem is empty")

    stored_char_count = user.get("char_count", len(owned_chars))

    to_recycle_counts = Counter(str(rid) for rid in char_ids)

    total_reward = 0
    current_counts = Counter(str(c.get("id")) for c in owned_chars if c.get("id") is not None)

    locked = {str(i) for i in (user.get("locked") or [])}
    for rid in to_recycle_counts:
        if str(rid) in locked:
            raise HTTPException(
                status_code=400, detail=f"Character ID {rid} is locked. Unlock it before recycling."
            )

    for rid, rcount in to_recycle_counts.items():
        if current_counts[rid] < rcount:
            raise HTTPException(status_code=400, detail=f"Insufficient duplicates for ID {rid}")

    new_harem = []
    temp_counts = Counter(to_recycle_counts)

    for char in owned_chars:
        cid = str(char.get("id"))
        if temp_counts[cid] > 0:
            total_reward += get_sell_price(user_id)
            temp_counts[cid] -= 1
        else:
            new_harem.append(char)

    uid_int = normalize_user_id(user["id"])
    removed_count = len(owned_chars) - len(new_harem)
    new_char_count = max(0, stored_char_count - removed_count)

    current_version = user.get("version")
    if current_version is None:
        q = {**get_user_id_query(uid_int), "version": {"$exists": False}}
    else:
        q = {**get_user_id_query(uid_int), "version": current_version}

    res = await user_collection.update_one(
        q,
        {
            "$set": {"characters": new_harem, "char_count": new_char_count},
            "$inc": {"balance": total_reward, "version": 1},
        },
    )
    if res.modified_count == 0:
        raise HTTPException(
            status_code=409, detail="User data modified during transaction. Please try again."
        )

    await invalidate_user_cache(user_id)
    await sync_user_to_cache(user_id)
    return {"status": "success", "reward": total_reward, "count": len(char_ids)}


@router.get("/gallery", response_model=PaginatedResponse)
async def get_gallery(
    user_id: CurrentUser,
    page: Annotated[int, Query(ge=1)] = 1,
    limit: Annotated[int, Query(ge=1, le=50)] = 24,
    search: str | None = None,
    sort: Annotated[str, Query(pattern="^(numeric|alphabet)$")] = "numeric",
    order: Annotated[str, Query(pattern="^(asc|desc)$")] = "asc",
):
    match_query = build_character_search_filter(search) or {}
    match_query.update(active_character_filter())

    sort_direction = 1 if order == "asc" else -1

    skip = (page - 1) * limit
    projection = {
        "id": 1,
        "name": 1,
        "anime": 1,
        "img_url": 1,
        "image_url": 1,
        "image": 1,
        "url": 1,
        "img": 1,
    }
    aggregate_projection = {"_id": 1, **projection}

    async def fetch_items() -> list[dict]:
        if sort == "alphabet":
            cursor = (
                collection.find(match_query, projection)
                .sort(
                    [
                        ("name", sort_direction),
                        ("id", 1),
                    ]
                )
                .skip(skip)
                .limit(limit)
            )
            return await cursor.to_list(length=limit)

        pipeline = [
            {"$match": match_query},
            {"$sort": {"numeric_id": sort_direction, "id": sort_direction}},
            {"$skip": skip},
            {"$limit": limit},
            {"$project": aggregate_projection},
        ]
        cursor = await collection.aggregate(pipeline)
        return await cursor.to_list(length=limit)

    async def fetch_owner_ids() -> set:

        owner_doc = await get_user_data(user_id)
        return {c.get("id") for c in ((owner_doc or {}).get("characters") or [])}

    total, owned_ids, items = await asyncio.gather(
        _cached_gallery_count(match_query),
        fetch_owner_ids(),
        fetch_items(),
    )

    for item in items:
        item["_id"] = str(item["_id"])
        item["owned"] = item.get("id") in owned_ids
        normalize_character_doc(item)

    return {"total": total, "page": page, "items": items}
