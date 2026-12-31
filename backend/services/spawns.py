import asyncio
import json
import random
import time
import unicodedata
from typing import Any

from cachetools import TTLCache
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from pyrogram import enums, types

from config import config
from core.cache import (
    cache_get,
    cache_list_get,
    cache_list_push,
    cache_set,
    invalidate_user_cache,
)
from core.logging import get_logger
from database import (
    client,
    group_user_totals_collection,
    message_counts_collection,
    spawns_collection,
    user_collection,
)
from database import r as _cache
from runtime import get_client
from services.user import add_user_set_on_insert
from services.waifu import PREMIUM_SOURCE, SPAWN_PREMIUM_CHANCE, sample_characters

LOGGER = get_logger(__name__)

MESSAGE_COUNT_TTL_SECONDS = 86400


ACTIVE_SPAWN_GRACE_SECONDS = 300


def _message_count_from_doc(doc: dict[str, Any] | None) -> int:
    if not doc:
        return 0
    try:
        stored_count = int(doc.get("count") or 0)
    except TypeError, ValueError:
        stored_count = 0
    users = doc.get("users") or {}
    user_total = 0
    if isinstance(users, dict):
        for value in users.values():
            try:
                user_total += int(value)
            except TypeError, ValueError:
                continue
    return max(stored_count, user_total)


async def _load_message_count_from_mongo(chat_id: int) -> int:
    chat_id_str = str(chat_id)
    doc = await message_counts_collection.find_one({"chat_id": chat_id_str})
    count = _message_count_from_doc(doc)
    if doc and doc.get("count") != count:
        await message_counts_collection.update_one(
            {"chat_id": chat_id_str},
            {"$max": {"count": count}},
        )
    return count


_pending_increments: dict[int, dict[str, Any]] = {}


def _record_pending_increment(chat_id: int, user_id: int) -> None:
    entry = _pending_increments.setdefault(chat_id, {"users": {}})
    users = entry["users"]
    users[user_id] = users.get(user_id, 0) + 1


async def flush_pending_message_increments() -> int:

    if not _pending_increments:
        return 0
    pending = dict(_pending_increments)
    _pending_increments.clear()

    from pymongo import UpdateOne

    ops = []
    for chat_id, entry in pending.items():
        # count is written only by flush_message_counts_to_db ($max from cache);
        # $inc here would double-count the same cache value.
        inc: dict[str, int] = {}
        for uid, n in entry["users"].items():
            inc[f"users.{uid}"] = n
        ops.append(
            UpdateOne(
                {"chat_id": str(chat_id)},
                {"$inc": inc},
                upsert=True,
            )
        )
    try:
        await message_counts_collection.bulk_write(ops, ordered=False)
    except Exception as e:
        for chat_id, entry in pending.items():
            target = _pending_increments.setdefault(chat_id, {"users": {}})
            for uid, n in entry["users"].items():
                target["users"][uid] = target["users"].get(uid, 0) + n
        LOGGER.error(f"Bulk flush of message increments failed ({len(ops)} chats): {e}")
        return 0
    return len(ops)


