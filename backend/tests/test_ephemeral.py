from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pyrogram import enums, types

from backend.core import utils as utils_mod


def _make_message(client):
    msg = types.Message(
        id=7,
        chat=types.Chat(id=100, type=enums.ChatType.GROUP),
        from_user=types.User(id=42, first_name="Tester", is_bot=False),
        text="/ping",
        client=client,
    )
    msg.reply_text = AsyncMock(return_value=MagicMock())
    return msg


@pytest.mark.asyncio
async def test_reply_ephemeral_sends_ephemeral_message():
    client = MagicMock()
    client.send_message = AsyncMock(return_value=MagicMock())
    msg = _make_message(client)

    result = await utils_mod.reply_ephemeral(msg, "hi")

    client.send_message.assert_awaited_once()
    kwargs = client.send_message.await_args.kwargs
    assert kwargs["ephemeral_message_parameters"].receiver_user_id == 42
    assert msg.reply_text.await_count == 0
    assert result is client.send_message.return_value


@pytest.mark.asyncio
async def test_reply_ephemeral_falls_back_when_disabled():
    client = MagicMock()
    client.send_message = AsyncMock()
    msg = _make_message(client)

    with patch.object(utils_mod.config, "EPHEMERAL_MESSAGES", False):
        await utils_mod.reply_ephemeral(msg, "hi")

    client.send_message.assert_not_awaited()
    msg.reply_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_reply_ephemeral_falls_back_on_error():
    client = MagicMock()
    client.send_message = AsyncMock(side_effect=RuntimeError("ephemeral unavailable"))
    msg = _make_message(client)

    result = await utils_mod.reply_ephemeral(msg, "hi")

    client.send_message.assert_awaited_once()
    msg.reply_text.assert_awaited_once()
    assert result is msg.reply_text.return_value


@pytest.mark.asyncio
async def test_reply_ephemeral_ignores_non_messages():
    assert await utils_mod.reply_ephemeral(MagicMock(), "hi") is None


@pytest.mark.asyncio
async def test_notify_handler_error_uses_ephemeral_for_messages():
    client = MagicMock()
    client.send_message = AsyncMock(return_value=MagicMock())
    msg = _make_message(client)

    await utils_mod.notify_handler_error(msg, "boom")

    client.send_message.assert_awaited_once()
    assert "boom" in client.send_message.await_args.args[1]
    msg.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_notify_handler_error_answers_callback_queries():
    query = MagicMock(spec=types.CallbackQuery)
    query.answer = AsyncMock()

    await utils_mod.notify_handler_error(query, "boom")

    query.answer.assert_awaited_once_with("boom", show_alert=True)


@pytest.mark.asyncio
async def test_ensure_registered_user_denial_is_ephemeral():
    from backend.gamebot import common as gb_common

    client = MagicMock()
    client.send_message = AsyncMock(return_value=MagicMock())
    msg = _make_message(client)

    fake_users = MagicMock()
    fake_users.find_one = AsyncMock(return_value=None)
    with (
        patch.object(gb_common, "get_cached_user", AsyncMock(return_value=None)),
        patch.object(gb_common, "user_collection", fake_users),
    ):
        ok = await gb_common.ensure_registered_user(msg)

    assert ok is False
    kwargs = client.send_message.await_args.kwargs
    assert kwargs["ephemeral_message_parameters"].receiver_user_id == 42
    assert kwargs["reply_markup"] is not None
