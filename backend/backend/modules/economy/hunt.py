import asyncio
import logging
import random
import uuid
from datetime import UTC, timedelta
from typing import Any

from pyrogram import enums, filters, types
from pyrogram.handlers import CallbackQueryHandler, MessageHandler

from backend.core.cache import invalidate_user_cache
from backend.core.cache import is_on_cooldown as cache_cooldown
from backend.core.constants import CORRUPTED_EGG_CHANCE, EGG_TIERS
from backend.core.keyboard import get_webapp_button
from backend.core.tasks import run_background_task
from backend.core.utils import format_currency, get_now_utc, html_escape, reply_media_dynamic
from backend.database import user_collection
from backend.modules.progression.achievements import check_achievements
from backend.modules.progression.quests import update_quest_progress
from backend.services.eggs import (
    find_egg,
    get_egg_purify_price,
    get_egg_sell_price,
    get_egg_tier_info,
    get_incubating_count,
    get_incubation_wait_minutes,
    get_next_egg_tier,
    normalize_egg_tier,
    roll_egg_tier,
)
from backend.services.leaderboard import sync_user_to_cache
from backend.services.pass_config import (
    PASS_BENEFITS,
    apply_pass_incubation_bonus,
    get_active_pass_type,
    get_pass_incubation_slots,
)
from backend.services.progression import add_xp
from backend.services.user import add_user_set_on_insert, get_user_filter
from config import config

LOGGER = logging.getLogger(__name__)


def load_handlers(bot):

    if bot.name != "MainBot":
        return
    bot.add_handler(MessageHandler(hunt_cmd, filters.command("hunt")), group=0)
    bot.add_handler(MessageHandler(eggs_cmd, filters.command(["eggs", "hatch"])), group=0)
    bot.add_handler(
        CallbackQueryHandler(egg_page_callback, filters.regex(r"^egg_page:(-?\d+):(\d+)$")), group=0
    )
    bot.add_handler(
        CallbackQueryHandler(
            egg_incubate_callback, filters.regex(r"^egg_incubate:([^:]+):(\d+):(\d+)$")
        ),
        group=0,
    )
    bot.add_handler(
        CallbackQueryHandler(egg_hatch_callback, filters.regex(r"^egg_hatch:([^:]+):(\d+):(\d+)$")),
        group=0,
    )
    bot.add_handler(
        CallbackQueryHandler(
            egg_ask_sell_callback, filters.regex(r"^egg_ask_sell:([^:]+):(\d+):(\d+)$")
        ),
        group=0,
    )
    bot.add_handler(
        CallbackQueryHandler(
            egg_sell_callback, filters.regex(r"^egg_confirm_sell:([^:]+):(\d+):(\d+)$")
        ),
        group=0,
    )
    bot.add_handler(
        CallbackQueryHandler(egg_cancel_callback, filters.regex(r"^egg_cancel:(\d+):(\d+)$")),
        group=0,
    )
    bot.add_handler(
        CallbackQueryHandler(
            egg_purify_callback, filters.regex(r"^egg_purify:([^:]+):(\d+):(\d+)$")
        ),
        group=0,
    )
    bot.add_handler(CallbackQueryHandler(egg_noop_callback, filters.regex(r"^egg_noop$")), group=0)
    LOGGER.info(f"Registered Hunt & Egg handlers for {bot.name}")


def _hunt_context() -> dict:

    return {
        "cooldown_duration": 60,
    }


