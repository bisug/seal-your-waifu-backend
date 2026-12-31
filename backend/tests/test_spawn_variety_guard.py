from unittest.mock import AsyncMock, patch

import pytest

from backend.database import r
from backend.services import spawns


class _Message:
    id = 1


class _Client:
    async def send_rich_message(self, *args, **kwargs):
        return _Message()

    async def send_media_safe(self, *args, **kwargs):
        return _Message()


def _chars(ids):
    return [
        {"id": cid, "name": f"Char{cid}", "img_url": f"https://example.test/{cid}.png"}
        for cid in ids
    ]


async def _spawn_many(chat_id, characters, count):
    await r.delete(f"spawn:recent:{chat_id}")

    async def sample(limit, exclude_ids=None, source_filter=None):
        fresh = [
            character
            for character in characters
            if str(character.get("id")) not in (exclude_ids or set())
        ]
        return fresh[:limit] or characters

    with (
        patch.object(spawns, "sample_characters", AsyncMock(side_effect=sample)),
        patch.object(spawns, "get_client", return_value=_Client()),
        patch.object(spawns, "get_chat_state", AsyncMock(return_value={})),
        patch.object(spawns, "set_active_spawn", AsyncMock()),
    ):
        for _ in range(count):
            await spawns.send_character(chat_id)


@pytest.mark.asyncio
async def test_spawn_prefers_fresh_characters():
    ids = [1, 2, 3]
    await _spawn_many(-9001, _chars(ids), 3)
    recent = await spawns._get_recent_spawn_ids(-9001)
    assert set(recent) == {"1", "2", "3"}


@pytest.mark.asyncio
async def test_spawn_rotates_through_the_whole_catalog():
    await _spawn_many(-9002, _chars([41, 7, 8, 9]), 4)
    recent = await spawns._get_recent_spawn_ids(-9002)
    assert set(recent) == {"41", "7", "8", "9"}
