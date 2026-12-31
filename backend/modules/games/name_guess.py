import re
from datetime import timedelta

from cachetools import TTLCache
from pymongo import ReturnDocument
from pyrogram import enums, filters, types

from bots.main import app
from core.tasks import run_background_task
from core.utils import get_now_utc, html_escape
from database import collection, sessions_collection
from modules.games.common import (
    award_gamebot_shards,
    enforce_game_cooldown,
    ensure_gamebot_ready,
    ensure_registered_user,
)
from services.waifu import get_character_image

NGUESS_TTL = timedelta(minutes=5)
NAME_GUESS_BASE_REWARD = 125
NAME_GUESS_PLAYER_BONUS = 25
NAME_GUESS_MAX_REWARD = 300
NAME_GUESS_MID_MILESTONE_BONUS = 1_500
NAME_GUESS_ELITE_MILESTONE_BONUS = 3_000
# Skip DB lookups for chats with no active nguess (refreshed on miss).
_ACTIVE_CHATS: TTLCache[int, bool] = TTLCache(
    maxsize=10000, ttl=int(NGUESS_TTL.total_seconds()) + 30
)
_MISS_CHECK: TTLCache[int, bool] = TTLCache(maxsize=10000, ttl=90)


def _mark_active(chat_id: int) -> None:
    _ACTIVE_CHATS[chat_id] = True
    _MISS_CHECK.pop(chat_id, None)


def _mark_inactive(chat_id: int) -> None:
    _ACTIVE_CHATS.pop(chat_id, None)


async def start_nguess_game(chat_id):

    cursor = await collection.aggregate([{"$sample": {"size": 1}}])
    res = await cursor.to_list(length=1)
    if not res:
        return await app.send_message_safe(
            chat_id,
            text=html_escape("No characters available for a guess."),
            auto_delete=300,
        )
    char = res[0]

    await sessions_collection.update_one(
        {"_id": f"nguess:{chat_id}"},
        {
            "$set": {
                "char": char,
                "players": [],
                "expires_at_dt": get_now_utc() + NGUESS_TTL,
            },
            "$unset": {
                "winner_id": "",
                "answered_at_dt": "",
            },
        },
        upsert=True,
    )
    _mark_active(chat_id)
    anime_name = char["anime"]
    briefing = f"Identify this character from the series <b>{html_escape(anime_name)}</b>"
    char_img = get_character_image(char)
    sent = await app.send_media_safe(
        chat_id,
        media_url=char_img,
        caption=briefing,
        parse_mode=enums.ParseMode.HTML,
        auto_delete=300,
    )
    if not sent:
        await sessions_collection.delete_one({"_id": f"nguess:{chat_id}"})
        _mark_inactive(chat_id)
        await app.send_message_safe(
            chat_id, text=html_escape("CRITICAL FAILURE: Transponder link lost."), auto_delete=300
        )


def get_name_variants(name: str):

    name = name.lower().strip()
    parts = re.split(r"\s+", name)
    variants = {name}
    for part in parts:
        if len(part) > 2:
            variants.add(part)
    return variants


@app.on_message(filters.command("nguess"))
async def nguess_start_handler(_, message: types.Message):
    chat_id = message.chat.id
    if not await ensure_gamebot_ready(message):
        return
    if await enforce_game_cooldown(message, "nguess"):
        return

    await start_nguess_game(chat_id)


def _open_session_filter(chat_id: int, now) -> dict:

    return {
        "_id": f"nguess:{chat_id}",
        "$or": [
            {"expires_at_dt": {"$exists": False}},
            {"expires_at_dt": {"$gt": now}},
        ],
        "winner_id": {"$in": [None]},
    }


def _claim_filter(chat_id: int, now, char: dict) -> dict:

    claim = _open_session_filter(chat_id, now)
    if char.get("id") is not None:
        claim["char.id"] = char.get("id")
    else:
        claim["char.name"] = char.get("name")
    return claim


async def _try_claim(message: types.Message, chat_id: int, now, char: dict):

    return await sessions_collection.find_one_and_update(
        _claim_filter(chat_id, now, char),
        {
            "$set": {
                "winner_id": message.from_user.id,
                "answered_at_dt": now,
            },
            "$addToSet": {"players": message.from_user.id},
        },
        return_document=ReturnDocument.AFTER,
    )


