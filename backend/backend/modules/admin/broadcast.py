import asyncio

from pyrogram import enums, errors, filters, types
from pyrogram.errors import FloodWait

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import handle_errors
from backend.database import group_collection, total_pm_users
from config import config

LOGGER = get_logger(__name__)


_SEND_DELAY = 0.08
_send_lock = asyncio.Lock()
_last_send_at = 0.0


async def _wait_for_send_slot() -> None:
    """Keep one global send rate across broadcasts, not one per broadcast."""
    global _last_send_at
    loop = asyncio.get_running_loop()
    async with _send_lock:
        now = loop.time()
        delay = _SEND_DELAY - (now - _last_send_at)
        if delay > 0:
            await asyncio.sleep(delay)
            now = loop.time()
        _last_send_at = now


async def _safe_forward(msg, target_id: int, max_retries: int = 3):

    await _wait_for_send_slot()
    for attempt in range(max_retries):
        try:
            await msg.forward(target_id)
            return True
        except FloodWait as e:
            wait = e.seconds + 2 * (2**attempt)
            LOGGER.warning(f"FloodWait {e.seconds}s — sleeping {wait}s (attempt {attempt + 1})")
            await asyncio.sleep(wait)
        except (errors.UserIsBlocked, errors.PeerIdInvalid, errors.InputUserDeactivated):
            return "blocked"
        except (errors.ChatWriteForbidden, errors.ChatAdminRequired, errors.ChannelPrivate):
            return "forbidden"
        except Exception as e:
            LOGGER.error(f"Broadcast error sending to {target_id}: {e}")
            return False
    return False


@app.on_message(filters.command("broadcast") & filters.user(config.OWNER_ID))
@handle_errors
async def broadcast_handler(_, message: types.Message):
    if not message.reply_to_message:
        return await message.reply_text(
            "❌ <b>Reply to a message to broadcast.</b>", parse_mode=enums.ParseMode.HTML
        )
    cmd_parts = message.text.split()
    send_users = "-u" in cmd_parts
    send_groups = "-g" in cmd_parts
    if not send_users and not send_groups:
        send_users = send_groups = True
    msg = message.reply_to_message
    status = await message.reply_text(
        "🚀 <b>Broadcast started...</b>", parse_mode=enums.ParseMode.HTML
    )
    success_u = failed_u = success_g = failed_g = 0
    total_sent = 0
    blocked_users = []
    if send_users:
        async for user in total_pm_users.find({}, {"_id": 1}):
            user_id = user["_id"]
            result = await _safe_forward(msg, user_id)
            if result is True:
                success_u += 1
            elif result == "blocked":
                failed_u += 1
                blocked_users.append(user_id)
            else:
                failed_u += 1
            total_sent += 1
            if total_sent % 50 == 0:
                try:
                    await status.edit_text(
                        f"⏳ <b>Broadcasting...</b>\n"
                        f"👤 Users: <code>{success_u}</code> ok / <code>{failed_u}</code> fail",
                        parse_mode=enums.ParseMode.HTML,
                    )
                except FloodWait as e:
                    await asyncio.sleep(e.seconds)
                except Exception:
                    pass

        if blocked_users:
            await total_pm_users.delete_many({"_id": {"$in": blocked_users}})
    if send_groups:
        async for group in group_collection.find({}, {"group_id": 1}):
            group_id = group["group_id"]
            result = await _safe_forward(msg, group_id)
            if result is True:
                success_g += 1
            elif result == "forbidden":
                failed_g += 1
            else:
                failed_g += 1
            total_sent += 1
            if total_sent % 50 == 0:
                try:
                    await status.edit_text(
                        f"⏳ <b>Broadcasting...</b>\n"
                        f"👤 Users: <code>{success_u}</code>/<code>{success_u + failed_u}</code> "
                        f"👥 Groups: <code>{success_g}</code>/<code>{success_g + failed_g}</code>",
                        parse_mode=enums.ParseMode.HTML,
                    )
                except Exception:
                    pass
    summary = (
        "📊 <b>Broadcast Complete</b>\n\n"
        f"👤 <b>Users:</b> <code>{success_u}</code> ok / <code>{failed_u}</code> failed\n"
        f"👥 <b>Groups:</b> <code>{success_g}</code> ok / <code>{failed_g}</code> failed"
    )
    await status.edit_text(summary, parse_mode=enums.ParseMode.HTML)
