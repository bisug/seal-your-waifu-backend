import os
import shlex

from pyrogram import enums, filters, types
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from backend import sudo_filter, uploader_filter
from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape
from backend.database import collection
from backend.services.roles import format_upload_reward, grant_upload_reward
from backend.services.uploads import (
    MAX_UPLOAD_SIZE,
    UploadError,
    download_media_url,
    remove_temp_file,
    temp_download_dir,
    upload_character_from_path,
)
from config import config

LOGGER = get_logger(__name__)

UPLOAD_USAGE = (
    "<b>Format:</b>\n"
    'Reply to media: <code>/upload "Name" "Anime"</code>\n'
    'With URL: <code>/upload URL "Name" "Anime"</code>'
)

UPLOAD_CONTENT_RULES = (
    "\n\n<b>Content rules — uploading means you confirm:</b>\n"
    "• You have the right to share this media\n"
    "• No adult/NSFW or suggestive content\n"
    "• No content designed to harass or defame\n"
    "Violations are removed and may cost upload rights."
)


def _message_has_upload_media(message: types.Message | None) -> bool:
    return bool(
        message
        and (
            message.photo
            or message.document
            or getattr(message, "video", None)
            or getattr(message, "animation", None)
        )
    )


def _parse_command_args(message: types.Message) -> list[str] | None:
    cmd_text = message.text or message.caption
    if not cmd_text:
        return None
    return shlex.split(cmd_text)[1:]


def _replied_media_size(message: types.Message) -> int | None:
    for attr in ("photo", "document", "video", "animation"):
        media = getattr(message, attr, None)
        if media:
            return getattr(media, "file_size", None)
    return None


async def _materialize_message_media(
    message: types.Message,
    *,
    media_url: str | None,
    is_reply: bool,
    status: types.Message,
    temp_prefix: str,
) -> str:
    if is_reply:
        await status.edit_text("📥 Downloading media from Telegram...")
        replied = message.reply_to_message
        declared_size = _replied_media_size(replied)
        if declared_size and declared_size > MAX_UPLOAD_SIZE:
            raise UploadError(
                f"File is too large. Max upload size is {config.UPLOAD_MAX_SIZE_MB}MB."
            )

        temp_path = await replied.download(file_name=temp_download_dir(temp_prefix) + "/")
        if not temp_path or not os.path.exists(temp_path):
            raise UploadError("Failed to retrieve Telegram media.")
        if os.path.getsize(temp_path) > MAX_UPLOAD_SIZE:
            remove_temp_file(temp_path)
            raise UploadError(
                f"File is too large. Max upload size is {config.UPLOAD_MAX_SIZE_MB}MB."
            )
        return temp_path

    await status.edit_text(f"📥 Fetching media from URL ({config.UPLOAD_MAX_SIZE_MB}MB limit)...")
    return await download_media_url(media_url or "", temp_prefix=temp_prefix)


def _split_media_args(
    args: list[str], is_reply: bool, required_count: int
) -> tuple[str | None, list[str]]:
    if is_reply:
        values = args
        media_url = None
    else:
        if len(args) < required_count + 1:
            raise UploadError("Missing media URL or required fields.")
        media_url = args[0]
        values = args[1:]

    if len(values) < required_count:
        raise UploadError("Missing required fields.")
    return media_url, values


