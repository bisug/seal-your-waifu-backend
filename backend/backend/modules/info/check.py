from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape, reply_media_dynamic
from backend.database import collection

LOGGER = get_logger(__name__)


@app.on_message(filters.command("check"))
@handle_errors
async def check_character(_, message: types.Message) -> None:
    try:
        if len(message.command) < 2:
            await message.reply_text(
                "Incorrect format. Please use: <code>/check character_id</code>",
                parse_mode=enums.ParseMode.HTML,
            )
            return
        character_id = message.command[1]
        character = await collection.find_one({"id": character_id})
        if character:
            response_message = (
                f"<b>Character Name:</b> {html_escape(character['name'])}\n"
                f"<b>Anime:</b> {html_escape(character['anime'])}\n"
                f"<b>Character ID:</b> <code>{character['id']}</code>\n"
            )
            await reply_media_dynamic(
                message,
                character["img_url"],
                caption=response_message,
                parse_mode=enums.ParseMode.HTML,
            )
        else:
            await message.reply_text("Character not found.")
    except Exception as e:
        LOGGER.error(f"Error in check_character: {e}")
        await message.reply_text(f"Error: {e!s}")
