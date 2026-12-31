from datetime import UTC, datetime

from pymongo import ReturnDocument
from pyrogram import enums, errors, filters, types

from bots.main import app
from config import config
from core.cache import invalidate_user_cache
from core.constants import SHOP_CHARACTER_PRICE, SHOP_LIMIT
from core.keyboard import KeyboardBuilder, get_webapp_button
from core.logging import get_logger
from core.utils import handle_errors, html_escape, reply_media_dynamic, safe_numeric_id
from database import client, collection, daily_shop_collection, user_collection
from modules.progression.achievements import check_achievements
from modules.progression.quests import update_quest_progress
from services.leaderboard import sync_user_to_cache
from services.progression import purchase_pass_levels
from services.roles import apply_role_discount
from services.sessions import create_session, get_session
from services.user import get_user_filter
from services.waifu import (
    normalize_character_doc,
    sample_characters,
    shop_character_filter,
)

LOGGER = get_logger(__name__)


DAILY_SHOP_SIZE = 10


class _PurchaseRollback(Exception):
    pass


def shop_price(user_id: int) -> int:
    return apply_role_discount(user_id, SHOP_CHARACTER_PRICE)[0]


async def get_daily_shop_characters():
    today = datetime.now(UTC).strftime("%Y-%m-%d")

    shop_doc = await daily_shop_collection.find_one({"date": today})
    if shop_doc:
        char_ids = shop_doc.get("character_ids", [])
        chars_raw = await collection.find({"id": {"$in": char_ids}}, {"_id": 0}).to_list(
            length=len(char_ids)
        )
        for c in chars_raw:
            normalize_character_doc(c)
        char_map = {c["id"]: c for c in chars_raw}
        chars_raw = [char_map[cid] for cid in char_ids if cid in char_map]
        return list(chars_raw)

    selected_raw = await sample_characters(DAILY_SHOP_SIZE, source_filter=shop_character_filter())
    if not selected_raw:
        cursor = await collection.aggregate([{"$sample": {"size": DAILY_SHOP_SIZE}}])
        selected_raw = await cursor.to_list(length=DAILY_SHOP_SIZE)
        for char in selected_raw:
            normalize_character_doc(char)

    if not selected_raw:
        LOGGER.warning("No characters found for daily shop selection.")
        return []

    selected_ids = [c["id"] for c in selected_raw]

    shop_doc = await daily_shop_collection.find_one_and_update(
        {"date": today},
        {
            "$setOnInsert": {
                "date": today,
                "character_ids": selected_ids,
                "created_at": datetime.now(UTC),
            }
        },
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    await daily_shop_collection.delete_many({"date": {"$ne": today}})
    final_ids = shop_doc.get("character_ids", selected_ids) if shop_doc else selected_ids
    if final_ids == selected_ids:
        return list(selected_raw)
    chars_raw = await collection.find({"id": {"$in": final_ids}}, {"_id": 0}).to_list(
        length=len(final_ids)
    )
    char_map = {c["id"]: c for c in chars_raw}
    return [char_map[cid] for cid in final_ids if cid in char_map]


SHOP_BANNER = config.PHOTO_URL[0] if config.PHOTO_URL else None


@app.on_message(filters.command("cshop"))
@handle_errors
async def cshop_cmd(_, message: types.Message):
    chars = await get_daily_shop_characters()
    if not chars:
        await message.reply_text(
            "<b>No shop characters available.</b>", parse_mode=enums.ParseMode.HTML
        )
        return
    user_id = message.from_user.id
    chars_data = list(chars)
    await create_session(f"shop_{user_id}", {"shop": chars_data, "page": 0})
    await send_shop_message(message, user_id)


@app.on_message(filters.command("shop"))
@handle_errors
async def shop_hub(_, message: types.Message):
    await send_shop_hub(message)


async def send_shop_hub(message_or_query):
    text = (
        "<b>Seal Shop</b>\n\n"
        "Open the Mini App shop, browse today's character rotation, or view the Battle Pass."
    )
    is_private = (
        message_or_query.message
        if isinstance(message_or_query, types.CallbackQuery)
        else message_or_query
    ).chat.type == enums.ChatType.PRIVATE
    builder = KeyboardBuilder()
    webapp_btn = get_webapp_button(is_private, path="#shop")
    if webapp_btn:
        builder.add_row(webapp_btn)
    builder.add_row(
        types.InlineKeyboardButton("Character Rotation", callback_data="hub_char"),
        types.InlineKeyboardButton("Battle Pass", callback_data="hub_pass"),
    )
    reply_markup = builder.build()
    try:
        if isinstance(message_or_query, types.CallbackQuery):
            if SHOP_BANNER:
                await message_or_query.edit_message_media(
                    media=types.InputMediaPhoto(
                        media=SHOP_BANNER, caption=text, parse_mode=enums.ParseMode.HTML
                    ),
                    reply_markup=reply_markup,
                )
            else:
                await message_or_query.message.edit_text(
                    text, reply_markup=reply_markup, parse_mode=enums.ParseMode.HTML
                )
        else:
            if SHOP_BANNER:
                await reply_media_dynamic(
                    message_or_query,
                    SHOP_BANNER,
                    caption=text,
                    reply_markup=reply_markup,
                    parse_mode=enums.ParseMode.HTML,
                )
            else:
                await message_or_query.reply_text(
                    text, reply_markup=reply_markup, parse_mode=enums.ParseMode.HTML
                )
    except Exception as e:
        LOGGER.error(f"Error in send_shop_hub: {e}")
        if isinstance(message_or_query, types.CallbackQuery):
            try:
                await message_or_query.message.edit_text(
                    text, reply_markup=reply_markup, parse_mode=enums.ParseMode.HTML
                )
            except errors.RPCError as e:
                LOGGER.debug(f"Non-critical fallback error: {e}")
        else:
            await message_or_query.reply_text(
                text, reply_markup=reply_markup, parse_mode=enums.ParseMode.HTML
            )


@app.on_callback_query(filters.regex(r"^hub_(char|pass|main)$"))
@handle_errors
async def hub_callback_handler(_, query: types.CallbackQuery):
    await query.answer()
    choice = query.data.split("_")[1]
    if choice == "main":
        await send_shop_hub(query)
    elif choice == "char":
        chars = await get_daily_shop_characters()
        if not chars:
            return await query.answer("No shop characters available.", show_alert=True)
        chars_data = list(chars)
        await create_session(f"shop_{query.from_user.id}", {"shop": chars_data, "page": 0})
        await send_shop_message(query, query.from_user.id)
    elif choice == "pass":
        import modules.progression.battlepass as pass_module

        await pass_module.view_pass_inline(query)


@app.on_callback_query(filters.regex(r"^shop_back_(\d+)$"))
@handle_errors
async def shop_back_handler(_, query: types.CallbackQuery):
    owner_id = int(query.data.split("_")[2])
    if query.from_user.id != owner_id:
        return await query.answer("Not yours!", show_alert=True)
    if not await get_session(f"shop_{owner_id}"):
        return await query.answer("Shop session expired. Use /shop again.", show_alert=True)
    await send_shop_message(query, owner_id)


async def send_shop_message(message, user_id):
    session = await get_session(f"shop_{user_id}")
    if not session:
        return
    page = session.get("page", 0)
    chars_data = session.get("shop", [])
    chars = list(chars_data)
    char = chars[page]
    price = shop_price(user_id)
    stock_limit = SHOP_LIMIT
    user_raw = await user_collection.find_one(get_user_filter(user_id))
    user = user_raw
    coin_balance = user.get("balance", 0) if user else 0
    sold_count = char.get("sold_count", 0)
    stock_display = f"{sold_count}/{stock_limit}"
    if sold_count >= stock_limit:
        stock_display = "SOLD OUT"
    text = (
        f"<b>Character Shop</b>\n"
        f"🪙 <b>Coins Balance:</b> <code>{coin_balance:,}</code>\n\n"
        f"<b>ID:</b> <code>{char['id']}</code>\n"
        f"<b>Name:</b> {html_escape(char['name'])}\n"
        f"<b>Anime:</b> {html_escape(char['anime'])}\n"
        f"<b>Stock:</b> {stock_display}\n"
        f"<b>Price:</b> <code>{price:,}</code> Coins"
    )
    builder = KeyboardBuilder()
    webapp_btn = get_webapp_button(
        user_id == message.from_user.id if hasattr(message, "from_user") else True, path="#shop"
    )
    if webapp_btn:
        builder.add_row(webapp_btn)
    builder.add_button(
        "Buy Character",
        callback_data=f"ask_buy_char_{char['id']}_{user_id}",
        style=enums.ButtonStyle.SUCCESS,
    )
    builder.add_row(
        types.InlineKeyboardButton("Prev", callback_data=f"shop_prev:{user_id}"),
        types.InlineKeyboardButton("Next", callback_data=f"shop_next:{user_id}"),
    )
    builder.add_button("Back to Hub", callback_data="hub_main")
    markup = builder.build()
    try:
        if isinstance(message, types.CallbackQuery):
            await message.edit_message_media(
                media=types.InputMediaPhoto(
                    media=char["img_url"], caption=text, parse_mode=enums.ParseMode.HTML
                ),
                reply_markup=markup,
            )
        else:
            await reply_media_dynamic(
                message,
                char["img_url"],
                caption=text,
                reply_markup=markup,
                parse_mode=enums.ParseMode.HTML,
            )
    except errors.MessageNotModified:
        pass
    except errors.RPCError as e:
        LOGGER.error(f"Error in send_shop_message: {e}")


@app.on_callback_query(filters.regex(r"^shop_(prev|next):(\d+)$"))
@handle_errors
async def shop_navigation(_, query: types.CallbackQuery):
    action, user_id_str = query.data.split(":")
    user_id = int(user_id_str)
    if query.from_user.id != user_id:
        await query.answer("This shop session is not for you!", show_alert=True)
        return
    session = await get_session(f"shop_{user_id}")
    if not session:
        return await query.answer("Shop session expired. Use /shop again.", show_alert=True)
    await query.answer()
    page = session["page"]
    chars_data = session["shop"]
    chars = list(chars_data)
    new_page = max(0, page - 1) if "prev" in action else min(len(chars) - 1, page + 1)
    session["page"] = new_page
    await create_session(f"shop_{user_id}", session)
    await send_shop_message(query, user_id)


@app.on_callback_query(filters.regex(r"^ask_buy_char_(.+)"))
@handle_errors
async def ask_buy_character(_, query: types.CallbackQuery):
    payload = query.data[len("ask_buy_char_") :]
    if "_" in payload:
        char_id, owner_id_str = payload.rsplit("_", 1)
        owner_id = safe_numeric_id(owner_id_str, 0)
    else:
        char_id, owner_id = payload, 0
    if owner_id and query.from_user.id != owner_id:
        return await query.answer("This is not your shop session!", show_alert=True)
    char_raw = await collection.find_one({"id": char_id})
    char = char_raw
    if not char:
        return await query.answer("Character not found.")
    price = shop_price(query.from_user.id)
    stock_limit = SHOP_LIMIT
    sold_count = char.get("sold_count", 0)
    text = (
        f"<b>Confirm Purchase</b>\n\n"
        f"<b>Name:</b> {html_escape(char['name'])}\n"
        f"<b>Anime:</b> {html_escape(char['anime'])}\n"
        f"<b>ID:</b> <code>{char_id}</code>\n"
        f"<b>Stock:</b> <code>{sold_count}</code>/{stock_limit}\n\n"
        f"<b>Price:</b> <code>{price:,}</code> Coins\n"
        f"Are you sure you want to buy this character?"
    )
    builder = KeyboardBuilder()
    builder.add_row(
        types.InlineKeyboardButton(
            "Confirm Purchase",
            callback_data=f"confirm_buy_char_{char_id}_{query.from_user.id}",
            style=enums.ButtonStyle.SUCCESS,
        ),
        types.InlineKeyboardButton(
            "Cancel",
            callback_data=f"shop_back_{query.from_user.id}",
            style=enums.ButtonStyle.DANGER,
        ),
    )
    await query.message.edit_caption(
        text, reply_markup=builder.build(), parse_mode=enums.ParseMode.HTML
    )


@app.on_callback_query(filters.regex(r"^confirm_buy_char_(.+)"))
@handle_errors
async def buy_character(_, query: types.CallbackQuery):
    user_id = query.from_user.id
    payload = query.data[len("confirm_buy_char_") :]
    if "_" in payload:
        char_id, owner_id_str = payload.rsplit("_", 1)
        owner_id = safe_numeric_id(owner_id_str, 0)
    else:
        char_id, owner_id = payload, 0
    if owner_id and user_id != owner_id:
        return await query.answer("This is not your purchase!", show_alert=True)
    user_raw = await user_collection.find_one(get_user_filter(user_id))
    user_data = user_raw
    owned = user_data.get("characters", []) if user_data else []
    char_raw = await collection.find_one({"id": char_id})
    char = char_raw

    shop_chars = await get_daily_shop_characters()
    shop_ids = [c["id"] for c in shop_chars]

    if not char or char["id"] not in shop_ids:
        await query.answer("Character not available in today's shop.", show_alert=True)
        return

    owned_ids = [c["id"] if isinstance(c, dict) else c for c in owned]
    if char_id in owned_ids:
        await query.answer("You already own this character!", show_alert=True)
        return
    price = shop_price(user_id)
    stock_limit = SHOP_LIMIT
    user_balance = user_data.get("balance", 0) if user_data else 0
    if user_balance < price:
        await query.answer(
            f"Insufficient Coins!\nYou have: {user_balance:,} Coins\nNeed: {price:,} Coins",
            show_alert=True,
        )
        return
    user_filt = get_user_filter(user_id)
    user_filt["balance"] = {"$gte": price}
    user_filt["characters.id"] = {"$ne": char_id}

    async def _apply_purchase(session=None):
        stock_update = await collection.update_one(
            {
                "id": char_id,
                "$or": [
                    {"sold_count": {"$lt": stock_limit}},
                    {"sold_count": {"$exists": False}},
                ],
            },
            {"$inc": {"sold_count": 1}},
            session=session,
        )
        if stock_update.modified_count == 0:
            raise _PurchaseRollback("sold_out")
        user_update = await user_collection.update_one(
            user_filt,
            {
                "$inc": {"balance": -price, "char_count": 1, "version": 1},
                "$push": {
                    "characters": {
                        "id": char["id"],
                        "name": char["name"],
                        "anime": char["anime"],
                        "img_url": char["img_url"],
                    }
                },
            },
            session=session,
        )
        if user_update.modified_count == 0:
            if session is None:
                await collection.update_one({"id": char_id}, {"$inc": {"sold_count": -1}})
            raise _PurchaseRollback("failed")

    try:
        try:
            async with client.start_session() as mongo_session:
                async with await mongo_session.start_transaction():
                    await _apply_purchase(mongo_session)
        except _PurchaseRollback:
            raise
        except Exception as tx_err:
            msg = str(tx_err).lower()
            if not any(
                s in msg
                for s in ("transactions are not supported", "replica set", "transaction numbers")
            ):
                raise
            LOGGER.warning("Mongo transactions unavailable, using atomic fallback for bot shop buy")
            await _apply_purchase(None)
    except _PurchaseRollback as reason:
        if str(reason) == "sold_out":
            await query.answer(
                "SOLD OUT! This character has reached the purchase limit.", show_alert=True
            )
            await query.message.edit_caption(
                f"<b>SOLD OUT</b>\n\nSomeone bought the last copy of {html_escape(char['name'])}!",
                parse_mode=enums.ParseMode.HTML,
            )
        else:
            await query.answer(
                "Transaction failed. Insufficient Coins or character already owned.",
                show_alert=True,
            )
        return
    await update_quest_progress(user_id, "big_spender", price)
    await update_quest_progress(user_id, "weekly_spender", price)
    await check_achievements(user_id)
    await sync_user_to_cache(user_id)
    await invalidate_user_cache(user_id)
    await query.message.edit_caption(
        f"<b>Purchase Successful!</b>\nYou now own <b>{html_escape(char['name'])}</b>!\nStock: <code>{char.get('sold_count', 0) + 1}</code>/{stock_limit}",
        parse_mode=enums.ParseMode.HTML,
        reply_markup=types.InlineKeyboardMarkup([]),
    )
    await query.answer("Success!")


@app.on_message(filters.command("buylevel"))
@handle_errors
async def buy_level_cmd(_, message: types.Message):
    user_id = message.from_user.id
    try:
        levels = int(message.command[1]) if len(message.command) > 1 else 1
    except ValueError:
        return await message.reply_text(
            "Usage: <code>/buylevel [amount]</code>\n\nExample: <code>/buylevel 5</code> to buy 5 levels.",
            parse_mode=enums.ParseMode.HTML,
        )
    if levels < 1 or levels > 50:
        return await message.reply_text(
            "Invalid amount (min 1, max 50 at a time).", parse_mode=enums.ParseMode.HTML
        )
    try:
        result = await purchase_pass_levels(user_id, levels)
    except ValueError as exc:
        return await message.reply_text(str(exc), parse_mode=enums.ParseMode.HTML)

    cost = result["cost"]
    purchased_levels = result["level"] - result["previous_level"]
    await update_quest_progress(user_id, "big_spender", cost)
    await update_quest_progress(user_id, "weekly_spender", cost)
    await check_achievements(user_id)
    await sync_user_to_cache(user_id)
    await message.reply_text(
        f"<b>Levels Purchased!</b>\n\nSpent {cost:,} 🪙 Coins for {purchased_levels} level(s). "
        f"Pass level: {result['level']} (+{result['xp_granted']:,} XP).",
        parse_mode=enums.ParseMode.HTML,
    )
