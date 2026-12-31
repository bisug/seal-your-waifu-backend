from pyrogram import filters, types

from bots.main import app
from core.utils import handle_errors
from services.roles import moderator
from services.spawns import send_character


@app.on_message(filters.command("cnow") & filters.group)
@handle_errors
async def cnow_handler(_, message: types.Message):
    if not message.from_user or not moderator(message.from_user.id):
        return
    await send_character(message.chat.id, force=True)
