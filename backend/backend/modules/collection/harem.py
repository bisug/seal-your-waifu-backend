import math
from collections import Counter

from pyrogram import enums, errors, filters, types

from backend.bots.main import app
from backend.core.keyboard import KeyboardBuilder, get_paginated_keyboard
from backend.core.logging import get_logger
from backend.core.utils import get_user_id_query, normalize_user_id, reply_media_dynamic
from backend.core.utils import html_escape as escape
from backend.services.leaderboard import get_total_ranked_users, get_user_rank
from backend.services.progression import get_user_progress
from backend.services.waifu import get_character_image
from config import config

LOGGER = get_logger(__name__)


def _cover_image(chars: list) -> str | None:
    for char in chars:
        img = get_character_image(char)
        if img:
            return img
    return None


FORMATS = [
    "└ {name} (<code>{id}</code>) ×{count}",
    "<code>{id}</code> - {name} ×{count}",
]


@app.on_message(filters.command(["harem", "collection"]))
async def harem_handler(_, message: types.Message):
    user_id = message.from_user.id
    await show_harem(message, user_id, 0)


@app.on_callback_query(filters.regex(r"^harem_view"))
async def harem_view_btn_handler(_, query: types.CallbackQuery):
    data = query.data.split(":")

    raw_id = data[1] if len(data) > 1 else "self"
    owner_id = query.from_user.id if raw_id == "self" else int(raw_id)
    if query.from_user.id != owner_id:
        return await query.answer("❌ This is not your profile!", show_alert=True)
    await query.answer()
    await show_harem(query, owner_id, 0)


def _group_and_sort(all_chars: list, favorites: list) -> tuple[Counter, list]:

    fav_set = {str(f) for f in favorites} if favorites else set()
    char_counts = Counter()
    unique_chars_map = {}
    for char in all_chars:
        cid = char.get("id")
        if cid is None:
            continue
        cid_str = str(cid)
        char_counts[cid_str] += 1
        if cid_str not in unique_chars_map:
            unique_chars_map[cid_str] = char

    unique_chars = sorted(
        unique_chars_map.values(),
        key=lambda x: (str(x.get("id")) not in fav_set, x.get("anime", ""), x.get("name", "")),
    )
    return char_counts, unique_chars


def _render_page(
    unique_chars: list,
    char_counts: Counter,
    page: int,
    per_page: int,
    char_format: str,
    favorites: list,
) -> str:

    fav_set = {str(f) for f in favorites} if favorites else set()
    start_idx = page * per_page
    current_slice = unique_chars[start_idx : start_idx + per_page]
    last_anime = ""
    text = ""
    for char in current_slice:
        anime = char.get("anime", "Mixed")
        char_id = str(char.get("id", "N/A"))

        if anime != last_anime:
            text += f"<b>{escape(anime)}</b>\n"
            last_anime = anime

        is_fav = char_id in fav_set
        fav_icon = " ⭐" if is_fav else ""

        text += (
            char_format.format(
                anime=anime,
                id=char_id,
                name=f"{escape(char.get('name', 'Unknown'))}{fav_icon}",
                count=char_counts.get(char_id, 1),
            )
            + "\n\n"
        )
    return text


def _render_rich_page(
    unique_chars: list,
    char_counts: Counter,
    page: int,
    per_page: int,
    favorites: list,
) -> str:
    fav_set = {str(f) for f in favorites} if favorites else set()
    start_idx = page * per_page
    current_slice = unique_chars[start_idx : start_idx + per_page]
    rows = []
    for char in current_slice:
        char_id = str(char.get("id", "N/A"))
        name = escape(str(char.get("name", "Unknown")))
        if char_id in fav_set:
            name = f"⭐ {name}"
        rows.append(
            "<tr>"
            f"<td>{name}</td>"
            f"<td>{escape(str(char.get('anime', 'Mixed')))}</td>"
            f"<td><code>{escape(char_id)}</code></td>"
            f"<td>{char_counts.get(char_id, 1)}</td>"
            "</tr>"
        )
    if not rows:
        return "<p><i>No characters on this page.</i></p>"
    return (
        "<table><tr><th>Character</th><th>Anime</th><th>ID</th><th>Copies</th></tr>"
        + "".join(rows)
        + "</table>"
    )