async def _increment_message_count_mongo(chat_id: int, user_id: int) -> int:
    await _load_message_count_from_mongo(chat_id)
    updated = await message_counts_collection.find_one_and_update(
        {"chat_id": str(chat_id)},
        {
            "$inc": {"count": 1, f"users.{user_id}": 1},
            "$setOnInsert": {"chat_id": str(chat_id)},
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    count = _message_count_from_doc(updated)
    await cache_set(f"msg_count:{chat_id}", str(count), ttl=MESSAGE_COUNT_TTL_SECONDS)
    return count


def _parse_cache_state(state: dict[bytes, Any]) -> dict[str, Any]:

    # A "_no_state" marker anywhere means the cached value is empty; the
    # sentinel is checked once up front, so no per-key filtering is needed.
    if not state or "_no_state" in state or b"_no_state" in state:
        return {}
    parsed_state = {}
    for k, v in state.items():
        if v == "None":
            parsed_state[k] = None
        elif v == "True":
            parsed_state[k] = True
        elif v == "False":
            parsed_state[k] = False
        elif k in ("last_character", "choices"):
            try:
                parsed_state[k] = json.loads(v)
            except ValueError, TypeError:
                parsed_state[k] = v
        elif k == "message_id":
            try:
                parsed_state[k] = int(v)
            except ValueError, TypeError:
                parsed_state[k] = v
        elif k == "last_spawn_time":
            try:
                parsed_state[k] = float(v)
            except ValueError, TypeError:
                parsed_state[k] = time.time()
        else:
            parsed_state[k] = v
    return parsed_state


async def _write_state_to_cache(key: str, state: dict[str, Any]) -> None:

    if not _cache:
        return
    try:
        if state:
            to_cache = {
                k: (json.dumps(v, default=str) if isinstance(v, (dict, list)) else str(v))
                for k, v in state.items()
                if k != "_id"
            }
            if to_cache:
                await _cache.hset(key, mapping=to_cache)
        else:
            await _cache.hset(key, mapping={"_no_state": "1"})
        await _cache.expire(key, 3600)
    except Exception as e:
        LOGGER.debug(f"Persistence error: {e}")


async def get_chat_state(chat_id: int) -> dict[str, Any]:

    key = f"spawn:state:{chat_id}"
    if _cache:
        try:
            state = await _cache.hgetall(key)
            if state:
                return _parse_cache_state(state)
        except Exception as e:
            LOGGER.warning(f"Cache get_chat_state error: {e}")
    state = await spawns_collection.find_one({"chat_id": chat_id})
    await _write_state_to_cache(key, state)
    return state or {}


async def track_user_activity(chat_id: int, user_id: int):

    if not _cache:
        return
    key = f"spawn:active_users:{chat_id}"
    try:
        async with _cache.pipeline(transaction=False) as pipe:
            pipe.zadd(key, {str(user_id): time.time()})
            pipe.expire(key, 600)
            await pipe.execute()
    except Exception as e:
        LOGGER.debug(f"User activity tracking error: {e}")


ACTIVE_COUNT_CACHE_TTL_SECONDS = 30.0
_active_count_cache: TTLCache[int, tuple[float, int]] = TTLCache(
    maxsize=10000, ttl=ACTIVE_COUNT_CACHE_TTL_SECONDS
)


async def get_active_user_count(chat_id: int) -> int:

    if not _cache:
        return 1
    now = time.monotonic()
    cached = _active_count_cache.get(chat_id)
    if cached and cached[0] > now:
        return cached[1]
    key = f"spawn:active_users:{chat_id}"
    try:
        async with _cache.pipeline(transaction=False) as pipe:
            pipe.zremrangebyscore(key, "-inf", time.time() - 600)
            pipe.zcard(key)
            _, count = await pipe.execute()
        count = int(count)
        _active_count_cache[chat_id] = (now + ACTIVE_COUNT_CACHE_TTL_SECONDS, count)
        return count
    except Exception as e:
        LOGGER.debug(f"Active user count error: {e}")
        return 1


async def get_target_spawn_frequency(chat_id: int):
    active_count = await get_active_user_count(chat_id)
    if active_count >= 6:
        base_freq = 40
    elif active_count >= 3:
        base_freq = 60
    else:
        freq = await get_chat_frequency(chat_id)
        base_freq = min(freq, 80) if freq is not None else 80
    return max(1, base_freq), active_count


async def set_active_spawn(
    chat_id: int,
    character: dict[str, Any],
    message_id: int,
    choices: list[dict[str, Any]] | None = None,
):

    key = f"spawn:state:{chat_id}"
    choices = choices or [character]
    data = {
        "last_character": json.dumps(character, default=str),
        "choices": json.dumps(choices, default=str),
        "message_id": str(message_id),
        "first_correct_guess": "None",
        "last_spawn_time": str(time.time()),
    }
    mongo_data = {
        "last_character": character,
        "choices": choices,
        "message_id": message_id,
        "first_correct_guess": None,
        "last_spawn_time": time.time(),
    }
    await spawns_collection.update_one(
        {"chat_id": chat_id},
        {
            "$set": mongo_data,
            "$unset": {"guessed_by": ""},
        },
        upsert=True,
    )
    if _cache:
        try:
            async with _cache.pipeline(transaction=False) as pipe:
                pipe.hset(key, mapping=data)
                pipe.expire(key, 3600)
                await pipe.execute()
        except Exception as e:
            LOGGER.debug(f"Cache operation bypassed: {e}")


SPAWN_CHOICE_COUNT = 4
SPAWN_SAMPLE_SIZE = 50
SPAWN_CHOICE_LABEL_MAX_NAME = 24
SPAWN_GRACE_MINUTES = ACTIVE_SPAWN_GRACE_SECONDS // 60
SPAWN_GUESS_INSTRUCTION = (
    f"Tap the right name. One guess each · first correct wins · ⏱ {SPAWN_GRACE_MINUTES} min"
)
SPAWN_WRONG_GUESS_MESSAGE = (
    "❌ Not that name. You've used your guess — someone else can still claim it."
)
SPAWN_ALREADY_GUESSED_MESSAGE = "You already guessed on this spawn."


def normalize_spawn_name(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in normalized).split())


def spawn_name_variants(value: str) -> set[str]:
    normalized = normalize_spawn_name(value)
    compact = normalized.replace(" ", "")
    return {value.strip().casefold(), normalized, compact} - {""}


def find_spawn_choice_index(choices: list[dict[str, Any]], guess: str) -> int | None:

    variants = spawn_name_variants(guess)
    return next(
        (
            index
            for index, choice in enumerate(choices)
            if variants & spawn_name_variants(choice["name"])
        ),
        None,
    )


def build_spawn_choices(
    characters: list[dict[str, Any]],
    character: dict[str, Any],
    *,
    id_field: str = "id",
) -> list[dict[str, Any]]:
    answer_name = str(character.get("name", "")).strip().casefold()
    names = {answer_name}
    choices = {str(character[id_field]): character}
    for candidate in characters:
        name = str(candidate.get("name", "")).strip().casefold()
        if name and name not in names:
            names.add(name)
            choices[str(candidate[id_field])] = candidate
        if len(choices) == SPAWN_CHOICE_COUNT:
            break
    options = list(choices.values())
    random.shuffle(options)
    return options


def spawn_choice_label(index: int, choice: dict[str, Any]) -> str:
    name = str(choice["name"])
    if len(name) > SPAWN_CHOICE_LABEL_MAX_NAME:
        name = name[: SPAWN_CHOICE_LABEL_MAX_NAME - 1].rstrip() + "…"
    return f"{index + 1}. {name}"


async def _grant_claimed_character(
    character: dict[str, Any], user_id: int, chat_id: int, mongo_session
) -> None:
    await user_collection.update_one(
        {"id": user_id},
        add_user_set_on_insert(
            {
                "$push": {"characters": character},
                "$inc": {"char_count": 1, "version": 1},
            },
            user_id,
        ),
        upsert=True,
        session=mongo_session,
    )
    await group_user_totals_collection.update_one(
        {"group_id": chat_id, "user_id": user_id},
        {"$inc": {"count": 1}},
        upsert=True,
        session=mongo_session,
    )


async def _mark_claim_in_cache(chat_id: int, user_id: int) -> None:
    if not _cache:
        return
    try:
        key = f"spawn:state:{chat_id}"
        async with _cache.pipeline(transaction=False) as pipe:
            pipe.hset(key, "first_correct_guess", str(user_id))
            pipe.hdel(key, "last_character", "message_id", "choices")
            pipe.expire(key, 3600)
            await pipe.execute()
    except Exception as e:
        LOGGER.debug(f"Persistence error: {e}")


async def claim_active_character(chat_id: int, user_id: int) -> tuple[str, dict[str, Any] | None]:
    """Claim a spawn without guess choices, granting the character atomically."""
    state = await spawns_collection.find_one({"chat_id": chat_id})
    character = state.get("last_character") if state else None
    if not character:
        return "unavailable", None
    async with client.start_session() as mongo_session:
        async with await mongo_session.start_transaction():
            claim = await spawns_collection.update_one(
                {
                    "chat_id": chat_id,
                    "last_character": {"$ne": None},
                    "first_correct_guess": None,
                },
                {
                    "$set": {"first_correct_guess": user_id},
                    "$unset": {"last_character": "", "message_id": "", "choices": ""},
                },
                session=mongo_session,
            )
            if claim.modified_count == 0:
                return "already_guessed", None
            await _grant_claimed_character(character, user_id, chat_id, mongo_session)
    await invalidate_user_cache(user_id)
    await _mark_claim_in_cache(chat_id, user_id)
    return "won", character


async def claim_spawn_choice(
    chat_id: int, user_id: int, message_id: int, choice_index: int
) -> tuple[str, dict[str, Any] | None]:
    state = await spawns_collection.find_one({"chat_id": chat_id, "message_id": message_id})
    character = state.get("last_character") if state else None
    if not character:
        return "unavailable", None
    choices = state.get("choices") or [character]
    try:
        selected = choices[choice_index]
        if time.time() - float(state.get("last_spawn_time", 0)) >= ACTIVE_SPAWN_GRACE_SECONDS:
            return "expired", None
    except IndexError, TypeError, ValueError:
        return "invalid", None

    active_filter = {
        "chat_id": chat_id,
        "message_id": message_id,
        "last_character": {"$ne": None},
        "first_correct_guess": None,
        "guessed_by": {"$ne": user_id},
    }
    if str(selected.get("id")) != str(character.get("id")):
        result = await spawns_collection.update_one(
            active_filter, {"$addToSet": {"guessed_by": user_id}}
        )
        return ("wrong", None) if result.modified_count else ("already_guessed", None)

    async with client.start_session() as mongo_session:
        async with await mongo_session.start_transaction():
            claim = await spawns_collection.update_one(
                active_filter,
                {
                    "$set": {"first_correct_guess": user_id},
                    "$addToSet": {"guessed_by": user_id},
                    "$unset": {"last_character": "", "message_id": "", "choices": ""},
                },
                session=mongo_session,
            )
            if claim.modified_count == 0:
                return "already_guessed", None
            await _grant_claimed_character(character, user_id, chat_id, mongo_session)
    await invalidate_user_cache(user_id)
    await _mark_claim_in_cache(chat_id, user_id)
    return "won", character


async def get_message_count(chat_id: int) -> int:
    key = f"msg_count:{chat_id}"
    val = await cache_get(key)
    if val is not None:
        return int(val)
    count = await _load_message_count_from_mongo(chat_id)
    await cache_set(key, str(count), ttl=MESSAGE_COUNT_TTL_SECONDS)
    return count


async def increment_message_count(chat_id: int, user_id: int) -> int:

    key = f"msg_count:{chat_id}"
    if _cache:
        try:
            async with _cache.pipeline(transaction=False) as pipe:
                pipe.set(key, 0, ex=MESSAGE_COUNT_TTL_SECONDS, nx=True)
                pipe.incr(key)
                pipe.expire(key, MESSAGE_COUNT_TTL_SECONDS)
                seeded, count, _ = await pipe.execute()
            count = int(count)
            if seeded:
                initial_count = await _load_message_count_from_mongo(chat_id)
                if initial_count > 0:
                    count = int(await _cache.incrby(key, initial_count))
                    await _cache.expire(key, MESSAGE_COUNT_TTL_SECONDS)
                LOGGER.info(f"Initialized Cache counter for {chat_id} at {count}")
        except Exception as e:
            LOGGER.error(f"Cache increment failed for {chat_id}: {e}")
        else:
            _record_pending_increment(chat_id, user_id)
            return count
    return await _increment_message_count_mongo(chat_id, user_id)


CHAT_FREQ_CACHE_TTL_SECONDS = 300.0
_chat_freq_cache: TTLCache[int, int] = TTLCache(maxsize=10000, ttl=CHAT_FREQ_CACHE_TTL_SECONDS)


async def get_chat_frequency(chat_id: int) -> int:

    cached = _chat_freq_cache.get(chat_id)
    if cached is not None:
        return cached
    key = f"spawn:state:{chat_id}"
    freq = None
    if _cache:
        try:
            freq = await asyncio.wait_for(
                _cache.hget(key, "_cached_frequency"),
                timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS,
            )
            freq = int(freq) if freq else None
        except Exception as e:
            LOGGER.debug(f"Cache frequency cache read failed for {chat_id}: {e}")
    if freq is None:
        freq = 100
        if _cache:
            try:
                async with _cache.pipeline(transaction=False) as pipe:
                    pipe.hset(key, "_cached_frequency", str(freq))
                    pipe.expire(key, 3600)
                    await pipe.execute()
            except Exception as e:
                LOGGER.debug(f"Cache frequency cache write failed for {chat_id}: {e}")
    _chat_freq_cache[chat_id] = freq
    return freq


async def flush_message_counts_to_db() -> int:

    if not _cache:
        return 0
    from pymongo import UpdateOne

    from core.cache import _scan_cache_keys

    synced = 0
    ops = []

    async def write_batch() -> None:
        nonlocal ops
        if not ops:
            return
        batch, ops = ops, []
        try:
            await message_counts_collection.bulk_write(batch, ordered=False)
        except Exception as e:
            LOGGER.error(f"Bulk flush of msg_count totals failed ({len(batch)} chats): {e}")

    keys = await _scan_cache_keys("msg_count:*")
    for i in range(0, len(keys), 100):
        chunk = keys[i : i + 100]
        try:
            values = await _cache.mget(*chunk)
        except Exception as e:
            LOGGER.error(f"MGET of msg_count keys failed ({len(chunk)} keys): {e}")
            continue
        for key, count in zip(chunk, values, strict=False):
            if not count:
                continue
            try:
                count_int = int(count)
            except TypeError, ValueError:
                continue
            ops.append(
                UpdateOne(
                    {"chat_id": key.split(":")[-1]},
                    {"$max": {"count": count_int}},
                    upsert=True,
                )
            )
            synced += 1
        if len(ops) >= 500:
            await write_batch()
    await write_batch()
    return synced


async def flush_cache_to_db():

    if not _cache:
        return
    while True:
        await asyncio.sleep(60)
        try:
            await flush_pending_message_increments()
            await flush_message_counts_to_db()
        except Exception as e:
            LOGGER.error(f"Error flushing count cache to DB: {e}")


async def has_recent_unclaimed_spawn(
    chat_id: int, *, max_age_seconds: float = ACTIVE_SPAWN_GRACE_SECONDS
) -> bool:

    state = await get_chat_state(chat_id)
    if not state.get("last_character"):
        return False
    try:
        age = time.time() - float(state.get("last_spawn_time"))
    except TypeError, ValueError:
        return True
    return age < max_age_seconds


SPAWN_RESERVATION_TTL_SECONDS = 30
_local_spawn_reservations: TTLCache[str, bool] = TTLCache(
    maxsize=1000, ttl=SPAWN_RESERVATION_TTL_SECONDS
)


def _reservation_key(chat_id: int, kind: str) -> str:
    return f"spawn:reserve:{kind}:{chat_id}"


async def _reserve_spawn(chat_id: int, kind: str) -> bool:
    """Win a short lock so two triggers cannot create a spawn for the same chat."""
    key = _reservation_key(chat_id, kind)
    if _cache:
        try:
            return bool(await _cache.set(key, "1", ex=SPAWN_RESERVATION_TTL_SECONDS, nx=True))
        except Exception as e:
            LOGGER.debug(f"Spawn reservation failed for {chat_id}: {e}")
            return True
    if key in _local_spawn_reservations:
        return False
    _local_spawn_reservations[key] = True
    return True


async def _release_spawn_reservation(chat_id: int, kind: str) -> None:
    key = _reservation_key(chat_id, kind)
    _local_spawn_reservations.pop(key, None)
    if _cache:
        try:
            await _cache.delete(key)
        except Exception as e:
            LOGGER.debug(f"Spawn reservation release failed for {chat_id}: {e}")


RECENT_SPAWN_HISTORY = 30
RECENT_SPAWN_TTL_SECONDS = 86400
RECENT_POKEMON_HISTORY = 30
RECENT_POKEMON_TTL_SECONDS = 86400


async def _get_recent_spawn_ids(chat_id: int) -> list:

    return await cache_list_get(f"spawn:recent:{chat_id}", label="Recent-spawn", subject=chat_id)


async def _record_recent_spawn(chat_id: int, char_id: str) -> None:

    await cache_list_push(
        f"spawn:recent:{chat_id}",
        char_id,
        limit=RECENT_SPAWN_HISTORY,
        ttl=RECENT_SPAWN_TTL_SECONDS,
        label="Recent-spawn",
        subject=chat_id,
    )


async def _get_recent_pokemon_spawn_dexes(chat_id: int) -> list:

    return await cache_list_get(
        f"pokespawn:recent:{chat_id}", label="Recent-Pokémon-spawn", subject=chat_id
    )


async def _record_recent_pokemon_spawn(chat_id: int, dex: int | str) -> None:

    if dex is None:
        return
    await cache_list_push(
        f"pokespawn:recent:{chat_id}",
        str(dex),
        limit=RECENT_POKEMON_HISTORY,
        ttl=RECENT_POKEMON_TTL_SECONDS,
        label="Recent-Pokémon-spawn",
        subject=chat_id,
    )


async def _send_rich_spawn(
    chat_id: int,
    title: str,
    instruction: str,
    image_url: str,
    choices: list[dict[str, Any]],
    callback_prefix: str,
) -> Any:
    blocks = [
        types.InputRichBlockParagraph(text=[types.RichTextBold(text=f"{title} "), instruction]),
        types.InputRichBlockPhoto(photo=types.InputMediaPhoto(media=image_url, has_spoiler=True)),
    ]
    blocks.extend(
        types.InputRichBlockButtons(
            buttons=[
                types.RichMessageButton(
                    text=spawn_choice_label(choice_index, choice),
                    callback_data=f"{callback_prefix}:{choice_index}",
                    style=(
                        enums.ButtonStyle.SUCCESS
                        if callback_prefix == "pokemon_guess"
                        else enums.ButtonStyle.PRIMARY
                    ),
                )
                for choice_index, choice in enumerate(choices[index : index + 2], start=index)
            ],
            align="center",
        )
        for index in range(0, len(choices), 2)
    )
    return await get_client("MainBot").send_rich_message(
        chat_id, rich_message=types.InputRichMessage(blocks=blocks)
    )


def _spawn_markup(
    choices: list[dict[str, Any]], callback_prefix: str
) -> types.InlineKeyboardMarkup:
    return types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    spawn_choice_label(choice_index, choice),
                    callback_data=f"{callback_prefix}:{choice_index}",
                )
                for choice_index, choice in enumerate(choices[index : index + 2], start=index)
            ]
            for index in range(0, len(choices), 2)
        ]
    )


