from pyrogram import enums, filters, types
from pyrogram.handlers import CallbackQueryHandler, MessageHandler

from backend.bots.main import app
from backend.core.cache import invalidate_leaderboard_cache, invalidate_user_cache
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape
from backend.database import client, user_collection
from backend.services.leaderboard import sync_user_to_cache
from backend.services.sessions import create_session, delete_session, get_session
from backend.services.user import add_user_set_on_insert, get_user_data, get_user_filter

LOGGER = get_logger(__name__)


def load_handlers(bot):

    if bot.name != "MainBot":
        return
    bot.add_handler(
        MessageHandler(transfer_collection_command, filters.command(["transfer", "tranafer"])),
        group=0,
    )
    bot.add_handler(
        CallbackQueryHandler(
            transfer_callback, filters.regex(r"^transfer_(next|confirm|cancel):(.+)")
        ),
        group=0,
    )
    LOGGER.info(f"Registered Transfer handlers for {bot.name}")


@handle_errors
async def transfer_collection_command(_, message: types.Message):

    if not message.reply_to_message:
        await message.reply_text(
            "<b>Usage:</b> Reply to the user you want to transfer your collection to with <code>/transfer</code>",
            parse_mode=enums.ParseMode.HTML,
        )
        return
    sender_id = message.from_user.id
    if not message.reply_to_message.from_user:
        await message.reply_text(
            "<b>Cannot transfer to this message (no user attached).</b>",
            parse_mode=enums.ParseMode.HTML,
        )
        return
    receiver_id = message.reply_to_message.from_user.id
    if sender_id == receiver_id:
        await message.reply_text(
            "You cannot transfer your collection to yourself!", parse_mode=enums.ParseMode.HTML
        )
        return
    if message.reply_to_message.from_user.is_bot:
        await message.reply_text(
            "You cannot transfer your collection to a bot!", parse_mode=enums.ParseMode.HTML
        )
        return

    sender_data = await get_user_data(sender_id)
    if not sender_data or not sender_data.get("characters"):
        await message.reply_text(
            "You don't have any characters to transfer.", parse_mode=enums.ParseMode.HTML
        )
        return
    char_count = len(sender_data["characters"])

    session_id = f"transfer_{sender_id}_{receiver_id}"
    session_data = {
        "sender_id": sender_id,
        "receiver_id": receiver_id,
        "char_count": char_count,
        "step": 1,
    }
    await create_session(session_id, session_data)
    receiver_name = message.reply_to_message.from_user.first_name
    caption = (
        f"<b>COLLECTION TRANSFER: STEP 1/2</b>\n\n"
        f"You are transferring your <b>entire collection</b> ({char_count} characters) "
        f"to <b>{html_escape(receiver_name)}</b>.\n\n"
        f"<b>What happens?</b>\n"
        f"1. Your collection will be <b>merged</b> into theirs.\n"
        f"2. Your character list and count will be <b>CLEARED</b>.\n\n"
        f"<i>Continue to the final confirmation?</i>"
    )
    markup = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton("Next", callback_data=f"transfer_next:{session_id}"),
                types.InlineKeyboardButton("Cancel", callback_data=f"transfer_cancel:{session_id}"),
            ]
        ]
    )
    await message.reply_text(caption, reply_markup=markup, parse_mode=enums.ParseMode.HTML)


async def _show_final_confirmation(query: types.CallbackQuery, session: dict, session_id: str):

    receiver_id = session["receiver_id"]
    char_count = session["char_count"]
    session["step"] = 2
    await create_session(session_id, session)
    receiver_user = await app.get_users(receiver_id)
    receiver_name = receiver_user.first_name if receiver_user else f"ID: {receiver_id}"
    caption = (
        f"<b>FINAL CONFIRMATION: STEP 2/2</b>\n\n"
        f"<b>ARE YOU ABSOLUTELY SURE?</b>\n\n"
        f"Target: <b>{html_escape(receiver_name)}</b>\n"
        f"Amount: <b>{char_count} characters</b>\n\n"
        f"<b>THIS ACTION CANNOT BE UNDONE.</b>\n"
        f"Confirming will empty your collection."
    )
    markup = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    "YES, MERGE COLLECTIONS", callback_data=f"transfer_confirm:{session_id}"
                ),
                types.InlineKeyboardButton("CANCEL", callback_data=f"transfer_cancel:{session_id}"),
            ]
        ]
    )
    await query.message.edit_text(caption, reply_markup=markup, parse_mode=enums.ParseMode.HTML)
    await query.answer("Final step.")


