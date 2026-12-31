import uuid

from pyrogram import enums, filters, types
from pyrogram.handlers import CallbackQueryHandler, MessageHandler

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape
from backend.database import user_collection
from backend.services.balance import check_and_deduct, get_user_balance, update_user_balance
from backend.services.sessions import consume_session, create_session, delete_session, get_session
from backend.services.user import get_user_filter

LOGGER = get_logger(__name__)


def load_handlers(bot):

    if bot.name != "MainBot":
        return
    bot.add_handler(MessageHandler(balance_cmd, filters.command(["balance", "bal"])), group=0)
    bot.add_handler(MessageHandler(pay_cmd, filters.command("pay")), group=0)
    bot.add_handler(CallbackQueryHandler(pay_callback_handler, filters.regex(r"^pay[:_]")), group=0)
    bot.add_handler(MessageHandler(mtop_cmd, filters.command("mtop")), group=0)
    LOGGER.info(f"Registered Balance handlers for {bot.name}")


@handle_errors
async def balance_cmd(_, message: types.Message):

    user_id = message.from_user.id
    user = await user_collection.find_one(get_user_filter(user_id))
    shards = 0 if not user else user.get("balance", 0)
    text = (
        f"<b>Your Balance</b>\n\n"
        f"<b>Coins:</b> {shards:,} 🪙"
    )
    await message.reply_text(text, parse_mode=enums.ParseMode.HTML)


@handle_errors
async def pay_cmd(_, message: types.Message):

    sender_id = message.from_user.id
    recipient = message.reply_to_message.from_user if message.reply_to_message else None
    if not recipient:
        return await message.reply_text(
            "<b>Usage:</b> <code>/pay &lt;amount&gt;</code> (reply to user)",
            parse_mode=enums.ParseMode.HTML,
        )
    recipient_id = recipient.id
    if recipient_id == sender_id:
        return await message.reply_text(
            "<b>You cannot pay yourself.</b>", parse_mode=enums.ParseMode.HTML
        )
    if getattr(recipient, "is_bot", False):
        return await message.reply_text(
            "<b>You cannot pay a bot.</b>", parse_mode=enums.ParseMode.HTML
        )
    try:
        amount = int(message.command[1])
        if amount <= 0:
            raise ValueError
    except (IndexError, ValueError):
        return await message.reply_text(
            "<b>Usage:</b> <code>/pay &lt;amount&gt;</code> (reply to user)",
            parse_mode=enums.ParseMode.HTML,
        )
    balance = await get_user_balance(sender_id)
    if balance < amount:
        return await message.reply_text(
            "<b>Insufficient balance!</b>", parse_mode=enums.ParseMode.HTML
        )
    payment_id = f"pay_{uuid.uuid4().hex}"
    await create_session(
        payment_id,
        {
            "sender": sender_id,
            "recipient": recipient_id,
            "amount": amount,
        },
        ttl=600,
    )
    buttons = [
        [
            types.InlineKeyboardButton("Confirm", callback_data=f"pay:c:{payment_id}"),
            types.InlineKeyboardButton("Cancel", callback_data=f"pay:a:{payment_id}"),
        ]
    ]
    await message.reply_text(
        f"<b>Payment Confirmation</b>\n\n"
        f'<b>To:</b> <a href="tg://user?id={recipient.id}">{html_escape(recipient.first_name)}</a>\n'
        f"<b>Amount:</b> {amount:,} 🪙\n\n"
        f"<i>Are you sure you want to send these Coins?</i>",
        reply_markup=types.InlineKeyboardMarkup(buttons),
        parse_mode=enums.ParseMode.HTML,
    )


async def pay_callback_handler(_, query: types.CallbackQuery):

    sender_id = query.from_user.id
    if ":" not in query.data:
        return await query.answer(
            "This payment confirmation has expired. Use /pay again.", show_alert=True
        )

    data = query.data.split(":")
    action = data[1]
    payment_id = data[2] if len(data) > 2 else ""
    payment_info = await get_session(payment_id)
    if not payment_info:
        return await query.answer("This payment expired or was already handled.", show_alert=True)
    owner_id = int(payment_info["sender"])
    if sender_id != owner_id:
        return await query.answer("This is not your payment!", show_alert=True)

    if action == "a":
        await delete_session(payment_id)
        await query.message.edit_text("<b>Payment cancelled.</b>", parse_mode=enums.ParseMode.HTML)
        return

    if action != "c":
        return await query.answer("Invalid payment action.", show_alert=True)
    payment_info = await consume_session(payment_id)
    if not payment_info:
        return await query.answer("This payment expired or was already handled.", show_alert=True)
    if sender_id != int(payment_info["sender"]):
        return await query.answer("This is not your payment!", show_alert=True)

    recipient_id = int(payment_info["recipient"])
    amount = int(payment_info["amount"])
    if await check_and_deduct(sender_id, amount):
        try:
            await update_user_balance(recipient_id, amount)
        except Exception as e:
            LOGGER.error(f"Payment credit failed {sender_id} -> {recipient_id}: {e}")
            try:
                await update_user_balance(sender_id, amount)
                refunded = True
            except Exception:
                refunded = False
                LOGGER.exception(f"CRITICAL: payment refund failed for {sender_id}")
            notice = (
                "Payment failed. Your Coins were returned."
                if refunded
                else "Payment failed. Your Coins were not returned. Please contact support."
            )
            return await query.answer(notice, show_alert=True)
        try:
            recipient = await app.get_users(recipient_id)
            mention = (
                f'<a href="tg://user?id={recipient.id}">{html_escape(recipient.first_name)}</a>'
            )
        except Exception:
            mention = f"User ID: {recipient_id}"
        await query.message.edit_text(
            f"<b>Payment Successful!</b>\n\n<b>Sent:</b> {amount:,} 🪙\n<b>To:</b> {mention}",
            parse_mode=enums.ParseMode.HTML,
        )
    else:
        await query.answer("Insufficient balance or transaction failed.", show_alert=True)


@handle_errors
async def mtop_cmd(_, message: types.Message):
    cursor = (
        user_collection.find({}, {"id": 1, "first_name": 1, "last_name": 1, "balance": 1})
        .sort("balance", -1)
        .limit(10)
    )
    top_users = await cursor.to_list(length=10)

    from backend.modules.info.leaderboard import _resolve_missing_names

    top_users = await _resolve_missing_names(top_users)

    lines = []
    for i, u in enumerate(top_users):
        uid = u.get("id")
        first_name = u.get("first_name", "User")
        last_name = u.get("last_name")
        full_name = f"{first_name} {last_name}" if last_name else first_name
        mention = f'<a href="tg://user?id={uid}">{html_escape(full_name)}</a>'
        balance = u.get("balance", 0)
        lines.append(f"{i + 1}. {mention} - <b>{balance:,} 🪙</b>")

    await message.reply_text(
        "<b>Top 10 Rich Users</b>\n\n" + "\n".join(lines), parse_mode=enums.ParseMode.HTML
    )