async def send_character(chat_id: int, *, force: bool = False):

    if not force and await has_recent_unclaimed_spawn(chat_id):
        LOGGER.debug("Spawn skipped in %s: previous spawn still unclaimed", chat_id)
        return
    if force and await has_recent_unclaimed_spawn(chat_id):
        LOGGER.info(f"Forced spawn replacing active spawn in {chat_id}")

    recent = await _get_recent_spawn_ids(chat_id)
    premium_filter = {"source": PREMIUM_SOURCE, "retired": {"$ne": True}}
    source_filter = premium_filter if random.random() < SPAWN_PREMIUM_CHANCE else None
    pool = await sample_characters(
        SPAWN_SAMPLE_SIZE, exclude_ids=set(recent), source_filter=source_filter
    )
    used_fallback = not pool
    if used_fallback:
        pool = await sample_characters(SPAWN_SAMPLE_SIZE)
    if not pool:
        LOGGER.warning("No characters with image found")
        return

    if used_fallback and recent:
        recency: dict[str, int] = {}
        for index, char_id in enumerate(recent):
            recency.setdefault(char_id, index)
        character = max(pool, key=lambda c: recency.get(str(c.get("id")), -1))
    else:
        character = random.choice(pool)
    img_url = (
        character.get("img_url")
        or character.get("image_url")
        or character.get("image")
        or character.get("url")
    )
    if not img_url:
        LOGGER.warning(
            "Selected character %s is missing image URL; skipping spawn in %s",
            character.get("id"),
            chat_id,
        )
        return
    character["img_url"] = img_url

    choice_pool = pool
    if len({str(c.get("name")) for c in choice_pool}) < SPAWN_CHOICE_COUNT:
        choice_pool = pool + await sample_characters(SPAWN_SAMPLE_SIZE)
    choices = build_spawn_choices(choice_pool, character)
    if not await _reserve_spawn(chat_id, "character"):
        LOGGER.debug(f"Spawn skipped in {chat_id}: another spawn is being created")
        return
    caption = f"🪽 <b>A new character appeared!</b>\n🔎 {SPAWN_GUESS_INSTRUCTION}"
    markup = _spawn_markup(choices, "spawn_guess")
    try:
        if config.RICH_MESSAGES:
            msg = await _send_rich_spawn(
                chat_id,
                "🪽 A new character appeared!",
                SPAWN_GUESS_INSTRUCTION,
                img_url,
                choices,
                "spawn_guess",
            )
        else:
            msg = await get_client("MainBot").send_media_safe(
                chat_id,
                media_url=img_url,
                caption=caption,
                reply_markup=markup,
                parse_mode=enums.ParseMode.HTML,
                has_spoiler=True,
            )
        if not msg:
            LOGGER.warning(
                f"send_character: failed to send spawn to {chat_id} (FloodWait or peer error)"
            )
            return
        await set_active_spawn(chat_id, character, msg.id, choices)
        await _record_recent_spawn(chat_id, str(character.get("id")))
    except Exception as e:
        LOGGER.error(f"Error sending character: {e}", exc_info=True)
    finally:
        await _release_spawn_reservation(chat_id, "character")