def render_harem_rich_html(
    *,
    first_name: str,
    rank: str,
    total_ranked: str,
    level: int,
    unique_count: int,
    total_count: int,
    page: int,
    total_pages: int,
    rows_html: str,
    has_media: bool,
) -> str:
    image = '<img src="tg://photo?id=cover">' if has_media else ""
    return (
        f"<h2>📚 {escape(first_name)}'s Collection</h2>"
        f"{image}"
        f"<p><b>Rank:</b> #{escape(str(rank))} / {escape(str(total_ranked))}</p>"
        f"<p><b>Level:</b> {level} · <b>Collection:</b> {unique_count:,} unique · {total_count:,} total</p>"
        f"{rows_html}"
        f"<footer>Page {page + 1} of {total_pages} · Use the buttons to browse or search.</footer>"
    )


async def _send_harem(
    message_obj,
    harem_text: str,
    markup,
    all_chars: list,
    rich_html: str | None = None,
    pic: str | None = None,
):

    if pic is None:
        pic = _cover_image(all_chars)

    if config.RICH_MESSAGES and not isinstance(message_obj, types.CallbackQuery):
        try:
            chat_id = message_obj.chat.id
            rich_html = rich_html or harem_text
            if pic and "tg://photo?id=cover" not in rich_html:
                rich_html = f'<img src="tg://photo?id=cover">{rich_html}'
            try:
                await app.send_rich_message_draft(
                    chat_id,
                    app.rnd_id(),
                    rich_message=types.InputRichMessage(html=rich_html),
                )
            except Exception as e:
                LOGGER.debug("Rich harem draft unavailable; sending final message directly: %s", e)
            return await app.send_rich_message(
                chat_id,
                rich_message=types.InputRichMessage(
                    html=rich_html,
                    media=[
                        types.InputRichMessageMedia(
                            id="cover", media=types.InputMediaPhoto(media=pic)
                        )
                    ]
                    if pic
                    else None,
                ),
                reply_markup=markup,
            )
        except Exception as e:
            LOGGER.warning("Rich harem message failed, using legacy send: %s", e)

    if isinstance(message_obj, types.CallbackQuery):
        if config.RICH_MESSAGES and getattr(message_obj.message, "rich_message", None):
            try:
                rich_html = rich_html or harem_text
                if pic and "tg://photo?id=cover" not in rich_html:
                    rich_html = f'<img src="tg://photo?id=cover">{rich_html}'
                return await app.edit_message_text(
                    message_obj.message.chat.id,
                    message_obj.message.id,
                    rich_message=types.InputRichMessage(
                        html=rich_html,
                        media=[
                            types.InputRichMessageMedia(
                                id="cover", media=types.InputMediaPhoto(media=pic)
                            )
                        ]
                        if pic
                        else None,
                    ),
                    reply_markup=markup,
                )
            except Exception as e:
                LOGGER.warning("Rich harem edit failed, using legacy edit: %s", e)
        if pic:
            await message_obj.edit_message_media(
                media=types.InputMediaPhoto(
                    media=pic, caption=harem_text, parse_mode=enums.ParseMode.HTML
                ),
                reply_markup=markup,
            )
        else:
            await message_obj.edit_message_text(
                text=harem_text, reply_markup=markup, parse_mode=enums.ParseMode.HTML
            )
    else:
        if pic:
            await reply_media_dynamic(
                message_obj,
                pic,
                caption=harem_text,
                reply_markup=markup,
                parse_mode=enums.ParseMode.HTML,
            )
        else:
            await message_obj.reply_text(
                harem_text, reply_markup=markup, parse_mode=enums.ParseMode.HTML
            )


