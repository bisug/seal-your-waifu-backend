from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import ensure_registered, handle_errors, html_escape
from backend.services.balance import update_user_balance
from backend.services.pokemon import add_pokemon_xp, get_catalog_pokemon, grant_pokemon
from backend.services.progression import add_xp
from backend.services.spawns import (
    POKEMON_GUESS_MON_XP,
    POKEMON_GUESS_REWARD,
    POKEMON_GUESS_XP,
    SPAWN_ALREADY_GUESSED_MESSAGE,
    SPAWN_WRONG_GUESS_MESSAGE,
    claim_pokemon_choice,
    find_spawn_choice_index,
    get_active_pokemon_spawn,
)
from config import config

LOGGER = get_logger(__name__)


async def _reward_pokemon_guess(
    chat_id: int,
    user: types.User,
    spawn: dict,
    *,
    query: types.CallbackQuery | None = None,
) -> None:
    granted = await grant_pokemon(user.id, spawn["dex"])
    cat = await get_catalog_pokemon(spawn["dex"])
    mon_name = cat["name"] if cat else spawn["name"]

    evo = None
    if granted:
        status_line = f"🎉 <b>{html_escape(mon_name)}</b> was added to your collection!"
        rich_status = f"🎉 {mon_name} was added to your collection!"
    else:
        _, dup_evo = await add_pokemon_xp(user.id, 50, "duplicate_catch", dex=spawn["dex"])
        evo = dup_evo
        status_line = (
            f"🔄 Duplicate catch! Your <b>{html_escape(mon_name)}</b> gained <b>+50 XP</b>!"
        )
        rich_status = f"🔄 Duplicate catch! {mon_name} gained +50 XP!"

    _, partner_evo = await add_pokemon_xp(user.id, POKEMON_GUESS_MON_XP, "pokemon_guess")
    if partner_evo and not evo:
        evo = partner_evo

    await update_user_balance(user.id, POKEMON_GUESS_REWARD)
    await add_xp(user.id, POKEMON_GUESS_XP, "pokemon_guess")
    mention = user.first_name
    mention_html = f'<a href="tg://user?id={user.id}">{html_escape(mention)}</a>'
    text = (
        f"✅ {mention_html} guessed the Pokémon!\n"
        f"🌀 It was <b>{html_escape(mon_name)}</b> (#{int(spawn['dex']):03d})\n"
        f"{status_line}\n"
        f"💰 <b>Reward:</b> +{POKEMON_GUESS_REWARD} Coins\n"
        f"📈 <b>+{POKEMON_GUESS_XP} XP</b> · partner <b>+{POKEMON_GUESS_MON_XP} XP</b>"
    )
    if evo:
        text += (
            f"\n✨ <b>{html_escape(evo['from_name'])}</b> evolved into "
            f"<b>{html_escape(evo['to_name'])}</b>!"
        )

    if query:
        try:
            if config.RICH_MESSAGES and getattr(query.message, "rich_message", None):
                await app.edit_message_text(
                    query.message.chat.id,
                    query.message.id,
                    rich_message=types.InputRichMessage(
                        blocks=[
                            types.InputRichBlockSectionHeading(
                                text=f"✅ {mention} guessed the Pokémon!", size=2
                            ),
                            types.InputRichBlockPhoto(
                                photo=types.InputMediaPhoto(media=spawn.get("img"))
                            ),
                            types.InputRichBlockParagraph(
                                text=[
                                    types.RichTextBold(text=f"Pokédex: #{int(spawn['dex']):03d}\n"),
                                    types.RichTextBold(
                                        text=f"Reward: {POKEMON_GUESS_REWARD} Coins\n"
                                    ),
                                    types.RichTextBold(
                                        text=(
                                            f"XP: +{POKEMON_GUESS_XP} Player · "
                                            f"+{POKEMON_GUESS_MON_XP} Partner"
                                        )
                                    ),
                                ]
                            ),
                            types.InputRichBlockFooter(text=rich_status),
                        ]
                    ),
                )
            else:
                await query.message.edit_caption(caption=text, parse_mode=enums.ParseMode.HTML)
        except Exception as e:
            LOGGER.error(f"Failed to edit Pokémon guess result: {e}")
    else:
        await app.send_media_safe(
            chat_id, media_url=spawn.get("img"), caption=text, parse_mode=enums.ParseMode.HTML
        )
    if evo:
        evo_cat = await get_catalog_pokemon(evo["to"])
        if evo_cat and evo_cat.get("img"):
            await app.send_media_safe(
                chat_id,
                media_url=evo_cat["img"],
                caption=(
                    f"✨ <b>{html_escape(evo['from_name'])}</b> evolved into "
                    f"<b>{html_escape(evo['to_name'])}</b>!"
                ),
                parse_mode=enums.ParseMode.HTML,
            )


@app.on_callback_query(filters.regex(r"^pokemon_guess:"))
@handle_errors
async def pokemon_guess_callback(_, query: types.CallbackQuery):
    try:
        choice_index = int(query.data.split(":", 1)[1])
    except (IndexError, ValueError):
        return await query.answer("Invalid choice.", show_alert=True)
    status, pokemon = await claim_pokemon_choice(
        query.message.chat.id, query.from_user.id, query.message.id, choice_index
    )
    if status == "wrong":
        return await query.answer(SPAWN_WRONG_GUESS_MESSAGE, show_alert=True)
    if status != "won":
        return await query.answer(
            {
                "already_guessed": SPAWN_ALREADY_GUESSED_MESSAGE,
                "expired": "This spawn has expired.",
            }.get(status, "This spawn is no longer active.")
        )
    await query.answer("🎉 Correct! You caught the Pokémon!", show_alert=True)
    await _reward_pokemon_guess(query.message.chat.id, query.from_user, pokemon, query=query)


@app.on_message(
    filters.group
    & filters.text
    & ~filters.bot
    & ~filters.command(["seal", "nguess", "top", "ctop"]),
    group=2,
)
@handle_errors
async def pokemon_guess_handler(_, message: types.Message):

    if not message.from_user or not message.text:
        return
    if message.text.startswith("/"):
        return
    chat_id = message.chat.id
    spawn = await get_active_pokemon_spawn(chat_id)
    if not spawn:
        return
    choices = spawn.get("choices") or [spawn]
    choice_index = find_spawn_choice_index(choices, message.text)
    if choice_index is None:
        return
    user = message.from_user
    if not await ensure_registered(message, user):
        return
    status, pokemon = await claim_pokemon_choice(
        chat_id, user.id, spawn["message_id"], choice_index
    )
    if status != "won":
        return await message.reply_text(
            {
                "wrong": SPAWN_WRONG_GUESS_MESSAGE,
                "already_guessed": SPAWN_ALREADY_GUESSED_MESSAGE,
                "expired": "This spawn has expired.",
                "unavailable": "This spawn is no longer active.",
            }.get(status, "This spawn is no longer active.")
        )
    await _reward_pokemon_guess(chat_id, user, pokemon)