POKEMON_SPAWN_EVERY = 3
POKEMON_SPAWN_STATE_TTL = 3600


POKEMON_SPAWN_MAX_AGE_SECONDS = 1800
POKEMON_GUESS_REWARD = 150
POKEMON_GUESS_XP = 15
POKEMON_GUESS_MON_XP = 25


_pokemon_slot_counter: dict[int, int] = {}


async def _next_pokemon_spawn_slot(chat_id: int) -> bool:

    n = POKEMON_SPAWN_EVERY
    if not _cache:
        _pokemon_slot_counter[chat_id] = (_pokemon_slot_counter.get(chat_id, 0) + 1) % n
        return _pokemon_slot_counter[chat_id] == 0
    try:
        key = f"pokespawn:slot:{chat_id}"
        async with _cache.pipeline(transaction=False) as pipe:
            pipe.incr(key)
            pipe.expire(key, 86400)
            slot, _ = await pipe.execute()
        return int(slot) % n == 0
    except Exception as e:
        LOGGER.debug(f"Pokémon slot counter failed for {chat_id}: {e}")
        return False


async def send_pokemon_spawn(chat_id: int, *, force: bool = False) -> bool:

    from database import pokemon_catalog_collection

    if not force and await get_active_pokemon_spawn(chat_id):
        LOGGER.debug(f"Pokémon spawn skipped in {chat_id}: previous spawn still unclaimed")
        return False
    recent = {
        int(dex)
        for dex in await _get_recent_pokemon_spawn_dexes(chat_id)
        if str(dex).lstrip("-").isdigit()
    }
    query = {
        "enabled": {"$ne": False},
        "dex": {"$nin": list(recent)},
        "img": {"$nin": [None, "", "https://via.placeholder.com/475x475"]},
    }
    cursor = await pokemon_catalog_collection.aggregate(
        [{"$match": query}, {"$sample": {"size": SPAWN_CHOICE_COUNT}}]
    )
    pokemon = await cursor.to_list(length=SPAWN_CHOICE_COUNT)
    if len(pokemon) < SPAWN_CHOICE_COUNT:
        fallback_cursor = await pokemon_catalog_collection.aggregate(
            [
                {"$match": {"enabled": {"$ne": False}, "img": query["img"]}},
                {"$sample": {"size": SPAWN_CHOICE_COUNT}},
            ]
        )
        seen_dexes = {p["dex"] for p in pokemon}
        for candidate in await fallback_cursor.to_list(length=SPAWN_CHOICE_COUNT):
            if candidate["dex"] not in seen_dexes:
                pokemon.append(candidate)
                seen_dexes.add(candidate["dex"])
    if not pokemon:
        return False
    mon = pokemon[0]
    choices = build_spawn_choices(pokemon, mon, id_field="dex")
    if not await _reserve_spawn(chat_id, "pokemon"):
        LOGGER.debug(f"Pokémon spawn skipped in {chat_id}: another spawn is being created")
        return False
    caption = f"🌀 <b>A wild Pokémon appeared!</b>\n🔎 {SPAWN_GUESS_INSTRUCTION}"
    markup = _spawn_markup(choices, "pokemon_guess")
    try:
        if config.RICH_MESSAGES:
            msg = await _send_rich_spawn(
                chat_id,
                "🌀 A wild Pokémon appeared!",
                SPAWN_GUESS_INSTRUCTION,
                mon["img"],
                choices,
                "pokemon_guess",
            )
        else:
            msg = await get_client("MainBot").send_media_safe(
                chat_id,
                media_url=mon["img"],
                caption=caption,
                reply_markup=markup,
                parse_mode=enums.ParseMode.HTML,
                has_spoiler=True,
            )
        if not msg:
            LOGGER.warning(f"send_pokemon_spawn: failed to send to {chat_id}")
            return False
        await set_active_pokemon_spawn(chat_id, mon, msg.id, choices)
        await _record_recent_pokemon_spawn(chat_id, mon.get("dex"))
        return True
    except Exception as e:
        LOGGER.error(f"Error sending Pokémon spawn: {e}")
        return False
    finally:
        await _release_spawn_reservation(chat_id, "pokemon")


