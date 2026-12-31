import asyncio
import os

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

# Lazy import (PEP 810): httpx is only used by the image-upload helpers below.
lazy import httpx

from backend.core.cache import cache_list_get, cache_list_push
from backend.core.logging import get_logger
from backend.database import collection, sequence_collection
from config import config

LOGGER = get_logger(__name__)


def _read_file_sync(file_path: str) -> bytes:
    with open(file_path, "rb") as f:
        return f.read()


async def get_next_sequence_number(sequence_name: str) -> int:

    existing = await sequence_collection.find_one({"_id": sequence_name})
    if existing is None:
        max_id = 0
        async for doc in collection.find({"id": {"$exists": True}}, {"id": 1, "_id": 0}):
            try:
                val = int(doc["id"])
                if val > max_id:
                    max_id = val
            except (ValueError, TypeError):
                pass
        LOGGER.info(f"Initializing sequence '{sequence_name}' from max existing ID: {max_id}")

        try:
            await sequence_collection.insert_one({"_id": sequence_name, "sequence_value": max_id})
        except DuplicateKeyError:
            # Another worker seeded it first; its value wins and the $inc below
            # continues from there.
            pass
        except Exception:
            # A failed seed must not fall through to the upsert: with no
            # sequence doc, $inc would create it at 1 and hand out IDs that
            # already belong to existing characters.
            LOGGER.error(
                "Failed to seed sequence '%s' at %s; refusing to allocate IDs.",
                sequence_name,
                max_id,
            )
            raise
    sequence_document = await sequence_collection.find_one_and_update(
        {"_id": sequence_name},
        {"$inc": {"sequence_value": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    return sequence_document["sequence_value"]


async def upload_image_to_catbox(file_path: str) -> str | None:

    try:
        file_bytes = await asyncio.to_thread(_read_file_sync, file_path)
        async with httpx.AsyncClient() as client:
            files = {"fileToUpload": (os.path.basename(file_path), file_bytes)}
            data = {"reqtype": "fileupload", "userhash": ""}
            response = await client.post(
                config.CATBOX_UPLOAD_URL,
                data=data,
                files=files,
                timeout=config.UPLOAD_TIMEOUT_SECONDS,
            )
            if response.status_code == 200 and response.text.startswith("https://"):
                return response.text.strip()
        return None
    except (httpx.HTTPError, ValueError) as e:
        LOGGER.error(f"Catbox upload error: {e}")
        return None


async def upload_image_to_imgbb(file_path: str) -> str | None:
    if not config.IMGBB_API_KEY:
        LOGGER.debug("ImgBB fallback skipped: IMGBB_API_KEY is not set.")
        return None
    try:
        file_bytes = await asyncio.to_thread(_read_file_sync, file_path)
        async with httpx.AsyncClient() as client:
            files = {"image": (os.path.basename(file_path), file_bytes)}
            data = {"key": config.IMGBB_API_KEY}
            response = await client.post(
                config.IMGBB_UPLOAD_URL,
                data=data,
                files=files,
                timeout=config.UPLOAD_TIMEOUT_SECONDS,
            )
            response_data = response.json()
            if response_data.get("success"):
                return response_data["data"]["url"]
        return None
    except (httpx.HTTPError, ValueError) as e:
        LOGGER.error(f"ImgBB upload error: {e}")
        return None


async def upload_media_safely(file_path: str) -> str | None:

    url = await upload_image_to_catbox(file_path)
    if url:
        return url
    if not str(file_path).endswith((".mp4", ".webm", ".gif")):
        LOGGER.warning(f"Catbox failed for {file_path}. Trying ImgBB.")
        url = await upload_image_to_imgbb(file_path)
        if url:
            return url
    LOGGER.error(f"Complete upload failure for {file_path}")
    return None


async def add_character_to_db(char_data: dict) -> str:

    for attempt in range(10):
        char_id = str(await get_next_sequence_number("character_id")).zfill(4)
        char_data["id"] = char_id

        try:
            char_data["numeric_id"] = int(char_id)
        except (TypeError, ValueError):
            char_data.pop("numeric_id", None)
        char_data.pop("_id", None)
        try:
            await collection.insert_one(char_data)
            return char_id
        except DuplicateKeyError:
            LOGGER.warning(
                f"DuplicateKeyError for char_id={char_id} (attempt {attempt + 1}/10). Skipping to next ID."
            )
            continue
    raise RuntimeError(
        "add_character_to_db: failed after 10 retries due to duplicate key — check sequence collection"
    )


async def get_character_by_id(char_id: str) -> dict | None:

    return await collection.find_one({"id": char_id})


MAL_SOURCE = "mal"
PREMIUM_SOURCE = "premium"
SPAWN_PREMIUM_CHANCE = 0.05


def active_character_filter() -> dict:
    return {"source": {"$in": [MAL_SOURCE, PREMIUM_SOURCE]}, "retired": {"$ne": True}}


def shop_character_filter() -> dict:
    return {"source": PREMIUM_SOURCE, "retired": {"$ne": True}}


def get_character_image(document: dict) -> str | None:
    for key in ("img_url", "image_url", "image", "url", "img"):
        value = document.get(key)
        if value:
            return value
    return None


def normalize_character_doc(document: dict) -> dict:
    if not document.get("img_url"):
        img = get_character_image(document)
        if img:
            document["img_url"] = str(img)
    for legacy_key in ("rarity", "rarity_id"):
        document.pop(legacy_key, None)
    return document


async def sample_characters(
    limit: int, *, exclude_ids: set[str] | None = None, source_filter: dict | None = None
) -> list[dict]:
    match = dict(source_filter or active_character_filter())
    match["img_url"] = {"$exists": True, "$ne": ""}
    if exclude_ids:
        match["id"] = {"$nin": [str(char_id) for char_id in exclude_ids]}
    cursor = await collection.aggregate(
        [{"$match": match}, {"$sample": {"size": max(1, int(limit))}}]
    )
    documents = await cursor.to_list(length=limit)
    for document in documents:
        normalize_character_doc(document)
    return documents


async def get_pool_size() -> int:
    return await collection.count_documents(active_character_filter())


RECENT_REWARD_HISTORY = 20
RECENT_REWARD_TTL_SECONDS = 7 * 86400


async def _get_recent_reward_ids(user_id: int) -> list:

    return await cache_list_get(f"reward:recent:{user_id}", label="Recent-reward", subject=user_id)


async def _record_recent_reward(user_id: int, char_id: str) -> None:

    if not char_id:
        return
    await cache_list_push(
        f"reward:recent:{user_id}",
        char_id,
        limit=RECENT_REWARD_HISTORY,
        ttl=RECENT_REWARD_TTL_SECONDS,
        label="Recent-reward",
        subject=user_id,
    )


async def sample_character(user_id: int | None = None) -> dict | None:

    exclude_ids = set(await _get_recent_reward_ids(user_id)) if user_id else set()
    picks = await sample_characters(1, exclude_ids=exclude_ids)
    if not picks and exclude_ids:
        picks = await sample_characters(1)
    if not picks:
        return None
    pick = picks[0]
    if user_id:
        await _record_recent_reward(user_id, str(pick.get("id") or ""))
    return pick


async def sample_claim_character(user_id: int) -> dict | None:
    return await sample_character(user_id)
