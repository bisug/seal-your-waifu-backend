import asyncio
import random
import time
import unicodedata
from datetime import timedelta

from cachetools import TTLCache
from pyrogram import enums, filters, types

from bots.main import app
from core.logging import get_logger
from core.tasks import run_background_task
from core.utils import get_now_utc, html_escape
from database import collection, sessions_collection
from modules.games.common import (
    award_gamebot_shards,
    enforce_game_cooldown,
    ensure_gamebot_ready,
    ensure_registered_user,
)

LOGGER = get_logger(__name__)


TIMEOUT = 60
SCRAMBLE_SESSION_TTL = timedelta(seconds=TIMEOUT + 30)
REWARD = 250
# Skip DB lookups for chats with no active scramble (refreshed on miss).
_ACTIVE_CHATS: TTLCache[int, bool] = TTLCache(maxsize=10000, ttl=TIMEOUT + 30)
_MISS_CHECK: TTLCache[int, float] = TTLCache(maxsize=10000, ttl=90)


def _mark_active(chat_id: int) -> None:
    _ACTIVE_CHATS[chat_id] = True
    _MISS_CHECK.pop(chat_id, None)


def _mark_inactive(chat_id: int) -> None:
    _ACTIVE_CHATS.pop(chat_id, None)


def normalize_answer(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    cleaned = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in normalized)
    return " ".join(cleaned.split())


def scramble_word(word):

    word_upper = word.upper()
    chars = list(word_upper)
    if len(chars) <= 1:
        return "-".join(chars)
    scrambled = "".join(chars)
    attempts = 0
    while scrambled == word_upper and attempts < 10:
        random.shuffle(chars)
        scrambled = "".join(chars)
        attempts += 1
    return "-".join(chars)


async def game_timeout_manager(chat_id, start_time):

    await asyncio.sleep(TIMEOUT)
    session = await sessions_collection.find_one({"_id": f"scramble:{chat_id}"})
    if session and session.get("start_time") == start_time:
        await sessions_collection.delete_one({"_id": f"scramble:{chat_id}"})
        _mark_inactive(chat_id)
        target = session.get("target_word", "Unknown")
        char_name = session.get("original_name", "Unknown")
        text = (
            f"\u23f1 <b>Time's up!</b>\n"
            f"The word was: <b>{html_escape(target)}</b>\n"
            f"Character: <b>{html_escape(char_name)}</b>"
        )
        await app.send_message_safe(chat_id, text, parse_mode=enums.ParseMode.HTML)


async def start_scramble_game(chat_id):

    try:
        existing = await sessions_collection.find_one({"_id": f"scramble:{chat_id}"})
        if existing:
            elapsed = time.time() - existing.get("start_time", 0)
            if elapsed < TIMEOUT:
                _mark_active(chat_id)
                return await app.send_message_safe(
                    chat_id,
                    f"\u26a0\ufe0f <b>Game active.</b> A scramble is already in progress. Try again in {int(TIMEOUT - elapsed)}s if no one solves it.",
                    parse_mode=enums.ParseMode.HTML,
                    auto_delete=30,
                )
            _mark_inactive(chat_id)

        cursor = await collection.aggregate([{"$sample": {"size": 1}}])
        res = await cursor.to_list(length=1)
        if not res:
            return await app.send_message_safe(
                chat_id, "\u274c <b>No characters found.</b>", parse_mode=enums.ParseMode.HTML
            )
        char = res[0]
        original_name = char["name"]

        clean_name = normalize_answer(original_name)
        name_parts = clean_name.split()

        candidates = [p for p in name_parts if len(p) >= 4]
        if not candidates:
            candidates = name_parts if name_parts else [clean_name]
        target_word = random.choice(candidates)
        scrambled = scramble_word(target_word)
        start_time = time.time()

        await sessions_collection.update_one(
            {"_id": f"scramble:{chat_id}"},
            {
                "$set": {
                    "char": char,
                    "target_word": target_word,
                    "original_name": original_name,
                    "scrambled": scrambled,
                    "start_time": start_time,
                    "expires_at_dt": get_now_utc() + SCRAMBLE_SESSION_TTL,
                }
            },
            upsert=True,
        )
        _mark_active(chat_id)
        text = (
            "\U0001f9e9 <b>Unscramble the Character Name!</b>\n\n"
            f"Series: <b>{html_escape(char['anime'])}</b>\n"
            f"Letters: <code>{scrambled}</code>\n\n"
            f"\U0001f4b0 <b>Reward:</b> {REWARD} Coins\n"
            f"\u23f1 <b>Time:</b> 1 minute"
        )
        await app.send_message_safe(chat_id, text, parse_mode=enums.ParseMode.HTML)

        run_background_task(game_timeout_manager(chat_id, start_time))
    except Exception as e:
        LOGGER.error(f"Error in start_scramble_game: {e}")
        await app.send_message_safe(
            chat_id,
            "\u274c <b>Could not start the game.</b>",
            parse_mode=enums.ParseMode.HTML,
        )