async def set_active_pokemon_spawn(
    chat_id: int,
    mon: dict[str, Any],
    message_id: int,
    choices: list[dict[str, Any]] | None = None,
) -> None:

    key = f"pokespawn:state:{chat_id}"
    choices = choices or [mon]
    data = {
        "dex": str(mon["dex"]),
        "name": mon["name"],
        "choices": json.dumps(choices, default=str),
        "message_id": str(message_id),
        "last_spawn_time": str(time.time()),
    }
    update_doc = {
        "$set": {
            "kind": "pokemon",
            "pokemon": mon,
            "choices": choices,
            "message_id": message_id,
            "last_spawn_time": time.time(),
            "expires_at_dt": time.time() + POKEMON_SPAWN_MAX_AGE_SECONDS,
        },
        "$unset": {"guessed_by": "", "winner_id": "", "chat_id": ""},
    }
    try:
        await spawns_collection.update_one(
            {"_id": f"pokespawn:{chat_id}"},
            update_doc,
            upsert=True,
        )
    except DuplicateKeyError as e:
        LOGGER.warning(
            f"DuplicateKeyError on active_spawns for chat {chat_id}; purging orphaned null chat_id documents and retrying: {e}"
        )
        await spawns_collection.delete_many(
            {
                "_id": {"$ne": f"pokespawn:{chat_id}"},
                "$or": [{"chat_id": None}, {"chat_id": {"$exists": False}}],
            }
        )
        await spawns_collection.update_one(
            {"_id": f"pokespawn:{chat_id}"},
            update_doc,
            upsert=True,
        )
    if _cache:
        try:
            async with _cache.pipeline(transaction=False) as pipe:
                pipe.hset(key, mapping=data)
                pipe.expire(key, POKEMON_SPAWN_STATE_TTL)
                await pipe.execute()
        except Exception as e:
            LOGGER.debug(f"Cache operation bypassed: {e}")


