import asyncio
import logging

from pyrogram import enums, filters, types
from pyrogram.handlers import CallbackQueryHandler, MessageHandler

from backend.core.cache import invalidate_user_cache
from backend.core.constants import SELL_CHARACTER_PRICE
from backend.core.utils import get_user_id_query, handle_errors, html_escape, safe_numeric_id
from backend.database import user_collection
from backend.services.leaderboard import sync_user_to_cache
from backend.services.roles import apply_role_bonus
from backend.services.user import get_user_data

LOGGER = logging.getLogger(__name__)


def load_handlers(bot):

    if bot.name != "MainBot":
        return
    bot.add_handler(MessageHandler(sell_handler, filters.command("sell")), group=0)
    bot.add_handler(CallbackQueryHandler(sell_callback_handler, filters.regex(r"^sell_")), group=0)
    LOGGER.info(f"Registered Sell handlers for {bot.name}")


def get_sell_price(user_id: int | None = None) -> int:
    return get_sell_price_details(user_id)[0]


def get_sell_price_details(user_id: int | None = None) -> tuple[int, int]:
    if user_id is None:
        return SELL_CHARACTER_PRICE, 0
    return apply_role_bonus(user_id, SELL_CHARACTER_PRICE, "sell_bonus_percent")


async def sell_character_from_user(user_id: int, char_id: str):
    for _ in range(3):
        user = await user_collection.find_one(get_user_id_query(user_id))
        if not user or not user.get("characters"):
            return None

        chars = user["characters"]
        idx_to_remove = next(
            (i for i, c in enumerate(chars) if str(c.get("id")) == str(char_id)), -1
        )
        if idx_to_remove == -1:
            return None

        char = chars[idx_to_remove]

        locked_set = {str(i) for i in (user.get("locked") or [])}
        if str(char.get("id")) in locked_set:
            return None

        price = get_sell_price(user_id)
        new_chars = chars[:idx_to_remove] + chars[idx_to_remove + 1 :]

        current_version = user.get("version")
        current_count = user.get("char_count", len(chars))
        new_count = max(0, current_count - 1)
        new_balance = user.get("balance", 0) + price

        update_filter = get_user_id_query(user_id)

        if current_version is None:
            update_filter["version"] = {"$exists": False}
        else:
            update_filter["version"] = current_version
        result = await user_collection.update_one(
            update_filter,
            {
                "$set": {"characters": new_chars, "char_count": new_count},
                "$inc": {"balance": price, "version": 1},
            },
        )
        if result.modified_count > 0:
            await sync_user_to_cache(user_id)
            await invalidate_user_cache(user_id)
            return char, price, new_balance

        await asyncio.sleep(0.1)
    return None


@handle_errors
async def sell_handler(_, message: types.Message):
    if len(message.command) < 2:
        return await message.reply_text(
            f"<b>Usage:</b> <code>/sell &lt;id&gt;</code>\n\n"
            f"<b>Sell Rate:</b> {SELL_CHARACTER_PRICE:,} 🪙 per character",
            parse_mode=enums.ParseMode.HTML,
        )
    char_id = message.command[1]
    user_id = message.from_user.id
    user = await get_user_data(user_id)
    if not user or not user.get("characters"):
        return await message.reply_text(
            "<b>Your collection is empty.</b>", parse_mode=enums.ParseMode.HTML
        )
    char = next((c for c in user["characters"] if str(c.get("id")) == char_id), None)
    if not char:
        return await message.reply_text(
            "<b>You don't own this character.</b>", parse_mode=enums.ParseMode.HTML
        )
    if str(char_id) in {str(i) for i in (user.get("locked") or [])}:
        return await message.reply_text(
            "🔒 This character is locked. Unlock it with <code>/unlock &lt;id&gt;</code> first.",
            parse_mode=enums.ParseMode.HTML,
        )
    price, staff_bonus = get_sell_price_details(user_id)
    buttons = [
        [
            types.InlineKeyboardButton("Confirm", callback_data=f"sell_c_{char_id}:{user_id}"),
            types.InlineKeyboardButton("Cancel", callback_data=f"sell_a:{user_id}"),
        ]
    ]
    current_shards = user.get("balance", 0)
    new_shards = current_shards + price
    confirmation_text = (
        f"<b>Sell Confirmation</b>\n\n"
        f"<b>Character:</b> {html_escape(char['name'])}\n"
        f"<b>Value:</b> <code>{price:,}</code> 🪙"
        f"{f' (+{staff_bonus:,} staff)' if staff_bonus else ''}\n\n"
        f"<b>Current Balance:</b> <code>{current_shards:,}</code> 🪙\n"
        f"<b>New Balance:</b> <code>{new_shards:,}</code> 🪙\n\n"
        f"<i>Are you sure you want to sell this character?</i>"
    )
    await message.reply_text(
        confirmation_text,
        reply_markup=types.InlineKeyboardMarkup(buttons),
        parse_mode=enums.ParseMode.HTML,
    )


async def sell_callback_handler(_, query: types.CallbackQuery):

    tail = query.data.split("_", 1)[1]
    if tail.startswith("a:"):
        try:
            owner_id = int(tail.split(":", 1)[1])
        except (IndexError, ValueError):
            owner_id = 0
        if owner_id and query.from_user.id != owner_id:
            return await query.answer("This is not your menu!", show_alert=True)
        await query.message.edit_text(
            "<b>Selling cancelled.</b>",
            parse_mode=enums.ParseMode.HTML,
            reply_markup=types.InlineKeyboardMarkup([]),
        )
        return

    if tail.startswith("c_"):
        c_payload = tail[2:]
        if ":" in c_payload:
            char_id, owner_id_str = c_payload.rsplit(":", 1)
            owner_id = safe_numeric_id(owner_id_str, 0)
        else:
            char_id = c_payload
            owner_id = 0
    else:
        return await query.answer("Invalid sell request.", show_alert=True)

    if owner_id and query.from_user.id != owner_id:
        return await query.answer("This is not your menu!", show_alert=True)
    user_id = query.from_user.id
    user = await get_user_data(user_id)
    if not user or not user.get("characters"):
        return await query.answer("Your collection is empty.", show_alert=True)
    char = next((c for c in user["characters"] if str(c.get("id")) == char_id), None)
    if not char:
        return await query.answer("You don't own this character anymore.", show_alert=True)
    if str(char_id) in {str(i) for i in (user.get("locked") or [])}:
        return await query.answer("🔒 This character is locked. Unlock it first.", show_alert=True)
    price = get_sell_price(user_id)
    current_shards = user.get("balance", 0)
    new_shards = current_shards + price
    sale = await sell_character_from_user(user_id, char_id)
    if sale:
        sold_char, price, new_shards = sale
        await query.message.edit_text(
            f"<b>Sold!</b>\n\n"
            f"<b>Character:</b> {html_escape(sold_char['name'])}\n"
            f"<b>Price:</b> <code>{price:,}</code> 🪙\n\n"
            f"<b>Your New Balance:</b> <code>{new_shards:,}</code> 🪙",
            parse_mode=enums.ParseMode.HTML,
            reply_markup=types.InlineKeyboardMarkup([]),
        )
    else:
        await query.answer("Failed to sell character.", show_alert=True)
