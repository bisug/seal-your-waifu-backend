import asyncio
import random

from pyrogram import enums, errors, filters, types

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.tasks import run_background_task
from backend.core.utils import handle_errors, html_escape, reply_media_dynamic
from backend.database import group_user_totals_collection
from backend.modules.progression.achievements import check_achievements
from backend.modules.progression.quests import update_quest_progress
from backend.services.progression import add_xp
from backend.services.spawns import (
    SPAWN_ALREADY_GUESSED_MESSAGE,
    SPAWN_WRONG_GUESS_MESSAGE,
    claim_active_character,
    claim_spawn_choice,
    find_spawn_choice_index,
    get_chat_state,
    normalize_spawn_name,
)
from backend.services.waifu import get_character_image
from config import config

LOGGER = get_logger(__name__)


async def _post_catch_rewards(user_id: int, chat_id: int, character: dict, *, grouped=False):
    if not grouped:
        await group_user_totals_collection.update_one(
            {"group_id": chat_id, "user_id": user_id}, {"$inc": {"count": 1}}, upsert=True
        )
    await asyncio.gather(
        add_xp(user_id, 10, "character_catch"),
        update_quest_progress(user_id, "catch_master", 1),
        update_quest_progress(user_id, "weekly_catch", 1),
        update_quest_progress(user_id, "pass_collector", 1),
    )
    await check_achievements(user_id)


@app.on_message(filters.command("seal") & filters.group)
@handle_errors
async def seal_handler(_, message: types.Message):

    if not message.from_user:
        return
    chat_id = message.chat.id
    user_id = message.from_user.id
    state = await get_chat_state(chat_id)
    character = state.get("last_character")
    if not character:
        return await message.reply_text("There's no character to collect right now!")
    if state.get("first_correct_guess") is not None:
        return
    if len(message.command) < 2:
        return await message.reply_text(
            "Provide the character's name! Usage: <code>/seal &lt;name&gt;</code>",
            parse_mode=enums.ParseMode.HTML,
        )
    guess = " ".join(message.command[1:]).strip()
    choices = state.get("choices") or []
    matching_index = find_spawn_choice_index(choices, guess) if choices else None

    is_match = normalize_spawn_name(guess) == normalize_spawn_name(character["name"])

    if choices and state.get("message_id"):
        choice_index = matching_index
        if choice_index is None:
            choice_index = next(
                (
                    index
                    for index, choice in enumerate(choices)
                    if str(choice["id"]) != str(character["id"])
                ),
                None,
            )
            if choice_index is None:
                return
        status, claimed_character = await claim_spawn_choice(
            chat_id, user_id, state["message_id"], choice_index
        )
        if status == "wrong":
            return await message.reply_text(SPAWN_WRONG_GUESS_MESSAGE)
        if status != "won":
            return await message.reply_text(
                {
                    "already_guessed": SPAWN_ALREADY_GUESSED_MESSAGE,
                    "expired": "This spawn has expired.",
                    "unavailable": "This spawn is no longer active.",
                }.get(status, "This spawn is no longer active.")
            )
        await _post_catch_rewards(user_id, chat_id, claimed_character, grouped=True)
        caption = (
            f'<b><a href="tg://user?id={user_id}">{html_escape(message.from_user.first_name)}</a> '
            f"caught the character!</b>\n\n"
            f"<b>Name:</b> {html_escape(claimed_character['name'])}\n"
            f"<b>Anime:</b> {html_escape(claimed_character['anime'])}\n"
            "Added to your harem!"
        )
        claimed_img = get_character_image(claimed_character)
        return await reply_media_dynamic(
            message, claimed_img, caption=caption, parse_mode=enums.ParseMode.HTML
        )

    if is_match:
        status, character = await claim_active_character(chat_id, user_id)
        if status != "won":
            return await message.reply_text("This spawn is no longer active.")

        async def send_reactions():
            try:
                emojis = ["🔥", "🎉", "🤩", "👏"]
                selected = random.choice(emojis)

                await app.send_reaction(chat_id, message_id=message.id, emoji=selected)
            except errors.MessageIdInvalid:
                pass
            except errors.RPCError as e:
                LOGGER.debug(f"Reaction task handled: {e}")

        run_background_task(send_reactions())
        await _post_catch_rewards(user_id, chat_id, character, grouped=True)
        spawn_msg_id = state.get("message_id")
        if spawn_msg_id:
            try:
                await app.delete_messages(chat_id, spawn_msg_id)
            except errors.RPCError:
                pass
        caption = (
            f'<b><a href="tg://user?id={message.from_user.id}">{html_escape(message.from_user.first_name)}</a> caught the character!</b>\n\n'
            f"<b>Name:</b> {html_escape(character['name'])}\n"
            f"<b>Anime:</b> {html_escape(character['anime'])}\n"
            f"Added to your harem!"
        )
        char_img = (
            character.get("img_url")
            or character.get("image_url")
            or character.get("image")
            or character.get("url")
            or character.get("img")
        )
        await reply_media_dynamic(
            message, char_img, caption=caption, parse_mode=enums.ParseMode.HTML
        )


@app.on_callback_query(filters.regex(r"^spawn_guess:"))
@handle_errors
async def spawn_guess_handler(_, query: types.CallbackQuery):
    try:
        choice_index = int(query.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await query.answer("Invalid choice.", show_alert=True)
    status, character = await claim_spawn_choice(
        query.message.chat.id, query.from_user.id, query.message.id, choice_index
    )
    if status == "wrong":
        await query.answer(SPAWN_WRONG_GUESS_MESSAGE, show_alert=True)
        return
    if status != "won":
        messages = {
            "already_guessed": SPAWN_ALREADY_GUESSED_MESSAGE,
            "expired": "This spawn has expired.",
            "unavailable": "This spawn is no longer active.",
        }
        await query.answer(messages.get(status, "This spawn is no longer active."))
        return

    await query.answer("🎉 Correct! You caught the character!", show_alert=True)
    mention = query.from_user.first_name
    caption = (
        f'🎉 <b><a href="tg://user?id={query.from_user.id}">{html_escape(mention)}</a> '
        f"caught the character!</b>\n\n"
        f"<b>Name:</b> {html_escape(character['name'])}\n"
        f"<b>Anime:</b> {html_escape(character['anime'])}\n"
        "Added to your harem!"
    )
    try:
        if config.RICH_MESSAGES and getattr(query.message, "rich_message", None):
            await app.edit_message_text(
                query.message.chat.id,
                query.message.id,
                rich_message=types.InputRichMessage(
                    blocks=[
                        types.InputRichBlockSectionHeading(
                            text=f"🎉 {mention} caught the character!", size=2
                        ),
                        types.InputRichBlockPhoto(
                            photo=types.InputMediaPhoto(media=character["img_url"])
                        ),
                        types.InputRichBlockParagraph(
                            text=[
                                types.RichTextBold(text=f"Name: {character['name']}\n"),
                                types.RichTextBold(text=f"Anime: {character['anime']}\n"),
                                "Added to your harem!",
                            ]
                        ),
                        types.InputRichBlockFooter(
                            text="Catch complete · Check /harem for your collection."
                        ),
                    ]
                ),
            )
        else:
            await query.message.edit_caption(caption=caption, parse_mode=enums.ParseMode.HTML)
    except errors.MessageNotModified:
        pass
    await _post_catch_rewards(query.from_user.id, query.message.chat.id, character, grouped=True)