@app.on_message(filters.command("scramble"))
async def scramble_cmd_handler(_, message: types.Message):
    if not await ensure_gamebot_ready(message):
        return
    if await enforce_game_cooldown(message, "scramble"):
        return
    await start_scramble_game(message.chat.id)


@app.on_message(filters.text & filters.group, group=11)
async def scramble_guess_handler(_, message: types.Message):
    if not message.text or message.text.startswith("/") or not message.from_user:
        return
    chat_id = message.chat.id
    if chat_id not in _ACTIVE_CHATS:
        if chat_id in _MISS_CHECK:
            return
        # One probe per miss window to stay correct after restart.
        now = get_now_utc()
        probe = await sessions_collection.find_one(
            {"_id": f"scramble:{chat_id}"}, {"_id": 1, "expires_at_dt": 1}
        )
        if not probe:
            _MISS_CHECK[chat_id] = True
            return
        expires_at = probe.get("expires_at_dt")
        if expires_at and expires_at.replace(tzinfo=None) <= now.replace(tzinfo=None):
            _MISS_CHECK[chat_id] = True
            return
        _mark_active(chat_id)

    now = get_now_utc()
    session = await sessions_collection.find_one(
        {
            "_id": f"scramble:{chat_id}",
            "$or": [
                {"expires_at_dt": {"$exists": False}},
                {"expires_at_dt": {"$gt": now}},
            ],
        }
    )
    if not session:
        _mark_inactive(chat_id)
        _MISS_CHECK[chat_id] = True
        return

    if time.time() - session["start_time"] > TIMEOUT + 5:
        return
    guess = normalize_answer(message.text)
    target = normalize_answer(session["target_word"])
    if guess == target:
        if not await ensure_registered_user(message):
            return

        res = await sessions_collection.delete_one(
            {"_id": f"scramble:{chat_id}", "start_time": session["start_time"]}
        )
        if res.deleted_count == 0:
            return
        _mark_inactive(chat_id)
        user_id = message.from_user.id
        await award_gamebot_shards(
            message.from_user,
            REWARD,
            extra_inc={"scramble_count": 1},
            game_key="scramble",
        )
        mention = (
            f'<a href="tg://user?id={user_id}">{html_escape(message.from_user.first_name)}</a>'
        )
        await app.send_message_safe(
            chat_id,
            f"\U0001f389 {mention} unscrambled it correctly!\n"
            f"\u2705 The word was: <b>{html_escape(session['target_word'])}</b>\n"
            f"\U0001f464 Character: <b>{html_escape(session['original_name'])}</b>\n"
            f"\U0001f4b0 <b>Reward:</b> +{REWARD} Coins",
            parse_mode=enums.ParseMode.HTML,
            reply_parameters=types.ReplyParameters(message_id=message.id),
        )
