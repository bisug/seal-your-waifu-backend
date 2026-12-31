from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from backend.webapp.routes import progression
from backend.webapp.routes.auth import SecureInitRequest
from backend.webapp.routes.shop import get_pokemon_catalog, get_shop_characters
from backend.webapp.routes.shop import router as shop_router


def test_secure_init_payload_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        SecureInitRequest.model_validate({"initData": "value", "unexpected": True})


def test_secure_init_payload_accepts_telegram_or_session_auth():
    assert SecureInitRequest(initData="signed-data").initData == "signed-data"
    assert SecureInitRequest(token="session-token").token == "session-token"
    assert SecureInitRequest().initData is None
    assert get_pokemon_catalog.__name__ == "get_pokemon_catalog"


def test_pokemon_catalog_route_is_registered():
    routes = {(route.path, tuple(sorted(route.methods or ()))) for route in shop_router.routes}
    assert ("/shop/pokemon", ("GET",)) in routes


def test_shop_characters_response_drops_mongo_object_id():
    character = {
        "_id": object(),
        "id": "char-1",
        "name": "A",
        "anime": "B",
        "img_url": "https://example.com/a.png",
    }
    user = {"id": 1, "characters": []}
    with patch(
        "backend.webapp.routes.shop.get_daily_shop_characters",
        new=AsyncMock(return_value=[character]),
    ):
        response = __import__("asyncio").run(get_shop_characters(user))

    assert response[0]["id"] == "char-1"
    assert "_id" not in response[0]


def test_secure_init_payload_bounds_untrusted_lengths():
    with pytest.raises(ValidationError):
        SecureInitRequest(initData="x" * 16_385)
    with pytest.raises(ValidationError):
        SecureInitRequest(token="x" * 513)


def test_pokemon_detail_returns_evolution_context_for_owned_partner():
    import asyncio

    catalog = {
        "dex": 25,
        "name": "Pikachu",
        "types": ["electric"],
        "base_stats": {"hp": 35},
        "base_total": 320,
        "evolution_chain": [25, 26],
    }
    line_docs = [
        {"dex": 25, "name": "Pikachu", "img": "", "types": ["electric"]},
        {"dex": 26, "name": "Raichu", "img": "", "types": ["electric"]},
    ]
    successors = [line_docs[1]]

    def cursor(rows):
        return MagicMock(to_list=AsyncMock(return_value=rows))

    with (
        patch.object(
            progression, "get_catalog_pokemon", new=AsyncMock(return_value=catalog)
        ),
        patch.object(progression, "pokemon_catalog_collection") as catalog_collection,
        patch.object(progression, "user_collection") as users,
    ):
        catalog_collection.find.side_effect = [cursor(line_docs), cursor(successors)]
        users.find_one = AsyncMock(
            return_value={
                "pokemon": [{"dex": 25, "level": 18, "xp": 40}],
                "current_pokemon": 25,
            }
        )
        detail = asyncio.run(progression.pokemon_detail(25, {"id": 123}))

    assert detail["owned"] is True
    assert detail["is_active"] is True
    assert detail["level"] == 18
    assert detail["xp_needed"] == 18 * progression.XP_PER_LEVEL
    assert detail["evolve_level"] == 16
    assert detail["next_evolutions"][0]["dex"] == 26
    assert detail["next_evolutions"][0]["owned"] is False
    assert detail["evolution_line"][0]["is_current"] is True
    successor_query = catalog_collection.find.call_args_list[1].args[0]
    assert successor_query == {"evolves_from": 25, "enabled": {"$ne": False}}
