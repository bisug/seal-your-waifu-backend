import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import backend.services.spawns as spawns
from backend.services.spawns import spawn_name_variants


class _UpdateResult:
    def __init__(self, matched_count=0, modified_count=0):
        self.matched_count = matched_count
        self.modified_count = modified_count


def test_name_variants_full_and_parts():
    variants = spawn_name_variants("Mr Mime")
    assert "mr mime" in variants
    assert "mrmime" in variants

    assert spawn_name_variants("  PIKACHU ") == {"pikachu"}

    assert {"ho oh", "ho-oh", "hooh"} & spawn_name_variants("Ho-Oh")
    assert "farfetchd" in spawn_name_variants("Farfetch'd")
    assert "mrmime" in spawn_name_variants("Mr. Mime")


def test_clear_active_pokemon_spawn_claims_once():

    with patch.object(spawns, "spawns_collection") as sc, patch.object(spawns, "_cache", None):
        sc.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        assert asyncio.run(spawns.clear_active_pokemon_spawn(-100, 42)) is True
        sc.update_one = AsyncMock(return_value=_UpdateResult(1, 0))
        assert asyncio.run(spawns.clear_active_pokemon_spawn(-100, 43)) is False
        filt = sc.update_one.call_args.args[0]
        assert filt["_id"] == "pokespawn:-100"
        assert filt["pokemon"] == {"$ne": None}


def test_get_active_pokemon_spawn_cache_roundtrip():

    raw = {
        b"dex": b"25",
        b"name": b"Pikachu",
        b"message_id": b"777",
        b"last_spawn_time": str(spawns.time.time()).encode(),
    }
    cache = MagicMock()
    cache.hgetall = AsyncMock(return_value=raw)
    with patch.object(spawns, "_cache", cache), patch.object(spawns, "spawns_collection") as sc:
        sc.find_one = AsyncMock(return_value=None)
        out = asyncio.run(spawns.get_active_pokemon_spawn(-100))
        assert out == {"dex": 25, "name": "Pikachu", "message_id": 777}


def test_get_active_pokemon_spawn_mongo_fallback():

    doc = {
        "_id": "pokespawn:-100",
        "pokemon": {"dex": 133, "name": "Eevee"},
        "message_id": 555,
        "last_spawn_time": spawns.time.time(),
    }
    with patch.object(spawns, "_cache", None), patch.object(spawns, "spawns_collection") as sc:
        sc.find_one = AsyncMock(return_value=doc)
        out = asyncio.run(spawns.get_active_pokemon_spawn(-100))
        assert out["dex"] == 133
        assert out["name"] == "Eevee"
        assert out["message_id"] == 555
        assert out["choices"] == [{"dex": 133, "name": "Eevee"}]
        filt = sc.find_one.call_args.args[0]
        assert filt["_id"] == "pokespawn:-100"


def test_stale_pokemon_spawn_reads_as_gone():
    with patch.object(spawns, "_cache", None), patch.object(spawns, "spawns_collection") as sc:
        sc.find_one = AsyncMock(return_value=None)
        assert asyncio.run(spawns.get_active_pokemon_spawn(-100)) is None
        filt = sc.find_one.call_args.args[0]
        assert "last_spawn_time" in filt


def test_stale_pokemon_spawn_cache_state_falls_back_to_mongo():
    stale_time = spawns.time.time() - spawns.POKEMON_SPAWN_MAX_AGE_SECONDS - 1
    cache = MagicMock()
    cache.hgetall = AsyncMock(
        return_value={
            b"dex": b"25",
            b"name": b"Pikachu",
            b"message_id": b"777",
            b"last_spawn_time": str(stale_time).encode(),
        }
    )
    cache.delete = AsyncMock()
    with patch.object(spawns, "_cache", cache), patch.object(spawns, "spawns_collection") as sc:
        sc.find_one = AsyncMock(return_value=None)
        assert asyncio.run(spawns.get_active_pokemon_spawn(-100)) is None
        cache.delete.assert_awaited_once_with("pokespawn:state:-100")
        sc.find_one.assert_awaited_once()