def _roll_hunt_rewards(ctx: dict, user: dict) -> tuple[int, int, list, str]:

    shards = random.randint(100, 300)
    bonus_text = ""
    pass_type = get_active_pass_type(user)
    pass_benefits = PASS_BENEFITS[pass_type]
    hunt_multiplier = pass_benefits["hunt_multiplier"]
    if hunt_multiplier > 1.0:
        pct = int((hunt_multiplier - 1.0) * 100)
        shards = int(shards * hunt_multiplier)
        bonus_text += f"\n<b>+{pct}% {pass_type.capitalize()} Coins!</b>"

    xp_gain = random.randint(10, 20)

    eggs_to_push = []
    base_drop_chance = min(80, 15 * pass_benefits["egg_drop_multiplier"])
    pass_bonus_drop = random.random() < pass_benefits.get("bonus_egg_chance", 0)
    extra_drop = pass_bonus_drop
    if random.uniform(0, 100) <= base_drop_chance or extra_drop:
        tier_key = roll_egg_tier(0.0, pass_benefits["egg_quality_bonus"])
        tier_data = EGG_TIERS.get(tier_key, EGG_TIERS["common"])
        corruption_chance = CORRUPTED_EGG_CHANCE * (
            1 - pass_benefits.get("corruption_resistance", 0)
        )
        egg_data = {
            "id": f"egg_{uuid.uuid4().hex[:12]}",
            "tier": tier_key,
            "name": tier_data["name"],
            "obtained_at": get_now_utc(),
            "status": "fresh",
            "is_corrupted": random.uniform(0, 100) <= corruption_chance,
        }
        eggs_to_push.append(egg_data)
        if extra_drop:
            bonus_tier = roll_egg_tier(0.0, pass_benefits["egg_quality_bonus"])
            bonus_tier_data = EGG_TIERS.get(bonus_tier, EGG_TIERS["common"])
            extra_egg = egg_data.copy()
            extra_egg.update(
                {
                    "id": f"egg_{uuid.uuid4().hex[:12]}",
                    "tier": bonus_tier,
                    "name": bonus_tier_data["name"],
                    "is_corrupted": random.uniform(0, 100) <= corruption_chance,
                }
            )
            eggs_to_push.append(extra_egg)
            bonus_text += f"\n<b>Bonus Egg Found!</b> ({pass_type.capitalize()})"
        if pass_type != "free":
            bonus_text += f"\n<b>{pass_type.capitalize()} Egg Luck:</b> improved drop and tier roll"
    return shards, xp_gain, eggs_to_push, bonus_text


async def hunt_cmd(bot, message: types.Message):

    user_id = message.from_user.id if message.from_user else None
    if not user_id:
        return
    LOGGER.info(f"HUNT_START: User {user_id} via {bot.name}")
    try:
        user = (
            await asyncio.wait_for(user_collection.find_one(get_user_filter(user_id)), timeout=5.0)
            or {}
        )
        ctx = _hunt_context()
        try:
            on_cd, seconds_left = await asyncio.wait_for(
                cache_cooldown("hunt", user_id, ctx["cooldown_duration"]),
                timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS,
            )
            if on_cd:
                return await message.reply_text(
                    f"Please wait <b>{seconds_left}s</b> before hunting again.",
                    parse_mode=enums.ParseMode.HTML,
                )
        except TimeoutError:
            LOGGER.warning(f"Cooldown check timed out for {user_id}. Rejecting as safe fallback.")
            return await message.reply_text(
                "System is busy. Please try hunting again in a moment.",
                parse_mode=enums.ParseMode.HTML,
            )
        msg = await message.reply_text(
            "<b>Your companion</b> is going hunting...", parse_mode=enums.ParseMode.HTML
        )
        await asyncio.sleep(2)
        shards, xp_gain, eggs_to_push, bonus_text = _roll_hunt_rewards(ctx, user)
        update_op = {"$inc": {"balance": shards}}
        if eggs_to_push:
            update_op["$push"] = {"eggs": {"$each": eggs_to_push}}
        await asyncio.wait_for(
            user_collection.update_one(
                get_user_filter(user_id), add_user_set_on_insert(update_op, user_id), upsert=True
            ),
            timeout=5.0,
        )
        run_background_task(add_xp(user_id, xp_gain, "hunt"))
        if eggs_to_push:
            run_background_task(update_quest_progress(user_id, "egg_hunter", len(eggs_to_push)))
        run_background_task(sync_user_to_cache(user_id))
        run_background_task(check_achievements(user_id))
        found_egg_desc = (
            f"<b>{html_escape(eggs_to_push[0]['name'])}</b> discovered!" if eggs_to_push else ""
        )
        shards_text = format_currency(shards)
        final_text = (
            f"<b>Hunt Complete, Collector!</b>\n\n"
            f"{'<b>Egg Found!</b>' if eggs_to_push else '<i>No eggs found this time.</i>'}\n"
            f"{found_egg_desc}\n"
            f"<b>+{shards_text}</b>{bonus_text}\n"
            f"<b>+{xp_gain} XP</b>"
        )
        await msg.edit_text(final_text, parse_mode=enums.ParseMode.HTML)
    except Exception:
        LOGGER.exception("HUNT_CRASH")
        await message.reply_text(
            "<b>Hunt failed.</b> Please try again in a moment.", parse_mode=enums.ParseMode.HTML
        )


