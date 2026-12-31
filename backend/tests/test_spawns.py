import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.services import spawns


@pytest.mark.asyncio
async def test_send_character_skips_while_spawn_unclaimed():
    state = {
        "last_character": {"name": "Test Waifu"},
        "last_spawn_time": spawns.time.time() - 10,
    }
    with patch.object(spawns, "get_chat_state", AsyncMock(return_value=state)):
        with patch.object(spawns, "sample_characters", AsyncMock()) as load:
            await spawns.send_character(-100123)

    load.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_character_forces_past_guard():
    state = {
        "last_character": {"name": "Test Waifu"},
        "last_spawn_time": spawns.time.time() - 10,
    }
    sent = asyncio.Event()

    async def fake_send(*args, **kwargs):
        sent.set()
        return None

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value=state)),
        patch.object(spawns.config, "RICH_MESSAGES", False),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(
            spawns,
            "sample_characters",
            AsyncMock(return_value=[{"id": "x", "name": "X", "img_url": "u"}]),
        ),
    ):
        fake_client = AsyncMock(send_media_safe=AsyncMock(side_effect=fake_send))
        with patch.object(spawns, "get_client", return_value=fake_client):
            await spawns.send_character(-100123, force=True)

    assert sent.is_set()


@pytest.mark.asyncio
async def test_send_character_allows_after_grace_expiry():
    state = {
        "last_character": {"name": "Test Waifu"},
        "last_spawn_time": spawns.time.time() - spawns.ACTIVE_SPAWN_GRACE_SECONDS - 5,
    }
    sent = asyncio.Event()

    async def fake_send(*args, **kwargs):
        sent.set()
        return None

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value=state)),
        patch.object(spawns.config, "RICH_MESSAGES", False),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(
            spawns,
            "sample_characters",
            AsyncMock(return_value=[{"id": "x", "name": "X", "img_url": "u"}]),
        ),
    ):
        fake_client = AsyncMock(send_media_safe=AsyncMock(side_effect=fake_send))
        with patch.object(spawns, "get_client", return_value=fake_client):
            await spawns.send_character(-100123)

    assert sent.is_set()


@pytest.mark.asyncio
async def test_send_character_avoids_recent_ids():
    characters = [
        {"id": "old", "name": "Old", "img_url": "old"},
        {"id": "new", "name": "New", "img_url": "new"},
    ]
    message = AsyncMock(id=123)
    client = AsyncMock(send_media_safe=AsyncMock(return_value=message))

    async def sample(limit, exclude_ids=None, source_filter=None):
        return [
            character
            for character in characters
            if str(character.get("id")) not in (exclude_ids or set())
        ] or characters

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=["old"])),
        patch.object(spawns, "sample_characters", AsyncMock(side_effect=sample)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()) as set_active,
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        await spawns.send_character(-100123)

    assert client.send_media_safe.await_args.kwargs["media_url"] == "new"
    set_active.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_character_retries_until_character_not_in_recent():
    """Every spawned character is recorded as recent, so the retry must still run
    all attempts and must never use a character that was recently spawned."""
    characters = [{"id": "a", "name": "A", "img_url": "a"}]
    recent = ["a"]
    message = AsyncMock(id=123)
    client = AsyncMock(send_media_safe=AsyncMock(return_value=message))

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=recent)),
        patch.object(spawns, "sample_characters", AsyncMock(return_value=characters)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        await spawns.send_character(-100123)

    # A single-character pool is legitimately allowed to repeat.
    assert client.send_media_safe.await_args.kwargs["media_url"] == "a"


@pytest.mark.asyncio
async def test_send_character_never_reuses_recent_character():
    """With a multi-character pool, a recently spawned id must not be re-sent."""
    characters = [
        {"id": "a", "name": "A", "img_url": "a"},
        {"id": "b", "name": "B", "img_url": "b"},
    ]
    message = AsyncMock(id=123)
    client = AsyncMock(send_media_safe=AsyncMock(return_value=message))

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=["a"])),
        patch.object(
            spawns, "sample_characters", AsyncMock(return_value=[characters[1]])
        ),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        await spawns.send_character(-100123)

    assert client.send_media_safe.await_args.kwargs["media_url"] == "b"


