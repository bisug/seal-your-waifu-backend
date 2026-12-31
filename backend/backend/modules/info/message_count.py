from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.utils import handle_errors
from backend.services.spawn_utils import get_target_spawn_frequency
from backend.services.spawns import get_message_count


@app.on_message(filters.command("messagecount") & filters.group)
@handle_errors
async def messagecount_handler(_, message: types.Message):
    chat_id = message.chat.id
    count = await get_message_count(chat_id)
    target_freq, active_count = await get_target_spawn_frequency(chat_id)
    remaining = target_freq - (count % target_freq)
    response = (
        f"📊 <b>Chat Activity Status</b>\n\n"
        f"🔹 <b>Total Messages:</b> <code>{count}</code>\n"
        f"🔹 <b>Active Users:</b> <code>{active_count}</code>\n"
        f"🔹 <b>Spawn Frequency:</b> Every <code>{target_freq}</code> messages\n"
        f"⏳ <b>Next Spawn In:</b> <code>{remaining}</code> messages"
    )
    await message.reply_text(response, parse_mode=enums.ParseMode.HTML)