async def get_active_pokemon_spawn(chat_id: int) -> dict[str, Any] | None:

    key = f"pokespawn:state:{chat_id}"
    if _cache:
        try:
            raw = await _cache.hgetall(key)
            if raw:
                state = {
                    (k.decode() if isinstance(k, bytes) else k): (
                        v.decode() if isinstance(v, bytes) else v
                    )
                    for k, v in raw.items()
                }
                if state.get("_no_spawn") == "1":
                    return None
                if state.get("dex"):
                    try:
                        spawn_time = float(state["last_spawn_time"])
                    except KeyError, TypeError, ValueError:
                        spawn_time = 0
                    if time.time() - spawn_time < POKEMON_SPAWN_MAX_AGE_SECONDS:
                        result = {
                            "dex": int(state["dex"]),
                            "name": state["name"],
                            "message_id": int(state["message_id"]),
                        }
                        if state.get("choices"):
                            try:
                                result["choices"] = json.loads(state["choices"])
                            except TypeError, ValueError:
                                result["choices"] = [result]
                        return result
                    await _cache.delete(key)
        except Exception as e:
            LOGGER.debug(f"Cache read bypassed: {e}")
    doc = await spawns_collection.find_one(
        {
            "_id": f"pokespawn:{chat_id}",
            "pokemon": {"$ne": None},
            "last_spawn_time": {"$gt": time.time() - POKEMON_SPAWN_MAX_AGE_SECONDS},
        }
    )
    if not doc or not doc.get("pokemon"):
        if _cache:
            try:
                await _cache.hset(key, mapping={"_no_spawn": "1"})
                await _cache.expire(key, 60)
            except Exception:
                pass
        return None
    result = {
        "dex": doc["pokemon"]["dex"],
        "name": doc["pokemon"]["name"],
        "message_id": doc.get("message_id"),
        "choices": doc.get("choices") or [doc["pokemon"]],
    }
    if _cache:
        try:
            ttl = max(
                1,
                int(POKEMON_SPAWN_STATE_TTL - (time.time() - float(doc.get("last_spawn_time", 0)))),
            )
            async with _cache.pipeline(transaction=False) as pipe:
                pipe.hset(
                    key,
                    mapping={
                        "dex": str(result["dex"]),
                        "name": result["name"],
                        "choices": json.dumps(result["choices"], default=str),
                        "message_id": str(result.get("message_id") or 0),
                        "last_spawn_time": str(doc.get("last_spawn_time", time.time())),
                    },
                )
                pipe.expire(key, ttl)
                await pipe.execute()
        except Exception as e:
            LOGGER.debug(f"Cache warm bypassed: {e}")
    return result


