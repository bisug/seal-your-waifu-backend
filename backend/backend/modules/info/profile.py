import random
import time

from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import handle_errors, html_escape, reply_media_dynamic
from backend.database import collection
from backend.services.eggs import get_incubating_count
from backend.services.pass_config import get_pass_incubation_slots
from backend.services.progression import get_progress_bar, get_user_progress
from backend.services.roles import get_role_payload
from backend.services.user import get_user_data, get_user_rank_with_fallback
from config import config

LOGGER = get_logger(__name__)
_TOTAL_CHARS_CACHE: tuple[int, float] = (0, 0.0)
_TOTAL_CHARS_CACHE_TTL = 300.0


async def _get_total_db_chars() -> int:
    global _TOTAL_CHARS_CACHE
    count, cached_at = _TOTAL_CHARS_CACHE
    now = time.monotonic()
    if count > 0 and (now - cached_at) < _TOTAL_CHARS_CACHE_TTL:
        return count
    try:
        count = await collection.estimated_document_count()
        _TOTAL_CHARS_CACHE = (count, now)
        return count
    except Exception:
        return count if count > 0 else 0


def _unique_characters(characters: list) -> list[dict]:
    unique = {}
    for index, character in enumerate(characters):
        if not isinstance(character, dict):
            continue
        key = character.get("id")
        key = str(key) if key is not None else f"missing:{index}"
        unique.setdefault(key, character)
    return list(unique.values())


async def _build_profile_data(user_id: int, user_data: dict, display_name: str) -> dict:

    user_name = html_escape(display_name or "Collector")
    user_balance = user_data.get("balance", 0)
    chars = user_data.get("characters", [])
    owned_copies = user_data.get("char_count")
    if owned_copies is None:
        owned_copies = len(chars)
    unique_chars = _unique_characters(chars)
    unique_count = len(unique_chars)
    total_db_chars = await _get_total_db_chars()
    progress_percent = (unique_count / total_db_chars * 100) if total_db_chars > 0 else 0
    progress_percent = min(100, max(0, progress_percent))
    bar_len = 10
    filled = int(progress_percent / 100 * bar_len)
    progress_bar = "▰" * filled + "▱" * (bar_len - filled)
    progress = await get_user_progress(user_id, user_data=user_data)
    level = progress["level"]
    total_xp = progress["xp"]
    xp_current = progress["xp_current"]
    xp_needed = progress["xp_needed"]
    pass_type = progress["pass_type"].capitalize()
    xp_bar = get_progress_bar(xp_current, xp_needed, 10)
    rank, total_ranked, percentile = await get_user_rank_with_fallback(user_id, total_xp)
    role_payload = get_role_payload(user_id)
    eggs = user_data.get("eggs") or []
    active_incubations = get_incubating_count(eggs)
    incubation_slots = get_pass_incubation_slots(user_data)
    titles = user_data.get("titles") or ["Rookie"]
    title = html_escape(str(user_data.get("title") or titles[-1] or "Rookie"))
    achievement_count = len(user_data.get("achievements") or [])
    favs = user_data.get("favorites", [])
    fav_id = favs[0] if favs else None
    fav_char = next(
        (c for c in chars if isinstance(c, dict) and str(c.get("id")) == str(fav_id)), None
    )
    fav_name = html_escape(str(fav_char.get("name") or "None set")) if fav_char else "None set"
    role_text = ""
    if role_payload.get("role_label"):
        role_text = (
            f"<b>Role:</b> {html_escape(role_payload.get('role_symbol') or '')} "
            f"{html_escape(role_payload['role_label'])}\n"
        )
    return {
        "user_id": user_id,
        "user_name": user_name,
        "title": title,
        "rank": rank,
        "total_ranked": total_ranked,
        "percentile": percentile,
        "role_text": role_text,
        "pass_type": pass_type,
        "level": level,
        "xp_bar": xp_bar,
        "xp_current": xp_current,
        "xp_needed": xp_needed,
        "total_xp": total_xp,
        "user_balance": user_balance,
        "unique_count": unique_count,
        "total_db_chars": total_db_chars,
        "progress_percent": progress_percent,
        "owned_copies": owned_copies,
        "progress_bar": progress_bar,
        "fav_name": fav_name,
        "active_incubations": active_incubations,
        "incubation_slots": incubation_slots,
        "achievement_count": achievement_count,
    }