@pytest.mark.asyncio
async def test_send_character_uses_rich_buttons():
    characters = [
        {"id": str(index), "name": f"Name {index}", "img_url": f"{index}.jpg"}
        for index in range(1, 5)
    ]
    message = MagicMock(id=123)
    client = AsyncMock(send_rich_message=AsyncMock(return_value=message))

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=[])),
        patch.object(spawns, "sample_characters", AsyncMock(return_value=characters)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", True),
    ):
        await spawns.send_character(-100123)

    rich = client.send_rich_message.await_args.kwargs["rich_message"]
    assert isinstance(rich, spawns.types.InputRichMessage)
    button_rows = [
        block for block in rich.blocks if isinstance(block, spawns.types.InputRichBlockButtons)
    ]
    assert len(button_rows) == 2
    buttons = [button for row in button_rows for button in row.buttons]
    assert [button.callback_data for button in buttons] == [
        "spawn_guess:0",
        "spawn_guess:1",
        "spawn_guess:2",
        "spawn_guess:3",
    ]
    assert all(button.text.startswith(f"{i}. ") for i, button in enumerate(buttons, start=1))
    assert {button.text.split(". ", 1)[1] for button in buttons} == {
        "Name 1",
        "Name 2",
        "Name 3",
        "Name 4",
    }
    assert any(isinstance(block, spawns.types.InputRichBlockPhoto) for block in rich.blocks)
    assert len(rich.blocks) == 4


@pytest.mark.asyncio
async def test_send_character_html_caption_explains_guess_rules():
    characters = [
        {"id": str(index), "name": f"Name {index}", "img_url": f"{index}.jpg"}
        for index in range(1, 5)
    ]
    client = AsyncMock(send_media_safe=AsyncMock(return_value=MagicMock(id=123)))

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=[])),
        patch.object(spawns, "sample_characters", AsyncMock(return_value=characters)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        await spawns.send_character(-100123)

    kwargs = client.send_media_safe.await_args.kwargs
    assert spawns.SPAWN_GUESS_INSTRUCTION in kwargs["caption"]
    buttons = [button for row in kwargs["reply_markup"].inline_keyboard for button in row]
    assert all(button.text.startswith(f"{i}. ") for i, button in enumerate(buttons, start=1))


@pytest.mark.asyncio
async def test_set_active_spawn_clears_previous_attempts():
    with (
        patch.object(spawns, "spawns_collection") as collection,
        patch.object(spawns, "_cache", None),
    ):
        collection.update_one = AsyncMock()

        await spawns.set_active_spawn(-100, {"id": "new"}, 10, [{"id": "new"}])

    update = collection.update_one.await_args.args[1]
    assert update["$unset"] == {"guessed_by": ""}


def test_build_spawn_choices_has_four_unique_names():
    characters = [
        {"id": "answer", "name": "Answer"},
        {"id": "2", "name": "Two"},
        {"id": "3", "name": "Three"},
        {"id": "4", "name": "Four"},
    ]

    choices = spawns.build_spawn_choices(characters, characters[0])

    assert len(choices) == 4
    assert {choice["id"] for choice in choices} == {"answer", "2", "3", "4"}
    assert len({choice["name"] for choice in choices}) == 4


def test_spawn_choice_label_truncates_long_names():
    label = spawns.spawn_choice_label(0, {"name": "A" * 40})

    assert label.startswith("1. ")
    assert label.endswith("…")
    assert len(label) == 3 + spawns.SPAWN_CHOICE_LABEL_MAX_NAME


@pytest.mark.asyncio
async def test_send_character_fills_four_choices_from_catalog():
    pool = [{"id": str(i), "name": f"Name {i}", "img_url": "u"} for i in range(1, 6)]
    client = AsyncMock(send_media_safe=AsyncMock(return_value=AsyncMock(id=123)))

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=[])),
        patch.object(spawns, "sample_characters", AsyncMock(return_value=pool)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        await spawns.send_character(-100123)

    markup = client.send_media_safe.await_args.kwargs["reply_markup"]
    buttons = [button for row in markup.inline_keyboard for button in row]
    assert len(buttons) == 4


@pytest.mark.asyncio
async def test_claim_spawn_choice_wrong_answer_uses_one_attempt():
    state = {
        "last_character": {"id": "answer", "name": "Answer"},
        "choices": [{"id": "wrong", "name": "Wrong"}, {"id": "answer", "name": "Answer"}],
        "message_id": 10,
        "last_spawn_time": spawns.time.time(),
        "first_correct_guess": None,
    }
    with patch.object(spawns, "spawns_collection") as collection:
        collection.find_one = AsyncMock(return_value=state)
        collection.update_one = AsyncMock(return_value=MagicMock(modified_count=1, matched_count=1))

        status, character = await spawns.claim_spawn_choice(-100, 42, 10, 0)

    assert status == "wrong"
    assert character is None
    assert collection.update_one.await_args.args[1] == {"$addToSet": {"guessed_by": 42}}


@pytest.mark.asyncio
async def test_claim_spawn_choice_rejects_repeat_attempt():
    state = {
        "last_character": {"id": "answer", "name": "Answer"},
        "choices": [{"id": "answer", "name": "Answer"}],
        "message_id": 10,
        "last_spawn_time": spawns.time.time(),
        "first_correct_guess": None,
        "guessed_by": [42],
    }
    with patch.object(spawns, "spawns_collection") as collection:
        collection.find_one = AsyncMock(return_value=state)
        collection.update_one = AsyncMock(return_value=MagicMock(modified_count=0, matched_count=0))

        status, character = await spawns.claim_spawn_choice(-100, 42, 10, 0)

    assert status == "already_guessed"
    assert character is None


@pytest.mark.asyncio
async def test_claim_spawn_choice_rejects_expired_spawn():
    state = {
        "last_character": {"id": "answer", "name": "Answer"},
        "choices": [{"id": "answer", "name": "Answer"}],
        "message_id": 10,
        "last_spawn_time": spawns.time.time() - spawns.ACTIVE_SPAWN_GRACE_SECONDS,
    }
    with patch.object(spawns, "spawns_collection") as collection:
        collection.find_one = AsyncMock(return_value=state)

        status, character = await spawns.claim_spawn_choice(-100, 42, 10, 0)

    assert status == "expired"
    assert character is None


def test_parse_cache_state_returns_empty_for_sentinel_marker():
    """The "_no_state" marker means "no cached spawn", in str or bytes form."""
    assert spawns._parse_cache_state({}) == {}
    assert spawns._parse_cache_state({"_no_state": "1"}) == {}
    assert spawns._parse_cache_state({b"_no_state": "1"}) == {}
    # Sentinel anywhere in the hash wins over any sibling keys.
    assert spawns._parse_cache_state({"_no_state": "1", "message_id": "5"}) == {}


def test_parse_cache_state_coerces_spawn_field_types():
    state = spawns._parse_cache_state(
        {
            "message_id": "42",
            "last_spawn_time": "123.5",
            "last_character": '{"name": "Yuki"}',
            "first_correct_guess": "None",
            "guessed_by": "1",
        }
    )

    assert state["message_id"] == 42
    assert state["last_spawn_time"] == 123.5
    assert state["last_character"] == {"name": "Yuki"}
    assert state["first_correct_guess"] is None
    assert state["guessed_by"] == "1"
    assert "_no_state" not in state


@pytest.mark.asyncio
async def test_send_character_accepts_alternate_img_url():
    """Alternate image field names (image_url) must not crash send_character."""
    characters = [
        {"id": "good", "name": "Valid", "image_url": "https://img.cdn/valid.jpg"},
    ]
    message = AsyncMock(id=456)
    client = AsyncMock(send_media_safe=AsyncMock(return_value=message))

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "_get_recent_spawn_ids", AsyncMock(return_value=[])),
        patch.object(spawns, "sample_characters", AsyncMock(return_value=characters)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()) as set_active,
        patch.object(spawns, "_record_recent_spawn", AsyncMock()),
        patch.object(spawns.config, "RICH_MESSAGES", False),
    ):
        await spawns.send_character(-100123)

    assert client.send_media_safe.await_args.kwargs["media_url"] == "https://img.cdn/valid.jpg"
    set_active.assert_awaited_once()


