import asyncio
import json
import os
import shlex
import tempfile
import uuid

import httpx
from cachetools import LRUCache
from pyrogram import enums, filters, types

from backend import sudo_filter
from backend.bots.main import app
from backend.core.cache import cache_delete, cache_get, cache_set
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape
from backend.database import collection
from backend.services.uploads import remove_temp_file
from backend.services.waifu import get_character_by_id, upload_media_safely
from config import config

LOGGER = get_logger(__name__)


def _write_temp_image(fd: int, data: bytes) -> None:
    with os.fdopen(fd, "wb") as file_obj:
        file_obj.write(data)


LOG_GROUP_ID = config.LOG_GROUP_ID
_MAX_PENDING_UPDATES = 1000
_pending_updates: LRUCache[str, dict] = LRUCache(maxsize=_MAX_PENDING_UPDATES)


def _remember_update(proposal_id: str, proposal_data: dict):
    _pending_updates[proposal_id] = proposal_data


def _forget_update(proposal_id: str):
    _pending_updates.pop(proposal_id, None)


async def _parse_update_args(cmd_args: list[str], message: types.Message) -> dict | None:

    updates = {}
    for arg in cmd_args:
        if "=" not in arg:
            continue
        key, val = arg.split("=", 1)
        key = key.lower().strip()
        val = val.strip()
        if key == "name":
            updates["name"] = val.title()
        elif key == "anime":
            updates["anime"] = val.title()
        elif key in ("url", "img_url"):
            if not val.startswith(("http://", "https://")):
                await message.reply_text("❌ Invalid URL scheme.")
                return None
            updates["img_url"] = val
    if not updates:
        await message.reply_text("❌ No valid fields to update provided.")
        return None
    return updates


@app.on_message(filters.command("update") & sudo_filter)
@handle_errors
async def update_waifu_handler(_, message: types.Message):

    cmd_text = message.text or message.caption
    if not cmd_text:
        return
    try:
        cmd_args = shlex.split(cmd_text)[1:]
    except ValueError as e:
        return await message.reply_text(f"❌ <b>Parsing Error:</b> {e}")
    if len(cmd_args) < 2:
        return await message.reply_text(
            '❌ <b>Usage:</b>\n<code>/update &lt;id&gt; name="New Name" anime="New Anime" url="new_url"</code>',
            parse_mode=enums.ParseMode.HTML,
        )
    char_id = cmd_args[0]
    character = await get_character_by_id(char_id)
    if not character:
        return await message.reply_text("❌ Character not found.")
    updates = await _parse_update_args(cmd_args[1:], message)
    if updates is None:
        return

    proposal_id = str(uuid.uuid4())[:8]
    proposal_data = {
        "char_id": char_id,
        "updates": updates,
        "old": {
            "name": character["name"],
            "anime": character["anime"],
            "img_url": character["img_url"],
        },
    }

    await cache_set(f"upd:{proposal_id}", json.dumps(proposal_data), 3600)
    _remember_update(proposal_id, proposal_data)

    diff_text = f"<b>🆕 Update Proposal for ID:</b> <code>{char_id}</code>\n\n"
    for k, new_v in updates.items():
        old_v = proposal_data["old"].get(k)
        diff_text += f"🔹 <b>{k.title()}:</b>\n  <s>{html_escape(str(old_v))}</s>\n  ➡️ <code>{html_escape(str(new_v))}</code>\n\n"
    diff_text += f'Proposed by <a href="tg://user?id={message.from_user.id}">{html_escape(message.from_user.first_name)}</a>'
    buttons = [
        [
            types.InlineKeyboardButton("✅ Confirm", callback_data=f"upd_cnf:{proposal_id}"),
            types.InlineKeyboardButton("❌ Cancel", callback_data=f"upd_can:{proposal_id}"),
        ]
    ]
    try:
        preview_url = updates.get("img_url", character["img_url"])
        await app.send_media_safe(
            chat_id=LOG_GROUP_ID,
            media_url=preview_url,
            caption=diff_text,
            reply_markup=types.InlineKeyboardMarkup(buttons),
            parse_mode=enums.ParseMode.HTML,
        )
        await message.reply_text(
            f"⏳ Proposal sent to the log group (ID: <code>{proposal_id}</code>).",
            parse_mode=enums.ParseMode.HTML,
        )
    except Exception as e:
        LOGGER.error(f"Proposal Failure: {e}")
        await message.reply_text(f"❌ Failed to send proposal: {e}")