def render_profile_html(data: dict) -> str:
    text = (
        "<b>Collector Profile</b>\n"
        f"<b>{data['user_name']}</b> <code>{data['user_id']}</code>\n\n"
        f"<b>Title:</b> <code>{data['title']}</code>\n"
        f"<b>Rank:</b> <code>#{data['rank']:,}</code> / <code>{data['total_ranked']:,}</code> ({data['percentile']:.1f}%)\n"
        f"{data['role_text']}"
        f"<b>Battle Pass:</b> {data['pass_type']}\n\n"
        f"<b>Level:</b> <code>{data['level']}</code>\n"
        f"<b>XP:</b> {data['xp_bar']} <code>{data['xp_current']:,}/{data['xp_needed']:,}</code>\n"
        f"<b>Total XP:</b> <code>{data['total_xp']:,}</code>\n\n"
        f"<b>Wallet:</b> <code>{data['user_balance']:,}</code> Coins\n\n"
        f"<b>Collection:</b> <code>{data['unique_count']:,}/{data['total_db_chars']:,}</code> unique ({data['progress_percent']:.1f}%)\n"
        f"<b>Total Copies:</b> <code>{data['owned_copies']:,}</code>\n"
        f"<b>Completion:</b> {data['progress_bar']}\n"
        f"<b>Favorite:</b> <code>{data['fav_name']}</code>\n"
        f"<b>Incubation:</b> <code>{data['active_incubations']}/{data['incubation_slots']}</code> slots\n"
        f"<b>Achievements:</b> <code>{data['achievement_count']}</code>\n"
    )
    return text


def render_profile_rich_html(data: dict) -> str:
    role_paragraph = ""
    if data["role_text"]:
        role_paragraph = f"<p>{data['role_text'].strip()}</p>"
    return (
        "<h2>Collector Profile</h2>"
        f"<p>{data['user_name']} {data['user_id']}</p>"
        '<img src="tg://photo?id=pfp">'
        f"<p><b>Title:</b> {data['title']}</p>"
        f"<p><b>Rank:</b> #{data['rank']:,} / {data['total_ranked']:,} ({data['percentile']:.1f}%)</p>"
        f"{role_paragraph}"
        f"<p><b>Battle Pass:</b> {data['pass_type']}</p>"
        f"<p><b>Level:</b> {data['level']}</p>"
        f"<p><b>XP:</b> {data['xp_bar']} {data['xp_current']:,}/{data['xp_needed']:,}</p>"
        f"<p><b>Total XP:</b> {data['total_xp']:,}</p>"
        f"<p><b>Wallet:</b> {data['user_balance']:,} Coins</p>"
        f"<p><b>Collection:</b> {data['unique_count']:,}/{data['total_db_chars']:,} unique ({data['progress_percent']:.1f}%)</p>"
        f"<p><b>Total Copies:</b> {data['owned_copies']:,}</p>"
        f"<p><b>Favorite:</b> {data['fav_name']}</p>"
        f"<p><b>Incubation:</b> {data['active_incubations']}/{data['incubation_slots']} slots</p>"
        f"<p><b>Achievements:</b> {data['achievement_count']}</p>"
        "<footer>View your harem or open the Mini App below.</footer>"
    )


@app.on_message(filters.command(["profile", "myprofile", "me", "status", "mystatus"]))
@handle_errors
async def profile_handler(_, message: types.Message):

    user_id = message.from_user.id
    user_data = await get_user_data(user_id)
    if not user_data:
        return await message.reply_text(
            "<b>No profile found!</b> Try collecting a character first.",
            parse_mode=enums.ParseMode.HTML,
        )
    await app.send_chat_action(message.chat.id, enums.ChatAction.TYPING)
    data = await _build_profile_data(user_id, user_data, message.from_user.first_name)
    profile_text = render_profile_html(data)
    rich_html = render_profile_rich_html(data)

    from backend.core.keyboard import KeyboardBuilder, get_webapp_button

    is_private = message.chat.type == enums.ChatType.PRIVATE
    builder = KeyboardBuilder()
    builder.add_button(
        "View Harem", callback_data=f"harem_view:{user_id}", style=enums.ButtonStyle.PRIMARY
    )
    webapp_btn = get_webapp_button(is_private, path="#profile")
    if webapp_btn:
        builder.add_row(webapp_btn)
    reply_markup = builder.build()

    pic = random.choice(config.PHOTO_URL)
    if config.RICH_MESSAGES and rich_html:
        try:
            await message.reply_rich(
                rich_message=types.InputRichMessage(
                    html=rich_html,
                    media=[
                        types.InputRichMessageMedia(
                            id="pfp", media=types.InputMediaPhoto(media=pic)
                        )
                    ],
                ),
                reply_markup=reply_markup,
            )
            return
        except Exception as e:
            LOGGER.warning(f"Rich profile send failed; falling back to media: {e}")
    try:
        await reply_media_dynamic(
            message,
            pic,
            caption=profile_text,
            reply_markup=reply_markup,
            parse_mode=enums.ParseMode.HTML,
        )
    except Exception as e:
        LOGGER.error(f"Profile Photo Error: {e}")
        await message.reply_text(
            profile_text, reply_markup=reply_markup, parse_mode=enums.ParseMode.HTML
        )