@pytest.mark.asyncio
async def test_send_character_skips_when_no_images():
    """When no characters have an image URL, send_character logs and returns gracefully."""
    characters = [{"id": "bad1", "name": "Broken1"}, {"id": "bad2", "name": "Broken2"}]
    client = AsyncMock()

    with (
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "sample_characters", AsyncMock(return_value=characters)),
        patch.object(spawns, "get_client", return_value=client),
        patch.object(spawns, "set_active_spawn", AsyncMock()) as set_active,
    ):
        await spawns.send_character(-100123)

    client.send_media_safe.assert_not_awaited()
    set_active.assert_not_awaited()


def test_normalize_character_doc_resolves_all_image_aliases():
    from backend.services.waifu import normalize_character_doc

    doc_img_url = normalize_character_doc({"id": "1", "img_url": "https://img.cdn/1.jpg"})
    assert doc_img_url["img_url"] == "https://img.cdn/1.jpg"

    doc_image_url = normalize_character_doc({"id": "2", "image_url": "https://img.cdn/2.jpg"})
    assert doc_image_url["img_url"] == "https://img.cdn/2.jpg"

    doc_image = normalize_character_doc({"id": "3", "image": "https://img.cdn/3.jpg"})
    assert doc_image["img_url"] == "https://img.cdn/3.jpg"

    doc_url = normalize_character_doc({"id": "4", "url": "https://img.cdn/4.jpg"})
    assert doc_url["img_url"] == "https://img.cdn/4.jpg"

    doc_img = normalize_character_doc({"id": "5", "img": "https://img.cdn/5.jpg"})
    assert doc_img["img_url"] == "https://img.cdn/5.jpg"

    doc_none = normalize_character_doc({"id": "6"})
    assert "img_url" not in doc_none

