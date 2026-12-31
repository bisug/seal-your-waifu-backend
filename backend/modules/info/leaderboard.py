import time

from cachetools import LRUCache
from pymongo import UpdateOne
from pyrogram import enums, errors, filters, types

from bots.main import app
from config import config
from core.constants import METRIC_ORDER, METRICS
from core.logging import get_logger
from core.tasks import run_background_task
from core.utils import handle_errors, html_escape
from database import group_user_totals_collection, user_collection
from services.progression import get_level_from_xp

LOGGER = get_logger(__name__)


def _needs_name_resolution(user: dict) -> bool:
    first_name = str(user.get("first_name") or "").strip()
    return not first_name or first_name.lower() == "user"


# A bot can only resolve peers it has already "met" (shared chat or incoming
# message). getUsers rejects the WHOLE batch with PeerIdInvalid if any single
# id is unknown, and repeating the call on every render fails again.
# Resolvable rows are retried individually (bounded) so one stale row cannot
# shadow them, and unresolvable peers are negative-cached briefly.
_RESOLVE_INDIVIDUAL_RETRY_LIMIT = 10
_RESOLVE_RETRY_WINDOW_SECONDS = 3600.0
_MAX_UNKNOWN_PEERS = 10000
_unknown_peers: LRUCache[int, float] = LRUCache(maxsize=_MAX_UNKNOWN_PEERS)


def _is_unknown_peer(uid: int, now: float) -> bool:
    expires_at = _unknown_peers.get(uid)
    if expires_at is None:
        return False
    if expires_at <= now:
        del _unknown_peers[uid]
        return False
    return True


def _mark_unknown_peer(uid: int, now: float) -> None:
    LOGGER.debug("Leaderboard name resolution negative-cached user %s", uid)
    _unknown_peers[uid] = now + _RESOLVE_RETRY_WINDOW_SECONDS