def test_pokemon_slot_counter_cache():

    calls = []

    class _Pipe:
        def incr(self, key):
            calls.append(key)
            return self

        def expire(self, key, ttl):
            return self

        async def execute(self):
            return [len(calls), None]

    class _PipeCtx:
        async def __aenter__(self):
            return _Pipe()

        async def __aexit__(self, *exc):
            return False

    cache = MagicMock()
    cache.pipeline = MagicMock(return_value=_PipeCtx())
    with patch.object(spawns, "_cache", cache):
        results = [
            asyncio.run(spawns._next_pokemon_spawn_slot(-100))
            for _ in range(spawns.POKEMON_SPAWN_EVERY)
        ]
    assert results[-1] is True
    assert not any(results[:-1])


def test_pokemon_slot_counter_no_cache_fallback():

    with patch.object(spawns, "_cache", None):
        spawns._pokemon_slot_counter.clear()
        results = [
            asyncio.run(spawns._next_pokemon_spawn_slot(-100))
            for _ in range(spawns.POKEMON_SPAWN_EVERY)
        ]
    assert results[-1] is True
    assert not any(results[:-1])


def test_get_active_pokemon_spawn_none_when_empty():
    with patch.object(spawns, "_cache", None), patch.object(spawns, "spawns_collection") as sc:
        sc.find_one = AsyncMock(return_value=None)
        assert asyncio.run(spawns.get_active_pokemon_spawn(-100)) is None


def test_send_pokemon_spawn_tops_up_short_sample_to_four_choices():
    first = [{"dex": 25, "name": "Pikachu", "img": "25.png"}]
    extra = [
        {"dex": 1, "name": "Bulbasaur", "img": "1.png"},
        {"dex": 4, "name": "Charmander", "img": "4.png"},
        {"dex": 7, "name": "Squirtle", "img": "7.png"},
    ]
    first_cursor = MagicMock()
    first_cursor.to_list = AsyncMock(return_value=first)
    fallback_cursor = MagicMock()
    fallback_cursor.to_list = AsyncMock(return_value=extra)
    catalog = MagicMock()
    catalog.aggregate = AsyncMock(side_effect=[first_cursor, fallback_cursor])
    client = AsyncMock(send_media_safe=AsyncMock(return_value=MagicMock(id=777)))

    with (
        patch("backend.database.pokemon_catalog_collection", catalog),
        patch.object(spawns, "get_active_pokemon_spawn", AsyncMock(return_value=None)),
        patch.object(spawns, "_get_recent_pokemon_spawn_dexes", AsyncMock(return_value=[])),
        patch.object(spawns, "set_active_pokemon_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_pokemon_spawn", AsyncMock()),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "_cache", None),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        assert asyncio.run(spawns.send_pokemon_spawn(-100)) is True

    markup = client.send_media_safe.await_args.kwargs["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    assert len(buttons) == 4
    assert catalog.aggregate.await_count == 2


def test_send_pokemon_spawn_rich_choices_and_records_history():
    cursor = MagicMock()
    pokemon = [
        {"dex": 25, "name": "Pikachu", "img": "pikachu.png"},
        {"dex": 1, "name": "Bulbasaur", "img": "bulbasaur.png"},
        {"dex": 4, "name": "Charmander", "img": "charmander.png"},
        {"dex": 7, "name": "Squirtle", "img": "squirtle.png"},
    ]
    cursor.to_list = AsyncMock(return_value=pokemon)
    catalog = MagicMock()
    catalog.aggregate = AsyncMock(return_value=cursor)
    message = MagicMock(id=777)
    client = AsyncMock(
        send_media_safe=AsyncMock(return_value=message),
        send_rich_message=AsyncMock(return_value=message),
    )

    with (
        patch("backend.database.pokemon_catalog_collection", catalog),
        patch.object(spawns, "get_active_pokemon_spawn", AsyncMock(return_value=None)),
        patch.object(spawns, "_get_recent_pokemon_spawn_dexes", AsyncMock(return_value=["1", "4"])),
        patch.object(spawns, "set_active_pokemon_spawn", AsyncMock()) as set_active,
        patch.object(spawns, "_record_recent_pokemon_spawn", AsyncMock()) as record_recent,
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns.config, "RICH_MESSAGES", True),
    ):
        assert asyncio.run(spawns.send_pokemon_spawn(-100)) is True

    match = catalog.aggregate.await_args.args[0][0]["$match"]
    assert set(match["dex"]["$nin"]) == {1, 4}
    assert "https://via.placeholder.com/475x475" in match["img"]["$nin"]
    rich = client.send_rich_message.await_args.kwargs["rich_message"]
    assert isinstance(rich, spawns.types.InputRichMessage)
    button_rows = [
        block for block in rich.blocks if isinstance(block, spawns.types.InputRichBlockButtons)
    ]
    assert len(button_rows) == 2
    buttons = [button for row in button_rows for button in row.buttons]
    assert [button.callback_data for button in buttons] == [
        "pokemon_guess:0",
        "pokemon_guess:1",
        "pokemon_guess:2",
        "pokemon_guess:3",
    ]
    assert all(button.text.startswith(f"{i}. ") for i, button in enumerate(buttons, start=1))
    assert len(rich.blocks) == 4
    client.send_media_safe.assert_not_awaited()
    set_active.assert_awaited_once()
    assert {choice["dex"] for choice in set_active.await_args.args[3]} == {
        choice["dex"] for choice in pokemon
    }
    record_recent.assert_called_once_with(-100, set_active.await_args.args[1]["dex"])


