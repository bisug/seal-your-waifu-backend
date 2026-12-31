from datetime import UTC, datetime, timedelta

from pymongo.errors import DuplicateKeyError
from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.cache import (
    get_daily_date,
    get_weekly_date,
    invalidate_user_cache,
    set_daily_date,
    set_weekly_date,
)
from backend.core.utils import get_user_id_query, handle_errors, html_escape, reply_media_dynamic
from backend.database import user_collection
from backend.services.leaderboard import sync_user_to_cache
from backend.services.pass_config import PASS_BENEFITS, get_active_pass_type
from backend.services.roles import apply_role_bonus
from backend.services.user import add_user_set_on_insert, get_user_data
from backend.services.waifu import sample_claim_character
from config import config

STREAK_REWARDS = frozendict({1: 100, 2: 200, 3: 300, 4: 400, 5: 500, 6: 600, 7: 1000})


def _claim_time(value: str | datetime | None) -> datetime | None:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


@app.on_message(filters.command("daily"))
@handle_errors
async def daily_command_handler(_, message: types.Message):

    in_main = message.chat.id == config.MAIN_GROUP_ID
    reward_mult = 1.0 if in_main else 0.6
    pm_note = "" if in_main else "\n\n<i>Tip: claim /daily in the main group for full rewards!</i>"
    user_id = message.from_user.id
    user = await get_user_data(user_id)
    user = user or {}
    now = datetime.now(UTC)
    now_stamp = now.isoformat()
    last_claim_date = await get_daily_date(user_id)
    if last_claim_date is None:
        last_claim_date = user.get("last_daily_date")
    last_claim = _claim_time(last_claim_date)
    if last_claim and now - last_claim < timedelta(days=1):
        return await message.reply_text(
            "You've already claimed your daily reward today!", parse_mode=enums.ParseMode.HTML
        )
    streak = user.get("daily_streak", 0)
    yesterday = (now - timedelta(days=1)).date()
    if last_claim and last_claim.date() == yesterday:
        streak += 1
    else:
        streak = 1

    if streak > 7:
        streak = 1
    reward_streak = min(streak, 7)
    reward_coins = STREAK_REWARDS.get(reward_streak, 100)
    pass_type = get_active_pass_type(user)
    multiplier = PASS_BENEFITS[pass_type]["daily_multiplier"]
    base_coins = reward_coins
    reward_coins = int(base_coins * multiplier * reward_mult)
    bonus_coins = reward_coins - base_coins

    pass_bonus_text = (
        f"\n<b>Pass Bonus:</b> +{bonus_coins} 🪙" if multiplier > 1.0 and bonus_coins > 0 else ""
    )
    reward_coins, staff_bonus = apply_role_bonus(user_id, reward_coins, "daily_bonus_percent")
    staff_bonus_text = f"\n<b>Staff Bonus:</b> +{staff_bonus} 🪙" if staff_bonus else ""
    char = await sample_claim_character(user_id)
    if not char:
        return await message.reply_text(
            "No characters available currently.", parse_mode=enums.ParseMode.HTML
        )
    claim_filter = get_user_id_query(user_id)
    claim_filter["$or"] = [
        {"last_daily_date": {"$exists": False}},
        {"last_daily_date": {"$lt": (now - timedelta(days=1)).isoformat()}},
    ]
    try:
        claim_result = await user_collection.update_one(
            claim_filter,
            add_user_set_on_insert(
                {
                    "$set": {"last_daily_date": now_stamp, "daily_streak": streak},
                    "$inc": {"balance": reward_coins, "char_count": 1, "version": 1},
                    "$push": {"characters": char},
                    "$setOnInsert": {"id": user_id},
                },
                user_id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            ),
            upsert=True,
        )
    except DuplicateKeyError:
        return await message.reply_text(
            "You've already claimed your daily reward today!", parse_mode=enums.ParseMode.HTML
        )
    if claim_result.modified_count == 0 and claim_result.upserted_id is None:
        return await message.reply_text(
            "You've already claimed your daily reward today!", parse_mode=enums.ParseMode.HTML
        )
    await set_daily_date(user_id, now_stamp)
    await invalidate_user_cache(user_id)
    await sync_user_to_cache(user_id)
    caption = (
        f'<a href="tg://user?id={message.from_user.id}">{html_escape(message.from_user.first_name)}</a> claimed their daily reward!\n\n'
        f"<b>Character:</b> {html_escape(char['name'])}\n"
        f"<b>Anime:</b> {html_escape(char['anime'])}\n\n"
        f"<b>Coins:</b> +{reward_coins} 🪙{pass_bonus_text}{staff_bonus_text}\n"
        f"<b>Streak:</b> {streak}/7 Days{pm_note}"
    )

    bonus_btn = types.InlineKeyboardButton(
        "🎁 Claim Bonus",
        url=f"https://t.me/{config.BOT_USERNAME}?start=bonus",
    )
    markup = types.InlineKeyboardMarkup([[bonus_btn]])
    await reply_media_dynamic(
        message,
        char["img_url"],
        caption=caption,
        reply_markup=markup,
        parse_mode=enums.ParseMode.HTML,
    )