async def show_harem(message_obj: types.Message | types.CallbackQuery, user_id: int, page: int):
    try:
        from backend.database import user_collection

        uid_int = normalize_user_id(user_id)
        user = await user_collection.find_one(get_user_id_query(uid_int))
        if not user or not user.get("characters"):
            text = (
                "❌ <b>Harem is Empty</b>\n\n"
                "Guess a spawned character in a group or use <code>/claim</code>."
            )
            if isinstance(message_obj, types.CallbackQuery):
                return await message_obj.answer(
                    "Harem is empty. Guess a spawn in a group or use /claim.", show_alert=True
                )
            return await message_obj.reply_text(text, parse_mode=enums.ParseMode.HTML)
        all_chars = user["characters"]

        if not all_chars:
            text = (
                "❌ <b>Harem is Empty</b>\n\n"
                "Guess a spawned character in a group or use <code>/claim</code>."
            )
            if isinstance(message_obj, types.CallbackQuery):
                return await message_obj.answer(
                    "Harem is empty. Guess a spawn in a group or use /claim.", show_alert=True
                )
            return await message_obj.reply_text(text, parse_mode=enums.ParseMode.HTML)

        favorites = user.get("favorites", [])
        char_counts, unique_chars = _group_and_sort(all_chars, favorites)

        per_page = 7
        total_pages = math.ceil(len(unique_chars) / per_page)
        page = max(0, min(page, total_pages - 1))
        current_idx = user.get("current_format_index", 0)
        char_format = FORMATS[current_idx % len(FORMATS)]
        first_name = user.get("first_name", "User")

        progress = await get_user_progress(uid_int, user_data=user)
        rank = await get_user_rank(uid_int) or "N/A"
        total_ranked = await get_total_ranked_users() or "???"

        harem_text = (
            f"<b>{escape(first_name)}'s Collection</b>\n"
            f"<b>Rank:</b> <code>#{rank}</code> / {total_ranked}\n"
            f"<b>Level:</b> <code>{progress['level']}</code>\n"
            f"<b>Stats:</b> <code>{len(unique_chars)}</code> Unique | <code>{len(all_chars)}</code> Total\n"
            "━━━━━━━━━━━━━━━━━━━━━\n\n"
        )

        harem_text += _render_page(
            unique_chars, char_counts, page, per_page, char_format, favorites
        )
        harem_text += f"<i>Page {page + 1} of {total_pages}</i>"
        rich_html = render_harem_rich_html(
            first_name=first_name,
            rank=rank,
            total_ranked=total_ranked,
            level=progress["level"],
            unique_count=len(unique_chars),
            total_count=len(all_chars),
            page=page,
            total_pages=total_pages,
            rows_html=_render_rich_page(unique_chars, char_counts, page, per_page, favorites),
            has_media=bool(_cover_image(all_chars)),
        )
        is_private = (
            message_obj.message if isinstance(message_obj, types.CallbackQuery) else message_obj
        ).chat.type == enums.ChatType.PRIVATE
        markup = get_paginated_keyboard(
            page, total_pages, "h", uid_int, is_private, webapp_path="#harem"
        )
        builder = KeyboardBuilder()
        builder.keyboard = markup.inline_keyboard.copy()
        builder.add_row(
            types.InlineKeyboardButton(
                "Search Collection", switch_inline_query_current_chat=f"collection.{uid_int} "
            )
        )
        markup = builder.build()
        await _send_harem(message_obj, harem_text, markup, all_chars, rich_html)
    except errors.MessageNotModified:
        pass
    except Exception as e:
        LOGGER.error(f"Error in show_harem: {e}", exc_info=True)
        if isinstance(message_obj, types.Message):
            await message_obj.reply_text("An error occurred while fetching your harem.")


@app.on_callback_query(filters.regex(r"^h:(p|n):"))
async def harem_nav_handler(_, query: types.CallbackQuery):
    try:
        data_parts = query.data.split(":")
        if len(data_parts) != 4:
            return await query.answer("❌ Invalid data!", show_alert=True)
        _, _, page_str, user_id_str = data_parts
        page = int(page_str)
        user_id = int(user_id_str)
        if query.from_user.id != user_id:
            return await query.answer("❌ This is not your harem!", show_alert=True)
        await query.answer()
        await show_harem(query, user_id, page)
    except ValueError:
        await query.answer("❌ Invalid data format!", show_alert=True)
