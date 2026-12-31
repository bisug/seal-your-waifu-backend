from pymongo import ReturnDocument
from pyrogram import types

from bots.main import app
from config import config
from core.cache import get_cached_user, is_on_cooldown
from core.utils import check_member_requirement, html_escape, reply_ephemeral
from database import sessions_collection, user_collection
from services.leaderboard import sync_user_to_cache
from services.user import add_user_set_on_insert, get_user_filter

GAME_COOLDOWN_SECONDS = 60


async def enforce_game_cooldown(message: types.Message, game: str) -> bool:
    on_cooldown, remaining = await is_on_cooldown(
        f"gamebot_{game}", message.from_user.id, GAME_COOLDOWN_SECONDS
    )
    if on_cooldown:
        await reply_ephemeral(message, f"⏳ Wait {remaining}s before playing {game} again.")
    return on_cooldown


async def send_requirement_failure(message: types.Message, reason: str, count: int = 0):
    if reason == "group_only":
        text = "<b>Group only.</b> Games work in group chats."
    elif reason == "member_count":
        text = (
            "<b>Not enough members.</b> This chat needs at least "
            "<b>50 members</b> to play games.\n\n"
            f"Current count: <code>{count}</code>"
        )
    else:
        text = "<b>Bot access needed.</b> I need proper access in this chat to run games."
    await reply_ephemeral(message, text)


async def ensure_registered_user(message: types.Message) -> bool:
    user = message.from_user
    cached = await get_cached_user(user.id)
    if cached is not None:
        return True

    db_user = await user_collection.find_one(get_user_filter(user.id), {"id": 1})
    if db_user:
        return True

    markup = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    "🚀 Start Bot in DM",
                    url=f"https://t.me/{config.BOT_USERNAME}?start=true",
                )
            ]
        ]
    )
    text = (
        "❌ <b>Access Denied!</b>\n\n"
        f"<a href='tg://user?id={user.id}'>{html_escape(user.first_name)}</a>, "
        "you must start the bot in private messages first to play and earn shards!"
    )
    await reply_ephemeral(message, text, reply_markup=markup)
    return False


async def ensure_gamebot_ready(message: types.Message, *, require_registered: bool = True) -> bool:

    if not message.from_user:
        return False

    meets_req, reason, count = await check_member_requirement(app, message.chat)
    if not meets_req:
        await send_requirement_failure(message, reason, count)
        return False

    if require_registered:
        return await ensure_registered_user(message)
    return True


async def award_gamebot_shards(
    user: types.User,
    amount: int,
    *,
    extra_inc: dict | None = None,
    game_key: str | None = None,
) -> dict:

    inc = {"balance": int(amount), "gamebot_earned": int(amount), "gamebot_wins": 1, "version": 1}
    if extra_inc:
        inc.update({key: int(value) for key, value in extra_inc.items()})

    update = {
        "$set": {
            "first_name": user.first_name,
            "last_name": user.last_name,
            "username": user.username,
        },
        "$inc": inc,
    }
    updated = await user_collection.find_one_and_update(
        get_user_filter(user.id),
        add_user_set_on_insert(
            update,
            user.id,
            first_name=user.first_name,
            last_name=user.last_name,
            username=user.username,
        ),
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )

    if game_key:
        await sessions_collection.update_one(
            {"id": "gamebot_global_stats"},
            {"$inc": {f"{game_key}_wins": 1, "total_rewards": int(amount)}},
            upsert=True,
        )

    await sync_user_to_cache(user.id, updated)
    from services.leaderboard import mark_leaderboard_dirty

    mark_leaderboard_dirty(["games", "shards"])
    return updated or {}