async def eggs_cmd(bot, message: types.Message):

    user_id = message.from_user.id if message.from_user else None
    if not user_id:
        return
    await show_egg_page(message, 0, user_id)


async def _ensure_egg_document(user_id: int, eggs: list, page: int) -> dict:

    raw_egg = eggs[page]
    if isinstance(raw_egg, dict) and raw_egg.get("id"):
        return raw_egg

    raw_tier = raw_egg.get("tier", "common") if isinstance(raw_egg, dict) else raw_egg
    tier_key, tier_info = get_egg_tier_info(raw_tier)
    egg = {
        "id": f"egg_{uuid.uuid4().hex[:12]}",
        "tier": tier_key,
        "name": tier_info["name"],
        "status": raw_egg.get("status", "fresh") if isinstance(raw_egg, dict) else "fresh",
        "is_corrupted": raw_egg.get("is_corrupted", False) if isinstance(raw_egg, dict) else False,
    }
    hatch_time = raw_egg.get("hatch_time") if isinstance(raw_egg, dict) else None
    if hatch_time:
        egg["hatch_time"] = hatch_time

    await user_collection.update_one(
        {**get_user_filter(user_id), f"eggs.{page}.id": {"$exists": False}},
        {"$set": {f"eggs.{page}": egg}},
    )
    return egg


