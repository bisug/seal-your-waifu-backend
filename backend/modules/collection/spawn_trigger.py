import asyncio
import logging

from pyrogram import enums, filters, types

from bots.main import app
from core.utils import handle_errors
from services.roles import moderator
from services.spawns import (
    _next_pokemon_spawn_slot,
    get_active_pokemon_spawn,
    get_message_count,
    get_target_spawn_frequency,
    increment_message_count,
    send_character,
    send_pokemon_spawn,
    track_user_activity,
)

SPAWN_LOGGER = logging.getLogger("spawns")


@app.on_message(filters.group & ~filters.bot, group=1)
async def message_counter_handler(_, message: types.Message):
    chat = message.chat
    if not chat or not message.from_user:
        return
    if getattr(message.from_user, "is_bot", False):
        return
    chat_id = chat.id
    user_id = message.from_user.id

    _, count = await asyncio.gather(
        track_user_activity(chat_id, user_id),
        increment_message_count(chat_id, user_id),
    )

    if count % 10 == 0:
        SPAWN_LOGGER.info(f"Chat {chat_id} reached {count} messages.")

    target_freq, _ = await get_target_spawn_frequency(chat_id)
    if count % target_freq == 0:
        if await _next_pokemon_spawn_slot(chat_id) and not await get_active_pokemon_spawn(chat_id):
            SPAWN_LOGGER.info(f"PokAcmon spawn triggered in {chat_id} (count={count})")
            if await send_pokemon_spawn(chat_id):
                return
        SPAWN_LOGGER.info(
            f"Standard spawn triggered in {chat_id} (count={count}, freq={target_freq})"
        )
        await send_character(chat_id)


@app.on_message(filters.command("cnow") & filters.group)
@handle_errors
async def cnow_handler(_, message: types.Message):
    if not message.from_user or not moderator(message.from_user.id):
        return
    await send_character(message.chat.id, force=True)


@app.on_message(filters.command("messagecount") & filters.group)
@handle_errors
async def messagecount_handler(_, message: types.Message):
    chat_id = message.chat.id
    count = await get_message_count(chat_id)
    target_freq, active_count = await get_target_spawn_frequency(chat_id)
    remaining = target_freq - (count % target_freq)
    response = (
        f"?? <b>Chat Activity Status</b>\n\n"
        f"?? <b>Total Messages:</b> <code>{count}</code>\n"
        f"?? <b>Active Users:</b> <code>{active_count}</code>\n"
        f"?? <b>Spawn Frequency:</b> Every <code>{target_freq}</code> messages\n"
        f"? <b>Next Spawn In:</b> <code>{remaining}</code> messages"
    )
    await message.reply_text(response, parse_mode=enums.ParseMode.HTML)
