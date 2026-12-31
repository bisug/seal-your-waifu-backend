from pyrogram import enums, filters, types

from bots.main import app
from config import config


@app.on_message(filters.command("games"))
async def games_handler(_, message: types.Message):
    text = (
        "🎮 <b>Games</b>\n\n"
        "Play in chat and earn coins.\n\n"
        "<b>/nguess</b> — guess the character from an image\n"
        "<b>/quiz</b> — answer anime trivia\n"
        "<b>/scramble</b> — unscramble a character name\n\n"
        "<b>Leaderboard:</b> /top (select Games)\n"
        "<b>Your totals:</b> /stats"
    )
    buttons = [
        [
            types.InlineKeyboardButton(
                "Support",
                url=f"https://t.me/{config.SUPPORT_CHAT}",
                style=enums.ButtonStyle.PRIMARY,
            ),
            types.InlineKeyboardButton(
                "Updates",
                url=f"https://t.me/{config.UPDATE_CHAT}",
                style=enums.ButtonStyle.PRIMARY,
            ),
        ]
    ]
    await app.send_message_safe(
        message.chat.id,
        text,
        reply_markup=types.InlineKeyboardMarkup(buttons),
        parse_mode=enums.ParseMode.HTML,
        reply_parameters=types.ReplyParameters(message_id=message.id),
    )