@app.on_callback_query(filters.regex(r"^upd_(cnf|can):"))
async def update_callback_handler(_, query: types.CallbackQuery):

    from backend.services.roles import is_sudo_or_owner

    if not is_sudo_or_owner(query.from_user.id):
        return await query.answer("❌ Only sudo users can review proposals.", show_alert=True)
    action, prop_id = query.data.split(":")
    raw_data = await cache_get(f"upd:{prop_id}")
    data = json.loads(raw_data) if raw_data else _pending_updates.get(prop_id)
    if not data:
        await query.answer("⌛ Proposal expired or not found.", show_alert=True)
        return await query.message.delete()
    if action == "can":
        await query.answer("❌ Update cancelled.")
        await cache_delete(f"upd:{prop_id}")
        _forget_update(prop_id)
        return await query.message.delete()

    await query.answer("⚙️ Applying changes...", show_alert=True)
    char_id = data["char_id"]
    updates = data["updates"]
    status_msg = await app.send_message_safe(
        LOG_GROUP_ID,
        f"⏳ Processing Update for <code>{char_id}</code>...",
        parse_mode=enums.ParseMode.HTML,
    )
    try:
        if "img_url" in updates:
            temp_path = None
            try:
                async with httpx.AsyncClient() as client:
                    resp = await client.get(updates["img_url"], timeout=20.0)
                    if resp.status_code == 200:
                        fd, temp_path = await asyncio.to_thread(
                            tempfile.mkstemp, prefix="upd_img_", suffix=".img"
                        )
                        await asyncio.to_thread(_write_temp_image, fd, resp.content)
                        final_url = await upload_media_safely(temp_path)
                        if final_url:
                            updates["img_url"] = final_url
                        else:
                            raise Exception("Re-hosting failed.")
                    else:
                        raise Exception(f"Failed to fetch new image (HTTP {resp.status_code})")
            finally:
                remove_temp_file(temp_path)

        await collection.update_one({"id": char_id}, {"$set": updates})

        updated_char = await get_character_by_id(char_id)

        msg_id = updated_char.get("message_id")
        if msg_id:
            new_caption = (
                f"<b>Character Name:</b> {html_escape(updated_char['name'])}\n"
                f"<b>Anime Name:</b> {html_escape(updated_char['anime'])}\n"
                f"<i>(Updated by Admin)</i>"
            )
            try:
                if "img_url" in updates:
                    media_type = (
                        "video"
                        if updates["img_url"].endswith((".mp4", ".webm", ".gif"))
                        else "photo"
                    )
                    await app.edit_message_media(
                        chat_id=config.GALLERY_CHANNEL_ID,
                        message_id=msg_id,
                        media=types.InputMedia(
                            media=updates["img_url"],
                            caption=new_caption,
                            parse_mode=enums.ParseMode.HTML,
                            type=media_type,
                        ),
                    )
                else:
                    await app.edit_message_caption(
                        chat_id=config.GALLERY_CHANNEL_ID,
                        message_id=msg_id,
                        caption=new_caption,
                        parse_mode=enums.ParseMode.HTML,
                    )
            except Exception as me:
                LOGGER.warning(f"Gallery Edit Failed for {char_id}: {me}")
        await status_msg.edit_text(
            f"✅ <b>Character {char_id} Updated!</b>\n\n"
            + "\n".join([f"• {k}: {v}" for k, v in updates.items()]),
            parse_mode=enums.ParseMode.HTML,
        )
        await query.message.delete()
        await cache_delete(f"upd:{prop_id}")
        _forget_update(prop_id)
        from backend.services.audit import audit_record

        await audit_record(
            actor_id=query.from_user.id,
            action="character.update",
            target_type="character",
            target_id=char_id,
            summary=f"Updated character {char_id}",
            metadata={"updates": str(updates)},
            surface="bot",
        )
    except Exception as e:
        LOGGER.error(f"Update Confirmation Error: {e}")
        await status_msg.edit_text(f"❌ <b>Update Failed:</b> {html_escape(str(e))}")
