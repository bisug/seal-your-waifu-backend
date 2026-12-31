import secrets

from pymongo import ReturnDocument
from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.cache import cache_delete
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape, reply_media_dynamic
from backend.database import collection, sessions_collection
from backend.services.leaderboard import sync_user_to_cache
from backend.services.sessions import (
    _live_session_filter,
    _session_key,
    create_session,
    get_session,
)
from backend.services.user import add_char_to_user
from config import config

LOGGER = get_logger(__name__)


async def generate_unique_code() -> str:
    for _ in range(5):
        code = secrets.token_urlsafe(6)
        if not await get_session(f"gen_{code}"):
            return code
    raise RuntimeError("Could not generate a unique giveaway code")


async def claim_giveaway_once(code: str, user_id: int) -> dict | None:
    """Take one copy atomically, so two claimers cannot both get the last copy."""
    key = _session_key(f"gen_{code}")
    doc = await sessions_collection.find_one_and_update(
        {
            **_live_session_filter(key),
            "data.quantity": {"$gt": 0},
            "data.claimed_by": {"$ne": user_id},
        },
        {
            "$inc": {"data.quantity": -1},
            "$addToSet": {"data.claimed_by": user_id},
        },
        return_document=ReturnDocument.AFTER,
    )
    if doc is None:
        return None
    await cache_delete(key)
    return doc.get("data")


async def process_core_claim(client, user, code: str):

    user_id = user.id
    details = await claim_giveaway_once(code, user_id)
    if details is None:
        current = await get_session(f"gen_{code}")
        if not current:
            return False, "❌ Invalid or expired code."
        if user_id in current.get("claimed_by", []):
            return False, "❌ You have already claimed this reward!"
        return False, "❌ This code has reached its claim limit."
    waifu = details["waifu"]
    new_quantity = details["quantity"]

    await add_char_to_user(user_id, waifu)
    await sync_user_to_cache(user_id)

    log_text = (
        f"🎁 <b>Reward Claimed</b>\n"
        f'Claimer: <a href="tg://user?id={user.id}">{html_escape(user.first_name)}</a> (<code>{user_id}</code>)\n'
        f"Code: <code>{code}</code>\n"
        f"Character: {html_escape(waifu['name'])}\n"
        f"Remaining quantity: {new_quantity}"
    )
    try:
        await client.send_message(
            chat_id=config.MAIN_GROUP_ID, text=log_text, parse_mode=enums.ParseMode.HTML
        )
    except Exception as e:
        LOGGER.error(f"Log sending failed in giveaway: {e}")
    return True, waifu


@app.on_message(filters.command("waifugen") & filters.user(config.OWNER_ID))
@handle_errors
async def waifugen(_, message: types.Message):
    if len(message.command) != 3:
        return await message.reply_text(
            "Usage: <code>/waifugen &lt;waifu_id&gt; &lt;quantity&gt;</code>",
            parse_mode=enums.ParseMode.HTML,
        )
    try:
        waifu_id = message.command[1]
        quantity = int(message.command[2])
    except ValueError:
        return await message.reply_text(
            "Invalid quantity. Please enter a number.", parse_mode=enums.ParseMode.HTML
        )
    if quantity <= 0:
        return await message.reply_text("Quantity must be greater than 0.")
    waifu = await collection.find_one({"id": waifu_id})
    if not waifu:
        return await message.reply_text("Invalid waifu ID.", parse_mode=enums.ParseMode.HTML)
    code = await generate_unique_code()

    await create_session(
        f"gen_{code}", {"waifu": waifu, "quantity": quantity, "claimed_by": []}, ttl=86400 * 7
    )
    bot_username = config.BOT_USERNAME or (await app.get_me()).username
    deep_link = f"https://t.me/{bot_username}?start=claim_{code}"
    response_text = (
        f"✅ <b>Giveaway Generated!</b>\n\n"
        f"<b>Code:</b> <code>{code}</code>\n"
        f"<b>Redeem:</b> <code>/redeem {code}</code>\n"
        f"<b>Quantity:</b> {quantity}\n"
        f"<b>Character:</b> {html_escape(waifu['name'])}\n\n"
        f"🔗 <b>Claim Link:</b>\n{deep_link}\n\n"
        f"<i>Share this link so users can claim the reward.</i>"
    )
    await message.reply_text(
        response_text,
        parse_mode=enums.ParseMode.HTML,
        link_preview_options=types.LinkPreviewOptions(is_disabled=True),
    )

    log_text = (
        f'🎟 <b>Giveaway Created</b> by <a href="tg://user?id={message.from_user.id}">{html_escape(message.from_user.first_name)}</a>\n'
        f"Code: <code>{code}</code>\n"
        f"Character: {html_escape(waifu['name'])} | <code>{waifu['id']}</code>\n"
        f"Copies: {quantity}"
    )
    try:
        await app.send_message(
            chat_id=config.MAIN_GROUP_ID, text=log_text, parse_mode=enums.ParseMode.HTML
        )
    except Exception as e:
        LOGGER.error(f"Log sending failed: {e}")