async def show_egg_page(message_or_query, page: int, user_id: int):

    user = await user_collection.find_one(get_user_filter(user_id)) or {}
    eggs = user.get("eggs", [])
    if not eggs:
        text = "<b>No eggs found!</b>\n\nUse <code>/hunt</code> to find eggs."
        if isinstance(message_or_query, types.CallbackQuery):
            return await message_or_query.message.edit_text(text, parse_mode=enums.ParseMode.HTML)
        return await message_or_query.reply_text(text, parse_mode=enums.ParseMode.HTML)
    page = page % len(eggs)
    egg = await _ensure_egg_document(user_id, eggs, page)
    raw_tier = egg.get("tier", "common")
    tier_key, tier_info = get_egg_tier_info(raw_tier)
    status = egg.get("status", "fresh")
    action_button = None
    extra_buttons = []
    status_display = ""
    corrupted_display = (
        "\n<b>⚠️ Corrupted:</b> up to 30% explosion risk at hatch!" if egg.get("is_corrupted") else ""
    )
    if status == "fresh":
        base_wait_min = get_incubation_wait_minutes(tier_key)
        wait_min = apply_pass_incubation_bonus(base_wait_min, user)
        active_incubations = get_incubating_count(eggs)
        slots = get_pass_incubation_slots(user)
        status_display = (
            f"<b>Status:</b> Not incubated\n"
            f"<b>Required:</b> {wait_min} minutes\n"
            f"<b>Incubators:</b> {active_incubations}/{slots}"
        )
        action_button = types.InlineKeyboardButton(
            "Start Incubation", callback_data=f"egg_incubate:{egg['id']}:{user_id}:{page}"
        )
        sell_price = get_egg_sell_price(tier_key)
        extra_buttons.append(
            types.InlineKeyboardButton(
                f"Sell ({sell_price:,} 🪙)",
                callback_data=f"egg_ask_sell:{egg['id']}:{user_id}:{page}",
            )
        )
        if egg.get("is_corrupted"):
            purify_price = get_egg_purify_price(tier_key)
            extra_buttons.append(
                types.InlineKeyboardButton(
                    f"Purify ({purify_price:,} 🪙)",
                    callback_data=f"egg_purify:{egg['id']}:{user_id}:{page}",
                )
            )
    elif status == "incubating":
        hatch_time = egg.get("hatch_time")
        if hatch_time:
            if hatch_time.tzinfo is None:
                hatch_time = hatch_time.replace(tzinfo=UTC)
            now = get_now_utc()
            if now < hatch_time:
                remaining = hatch_time - now
                mins_left = int(remaining.total_seconds() / 60)
                status_display = f"<b>Status:</b> Incubating\n<b>Time Left:</b> {mins_left} minutes"
                action_button = types.InlineKeyboardButton(
                    "Incubating...", callback_data="egg_noop"
                )
            else:
                status_display = "<b>Status:</b> Ready to hatch!"
                action_button = types.InlineKeyboardButton(
                    "Hatch Egg", callback_data=f"egg_hatch:{egg['id']}:{user_id}:{page}"
                )
    text = (
        f"<b>Collector Stash</b>\n\n"
        f"<b>{html_escape(egg.get('name', tier_info['name']))}</b>\n"
        f"{status_display}{corrupted_display}\n\n"
        f"<i>Egg {page + 1} of {len(eggs)}</i>"
    )
    buttons = []
    if len(eggs) > 1:
        buttons.append(
            [
                types.InlineKeyboardButton("Prev", callback_data=f"egg_page:{page - 1}:{user_id}"),
                types.InlineKeyboardButton(f"{page + 1}/{len(eggs)}", callback_data="egg_noop"),
                types.InlineKeyboardButton("Next", callback_data=f"egg_page:{page + 1}:{user_id}"),
            ]
        )
    if action_button:
        buttons.append([action_button])
    if extra_buttons:
        buttons.append(extra_buttons)
    if isinstance(message_or_query, types.CallbackQuery):
        is_private = message_or_query.message.chat.type == enums.ChatType.PRIVATE
    else:
        is_private = message_or_query.chat.type == enums.ChatType.PRIVATE
    webapp_btn = get_webapp_button(is_private, path="#incubation")
    if webapp_btn:
        buttons.append([webapp_btn])
    buttons.append([types.InlineKeyboardButton("Back to Hub", callback_data="hub_main")])
    markup = types.InlineKeyboardMarkup(buttons)
    try:
        if isinstance(message_or_query, types.CallbackQuery):
            await message_or_query.message.edit_text(
                text, parse_mode=enums.ParseMode.HTML, reply_markup=markup
            )
        else:
            await message_or_query.reply_text(
                text, parse_mode=enums.ParseMode.HTML, reply_markup=markup
            )
    except Exception as e:
        LOGGER.debug(f"Egg UI error: {e}")


async def egg_page_callback(_, query: types.CallbackQuery):
    data = query.data.split(":")
    page, owner_id = int(data[1]), int(data[2])
    if query.from_user.id != owner_id:
        return await query.answer("Not your inventory!", show_alert=True)
    await query.answer()
    await show_egg_page(query, page, owner_id)