def _safe_int_id(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


async def _fetch_missing_user_info(user_ids: set[int]) -> dict[int, dict]:
    """Best-effort Telegram lookup of user names.

    Returns {user_id: {first_name, last_name, username}} for the peers that
    resolved. Never raises; unresolvable peers are negative-cached so later
    renders skip rather than repeat the failing API call.
    """

    now = time.monotonic()
    to_fetch = [uid for uid in sorted(user_ids) if not _is_unknown_peer(uid, now)]
    if not to_fetch:
        return {}

    info: dict[int, dict] = {}
    try:
        fetched = await app.get_users(to_fetch)
    except errors.PeerIdInvalid:
        for uid in to_fetch[:_RESOLVE_INDIVIDUAL_RETRY_LIMIT]:
            try:
                user = await app.get_users(uid)
            except errors.PeerIdInvalid:
                _mark_unknown_peer(uid, now)
                continue
            except Exception as e:
                LOGGER.debug(f"_resolve_missing_names: single lookup for {uid} failed: {e}")
                continue
            if user.first_name:
                info[user.id] = _name_fields(user)
        for uid in to_fetch[_RESOLVE_INDIVIDUAL_RETRY_LIMIT:]:
            _mark_unknown_peer(uid, now)
        return info
    except Exception as e:
        LOGGER.warning(f"_resolve_missing_names: Telegram API fallback failed: {e}")
        return info

    if not isinstance(fetched, list):
        fetched = [fetched]
    for user in fetched:
        if user.first_name:
            info[user.id] = _name_fields(user)
    return info


def _name_fields(user) -> dict:
    return {"first_name": user.first_name, "last_name": user.last_name, "username": user.username}


async def _resolve_missing_names(users: list) -> list:

    missing_ids: set[int] = set()
    for u in users:
        if not _needs_name_resolution(u):
            continue
        uid = _safe_int_id(u.get("id"))
        if uid is not None:
            missing_ids.add(uid)
    if not missing_ids:
        return users

    info = await _fetch_missing_user_info(missing_ids)
    if not info:
        return users

    ops = [UpdateOne({"id": uid}, {"$set": fields}) for uid, fields in info.items()]
    await user_collection.bulk_write(ops, ordered=False)
    for u in users:
        if _needs_name_resolution(u):
            resolved = info.get(_safe_int_id(u.get("id")))
            if resolved:
                u.update(resolved)
    return users


async def _fetch_top_from_zset(metric: str, limit: int) -> list | None:

    from core.cache import set_cached_leaderboard
    from database import r, user_collection
    from services.leaderboard import _zset_key

    if not r:
        return None
    try:
        uids = await r.zrevrange(_zset_key(metric), 0, limit - 1, withscores=True)
        if not uids:
            return None

        valid_uids = [(uid, score) for uid, score in uids if uid is not None]

        user_ids = [val for uid, _ in valid_uids if (val := _safe_int_id(uid)) is not None]
        projection = {
            "id": 1,
            "first_name": 1,
            "last_name": 1,
            "username": 1,
            "avatar": 1,
            "pass_type": 1,
        }
        if metric == "games":
            projection.update({"guess_count": 1, "quiz_count": 1, "scramble_count": 1})
        mongo_users = await user_collection.find({"id": {"$in": user_ids}}, projection).to_list(
            length=len(user_ids)
        )

        user_map = {str(user["id"]): user for user in mongo_users if "id" in user}
        results = []
        for uid, score in valid_uids:
            u = user_map.get(str(uid))
            if u:
                results.append({**u, METRICS[metric]["field"]: int(score)})
            else:
                results.append(
                    {"id": int(uid), "first_name": "User", METRICS[metric]["field"]: int(score)}
                )
        if results:
            results = await _resolve_missing_names(results)
            await set_cached_leaderboard(metric, results, limit)
        return results
    except Exception as e:
        LOGGER.warning(f"Cache ZSET leaderboard fetch failed for {metric}: {e}")
        return None


async def get_top_users(metric: str, limit: int = 10):
    from core.cache import get_cached_leaderboard
    from database import r, user_collection
    from services.leaderboard import rebuild_leaderboard

    cached = await get_cached_leaderboard(metric, limit)
    if cached:
        return cached

    results = await _fetch_top_from_zset(metric, limit)
    if results is not None:
        return results

    field = METRICS[metric]["field"]
    extra = {}
    if metric == "games":
        extra = {
            "guess_count": {"$ifNull": ["$guess_count", 0]},
            "quiz_count": {"$ifNull": ["$quiz_count", 0]},
            "scramble_count": {"$ifNull": ["$scramble_count", 0]},
        }
    pipeline = [
        {
            "$project": {
                "first_name": 1,
                "last_name": 1,
                "username": 1,
                "id": 1,
                "avatar": 1,
                "pass_type": 1,
                field: {"$ifNull": [f"${field}", 0]},
                **extra,
            }
        },
        {"$sort": {field: -1}},
        {"$limit": limit},
    ]
    cursor = await user_collection.aggregate(pipeline)
    results = await cursor.to_list(length=limit)
    results = await _resolve_missing_names(results)

    if r:
        run_background_task(rebuild_leaderboard(user_collection, metric=metric))

    return results


def _format_metric_value(metric: str, value) -> str:
    if metric == "level":
        return f"Lvl {get_level_from_xp(value)}"
    if metric == "shards":
        return f"{value:,} 🪙"
    if metric == "guesses":
        return f"{value:,} Guesses"
    if metric == "games":
        return f"{value:,} Wins"
    return f"{value:,} Chars"


def _leaderboard_mention(user: dict) -> str:
    uid = user.get("id")
    first_name = user.get("first_name", "User")
    last_name = user.get("last_name")
    full_name = f"{first_name} {last_name}" if last_name else first_name
    mention = f'<a href="tg://user?id={uid}">{html_escape(full_name)}</a>'

    pass_type = user.get("pass_type", "free")
    if pass_type == "elite":
        mention += " (Elite)"
    elif pass_type == "premium":
        mention += " (Premium)"
    return mention


def build_leaderboard_text(metric: str, users: list):
    info = METRICS[metric]
    text = "<b>Global Leaderboard</b>\n"
    text += f"<b>Category:</b> {info['label']}\n"
    text += "━━━━━━━━━━━━━━━━━━━━━\n\n"
    if not users:
        text += "<i>No data available yet.</i>"
        return text
    for i, user in enumerate(users, 1):
        mention = _leaderboard_mention(user)
        value = _format_metric_value(metric, user.get(info["field"], 0))
        if metric == "games":
            parts = []
            for key, label in (
                ("guess_count", "nguess"),
                ("quiz_count", "quiz"),
                ("scramble_count", "scramble"),
            ):
                if user.get(key):
                    parts.append(f"{label} {int(user[key]):,}")
            detail = f" <i>({', '.join(parts)})</i>" if parts else ""
            text += f"{i}. {mention} ? <b>{value}</b>{detail}\n"
        else:
            text += f"{i}. {mention} ? <b>{value}</b>\n"
    text += "\n━━━━━━━━━━━━━━━━━━━━━"
    return text


def build_leaderboard_rich_html(metric: str, users: list) -> str | None:
    """Render the leaderboard as rich-message HTML (Bot API 10.2/10.3):
    a real table with a section heading and footer. Returns None when there
    is nothing to display (callers fall back to the plain text layout)."""

    info = METRICS[metric]
    if not users:
        return None

    rows = []
    for i, user in enumerate(users, 1):
        value = _format_metric_value(metric, user.get(info["field"], 0))
        rows.append(
            f"<tr><td>{i}</td>"
            f"<td>{_leaderboard_mention(user)}</td>"
            f"<td><b>{html_escape(value)}</b></td></tr>"
        )
    header = (
        "<tr><td><b>#</b></td><td><b>Collector</b></td>"
        f"<td><b>{html_escape(info['label'])}</b></td></tr>"
    )
    return (
        "<h2>🏆 Global Leaderboard</h2>"
        f"<p><b>Category:</b> {html_escape(info['label'])}</p>"
        f"<table>{header}{''.join(rows)}</table>"
        "<footer>Use the arrows below to switch categories.</footer>"
    )


async def _send_leaderboard(message: types.Message, metric: str, users: list, keyboard) -> None:
    """Send the leaderboard, preferring rich rendering with a fallback to the
    plain HTML layout whenever rich messaging is disabled or rejected."""

    if config.RICH_MESSAGES:
        rich_html = build_leaderboard_rich_html(metric, users)
        if rich_html:
            try:
                await message.reply_rich(
                    rich_message=types.InputRichMessage(html=rich_html),
                    reply_markup=keyboard,
                )
                return
            except Exception as e:
                LOGGER.debug(f"Rich leaderboard send failed; using plain text: {e}")
    text = build_leaderboard_text(metric, users)
    await message.reply_text(text, reply_markup=keyboard, parse_mode=enums.ParseMode.HTML)


def build_leaderboard_keyboard(current_metric: str, user_id: int, is_private: bool):
    idx = METRIC_ORDER.index(current_metric)
    prev_metric = METRIC_ORDER[(idx - 1) % len(METRIC_ORDER)]
    next_metric = METRIC_ORDER[(idx + 1) % len(METRIC_ORDER)]
    buttons = [
        [
            types.InlineKeyboardButton("«", callback_data=f"top_switch:{prev_metric}:{user_id}"),
            types.InlineKeyboardButton(METRICS[current_metric]["label"], callback_data="top_info"),
            types.InlineKeyboardButton("»", callback_data=f"top_switch:{next_metric}:{user_id}"),
        ]
    ]
    from core.keyboard import get_webapp_button

    webapp_btn = get_webapp_button(is_private, path="#leaderboard")
    if webapp_btn:
        buttons.append([webapp_btn])
    buttons.append([types.InlineKeyboardButton("Close", callback_data=f"top_close:{user_id}")])
    return types.InlineKeyboardMarkup(buttons)


@app.on_message(filters.command("top"))
@handle_errors
async def global_leaderboard_handler(_, message: types.Message):
    await app.send_chat_action(message.chat.id, enums.ChatAction.TYPING)
    users = await get_top_users("harem")
    is_private = message.chat.type == enums.ChatType.PRIVATE
    keyboard = build_leaderboard_keyboard("harem", message.from_user.id, is_private)
    await _send_leaderboard(message, "harem", users, keyboard)


@app.on_callback_query(filters.regex(r"^top_switch:"))
async def leaderboard_callback(_, query: types.CallbackQuery):
    data = query.data.split(":")
    metric = data[1]
    owner_id = int(data[2])
    if query.from_user.id != owner_id:
        return await query.answer("This is not your leaderboard!", show_alert=True)
    users = await get_top_users(metric)
    text = build_leaderboard_text(metric, users)
    is_private = query.message.chat.type == enums.ChatType.PRIVATE
    keyboard = build_leaderboard_keyboard(metric, owner_id, is_private)

    rich_html = None
    if config.RICH_MESSAGES and getattr(query.message, "rich_message", None) is not None:
        rich_html = build_leaderboard_rich_html(metric, users)
    try:
        if rich_html:
            await app.edit_message_text(
                query.message.chat.id,
                query.message.id,
                rich_message=types.InputRichMessage(html=rich_html),
                reply_markup=keyboard,
            )
        else:
            await query.message.edit_text(
                text, reply_markup=keyboard, parse_mode=enums.ParseMode.HTML
            )
    except Exception:
        if rich_html:
            try:
                await query.message.edit_text(
                    text, reply_markup=keyboard, parse_mode=enums.ParseMode.HTML
                )
            except Exception:
                pass
    await query.answer()


@app.on_callback_query(filters.regex(r"^top_close:"))
async def leaderboard_close_callback(_, query: types.CallbackQuery):
    owner_id = int(query.data.split(":")[1])
    if query.from_user.id != owner_id:
        return await query.answer("This is not your leaderboard!", show_alert=True)
    await query.message.delete()
    await query.answer("Leaderboard closed.")


@app.on_callback_query(filters.regex(r"^top_info$"))
async def leaderboard_info_callback(_, query: types.CallbackQuery):
    await query.answer("Use arrows to switch categories!", show_alert=False)


@app.on_message(filters.command("ctop") & filters.group)
@handle_errors
async def chat_leaderboard_handler(_, message: types.Message):
    chat_id = message.chat.id
    from core.cache import cache_get, cache_set

    cache_key = f"ctop_text:{chat_id}"
    cached_text = await cache_get(cache_key)
    if cached_text:
        return await message.reply_text(cached_text, parse_mode=enums.ParseMode.HTML)
    await app.send_chat_action(chat_id, enums.ChatAction.TYPING)
    cursor = await group_user_totals_collection.aggregate(
        [{"$match": {"group_id": chat_id}}, {"$sort": {"count": -1}}, {"$limit": 10}]
    )
    top_members = await cursor.to_list(length=10)
    if not top_members:
        return await message.reply_text(
            "No data yet for this group.", parse_mode=enums.ParseMode.HTML
        )
    user_ids = [m["user_id"] for m in top_members]
    user_map = {}

    mongo_users = await user_collection.find(
        {"id": {"$in": user_ids}}, {"id": 1, "first_name": 1, "last_name": 1}
    ).to_list(length=10)
    for u in mongo_users:
        first_name = u.get("first_name", "User")
        last_name = u.get("last_name")
        full_name = f"{first_name} {last_name}" if last_name else first_name
        user_map[int(u["id"])] = full_name

    missing_ids = [uid for uid in user_ids if uid not in user_map]
    if missing_ids:
        try:
            fetched = await app.get_users(missing_ids)
            if not isinstance(fetched, list):
                fetched = [fetched]
            for u in fetched:
                first_name = u.first_name or "User"
                last_name = u.last_name
                full_name = f"{first_name} {last_name}" if last_name else first_name
                user_map[u.id] = full_name
        except Exception:
            pass
    text = f"<b>Top Members in {html_escape(message.chat.title)}</b>\n\n"
    for i, member in enumerate(top_members, 1):
        uid = member["user_id"]
        name = html_escape(user_map.get(uid, f"User {uid}"))
        mention = f'<a href="tg://user?id={uid}">{name}</a>'
        text += f"{i}. {mention} ➾ <b>{member['count']}</b>\n"

    await cache_set(cache_key, text, 600)
    await message.reply_text(text, parse_mode=enums.ParseMode.HTML)
