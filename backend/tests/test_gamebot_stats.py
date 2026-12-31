from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.gamebot import stats


class _Cursor:
    def __init__(self, documents):
        self.documents = documents

    async def to_list(self, length=None):
        return self.documents[:length]


@pytest.mark.asyncio
async def test_stats_handler_loads_global_stats_in_one_query():
    cursor = _Cursor(
        [
            {"id": "gamebot_global_stats", "quiz_wins": 3, "total_rewards": 10},
            {"id": "nguess_global_stats", "total_guesses": 7},
        ]
    )
    sessions_find = MagicMock(return_value=cursor)
    user_aggregate = AsyncMock(return_value=_Cursor([]))
    message = SimpleNamespace(chat=SimpleNamespace(id=42), id=9)

    with (
        patch.object(stats.sessions_collection, "find", sessions_find),
        patch.object(stats.user_collection, "aggregate", user_aggregate),
        patch.object(stats.game_bot, "send_message_safe", AsyncMock()) as send_message,
    ):
        await stats.gamebot_stats_handler(None, message)

    sessions_find.assert_called_once_with(
        {"id": {"$in": ["gamebot_global_stats", "nguess_global_stats"]}}
    )
    sent_text = send_message.await_args.args[1]
    assert "Name guesses:</b> <code>7" in sent_text
    assert "Quiz wins:</b> <code>3" in sent_text