async def egg_incubate_callback(_, query: types.CallbackQuery):
    data = query.data.split(":")
    egg_id, owner_id = data[1], int(data[2])
    page = int(data[3])
    if query.from_user.id != owner_id:
        return await query.answer("Not your egg!", show_alert=True)
    user = await user_collection.find_one(get_user_filter(owner_id)) or {}
    eggs = user.get("eggs", [])
    egg = find_egg(eggs, egg_id)
    if not egg:
        return await query.answer("Egg not found!")
    if egg.get("status", "fresh") != "fresh":
        return await query.answer("This egg is already incubating or hatched.", show_alert=True)
    active_incubations = get_incubating_count(eggs)
    slots = get_pass_incubation_slots(user)
    if active_incubations >= slots:
        return await query.answer(
            f"All incubators are busy ({active_incubations}/{slots}).", show_alert=True
        )
    raw_tier = egg.get("tier", "common") if isinstance(egg, dict) else egg
    tier_key = normalize_egg_tier(raw_tier)
    base_wait_min = get_incubation_wait_minutes(tier_key)
    wait_min = apply_pass_incubation_bonus(base_wait_min, user)
    ready_time = get_now_utc() + timedelta(minutes=wait_min)
    incubate_filter = get_user_filter(owner_id)
    incubate_filter["eggs"] = {"$elemMatch": {"id": egg_id, "status": "fresh"}}

    incubate_filter["$expr"] = {
        "$lt": [
            {
                "$size": {
                    "$filter": {
                        "input": {"$ifNull": ["$eggs", []]},
                        "as": "e",
                        "cond": {"$eq": ["$$e.status", "incubating"]},
                    }
                }
            },
            slots,
        ]
    }
    result = await user_collection.update_one(
        incubate_filter,
        {
            "$set": {
                "eggs.$.status": "incubating",
                "eggs.$.hatch_time": ready_time,
                "eggs.$.incubation_started_at": get_now_utc(),
                "eggs.$.incubation_base_minutes": base_wait_min,
                "eggs.$.incubation_minutes": wait_min,
                "eggs.$.incubation_pass_type": get_active_pass_type(user),
            }
        },
    )
    if result.modified_count == 0:
        return await query.answer("This egg was already handled.", show_alert=True)
    await sync_user_to_cache(owner_id)
    await invalidate_user_cache(owner_id)
    await query.answer(f"Incubation started! Ready in {wait_min}m.", show_alert=True)
    await show_egg_page(query, page, owner_id)


async def egg_hatch_callback(_, query: types.CallbackQuery):
    data = query.data.split(":")
    egg_id, owner_id = data[1], int(data[2])
    if query.from_user.id != owner_id:
        return await query.answer("Not your egg!", show_alert=True)
    user = await user_collection.find_one(get_user_filter(owner_id)) or {}
    eggs = user.get("eggs", [])
    egg = find_egg(eggs, egg_id)
    if not egg:
        return await query.answer("Egg not found!")
    if egg.get("status") != "incubating":
        return await query.answer("Not ready to hatch!")
    hatch_time = egg.get("hatch_time")
    if hatch_time:
        if hatch_time.tzinfo is None:
            hatch_time = hatch_time.replace(tzinfo=UTC)
        if get_now_utc() < hatch_time:
            return await query.answer("Still incubating!")
    success, result = await process_egg_hatch(owner_id, egg)
    if not success:
        return await query.answer(result, show_alert=True)
    character = result
    caption = (
        f"🐣 <b>Egg Hatched!</b>\n\n"
        f"<b>Name:</b> {html_escape(character['name'])}\n"
        f"<b>Anime:</b> {html_escape(character['anime'])}"
    )
    await query.answer("Hatched!", show_alert=True)
    try:
        await query.message.delete()
    except Exception as e:
        LOGGER.debug(f"Could not delete egg message: {e}")
    await reply_media_dynamic(
        query.message, character["img_url"], caption=caption, parse_mode=enums.ParseMode.HTML
    )


