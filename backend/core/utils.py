import asyncio
import html
import logging
from datetime import UTC, datetime
from functools import wraps

from cachetools import TTLCache
from pyrogram import enums, errors, types
from pyrogram.errors import FloodWait

from config import config
from core.constants import MAX_FLOOD_WAIT_SECONDS, PERMISSION_DENIED_ERRORS
from database import r as _cache
from database import user_collection


def get_now_utc() -> datetime:

    return datetime.now(UTC)


LOGGER = logging.getLogger(__name__)


def parse_user_id(value) -> int | None:
    try:
        return int(value)
    except ValueError, TypeError:
        return None


def normalize_user_id(uid):

    if isinstance(uid, list):
        if not uid:
            return 0
        uid = uid[0]
    return parse_user_id(uid) or 0


def get_user_id_query(user_id):

    return {"id": normalize_user_id(user_id)}


def safe_numeric_id(value: str | None, default=None):
    """Parse short numeric IDs without hitting Python's int-string length limit."""
    if not value or len(value) > 18 or not str(value).isdecimal():
        return default
    return int(value)


def html_escape(text: str) -> str:

    if not text:
        return ""
    return html.escape(text)


def format_currency(amount: int, symbol: str = "🪙") -> str:

    try:
        if not amount:
            return f"0 {symbol}"
        return f"{int(amount):,} {symbol}"
    except ValueError, TypeError:
        return f"0 {symbol}"


_member_ok_cache: TTLCache[int, int] = TTLCache(maxsize=2000, ttl=300)


async def check_member_requirement(bot, chat, min_count=50):

    if chat.type in [enums.ChatType.PRIVATE, enums.ChatType.BOT]:
        return False, "group_only", 0
    cached_count = _member_ok_cache.get(chat.id)
    if cached_count is not None:
        return True, None, cached_count
    try:
        count = await bot.get_chat_members_count(chat.id)
        if count < min_count:
            return False, "member_count", count

        try:
            await bot.get_chat_member(chat.id, config.BOT_ID)
        except errors.UserNotParticipant:
            return False, "main_bot_missing", count
        except Exception as e:
            LOGGER.debug(f"User participation check failed: {e}")
        _member_ok_cache[chat.id] = count
        return True, None, count
    except Exception as e:
        LOGGER.error(f"Group membership resolution error: {e}")
        return False, "membership_check_failed", 0


async def _media_send(media_url, kwargs, *, video_fn, photo_fn, text_fn, log_template: str):

    caption = kwargs.get("caption", "")
    try:
        if isinstance(media_url, str) and media_url.endswith((".mp4", ".webm", ".gif")):
            return await video_fn(video=media_url, **kwargs)
        return await photo_fn(photo=media_url, **kwargs)
    except FloodWait, errors.SlowmodeWait:
        raise
    except Exception as e:
        LOGGER.warning(log_template.format(media_url=media_url, error=e))
        if caption and text_fn:
            text_kwargs = {
                k: v
                for k, v in kwargs.items()
                if k not in ("caption", "has_spoiler", "ttl_seconds")
            }
            return await text_fn(text=caption, **text_kwargs)
        raise


async def send_media_dynamic(client, chat_id, media_url, **kwargs):

    return await _media_send(
        media_url,
        kwargs,
        video_fn=lambda **kw: client.send_video(chat_id, **kw),
        photo_fn=lambda **kw: client.send_photo(chat_id, **kw),
        text_fn=(lambda **kw: client.send_message(chat_id, **kw))
        if hasattr(client, "send_message")
        else None,
        log_template="Failed to send media ({media_url}) to chat "
        + str(chat_id)
        + ": {error}. Falling back to text.",
    )


async def reply_media_dynamic(message_obj, media_url, **kwargs):

    return await _media_send(
        media_url,
        kwargs,
        video_fn=message_obj.reply_video,
        photo_fn=message_obj.reply_photo,
        text_fn=getattr(message_obj, "reply_text", None),
        log_template="Failed to reply with media ({media_url}): {error}. Falling back to text.",
    )


async def reply_ephemeral(message, text: str, *, reply_markup=None):
    """Reply with a self-expiring ephemeral message visible only to the sender.

    Ephemeral messages (kurigram 2.2.26 / Bot API 10.2) keep per-user notices
    out of shared chats and remove the need for scheduled deletions. Falls
    back to a normal persistent reply whenever ephemeral messaging is
    disabled, unavailable, or rejected by Telegram. Never raises.
    """

    if not isinstance(message, types.Message):
        return None

    user = getattr(message, "from_user", None)
    client = getattr(message, "_client", None)
    if config.EPHEMERAL_MESSAGES and client is not None and user is not None:
        try:
            return await client.send_message(
                message.chat.id,
                text,
                parse_mode=enums.ParseMode.HTML,
                reply_markup=reply_markup,
                ephemeral_message_parameters=types.EphemeralMessageParameters(
                    receiver_user_id=user.id
                ),
            )
        except (FloodWait, errors.SlowmodeWait) as e:
            LOGGER.warning(f"Ephemeral send deferred ({type(e).__name__}); using normal reply.")
        except Exception as e:
            LOGGER.debug(f"Ephemeral send failed; using normal reply: {e}")

    try:
        return await message.reply_text(
            text, reply_markup=reply_markup, parse_mode=enums.ParseMode.HTML
        )
    except Exception as e:
        LOGGER.debug(f"Ephemeral fallback reply failed: {e}")
        return None


