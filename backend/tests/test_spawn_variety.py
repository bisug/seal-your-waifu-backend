from unittest.mock import AsyncMock, patch

import pytest
from pymongo.errors import DuplicateKeyError

from backend.services import waifu
from backend.services.waifu import sample_character


def test_premium_filters():
    assert waifu.active_character_filter() == {
        "source": {"$in": [waifu.MAL_SOURCE, waifu.PREMIUM_SOURCE]},
        "retired": {"$ne": True},
    }
    assert waifu.shop_character_filter() == {
        "source": waifu.PREMIUM_SOURCE,
        "retired": {"$ne": True},
    }


@pytest.mark.asyncio
async def test_sample_characters_queries_active_catalog():
    cursor = AsyncMock()
    cursor.to_list = AsyncMock(return_value=[{"id": "c1"}])
    collection = AsyncMock()
    collection.aggregate = AsyncMock(return_value=cursor)

    with patch.object(waifu, "collection", collection):
        documents = await waifu.sample_characters(4, exclude_ids={"old"})

    assert documents == [{"id": "c1"}]
    pipeline = collection.aggregate.await_args.args[0]
    assert pipeline[0]["$match"]["source"] == {"$in": [waifu.MAL_SOURCE, waifu.PREMIUM_SOURCE]}
    assert pipeline[0]["$match"]["retired"] == {"$ne": True}
    assert pipeline[0]["$match"]["id"] == {"$nin": ["old"]}
    assert pipeline[1] == {"$sample": {"size": 4}}


@pytest.mark.asyncio
async def test_sample_characters_honors_source_filter():
    cursor = AsyncMock()
    cursor.to_list = AsyncMock(return_value=[])
    collection = AsyncMock()
    collection.aggregate = AsyncMock(return_value=cursor)

    with patch.object(waifu, "collection", collection):
        await waifu.sample_characters(10, source_filter=waifu.shop_character_filter())

    assert collection.aggregate.await_args.args[0][0]["$match"]["source"] == "premium"


@pytest.mark.asyncio
async def test_sample_character_excludes_and_records_recent_rewards():
    pick = {"id": "c1"}
    with (
        patch.object(waifu, "_get_recent_reward_ids", AsyncMock(return_value=["c0"])),
        patch.object(waifu, "_record_recent_reward", AsyncMock()) as record,
        patch.object(waifu, "sample_characters", AsyncMock(return_value=[pick])) as sample,
    ):
        result = await sample_character(user_id=42)

    assert result is pick
    sample.assert_awaited_once_with(1, exclude_ids={"c0"})
    record.assert_awaited_once_with(42, "c1")


@pytest.mark.asyncio
async def test_sample_character_retries_without_exclusions_when_exhausted():
    pick = {"id": "c0"}
    with (
        patch.object(waifu, "_get_recent_reward_ids", AsyncMock(return_value=["c0"])),
        patch.object(waifu, "_record_recent_reward", AsyncMock()),
        patch.object(
            waifu, "sample_characters", AsyncMock(side_effect=[[], [pick]])
        ) as sample,
    ):
        result = await sample_character(user_id=42)

    assert result is pick
    assert sample.await_args_list[0].args == (1,)
    assert sample.await_args_list[0].kwargs == {"exclude_ids": {"c0"}}
    assert sample.await_args_list[1].args == (1,)
    assert sample.await_args_list[1].kwargs == {}


@pytest.mark.asyncio
async def test_sample_character_without_user_is_plain_sample():
    pick = {"id": "c1"}
    with (
        patch.object(waifu, "_get_recent_reward_ids", AsyncMock()) as recent,
        patch.object(waifu, "_record_recent_reward", AsyncMock()) as record,
        patch.object(waifu, "sample_characters", AsyncMock(return_value=[pick])),
    ):
        assert await sample_character() is pick

    recent.assert_not_awaited()
    record.assert_not_awaited()