def test_set_active_pokemon_spawn_clears_previous_attempts():
    with (
        patch.object(spawns, "spawns_collection") as collection,
        patch.object(spawns, "_cache", None),
    ):
        collection.update_one = AsyncMock()

        asyncio.run(
            spawns.set_active_pokemon_spawn(
                -100, {"dex": 25, "name": "Pikachu"}, 777, [{"dex": 25, "name": "Pikachu"}]
            )
        )

    update = collection.update_one.call_args.args[1]
    assert update["$unset"] == {"guessed_by": "", "winner_id": "", "chat_id": ""}


def test_set_active_pokemon_spawn_recovers_from_duplicate_key_error():
    from pymongo.errors import DuplicateKeyError

    with (
        patch.object(spawns, "spawns_collection") as collection,
        patch.object(spawns, "_cache", None),
    ):
        dup_err = DuplicateKeyError(
            "E11000 duplicate key error collection: active_spawns index: chat_id_1 dup key: { chat_id: null }"
        )
        collection.update_one = AsyncMock(side_effect=[dup_err, _UpdateResult(1, 1)])
        collection.delete_many = AsyncMock()

        asyncio.run(
            spawns.set_active_pokemon_spawn(
                -100, {"dex": 25, "name": "Pikachu"}, 777, [{"dex": 25, "name": "Pikachu"}]
            )
        )

        assert collection.update_one.await_count == 2
        collection.delete_many.assert_awaited_once_with(
            {
                "_id": {"$ne": "pokespawn:-100"},
                "$or": [{"chat_id": None}, {"chat_id": {"$exists": False}}],
            }
        )


def test_claim_pokemon_choice_wrong_and_repeat_attempts():
    state = {
        "pokemon": {"dex": 25, "name": "Pikachu"},
        "choices": [{"dex": 1, "name": "Bulbasaur"}, {"dex": 25, "name": "Pikachu"}],
        "message_id": 777,
        "last_spawn_time": spawns.time.time(),
    }
    with (
        patch.object(spawns, "spawns_collection") as collection,
        patch.object(spawns, "_cache", None),
    ):
        collection.find_one = AsyncMock(return_value=state)
        collection.update_one = AsyncMock(return_value=_UpdateResult(1, 1))
        assert asyncio.run(spawns.claim_pokemon_choice(-100, 42, 777, 0))[0] == "wrong"
        collection.update_one = AsyncMock(return_value=_UpdateResult(0, 0))
        assert asyncio.run(spawns.claim_pokemon_choice(-100, 42, 777, 0))[0] == ("already_guessed")


def test_claim_pokemon_choice_correct_claims_once():
    state = {
        "pokemon": {"dex": 25, "name": "Pikachu"},
        "choices": [{"dex": 25, "name": "Pikachu"}],
        "message_id": 777,
        "last_spawn_time": spawns.time.time(),
    }
    with (
        patch.object(spawns, "spawns_collection") as collection,
        patch.object(spawns, "_cache", None),
    ):
        collection.find_one = AsyncMock(return_value=state)
        collection.update_one = AsyncMock(return_value=_UpdateResult(1, 1))

        status, pokemon = asyncio.run(spawns.claim_pokemon_choice(-100, 42, 777, 0))

    assert status == "won"
    assert pokemon == state["pokemon"]