@app.on_message(filters.command("weekly"))
@handle_errors
async def weekly_command_handler(_, message: types.Message):

    in_main = message.chat.id == config.MAIN_GROUP_ID
    reward_mult = 1.0 if in_main else 0.6
    pm_note = "" if in_main else "\n\n<i>Tip: claim /weekly in the main group for full rewards!</i>"
    user_id = message.from_user.id
    user = await get_user_data(user_id)
    user = user or {}
    now = datetime.now(UTC)
    now_str = now.isoformat()
    last_weekly_cached = await get_weekly_date(user_id)
    last_weekly = last_weekly_cached or user.get("last_weekly_date")
    last_date = _claim_time(last_weekly)
    if last_date and now - last_date < timedelta(days=7):
        remaining = max(
            1, int((timedelta(days=7) - (now - last_date)).total_seconds() // 86400) + 1
        )
        return await message.reply_text(
            f"You can claim your weekly reward again in {remaining} days.",
            parse_mode=enums.ParseMode.HTML,
        )
    pass_type = get_active_pass_type(user)
    multiplier = PASS_BENEFITS[pass_type]["weekly_multiplier"]
    base_coins = 2000
    reward_coins = int(base_coins * multiplier * reward_mult)
    xp_reward = int(500 * PASS_BENEFITS[pass_type]["xp_multiplier"])
    bonus_coins = reward_coins - base_coins
    pass_bonus_text = (
        f"\n(+{bonus_coins} Pass Bonus)" if multiplier > 1.0 and bonus_coins > 0 else ""
    )
    reward_coins, staff_coin_bonus = apply_role_bonus(user_id, reward_coins, "weekly_bonus_percent")
    xp_reward, staff_xp_bonus = apply_role_bonus(user_id, xp_reward, "weekly_xp_bonus_percent")
    staff_coin_text = f"\n(+{staff_coin_bonus:,} Staff Bonus)" if staff_coin_bonus else ""
    staff_xp_text = f"\n(+{staff_xp_bonus:,} Staff XP)" if staff_xp_bonus else ""
    weekly_filter = get_user_id_query(user_id)
    weekly_filter["$or"] = [
        {"last_weekly_date": {"$exists": False}},
        {"last_weekly_date": {"$lt": (now - timedelta(days=7)).isoformat()}},
    ]
    try:
        weekly_result = await user_collection.update_one(
            weekly_filter,
            add_user_set_on_insert(
                {
                    "$set": {"last_weekly_date": now_str},
                    "$inc": {"balance": reward_coins, "version": 1},
                },
                user_id,
                first_name=message.from_user.first_name,
                last_name=message.from_user.last_name,
                username=message.from_user.username,
            ),
            upsert=True,
        )
    except DuplicateKeyError:
        return await message.reply_text(
            "You have already claimed this weekly reward.", parse_mode=enums.ParseMode.HTML
        )
    if weekly_result.modified_count == 0 and weekly_result.upserted_id is None:
        return await message.reply_text(
            "You have already claimed this weekly reward.", parse_mode=enums.ParseMode.HTML
        )
    await set_weekly_date(user_id, now_str)
    await invalidate_user_cache(user_id)
    await sync_user_to_cache(user_id)
    from backend.services.progression import add_xp

    await add_xp(user_id, xp_reward, "weekly_claim")
    await message.reply_text(
        f"<b>Weekly Reward Claimed!</b>\n\n"
        f"<b>Coins:</b> +{reward_coins} 🪙{pass_bonus_text}{staff_coin_text}\n"
        f"<b>XP:</b> +{xp_reward} XP{staff_xp_text}\n"
        f"Come back in 7 days!{pm_note}",
        parse_mode=enums.ParseMode.HTML,
    )
