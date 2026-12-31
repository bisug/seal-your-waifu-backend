from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.modules.economy import daily


def test_claim_time_accepts_old_dates_and_new_stamps():
    assert daily._claim_time(None) is None
    assert daily._claim_time("bad") is None
    assert daily._claim_time("2026-11-17") == datetime(2026, 11, 17, tzinfo=UTC)
    stamp = datetime(2026, 11, 17, 12, tzinfo=UTC).isoformat()
    assert daily._claim_time(stamp) == datetime(2026, 11, 17, 12, tzinfo=UTC)


@pytest.mark.asyncio
async def test_daily_rejects_claim_made_one_hour_ago():
    message = MagicMock()
    message.chat.id = -100
    message.from_user.id = 42
    message.from_user.first_name = "Fan"
    message.reply_text = AsyncMock()
    recent = (datetime.now(UTC) - timedelta(hours=1)).isoformat()

    with (
        patch.object(daily, "get_user_data", AsyncMock(return_value={"daily_streak": 1})),
        patch.object(daily, "get_daily_date", AsyncMock(return_value=recent)),
        patch.object(daily.user_collection, "update_one", AsyncMock()) as update,
    ):
        await daily.daily_command_handler.__wrapped__(None, message)

    message.reply_text.assert_awaited_once()
    update.assert_not_awaited()


@pytest.mark.asyncio
async def test_weekly_rejects_claim_made_two_days_ago():
    message = MagicMock()
    message.chat.id = -100
    message.from_user.id = 42
    message.from_user.first_name = "Fan"
    message.reply_text = AsyncMock()
    recent = (datetime.now(UTC) - timedelta(days=2)).isoformat()

    with (
        patch.object(daily, "get_user_data", AsyncMock(return_value={})),
        patch.object(daily, "get_weekly_date", AsyncMock(return_value=recent)),
        patch.object(daily.user_collection, "update_one", AsyncMock()) as update,
    ):
        await daily.weekly_command_handler.__wrapped__(None, message)

    message.reply_text.assert_awaited_once()
    update.assert_not_awaited()
