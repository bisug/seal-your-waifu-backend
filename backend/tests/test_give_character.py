from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.modules.admin import give_character


def _message(*, reply: bool) -> SimpleNamespace:
    msg = SimpleNamespace(
        from_user=SimpleNamespace(id=1, first_name="Owner"),
        command=["give", "c1"],
        reply_to_message=None,
        reply_text=AsyncMock(),
    )
    if reply:
        msg.reply_to_message = SimpleNamespace(
            from_user=SimpleNamespace(id=99, first_name="Fan")
        )
    return msg


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [True, False])
async def test_give_credits_reply_target_or_sender(reply):
    message = _message(reply=reply)
    expected = 99 if reply else 1
    with (
        patch.object(
            give_character.collection,
            "find_one",
            AsyncMock(return_value={"id": "c1", "name": "Hero"}),
        ),
        patch.object(give_character.user_collection, "find_one", AsyncMock(return_value=None)),
        patch.object(give_character, "add_char_to_user", AsyncMock()) as grant,
    ):
        await give_character.give_cmd.__wrapped__(None, message)

    grant.assert_awaited_once_with(
        expected, {"id": "c1", "name": "Hero"}
    )