async def _milestone_bonus() -> tuple[int, str, int]:

    stats = await sessions_collection.find_one_and_update(
        {"id": "nguess_global_stats"},
        {"$inc": {"total_guesses": 1}},
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    total_guesses = stats.get("total_guesses", 1)
    if total_guesses % 100 == 0:
        bonus = NAME_GUESS_ELITE_MILESTONE_BONUS
        text = f"\n\n<b>ELITE MILESTONE ACHIEVED</b>\nYou are the {total_guesses}th guesser! Granted {bonus:,} bonus Coins."
    elif total_guesses % 100 == 50:
        bonus = NAME_GUESS_MID_MILESTONE_BONUS
        text = f"\n\n<b>MILESTONE REACHED</b>\nYou are the {total_guesses}th guesser! Granted {bonus:,} bonus Coins."
    else:
        return 0, "", total_guesses
    return bonus, text, total_guesses


@app.on_message(
    filters.text & filters.group & ~filters.command(["nguess", "top", "ctop"]), group=10
)
async def nguess_check_handler(_, message: types.Message):
    if not message.from_user or not message.text or message.text.startswith("/"):
        return
    chat_id = message.chat.id
    if chat_id not in _ACTIVE_CHATS:
        if chat_id in _MISS_CHECK:
            return
        # One probe per miss window to stay correct after restart.
        probe = await sessions_collection.find_one(
            {"_id": f"nguess:{chat_id}"}, {"_id": 1, "expires_at_dt": 1}
        )
        if not probe:
            _MISS_CHECK[chat_id] = True
            return
        expires_at = probe.get("expires_at_dt")
        if expires_at and expires_at.replace(tzinfo=None) <= get_now_utc().replace(tzinfo=None):
            _MISS_CHECK[chat_id] = True
            return
        _mark_active(chat_id)
    now = get_now_utc()
    session = await sessions_collection.find_one(_open_session_filter(chat_id, now))
    if not session:
        _mark_inactive(chat_id)
        _MISS_CHECK[chat_id] = True
        return
    guess = message.text.lower().strip()
    char = session["char"]
    if guess not in get_name_variants(char["name"]):
        await sessions_collection.update_one(
            {"_id": f"nguess:{chat_id}"},
            {"$addToSet": {"players": message.from_user.id}},
        )
        return

    if not await ensure_registered_user(message):
        return
    claimed = await _try_claim(message, chat_id, now, char)
    if not claimed:
        return

    player_count = len(claimed.get("players", []))
    reward = min(
        NAME_GUESS_BASE_REWARD + (player_count - 1) * NAME_GUESS_PLAYER_BONUS,
        NAME_GUESS_MAX_REWARD,
    )
    bonus, milestone_text, total_guesses = await _milestone_bonus()
    total_reward = reward + bonus
    await award_gamebot_shards(
        message.from_user,
        total_reward,
        extra_inc={"guess_count": 1},
        game_key="name_guess",
    )

    from modules.progression.achievements import check_achievements
    from modules.progression.quests import update_quest_progress

    run_background_task(update_quest_progress(message.from_user.id, "guesser", 1))
    run_background_task(update_quest_progress(message.from_user.id, "weekly_guesser", 1))
    run_background_task(check_achievements(message.from_user.id))

    await sessions_collection.delete_one(
        {"_id": f"nguess:{chat_id}", "winner_id": message.from_user.id}
    )
    _mark_inactive(chat_id)
    display_progress = total_guesses % 100 if total_guesses % 100 != 0 else 100
    mention = f'<a href="tg://user?id={message.from_user.id}">{html_escape(message.from_user.first_name)}</a>'
    target_name = html_escape(char["name"])
    success_msg = (
        f"✅ {mention} identified <b>{target_name}</b>!\n"
        f"💰 <b>Bounty:</b> +{reward} Coins\n"
        f"📈 <b>Progress:</b> {display_progress}/100{milestone_text}"
    )
    await app.send_message_safe(
        chat_id, text=success_msg, parse_mode=enums.ParseMode.HTML, auto_delete=300
    )

    await start_nguess_game(chat_id)