async def process_egg_hatch(user_id: int, egg: dict) -> tuple[bool, Any]:

    try:
        user = (
            await user_collection.find_one(
                get_user_filter(user_id), {"pass_type": 1, "pass_entitlements": 1, "season": 1}
            )
            or {}
        )
        pass_type = get_active_pass_type(user)
        pass_benefits = PASS_BENEFITS[pass_type]
        corruption_explosion_chance = 0.3 * (1 - pass_benefits.get("corruption_resistance", 0))
        if egg.get("is_corrupted", False) and random.random() < corruption_explosion_chance:
            await user_collection.update_one(
                get_user_filter(user_id), {"$pull": {"eggs": {"id": egg["id"]}}}
            )
            await sync_user_to_cache(user_id)
            await invalidate_user_cache(user_id)
            return False, "💥 The egg exploded! It was corrupted."
        _, tier_info = get_egg_tier_info(egg.get("tier", "common"))
        from backend.services.waifu import sample_character

        character = await sample_character(user_id)
        if not character:
            return False, "Egg was empty! No characters are available right now."
        hatch_filter = get_user_filter(user_id)

        hatch_filter["eggs"] = {"$elemMatch": {"id": egg["id"], "status": "incubating"}}
        result = await user_collection.update_one(
            hatch_filter,
            {
                "$pull": {"eggs": {"id": egg["id"]}},
                "$push": {"characters": character},
                "$inc": {"char_count": 1, "hatch_count": 1},
            },
        )
        if result.modified_count == 0:
            return False, "This egg has already hatched!"
        hatch_xp = 15 + (int(tier_info.get("rank", 0)) * 5)
        await add_xp(user_id, hatch_xp, "egg_hatch")
        run_background_task(update_quest_progress(user_id, "egg_hatcher", 1))
        run_background_task(update_quest_progress(user_id, "weekly_hatcher", 1))
        run_background_task(update_quest_progress(user_id, "pass_hatcher", 1))
        run_background_task(check_achievements(user_id))

        await sync_user_to_cache(user_id)
        await invalidate_user_cache(user_id)
        return True, character
    except Exception as e:
        LOGGER.error(f"process_egg_hatch error: {e}")
        return False, f"Error: {e!s}"


async def process_egg_sell(user_id: int, egg_id: str) -> tuple[bool, str, int]:

    user = await user_collection.find_one(get_user_filter(user_id), {"eggs": 1}) or {}
    egg = find_egg(user.get("eggs", []), egg_id)
    if not egg:
        return False, "Egg not found!", 0
    if egg.get("status", "fresh") != "fresh":
        return False, "Only fresh eggs can be sold.", 0
    price = get_egg_sell_price(egg.get("tier", "common"))

    result = await user_collection.update_one(
        {**get_user_filter(user_id), "eggs": {"$elemMatch": {"id": egg_id, "status": "fresh"}}},
        {"$pull": {"eggs": {"id": egg_id}}, "$inc": {"balance": price}},
    )
    if result.modified_count == 0:
        return False, "This egg was already handled.", 0
    run_background_task(sync_user_to_cache(user_id))
    run_background_task(invalidate_user_cache(user_id))
    return True, f"Sold for {price:,} 🪙!", price


async def process_egg_purify(user_id: int, egg_id: str) -> tuple[bool, str]:

    user = await user_collection.find_one(get_user_filter(user_id), {"eggs": 1, "balance": 1}) or {}
    egg = find_egg(user.get("eggs", []), egg_id)
    if not egg:
        return False, "Egg not found!"
    if not egg.get("is_corrupted", False):
        return False, "This egg is not corrupted."
    price = get_egg_purify_price(egg.get("tier", "common"))
    balance = user.get("balance", 0)
    if balance < price:
        return False, f"Purification costs {price:,} 🪙. You have {balance:,} 🪙."

    result = await user_collection.update_one(
        {
            **get_user_filter(user_id),
            "eggs": {"$elemMatch": {"id": egg_id, "is_corrupted": True}},
            "balance": {"$gte": price},
        },
        {"$set": {"eggs.$.is_corrupted": False}, "$inc": {"balance": -price}},
    )
    if result.modified_count == 0:
        return False, "This egg was already handled."
    run_background_task(sync_user_to_cache(user_id))
    run_background_task(invalidate_user_cache(user_id))
    return True, f"Purified for {price:,} 🪙! Safe to incubate."