@app.on_message(filters.command("upload") & uploader_filter)
@handle_errors
async def upload_waifu_handler(_, message: types.Message):
    try:
        args = _parse_command_args(message)
    except ValueError as e:
        return await message.reply_text(
            f"❌ <b>Parsing Error:</b> {html_escape(str(e))}", parse_mode=enums.ParseMode.HTML
        )

    if args is None:
        return

    is_reply = _message_has_upload_media(message.reply_to_message)
    try:
        media_url, values = _split_media_args(args, is_reply, 2)
        name, anime = values[0], values[1]
    except UploadError:
        return await message.reply_text(
            UPLOAD_USAGE + UPLOAD_CONTENT_RULES, parse_mode=enums.ParseMode.HTML
        )

    status = await message.reply_text(
        "⏳ <b>Processing upload...</b>", parse_mode=enums.ParseMode.HTML
    )
    temp_path = None

    try:
        temp_path = await _materialize_message_media(
            message,
            media_url=media_url,
            is_reply=is_reply,
            status=status,
            temp_prefix=f"tg_char_{message.id}",
        )
        await status.edit_text("☁️ Uploading media to secure host...")
        character = await upload_character_from_path(
            temp_path,
            name=name,
            anime=anime,
            added_by_id=message.from_user.id,
            added_by_name=message.from_user.first_name,
        )
        final_url = character["img_url"]
        reward = await grant_upload_reward(message.from_user.id, source="bot_character")
        reward_text = format_upload_reward(reward)
        reward_line = f"\nReward: <code>{html_escape(reward_text)}</code>" if reward_text else ""
        await status.edit_text(
            f"✅ <b>Waifu Uploaded!</b>\n"
            f"ID: <code>{character['id']}</code>\n"
            f"Name: {html_escape(character['name'])}\n"
            f"Host: {'Catbox' if 'catbox' in final_url else 'ImgBB'}"
            f"{reward_line}",
            parse_mode=enums.ParseMode.HTML,
        )
    except UploadError as e:
        await status.edit_text(f"❌ {html_escape(str(e))}", parse_mode=enums.ParseMode.HTML)
    except Exception as e:
        LOGGER.error("Upload Failure: %s", e, exc_info=True)
        await status.edit_text(
            "❌ Upload failed. Check the media and try again.", parse_mode=enums.ParseMode.HTML
        )
    finally:
        remove_temp_file(temp_path)


@app.on_message(filters.command(["delchar", "del"]) & sudo_filter)
@handle_errors
async def delete_waifu_handler(_, message: types.Message):
    if len(message.command) < 2:
        return await message.reply_text(
            "❌ Usage: <code>/delchar &lt;id&gt;</code>", parse_mode=enums.ParseMode.HTML
        )
    raw_id = message.command[1]
    char_id = raw_id.zfill(2) if raw_id.isdigit() else raw_id
    character = await collection.find_one({"id": char_id})
    if not character:
        return await message.reply_text(
            f"❌ Character not found with ID: <code>{char_id}</code>",
            parse_mode=enums.ParseMode.HTML,
        )
    text = (
        f"⚠️ <b>Delete Confirmation</b>\n\n"
        f"Are you sure you want to delete this character?\n\n"
        f"🆔 ID: <code>{char_id}</code>\n"
        f"📛 Name: <b>{html_escape(character['name'])}</b>\n"
        f"🎬 Anime: {html_escape(character['anime'])}"
    )
    buttons = [
        [
            InlineKeyboardButton("✅ Confirm", callback_data=f"del_confirm:{char_id}"),
            InlineKeyboardButton("❌ Cancel", callback_data="del_cancel"),
        ]
    ]
    await message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup(buttons),
        parse_mode=enums.ParseMode.HTML,
    )


@app.on_callback_query(filters.regex(r"^del_") & sudo_filter)
async def delete_callback_handler(_, query: types.CallbackQuery):
    data = query.data.split(":")
    action = data[0]
    if action == "del_cancel":
        await query.message.delete()
        return await query.answer("Deletion cancelled.")
    if action == "del_confirm":
        char_id = data[1]
        character = await collection.find_one_and_delete({"id": char_id})
        if character:
            msg_id = character.get("message_id")
            if msg_id:
                try:
                    await app.delete_messages(config.GALLERY_CHANNEL_ID, msg_id)
                except Exception as e:
                    LOGGER.debug(f"Failed to delete gallery message {msg_id}: {e}")
            await query.message.edit_text(
                f"✅ <b>Deleted!</b>\n"
                f"ID: <code>{char_id}</code>\n"
                f"Name: <b>{html_escape(character['name'])}</b>",
                parse_mode=enums.ParseMode.HTML,
            )
            await query.answer("Character deleted.")
            from backend.services.audit import audit_record

            await audit_record(
                actor_id=query.from_user.id,
                action="character.delete",
                target_type="character",
                target_id=char_id,
                summary=f"Deleted character {character.get('name', char_id)}",
                metadata={"name": character.get("name")},
                surface="bot",
            )
        else:
            await query.answer("❌ Error: Character not found or already deleted.", show_alert=True)
            await query.message.delete()