async def _execute_transfer(sender_id: int, receiver_id: int) -> int:

    num_chars = 0
    async with client.start_session() as mongo_session:
        async with await mongo_session.start_transaction():
            sender_data = await user_collection.find_one(
                get_user_filter(sender_id), session=mongo_session
            )
            if not sender_data or not sender_data.get("characters"):
                raise ValueError("You no longer have any characters.")

            characters_to_move = list(sender_data["characters"])
            num_chars = len(characters_to_move)
            sender_version = sender_data.get("version")

            await user_collection.update_one(
                get_user_filter(receiver_id),
                add_user_set_on_insert(
                    {
                        "$push": {"characters": {"$each": characters_to_move}},
                        "$inc": {"char_count": num_chars, "version": 1},
                    },
                    receiver_id,
                ),
                upsert=True,
                session=mongo_session,
            )

            sender_filter = get_user_filter(sender_id)
            if sender_version is None:
                sender_filter["version"] = {"$exists": False}
            else:
                sender_filter["version"] = sender_version
            sender_update = await user_collection.update_one(
                sender_filter,
                {
                    "$set": {"characters": [], "char_count": 0, "favorites": [], "locked": []},
                    "$inc": {"version": 1},
                },
                session=mongo_session,
            )
            if sender_update.modified_count == 0:
                raise ValueError("Sender collection changed during transfer.")
    return num_chars


async def transfer_callback(_, query: types.CallbackQuery):
    action, session_id = query.data.split(":", 1)
    session = await get_session(session_id)
    if not session:
        await query.answer("Session expired or invalid.", show_alert=True)
        await query.message.edit_text(
            "This transfer session has expired.",
            reply_markup=types.InlineKeyboardMarkup([]),
        )
        return
    sender_id = session["sender_id"]
    if query.from_user.id != sender_id:
        await query.answer("This is not your transfer session!", show_alert=True)
        return
    if action == "transfer_cancel":
        await delete_session(session_id)
        await query.message.edit_text(
            "<b>Transfer cancelled.</b> Your collection is safe.", parse_mode=enums.ParseMode.HTML
        )
        await query.answer("Cancelled.")
        return
    if action == "transfer_next":
        await _show_final_confirmation(query, session, session_id)
        return
    if action == "transfer_confirm":
        if session.get("step") != 2:
            await query.answer("Invalid sequence. Start over.", show_alert=True)
            return
        await delete_session(session_id)

        receiver_id = session["receiver_id"]
        try:
            num_chars = await _execute_transfer(sender_id, receiver_id)

            receiver_user = await app.get_users(receiver_id)
            receiver_name = receiver_user.first_name if receiver_user else f"ID: {receiver_id}"
            await query.message.edit_text(
                f"<b>Collection Transferred!</b>\n\n"
                f"Moved <b>{num_chars}</b> characters to <b>{html_escape(receiver_name)}</b>.\n"
                f"Your harem is now empty.",
                parse_mode=enums.ParseMode.HTML,
                reply_markup=types.InlineKeyboardMarkup([]),
            )

            LOGGER.info(f"FULL TRANSFER: {sender_id} -> {receiver_id} ({num_chars} chars)")

            await sync_user_to_cache(sender_id)
            await sync_user_to_cache(receiver_id)
            await invalidate_user_cache(sender_id)
            await invalidate_user_cache(receiver_id)
            await invalidate_leaderboard_cache()
        except ValueError as e:
            await query.answer(str(e), show_alert=True)
            await query.message.edit_text(
                f"<b>Transfer failed:</b> {html_escape(str(e))}",
                parse_mode=enums.ParseMode.HTML,
                reply_markup=types.InlineKeyboardMarkup([]),
            )
        except Exception as e:
            LOGGER.error(f"Error during collection transfer {sender_id}->{receiver_id}: {e}")
            await query.answer(
                "An error occurred during the transfer. Please contact an admin.", show_alert=True
            )
