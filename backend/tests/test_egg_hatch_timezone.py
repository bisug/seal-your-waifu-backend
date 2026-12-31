from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from fastapi import HTTPException

from backend.webapp.routes import progression

_EGG_ID = "egg1"
_CHARACTER = {"id": "c1", "name": "Test", "anime": "Test"}


def _user(hatch_time):
    return {
        "id": 1,
        "eggs": [{"id": _EGG_ID, "status": "incubating", "hatch_time": hatch_time}],
    }


async def _hatch(hatch_time, hatch_result):
    collection = MagicMock()
    collection.find_one = AsyncMock(return_value=_user(hatch_time))
    with (
        patch.object(progression, "user_collection", collection),
        patch(
            "backend.modules.economy.hunt.process_egg_hatch",
            AsyncMock(return_value=hatch_result),
        ) as process,
    ):
        return await progression.hatch_egg(_EGG_ID, {"id": 1}), process


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "hatch_time",
    [
        lambda: (datetime.now(UTC) + timedelta(hours=2)).astimezone(
            ZoneInfo("Asia/Kolkata")
        ),
        lambda: (datetime.now(UTC) + timedelta(hours=2)).replace(tzinfo=None),
        lambda: (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        lambda: "not-a-date",
    ],
)
async def test_hatch_rejects_future_or_unparseable_deadline(hatch_time):
    with pytest.raises(HTTPException) as error:
        await _hatch(hatch_time(), (True, _CHARACTER))
    assert error.value.status_code == 400


@pytest.mark.asyncio
async def test_hatch_allows_past_deadline():
    past = datetime.now(UTC) - timedelta(minutes=1)
    response, process = await _hatch(past, (True, _CHARACTER))
    assert response["status"] == "success"
    process.assert_awaited_once()


def test_hatch_deadline_uses_ist():
    ist = ZoneInfo("Asia/Kolkata")
    future = datetime.now(UTC) + timedelta(hours=1)

    assert progression._hatch_deadline(future).tzinfo == ist
    assert progression._hatch_deadline(future.replace(tzinfo=None)).tzinfo == ist
