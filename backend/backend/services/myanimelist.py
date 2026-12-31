"""MyAnimeList lookups through the Jikan REST API.

Jikan is an unofficial read-only API over MyAnimeList data. It needs no
credentials and returns the MAL anime and character IDs, titles and images.
"""

lazy import httpx

from backend.core.logging import get_logger

LOGGER = get_logger(__name__)

JIKAN_BASE_URL = "https://api.jikan.moe/v4"
REQUEST_TIMEOUT_SECONDS = 10.0
ANIME_SEARCH_LIMIT = 8
CHARACTER_LIMIT = 60


class MyAnimeListError(RuntimeError):
    pass


async def _get(path: str, params: dict | None = None) -> dict:
    url = f"{JIKAN_BASE_URL}{path}"
    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url, params=params, timeout=REQUEST_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        LOGGER.warning("MyAnimeList request failed for %s: %s", path, exc)
        raise MyAnimeListError("MyAnimeList is unavailable right now.") from exc
    if response.status_code != 200:
        LOGGER.warning("MyAnimeList request %s returned HTTP %s", path, response.status_code)
        raise MyAnimeListError("MyAnimeList is unavailable right now.")
    try:
        payload = response.json()
    except ValueError as exc:
        raise MyAnimeListError("MyAnimeList returned an invalid response.") from exc
    if not isinstance(payload, dict):
        raise MyAnimeListError("MyAnimeList returned an invalid response.")
    return payload


def _image_url(entry: dict) -> str:
    images = entry.get("images") or {}
    jpg = images.get("jpg") or {}
    return str(jpg.get("image_url") or "")


async def search_anime(query: str) -> list[dict]:
    payload = await _get(
        "/anime",
        {"q": query, "limit": ANIME_SEARCH_LIMIT, "sfw": "true"},
    )
    results = []
    for item in payload.get("data") or []:
        if not isinstance(item, dict) or item.get("mal_id") is None:
            continue
        results.append(
            {
                "id": int(item["mal_id"]),
                "title": item.get("title_english") or item.get("title") or "",
                "image_url": _image_url(item),
                "year": item.get("year"),
                "episodes": item.get("episodes"),
            }
        )
    return results


async def anime_characters(anime_id: int) -> list[dict]:
    payload = await _get(f"/anime/{anime_id}/characters")
    results = []
    for item in payload.get("data") or []:
        character = item.get("character") if isinstance(item, dict) else None
        if not isinstance(character, dict) or character.get("mal_id") is None:
            continue
        name = str(character.get("name") or "").strip()
        if not name:
            continue
        results.append(
            {
                "id": int(character["mal_id"]),
                "name": name,
                "image_url": _image_url(character),
                "role": item.get("role") or "",
                "favorites": int(item.get("favorites") or 0),
            }
        )
    results.sort(key=lambda c: (c["role"].lower() != "main", -c["favorites"], c["name"]))
    return results[:CHARACTER_LIMIT]
