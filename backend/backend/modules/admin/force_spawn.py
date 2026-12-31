from pyrogram import filters, types

from backend.bots.main import app
from backend.core.utils import handle_errors
from backend.services.roles import moderator
from backend.services.spawns import send_character


@app.on_message(filters.command("cnow") & filters.group)
@handle_errors
async def cnow_handler(_, message: types.Message):
    if not message.from_user or not moderator(message.from_user.id):
        return
    await send_character(message.chat.id, force=True)
