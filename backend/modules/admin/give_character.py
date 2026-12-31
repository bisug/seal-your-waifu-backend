from pyrogram import filters, types

from bots.main import app
from config import config
from core.utils import get_user_id_query, handle_errors, html_escape, safe_numeric_id
from database import collection, user_collection
from services.user import add_char_to_user


@app.on_message(filters.command("give") & filters.user(config.OWNER_ID))
@handle_errors
async def give_cmd(_, message: types.Message) -> None:
    recipient = (
        message.reply_to_message.from_user if message.reply_to_message else message.from_user
    )
    user_id = recipient.id
    if len(message.command) < 2:
        await message.reply_text("Please provide a character ID.")
        return
    character_id = message.command[1]
    numeric_id = safe_numeric_id(character_id)
    ids = [character_id] if numeric_id is None else [character_id, numeric_id]
    character = await collection.find_one({"id": {"$in": ids}})
    if not character:
        await message.reply_text("Character not found.")
        return
    existing_user = await user_collection.find_one(
        {**get_user_id_query(user_id), "characters.id": {"$in": ids}},
        {"id": 1},
    )
    recipient_name = html_escape(recipient.first_name)
    if existing_user:
        await message.reply_text(
            f"{recipient_name} already has {character['name']} in their harem!"
        )
        return
    await add_char_to_user(user_id, character)
    await message.reply_text(f"Character {character['name']} added to {recipient_name}'s harem!")