async def claim_pokemon_choice(
    chat_id: int, user_id: int, message_id: int, choice_index: int
) -> tuple[str, dict[str, Any] | None]:
    state = await spawns_collection.find_one(
        {
            "_id": f"pokespawn:{chat_id}",
            "message_id": message_id,
            "pokemon": {"$ne": None},
            "last_spawn_time": {"$gt": time.time() - POKEMON_SPAWN_MAX_AGE_SECONDS},
        }
    )
    pokemon = state.get("pokemon") if state else None
    if not pokemon:
        return "unavailable", None
    choices = state.get("choices") or [pokemon]
    try:
        selected = choices[choice_index]
    except IndexError, TypeError:
        return "invalid", None

    active_filter = {
        "_id": f"pokespawn:{chat_id}",
        "message_id": message_id,
        "pokemon": {"$ne": None},
        "guessed_by": {"$ne": user_id},
        "last_spawn_time": {"$gt": time.time() - POKEMON_SPAWN_MAX_AGE_SECONDS},
    }
    if str(selected.get("dex")) != str(pokemon.get("dex")):
        result = await spawns_collection.update_one(
            active_filter, {"$addToSet": {"guessed_by": user_id}}
        )
        return ("wrong", None) if result.modified_count else ("already_guessed", None)

    result = await spawns_collection.update_one(
        active_filter,
        {
            "$set": {"winner_id": user_id},
            "$addToSet": {"guessed_by": user_id},
            "$unset": {"pokemon": "", "message_id": "", "choices": ""},
        },
    )
    if result.modified_count == 0:
        return "already_guessed", None
    if _cache:
        try:
            key = f"pokespawn:state:{chat_id}"
            async with _cache.pipeline(transaction=False) as pipe:
                pipe.delete(key)
                pipe.hset(key, mapping={"_no_spawn": "1"})
                pipe.expire(key, 60)
                await pipe.execute()
        except Exception as e:
            LOGGER.debug(f"Cache clear bypassed: {e}")
    return "won", pokemon


async def clear_active_pokemon_spawn(chat_id: int, user_id: int) -> bool:

    result = await spawns_collection.update_one(
        {"_id": f"pokespawn:{chat_id}", "pokemon": {"$ne": None}},
        {"$set": {"winner_id": user_id}, "$unset": {"pokemon": "", "message_id": ""}},
    )
    if result.modified_count > 0:
        if _cache:
            try:
                key = f"pokespawn:state:{chat_id}"
                async with _cache.pipeline(transaction=False) as pipe:
                    pipe.delete(key)
                    pipe.hset(key, mapping={"_no_spawn": "1"})
                    pipe.expire(key, 60)
                    await pipe.execute()
            except Exception as e:
                LOGGER.debug(f"Cache clear bypassed: {e}")
        return True
    return False