class _FakeCharacterCursor:
    """Async cursor over fixed docs, standing in for anime_characters.find()."""

    def __init__(self, docs):
        self._docs = docs

    def find(self, *args, **kwargs):
        docs = self._docs

        async def _gen():
            for doc in docs:
                yield doc

        return _gen()


@pytest.mark.asyncio
async def test_sequence_seed_failure_does_not_reuse_existing_ids():
    """A failed seed insert must not fall through to the upsert.

    With no sequence document, find_one_and_update(upsert=True, $inc) creates it
    at 1, which would hand out IDs that existing characters already own.
    """
    sequences = AsyncMock()
    sequences.find_one = AsyncMock(return_value=None)

    async def failing_insert(*args, **kwargs):
        raise RuntimeError("transient write failure")

    sequences.insert_one.side_effect = failing_insert
    sequences.find_one_and_update = AsyncMock(return_value={"sequence_value": 1})

    characters = _FakeCharacterCursor([{"id": "0001"}, {"id": "0042"}])

    with (
        patch.object(waifu, "sequence_collection", sequences),
        patch.object(waifu, "collection", characters),
    ):
        with pytest.raises(RuntimeError):
            await waifu.get_next_sequence_number("character_id")

    sequences.find_one_and_update.assert_not_awaited()


@pytest.mark.asyncio
async def test_sequence_seed_tolerates_duplicate_key_race():
    """A concurrent worker seeding first is benign: its value wins."""
    sequences = AsyncMock()
    sequences.find_one = AsyncMock(return_value=None)
    sequences.insert_one.side_effect = DuplicateKeyError("already seeded")
    sequences.find_one_and_update = AsyncMock(return_value={"sequence_value": 43})

    characters = _FakeCharacterCursor([{"id": "0001"}, {"id": "0042"}])

    with (
        patch.object(waifu, "sequence_collection", sequences),
        patch.object(waifu, "collection", characters),
    ):
        assert await waifu.get_next_sequence_number("character_id") == 43

    sequences.find_one_and_update.assert_awaited_once()


def _catalog_stub(count: int | Exception):
    """A pokemon_catalog_collection whose count_documents is deterministic."""
    coll = AsyncMock()
    if isinstance(count, Exception):
        coll.count_documents = AsyncMock(side_effect=count)
    else:
        coll.count_documents = AsyncMock(return_value=count)
    return coll


@pytest.mark.asyncio
async def test_startup_guard_reports_empty_pokemon_catalog(caplog):
    """An empty catalog must be reported loudly, not silently tolerated."""
    import backend.database as database
    from backend import runner

    status: dict = {}
    with patch.object(database, "pokemon_catalog_collection", _catalog_stub(0)):
        with caplog.at_level("ERROR", logger="backend.runner"):
            await runner._verify_pokemon_catalog(status)

    assert status["pokemon_catalog"] == "loaded:0"
    assert "pokemon_import" in caplog.text


@pytest.mark.asyncio
async def test_startup_guard_reports_populated_catalog(caplog):
    import backend.database as database
    from backend import runner

    status: dict = {}
    with patch.object(database, "pokemon_catalog_collection", _catalog_stub(1025)):
        with caplog.at_level("INFO", logger="backend.runner"):
            await runner._verify_pokemon_catalog(status)

    assert status["pokemon_catalog"] == "loaded:1025"
    assert "pokemon_import" not in caplog.text


@pytest.mark.asyncio
async def test_startup_guard_never_raises_when_count_fails():
    """A DB error here must not stop the bots from booting."""
    import backend.database as database
    from backend import runner

    status: dict = {}
    with patch.object(database, "pokemon_catalog_collection", _catalog_stub(RuntimeError("boom"))):
        await runner._verify_pokemon_catalog(status)

    assert status["pokemon_catalog"] == "unknown:RuntimeError"


def test_startup_report_lists_pokemon_catalog():
    from backend.core.startup import _format_startup_status

    lines = _format_startup_status({"pokemon_catalog": "loaded:0"})
    assert any("Pokémon" in line and "loaded:0" in line for line in lines)