async def notify_handler_error(update, text: str = "This command failed. Please try again."):

    try:
        if isinstance(update, types.CallbackQuery):
            await update.answer(text, show_alert=True)
        elif hasattr(update, "reply_text"):
            await reply_ephemeral(update, f"<b>{html_escape(text)}</b>")
    except Exception as e:
        LOGGER.debug(f"Could not send handler error notice: {e}")


async def _is_duplicate_update(message) -> bool:

    # Only regular Messages can arrive twice from Telegram (flood re-delivery).
    # CallbackQueries are delivered once per button press, and the source
    # message id stays the same across in-place edits (edit_caption /
    # edit_message_media). Deduplicating by that id would silently swallow
    # legitimate sequential presses on the same inline message (e.g. shop
    # Buy -> Confirm, shop pagination, GDPR confirm/cancel, admin menus).
    if not isinstance(message, types.Message):
        return False

    # Ephemeral messages (kurigram 2.2.26 / Bot API 10.2) always carry id=0
    # and the id may be reused, so the regular dedup key would collapse
    # distinct ephemeral messages into one slot; they bypass dedup entirely.
    if getattr(message, "ephemeral_message_id", None) is not None:
        return False

    try:
        _src = message
        if _src.chat is not None and _cache is not None:
            _dedup_key = f"dedup:{_src.chat.id}:{_src.id}"
            return not await _cache.set(_dedup_key, "1", ex=60, nx=True)
    except Exception:
        pass
    return False


def _is_start_like_message(message) -> bool:

    if isinstance(message, types.Message):
        text = message.text or message.caption or ""
        return text.startswith("/start")
    if isinstance(message, types.CallbackQuery):
        return bool(message.data and message.data.startswith(("st:", "help:", "free_spin")))
    return False


async def _deny_unregistered(message, user) -> None:

    markup = types.InlineKeyboardMarkup(
        [
            [
                types.InlineKeyboardButton(
                    "🚀 Start Bot in DM", url=f"https://t.me/{config.BOT_USERNAME}?start=true"
                )
            ]
        ]
    )
    text = f"❌ <b>Access Denied</b>\n\n<a href='tg://user?id={user.id}'>{html_escape(user.first_name)}</a>, you must start the bot in private messages first before playing!"
    if hasattr(message, "reply_text"):
        await reply_ephemeral(message, text, reply_markup=markup)
    elif hasattr(message, "answer"):
        try:
            await message.answer("You must start the bot in PM first!", show_alert=True)
        except Exception:
            pass


async def ensure_registered(message, user) -> bool:

    from services.user import get_cached_user

    cached = await get_cached_user(user.id)
    if cached:
        return True
    db_user = await user_collection.find_one({"id": user.id})
    if db_user:
        return True
    await _deny_unregistered(message, user)
    return False


def handle_errors(func):

    @wraps(func)
    async def wrapper(client, message, *args, **kwargs):
        if await _is_duplicate_update(message):
            return

        user = getattr(message, "from_user", None)
        if user:
            from services.roles import is_staff

            is_sudo = is_staff(user.id)
            is_start = _is_start_like_message(message)
            addressed = not isinstance(message, types.Message) or (
                message.text or message.caption or ""
            ).startswith("/")
            if (
                addressed
                and not is_start
                and not is_sudo
                and not await ensure_registered(message, user)
            ):
                return

        try:
            return await func(client, message, *args, **kwargs)
        except FloodWait as e:
            LOGGER.warning(f"FloodWait in {func.__name__}: {e.seconds}s")
            if e.seconds > MAX_FLOOD_WAIT_SECONDS:
                await notify_handler_error(
                    message, f"Rate limited by Telegram. Try again in {e.seconds}s."
                )
                return
            await asyncio.sleep(e.seconds)
            try:
                return await func(client, message, *args, **kwargs)
            except Exception as e2:
                LOGGER.error(
                    f"Retry after FloodWait failed in {func.__name__}: {e2}", exc_info=True
                )
                await notify_handler_error(message)
        except errors.SlowmodeWait as e:
            LOGGER.warning(f"SlowmodeWait in {func.__name__}: {e.seconds}s")
            await notify_handler_error(message, f"Slowmode is active. Try again in {e.seconds}s.")
        except PERMISSION_DENIED_ERRORS as e:
            LOGGER.debug(f"Permission error in {func.__name__}: {e}")
        except errors.MessageNotModified:
            pass
        except errors.BadRequest as e:
            LOGGER.error(f"BadRequest in {func.__name__}: {e}", exc_info=True)
            await notify_handler_error(message)
        except Exception as e:
            LOGGER.error(f"Unhandled error in {func.__name__}: {e}", exc_info=True)
            await notify_handler_error(message)

    return wrapper
