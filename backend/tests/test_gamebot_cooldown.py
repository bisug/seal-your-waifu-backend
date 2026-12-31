from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.gamebot import common


@pytest.mark.asyncio
async def test_game_cooldown_blocks_repeat_play():
    message = SimpleNamespace(from_user=SimpleNamespace(id=42))
    with (
        patch.object(common, "is_on_cooldown", AsyncMock(return_value=(True, 37))) as cooldown,
        patch.object(common, "reply_ephemeral", AsyncMock()) as reply,
    ):
        assert await common.enforce_game_cooldown(message, "quiz") is True

    cooldown.assert_awaited_once_with("gamebot_quiz", 42, common.GAME_COOLDOWN_SECONDS)
    reply.assert_awaited_once()
    assert "37" in reply.await_args.args[1]


@pytest.mark.asyncio
async def test_game_cooldown_allows_first_play():
    message = SimpleNamespace(from_user=SimpleNamespace(id=42))
    with (
        patch.object(common, "is_on_cooldown", AsyncMock(return_value=(False, 0))),
        patch.object(common, "reply_ephemeral", AsyncMock()) as reply,
    ):
        assert await common.enforce_game_cooldown(message, "scramble") is False

    reply.assert_not_awaited()