async def process_egg_fusion(user_id: int, raw_tier) -> tuple[bool, str]:

    tier_key, tier_info = get_egg_tier_info(raw_tier)
    next_tier = get_next_egg_tier(tier_key)
    if not next_tier:
        return False, "Celestial eggs are already the highest tier!"
    next_info = EGG_TIERS[next_tier]
    user = await user_collection.find_one(get_user_filter(user_id), {"eggs": 1}) or {}
    fuse_ids = [
        e["id"]
        for e in user.get("eggs", [])
        if isinstance(e, dict)
        and e.get("id")
        and normalize_egg_tier(e.get("tier", "common")) == tier_key
        and e.get("status", "fresh") == "fresh"
        and not e.get("is_corrupted", False)
    ][:3]
    if len(fuse_ids) < 3:
        return (
            False,
            f"You need 3 clean fresh {tier_info['name']}s to fuse (you have {len(fuse_ids)}).",
        )
    new_egg = {
        "id": f"egg_{uuid.uuid4().hex[:12]}",
        "tier": next_tier,
        "name": next_info["name"],
        "obtained_at": get_now_utc(),
        "status": "fresh",
        "is_corrupted": False,
    }

    result = await user_collection.update_one(
        {
            **get_user_filter(user_id),
            "$expr": {
                "$eq": [
                    {
                        "$size": {
                            "$filter": {
                                "input": {"$ifNull": ["$eggs", []]},
                                "as": "e",
                                "cond": {
                                    "$and": [
                                        {"$in": ["$$e.id", fuse_ids]},
                                        {"$eq": [{"$ifNull": ["$$e.status", "fresh"]}, "fresh"]},
                                        {"$ne": [{"$ifNull": ["$$e.is_corrupted", False]}, True]},
                                    ]
                                },
                            }
                        },
                    },
                    3,
                ]
            },
        },
        {"$pull": {"eggs": {"id": {"$in": fuse_ids}}}, "$push": {"eggs": new_egg}},
    )
    if result.modified_count == 0:
        return False, "Not enough fresh eggs (they may have started incubating)."
    run_background_task(sync_user_to_cache(user_id))
    run_background_task(invalidate_user_cache(user_id))
    return True, f"Fused 3× {tier_info['name']} into a {next_info['name']}!"


async def _run_egg_action(
    query: types.CallbackQuery, page: int, owner_id: int, noun: str, process, *process_args
):

    if query.from_user.id != owner_id:
        return await query.answer(f"Not your {noun}!", show_alert=True)
    result = await process(owner_id, *process_args)
    success, msg = result[0], result[1]
    await query.answer(msg, show_alert=not success)
    if success:
        await show_egg_page(query, page, owner_id)


async def egg_ask_sell_callback(_, query: types.CallbackQuery):
    _, egg_id, owner_id, page = query.data.split(":")
    if query.from_user.id != int(owner_id):
        return await query.answer("Not your egg!", show_alert=True)
    user = await user_collection.find_one(get_user_filter(int(owner_id)), {"eggs": 1}) or {}
    egg = find_egg(user.get("eggs", []), egg_id)
    if not egg:
        return await query.answer("Egg not found!", show_alert=True)
    price = get_egg_sell_price(normalize_egg_tier(egg.get("tier", "common")))
    await query.answer()
    markup = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    "Confirm", callback_data=f"egg_confirm_sell:{egg_id}:{owner_id}:{page}"
                ),
                types.InlineKeyboardButton(
                    "Cancel", callback_data=f"egg_cancel:{owner_id}:{page}"
                ),
            ]
        ]
    )
    await query.message.edit_text(
        f"Sell this egg for <b>{price:,} 🪙</b>? This cannot be undone.",
        parse_mode=enums.ParseMode.HTML,
        reply_markup=markup,
    )


async def egg_cancel_callback(_, query: types.CallbackQuery):
    _, owner_id, page = query.data.split(":")
    if query.from_user.id != int(owner_id):
        return await query.answer("Not yours!", show_alert=True)
    await query.answer("Cancelled.")
    await show_egg_page(query, int(page), int(owner_id))


async def egg_sell_callback(_, query: types.CallbackQuery):
    _, egg_id, owner_id, page = query.data.split(":")
    await _run_egg_action(query, int(page), int(owner_id), "egg", process_egg_sell, egg_id)


async def egg_purify_callback(_, query: types.CallbackQuery):
    _, egg_id, owner_id, page = query.data.split(":")
    await _run_egg_action(query, int(page), int(owner_id), "egg", process_egg_purify, egg_id)


async def egg_noop_callback(_, query: types.CallbackQuery):
    await query.answer()
