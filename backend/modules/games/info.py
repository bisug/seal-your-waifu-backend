from pyrogram import enums, filters, types

from bots.main import app
from config import config


@app.on_message(filters.command("games"))
async def games_handler(_, message: types.Message):
    text = (
        "<b>Games</b>\n\n"
        "Play in chat and earn rewards:\n"
        "- <code>/nguess</code> - guess the character from image\n"
        "- <code>/quiz</code> - anime trivia\n"
        "- <code>/scramble</code> - unscramble the character name\n\n"
        "Rankings: <code>/top</code> (Games tab)\n"
        "Your totals: <code>/stats</code>"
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
