import asyncio
import logging

from pyrogram import filters, types

from backend.bots.main import app
from backend.services.spawn_utils import get_target_spawn_frequency
from backend.services.spawns import (
    _next_pokemon_spawn_slot,
    get_active_pokemon_spawn,
    increment_message_count,
    send_character,
    send_pokemon_spawn,
    track_user_activity,
)

SPAWN_LOGGER = logging.getLogger("backend.spawns")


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
            SPAWN_LOGGER.info(f"Pokémon spawn triggered in {chat_id} (count={count})")
            if await send_pokemon_spawn(chat_id):
                return
        SPAWN_LOGGER.info(
            f"Standard spawn triggered in {chat_id} (count={count}, freq={target_freq})"
        )
        await send_character(chat_id)