@app.on_message(filters.command(["reedem", "redeem", "claimwaifu"]))
@handle_errors
async def redeem_waifu(_, message: types.Message):
    if len(message.command) < 2:
        return await message.reply_text(
            "Usage: <code>/redeem &lt;code&gt;</code>", parse_mode=enums.ParseMode.HTML
        )
    code = message.command[1].strip()
    success, result = await process_core_claim(app, message.from_user, code)
    if not success:
        return await message.reply_text(result, parse_mode=enums.ParseMode.HTML)
    waifu = result
    response_text = (
        f'🎉 Congratulations <a href="tg://user?id={message.from_user.id}">{html_escape(message.from_user.first_name)}</a>!\n'
        f"You claimed a character!\n\n"
        f"Name: {html_escape(waifu['name'])}\n"
        f"Anime: {html_escape(waifu['anime'])}\n"
        f"ID: <code>{waifu['id']}</code>\n"
    )
    await reply_media_dynamic(
        message, waifu["img_url"], caption=response_text, parse_mode=enums.ParseMode.HTML
    )


@app.on_message(filters.command("drop") & filters.user(config.OWNER_ID))
@handle_errors
async def drop_waifu(_, message: types.Message):

    if len(message.command) != 3:
        return await message.reply_text(
            "Usage: <code>/drop &lt;waifu_id&gt; &lt;quantity&gt;</code>",
            parse_mode=enums.ParseMode.HTML,
        )
    try:
        waifu_id = message.command[1]
        quantity = int(message.command[2])
    except ValueError:
        return await message.reply_text(
            "Quantity must be a number.", parse_mode=enums.ParseMode.HTML
        )
    if quantity <= 0:
        return await message.reply_text("Quantity must be greater than 0.")
    waifu = await collection.find_one({"id": waifu_id})
    if not waifu:
        return await message.reply_text("Invalid waifu ID.", parse_mode=enums.ParseMode.HTML)
    code = await generate_unique_code()
    await create_session(
        f"gen_{code}",
        {"waifu": waifu, "quantity": quantity, "initial_quantity": quantity, "claimed_by": []},
        ttl=86400 * 7,
    )
    markup = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    f"🎁 Claim Reward (0/{quantity})", callback_data=f"drop_{code}"
                )
            ]
        ]
    )
    caption = (
        f"🚨 <b>A WILD DROP APPEARED!</b> 🚨\n\n"
        f"<b>Character:</b> {html_escape(waifu['name'])}\n\n"
        f"<i>Quick! Click the button below to claim!</i>"
    )
    await reply_media_dynamic(
        message,
        waifu["img_url"],
        caption=caption,
        reply_markup=markup,
        parse_mode=enums.ParseMode.HTML,
    )


@app.on_callback_query(filters.regex(r"^drop_(.*)"))
async def process_drop_claim(client, query: types.CallbackQuery):
    code = query.data.split("_")[1]
    success, result = await process_core_claim(client, query.from_user, code)
    if not success:
        return await query.answer(result, show_alert=True)
    waifu = result

    details = await get_session(f"gen_{code}")
    if not details:
        await query.answer("🎉 You got the last one!", show_alert=True)
        try:
            await query.message.edit_reply_markup(None)
        except Exception:
            pass
    else:
        claimed_count = len(details.get("claimed_by", []))
        total_count = details.get("initial_quantity", claimed_count + details["quantity"])
        await query.answer(f"🎉 You claimed {waifu['name']}!", show_alert=True)
        try:
            markup = types.InlineKeyboardMarkup(
                [
                    [
                        types.InlineKeyboardButton(
                            f"🎁 Claim Reward ({claimed_count}/{total_count})",
                            callback_data=f"drop_{code}",
                        )
                    ]
                ]
            )
            await query.message.edit_reply_markup(markup)
        except Exception:
            pass
