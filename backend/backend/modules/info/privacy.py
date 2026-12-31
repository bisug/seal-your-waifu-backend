from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.cache import cache_delete, invalidate_user_cache
from backend.core.logging import get_logger
from backend.core.utils import get_user_id_query, handle_errors
from backend.database import (
    group_user_totals_collection,
    sessions_collection,
    total_pm_users,
    user_collection,
)
from config import config

LOGGER = get_logger(__name__)

PRIVACY_TEXT = (
    "<b>SEAL Privacy Policy</b>\n\n"
    "<b>What we store</b>\n"
    "• Your Telegram ID, first name, username, and avatar URL\n"
    "• Gameplay data: balance, characters, quests, XP, battle pass\n"
    "• Per-chat activity counts (messages sent, characters caught) — counts only, never message content\n"
    "• Referral links between users (who invited whom)\n"
    "• WebApp session tokens (hashed, expire after 1 hour)\n\n"
    "<b>What we never store</b>\n"
    "• Message text or media content from your chats\n"
    "• Payment details — Telegram Stars payments are processed by Telegram\n\n"
    "<b>How data is used</b>\n"
    "Gameplay state, leaderboards, and anti-abuse. We never sell or share personal data.\n\n"
    "<b>Your rights</b>\n"
    "• <code>/delete</code> — permanently erase all your data\n"
    "• Contact @{} for anything else\n\n"
    "<b>Copyright</b>\n"
    "Rights holders: use <code>/dmca &lt;character_id&gt;</code> or email {}."
)


@app.on_message(filters.command("privacy"))
@handle_errors
async def privacy_command(_, message: types.Message):
    await message.reply_text(
        PRIVACY_TEXT.format(config.SUPPORT_CHAT, config.DMCA_CONTACT or "the support chat"),
        parse_mode=enums.ParseMode.HTML,
        link_preview_options=types.LinkPreviewOptions(is_disabled=True),
    )


@app.on_message(filters.command(["delete", "deleteaccount", "erase"]))
@handle_errors
async def delete_command(_, message: types.Message):
    user_id = message.from_user.id
    buttons = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    "⚠️ Erase everything", callback_data=f"gdpr:confirm:{user_id}"
                ),
                types.InlineKeyboardButton("Cancel", callback_data="gdpr:cancel"),
            ]
        ]
    )
    await message.reply_text(
        "<b>Delete your account?</b>\n\n"
        "This <b>permanently erases</b>:\n"
        "• Your profile, balance, characters, and progress\n"
        "• Your activity counts in every chat\n"
        "• Your referral history\n"
        "• All active web sessions\n\n"
        "This cannot be undone. Characters you caught stay gone.",
        parse_mode=enums.ParseMode.HTML,
        reply_markup=buttons,
    )


@app.on_callback_query(filters.regex(r"^gdpr:(confirm|cancel)"))
@handle_errors
async def gdpr_callback(_, query: types.CallbackQuery):
    if query.data == "gdpr:cancel":
        await query.message.edit_text("Deletion cancelled.")
        return await query.answer()

    _, action, target_id = query.data.split(":", 2)

    if action == "confirm" and int(target_id) != query.from_user.id:
        return await query.answer("This deletion request belongs to someone else.", show_alert=True)

    user_id = int(target_id)
    user_filter = get_user_id_query(user_id)

    await user_collection.delete_many(user_filter)

    await total_pm_users.delete_one({"_id": user_id})
    await group_user_totals_collection.delete_many({"user_id": user_id})

    await sessions_collection.delete_many({"user_id": str(user_id)})
    await sessions_collection.delete_many({"user_id": user_id})

    await user_collection.update_many({"referrals": user_id}, {"$pull": {"referrals": user_id}})

    await cache_delete(
        f"user:{user_id}",
        f"balance:{user_id}",
        f"reward:recent:{user_id}",
        f"last_sync:{user_id}",
    )
    await invalidate_user_cache(user_id)

    LOGGER.warning("GDPR: user %s erased all data via /delete", user_id)
    await query.message.edit_text(
        "✅ <b>Your data has been erased.</b>\n\n"
        "All profile, gameplay, activity, and session data was permanently deleted. "
        "If you use the bot again, a fresh account is created.",
        parse_mode=enums.ParseMode.HTML,
    )
    await query.answer()
