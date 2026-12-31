from pyrogram import enums, filters, types

from backend.bots.main import app
from backend.core.logging import get_logger
from backend.core.utils import html_escape as html_escape_v2
from backend.database import collection, user_collection
from backend.services.character_search import build_character_search_filter
from backend.services.waifu import active_character_filter

LOGGER = get_logger(__name__)
RESULTS_PER_PAGE = 50


@app.on_inline_query()
async def inline_query_handler(_, query: types.InlineQuery) -> None:
    query_text = query.query.strip()
    offset = int(query.offset) if query.offset else 0
    results = []
    if query_text.startswith("collection."):
        try:
            parts = query_text.split(" ", 1)
            header = parts[0].split(".")
            if len(header) < 2:
                return await query.answer([], cache_time=1)
            user_id = int(header[1])
            search_text = parts[1] if len(parts) > 1 else ""
            match_query = {"id": user_id}
            pipeline = [
                {"$match": match_query},
                {"$unwind": "$characters"},
                {"$replaceRoot": {"newRoot": "$characters"}},
            ]
            if search_text:
                search_filter = build_character_search_filter(search_text)
                if search_filter:
                    pipeline.append({"$match": search_filter})
            pipeline.extend(
                [
                    {
                        "$group": {
                            "_id": "$id",
                            "id": {"$first": "$id"},
                            "name": {"$first": "$name"},
                            "anime": {"$first": "$anime"},
                            "img_url": {"$first": "$img_url"},
                        }
                    },
                    {"$sort": {"id": 1}},
                    {"$skip": offset},
                    {"$limit": RESULTS_PER_PAGE},
                ]
            )
            cursor = await user_collection.aggregate(pipeline)
            characters = await cursor.to_list(length=RESULTS_PER_PAGE)
            for char in characters:
                res = create_inline_result(char)
                if res:
                    results.append(res)
            next_offset = (
                str(offset + RESULTS_PER_PAGE) if len(characters) == RESULTS_PER_PAGE else ""
            )
            await query.answer(results, cache_time=60, next_offset=next_offset)
            return
        except (ValueError, IndexError):
            return await query.answer([], cache_time=60)
        except Exception as e:
            LOGGER.error(f"Inline collection error: {e}")
            return await query.answer([], cache_time=60)
    filter_query = active_character_filter()
    if query_text:
        search_filter = build_character_search_filter(query_text)
        if search_filter:
            filter_query = {"$and": [search_filter, active_character_filter()]}
    cursor = collection.find(filter_query).sort("id", 1).skip(offset).limit(RESULTS_PER_PAGE)
    characters = await cursor.to_list(length=RESULTS_PER_PAGE)
    for char in characters:
        res = create_inline_result(char)
        if res:
            results.append(res)
    next_offset = str(offset + RESULTS_PER_PAGE) if len(characters) == RESULTS_PER_PAGE else ""
    await query.answer(results, cache_time=60, next_offset=next_offset)


def create_gallery_keyboard(current_char_id):
    buttons = [
        [
            types.InlineKeyboardButton(
                "Owners Count", callback_data=f"character_count:{current_char_id}"
            )
        ]
    ]
    return types.InlineKeyboardMarkup(buttons)


def create_inline_result(character: dict) -> types.InlineQueryResultPhoto:
    if not character.get("img_url"):
        return None
    char_id = str(character["id"])
    name = character["name"]
    anime = character["anime"]
    img_url = character["img_url"]
    caption = (
        f"<b>{html_escape_v2(name)}</b>\n"
        f"<b>Anime:</b> {html_escape_v2(anime)}\n"
        f"<b>ID:</b> <code>{char_id}</code>"
    )
    reply_markup = create_gallery_keyboard(char_id)
    return types.InlineQueryResultPhoto(
        id=char_id,
        photo_url=img_url,
        thumb_url=img_url,
        title=name,
        description=f"Anime: {anime} | ID: {char_id}",
        caption=caption,
        reply_markup=reply_markup,
        parse_mode=enums.ParseMode.HTML,
    )


@app.on_callback_query(filters.regex(r"^character_count:.+$"))
async def guessed_callback(_, query: types.CallbackQuery) -> None:
    char_id = query.data.split("character_count:")[1]
    try:
        cursor = await user_collection.aggregate(
            [{"$match": {"characters.id": char_id}}, {"$count": "user_count"}]
        )
        result = await cursor.to_list(length=1)
        user_count = result[0]["user_count"] if result else 0
        if user_count == 0:
            await query.answer("No users currently own this character.", show_alert=True)
        else:
            await query.answer(f"Owner count: {user_count}", show_alert=True)
    except Exception as e:
        LOGGER.error(f"Error in guessed_callback: {e}")
        await query.answer("An error occurred while fetching stats.", show_alert=True)
