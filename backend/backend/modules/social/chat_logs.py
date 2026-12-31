import asyncio

from pyrogram import filters, types

from backend.bots.main import app
from backend.core.utils import handle_errors
from backend.database import group_collection, message_counts_collection, spawns_collection
from config import config


async def _get_bot_id(client=None) -> int | None:
    bot = client or app
    me = getattr(bot, "me", None)
    if me is not None and isinstance(getattr(me, "id", None), int):
        return me.id
    bot_id = getattr(bot, "bot_id", None)
    if isinstance(bot_id, int):
        return bot_id
    if config.BOT_ID:
        return config.BOT_ID
    if hasattr(bot, "get_me"):
        res = bot.get_me()
        if asyncio.iscoroutine(res):
            res = await res
        if res and isinstance(getattr(res, "id", None), int):
            return res.id
    return None


@app.on_message(filters.new_chat_members)
@handle_errors
async def on_new_chat_members(client, message: types.Message):
    bot_id = await _get_bot_id(client)
    if not bot_id:
        return
    new_members = [user.id for user in (message.new_chat_members or [])]
    if bot_id in new_members:
        chat_id = message.chat.id
        chat_title = message.chat.title
        existing_group = await group_collection.find_one({"group_id": chat_id})
        if not existing_group:
            await group_collection.insert_one({"group_id": chat_id, "group_name": chat_title})


@app.on_message(filters.left_chat_member)
@handle_errors
async def on_left_chat_member(client, message: types.Message):
    bot_id = await _get_bot_id(client)
    if not bot_id:
        return
    left_user = getattr(message, "left_chat_member", None)
    if left_user and bot_id == left_user.id:
        chat_id = message.chat.id
        await group_collection.delete_one({"group_id": chat_id})
        await spawns_collection.delete_one({"chat_id": chat_id})
        await message_counts_collection.delete_one({"chat_id": str(chat_id)})


