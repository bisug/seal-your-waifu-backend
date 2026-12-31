from unittest.mock import AsyncMock, patch

import pytest

from backend.services import myanimelist


@pytest.mark.asyncio
async def test_search_anime_maps_myanimelist_fields():
    payload = {
        "data": [
            {
                "mal_id": 21,
                "title": "One Piece",
                "title_english": "One Piece",
                "images": {"jpg": {"image_url": "https://cdn.test/op.jpg"}},
                "year": 1999,
                "episodes": None,
            }
        ]
    }
    with patch.object(myanimelist, "_get", AsyncMock(return_value=payload)) as get:
        results = await myanimelist.search_anime("one piece")

    assert results == [
        {
            "id": 21,
            "title": "One Piece",
            "image_url": "https://cdn.test/op.jpg",
            "year": 1999,
            "episodes": None,
        }
    ]
    get.assert_awaited_once_with(
        "/anime", {"q": "one piece", "limit": myanimelist.ANIME_SEARCH_LIMIT, "sfw": "true"}
    )


@pytest.mark.asyncio
async def test_anime_characters_keeps_main_cast_first():
    payload = {
        "data": [
            {
                "character": {
                    "mal_id": 2,
                    "name": "Supporting",
                    "images": {"jpg": {"image_url": "https://cdn.test/2.jpg"}},
                },
                "role": "Supporting",
                "favorites": 10,
            },
            {
                "character": {
                    "mal_id": 1,
                    "name": "Main",
                    "images": {"jpg": {"image_url": "https://cdn.test/1.jpg"}},
                },
                "role": "Main",
                "favorites": 1,
            },
        ]
    }
    with patch.object(myanimelist, "_get", AsyncMock(return_value=payload)):
        results = await myanimelist.anime_characters(21)

    assert [item["id"] for item in results] == [1, 2]
    assert results[0]["name"] == "Main"
