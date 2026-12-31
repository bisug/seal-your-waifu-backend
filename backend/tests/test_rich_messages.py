from collections import Counter
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pyrogram import types

from backend.modules.collection import harem as harem_mod
from backend.modules.info import leaderboard as lb_mod


def _user(user_id=101, first_name="Player", pass_type="free", value=10):
    return {
        "id": user_id,
        "first_name": first_name,
        "pass_type": pass_type,
        "char_count": value,
        "balance": value,
    }


def test_build_leaderboard_rich_html_renders_table():
    users = [_user(101, "Alice", "elite", 25), _user(102, "<b>Bob</b>", "free", 5)]
    html = lb_mod.build_leaderboard_rich_html("harem", users)

    assert html is not None
    assert "<h2>🏆 Global Leaderboard</h2>" in html
    assert "<table>" in html
    assert "<td>1</td>" in html
    assert '<a href="tg://user?id=101">Alice</a>' in html
    assert "(Elite)" in html
    assert "&lt;b&gt;Bob&lt;/b&gt;" in html
    assert "<b>25 Chars</b>" in html
    assert "<footer>" in html


def test_build_leaderboard_rich_html_empty_users_returns_none():
    assert lb_mod.build_leaderboard_rich_html("harem", []) is None


def test_format_metric_value_level():
    from backend.services.progression import get_level_from_xp

    assert lb_mod._format_metric_value("level", 500) == f"Lvl {get_level_from_xp(500)}"
    assert lb_mod._format_metric_value("shards", 1234) == "1,234 🪙"
    assert lb_mod._format_metric_value("guesses", 7) == "7 Guesses"
    assert lb_mod._format_metric_value("harem", 12) == "12 Chars"


@pytest.mark.asyncio
async def test_send_leaderboard_prefers_rich():
    msg = MagicMock()
    msg.reply_rich = AsyncMock(return_value=MagicMock())
    msg.reply_text = AsyncMock()
    keyboard = MagicMock()

    with patch.object(lb_mod.config, "RICH_MESSAGES", True):
        await lb_mod._send_leaderboard(msg, "harem", [_user()], keyboard)

    msg.reply_rich.assert_awaited_once()
    rich = msg.reply_rich.await_args.kwargs["rich_message"]
    assert isinstance(rich, types.InputRichMessage)
    assert "<table>" in rich.html
    msg.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_send_leaderboard_falls_back_on_rich_error():
    msg = MagicMock()
    msg.reply_rich = AsyncMock(side_effect=RuntimeError("rich rejected"))
    msg.reply_text = AsyncMock()
    keyboard = MagicMock()

    with patch.object(lb_mod.config, "RICH_MESSAGES", True):
        await lb_mod._send_leaderboard(msg, "harem", [_user()], keyboard)

    msg.reply_rich.assert_awaited_once()
    msg.reply_text.assert_awaited_once()
    assert msg.reply_text.await_args.kwargs["parse_mode"] is not None


@pytest.mark.asyncio
async def test_send_leaderboard_uses_plain_when_disabled():
    msg = MagicMock()
    msg.reply_rich = AsyncMock()
    msg.reply_text = AsyncMock()
    keyboard = MagicMock()

    with patch.object(lb_mod.config, "RICH_MESSAGES", False):
        await lb_mod._send_leaderboard(msg, "harem", [_user()], keyboard)

    msg.reply_rich.assert_not_awaited()
    msg.reply_text.assert_awaited_once()


def _make_query(*, rich: bool):
    query = MagicMock()
    query.data = "top_switch:shards:101"
    query.from_user.id = 101
    query.message = MagicMock()
    query.message.chat = MagicMock()
    query.message.chat.type = "supergroup"
    query.message.chat.id = -100
    query.message.id = 7
    query.message.rich_message = MagicMock() if rich else None
    query.message.edit_text = AsyncMock()
    query.answer = AsyncMock()
    return query


@pytest.mark.asyncio
async def test_leaderboard_callback_edits_rich_when_original_is_rich():
    query = _make_query(rich=True)
    mock_app = MagicMock()
    mock_app.edit_message_text = AsyncMock()

    with (
        patch.object(lb_mod, "app", mock_app),
        patch.object(lb_mod.config, "RICH_MESSAGES", True),
        patch.object(
            lb_mod, "get_top_users", AsyncMock(return_value=[_user(101, "Alice", value=50)])
        ),
    ):
        await lb_mod.leaderboard_callback(MagicMock(), query)

    mock_app.edit_message_text.assert_awaited_once()
    kwargs = mock_app.edit_message_text.await_args.kwargs
    assert isinstance(kwargs["rich_message"], types.InputRichMessage)
    assert "<table>" in kwargs["rich_message"].html
    query.message.edit_text.assert_not_awaited()
    query.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_leaderboard_callback_edits_plain_when_original_is_text():
    query = _make_query(rich=False)
    mock_app = MagicMock()
    mock_app.edit_message_text = AsyncMock()

    with (
        patch.object(lb_mod, "app", mock_app),
        patch.object(lb_mod.config, "RICH_MESSAGES", True),
        patch.object(
            lb_mod, "get_top_users", AsyncMock(return_value=[_user(101, "Alice", value=50)])
        ),
    ):
        await lb_mod.leaderboard_callback(MagicMock(), query)

    mock_app.edit_message_text.assert_not_awaited()
    query.message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_leaderboard_callback_falls_back_to_plain_edit_on_rich_failure():
    query = _make_query(rich=True)
    mock_app = MagicMock()
    mock_app.edit_message_text = AsyncMock(side_effect=RuntimeError("edit rejected"))
    query.message.edit_text = AsyncMock()

    with (
        patch.object(lb_mod, "app", mock_app),
        patch.object(lb_mod.config, "RICH_MESSAGES", True),
        patch.object(
            lb_mod, "get_top_users", AsyncMock(return_value=[_user(101, "Alice", value=50)])
        ),
    ):
        await lb_mod.leaderboard_callback(MagicMock(), query)

    mock_app.edit_message_text.assert_awaited_once()
    query.message.edit_text.assert_awaited_once()
    query.answer.assert_awaited_once()


@pytest.mark.asyncio
async def test_harem_initial_send_streams_draft_then_sends_rich_message():
    message = MagicMock()
    message.chat.id = -100123
    message.reply_text = AsyncMock()
    client = MagicMock()
    client.rnd_id.return_value = 12345
    client.send_rich_message_draft = AsyncMock(side_effect=RuntimeError("draft rejected"))
    client.send_rich_message = AsyncMock(return_value=MagicMock())
    markup = types.InlineKeyboardMarkup([])

    with (
        patch.object(harem_mod, "app", client),
        patch.object(harem_mod.config, "RICH_MESSAGES", True),
    ):
        await harem_mod._send_harem(
            message, "<b>Harem</b>", markup, [{"img_url": "https://img/1.jpg"}]
        )

    client.send_rich_message_draft.assert_awaited_once()
    client.send_rich_message.assert_awaited_once()
    rich = client.send_rich_message.await_args.kwargs["rich_message"]
    assert isinstance(rich, types.InputRichMessage)
    assert rich.media[0].id == "cover"
    message.reply_text.assert_not_awaited()


@pytest.mark.asyncio
async def test_harem_callback_edits_existing_rich_message():
    query = MagicMock()
    query.message.chat.id = -100123
    query.message.id = 7
    query.message.rich_message = MagicMock()
    query.message.edit_message_media = AsyncMock()
    client = MagicMock()
    client.edit_message_text = AsyncMock()
    markup = types.InlineKeyboardMarkup([])

    class Callback:
        pass

    callback = Callback()
    callback.message = query.message

    with (
        patch.object(harem_mod, "app", client),
        patch.object(harem_mod.config, "RICH_MESSAGES", True),
        patch.object(harem_mod.types, "CallbackQuery", Callback),
    ):
        await harem_mod._send_harem(callback, "<b>Harem</b>", markup, [])

    client.edit_message_text.assert_awaited_once()
    query.message.edit_message_media.assert_not_awaited()
    assert isinstance(
        client.edit_message_text.await_args.kwargs["rich_message"], types.InputRichMessage
    )


def test_render_harem_rich_html_uses_structured_table():
    html = harem_mod.render_harem_rich_html(
        first_name="<Alice>",
        rank=4,
        total_ranked=20,
        level=3,
        unique_count=1,
        total_count=2,
        page=0,
        total_pages=2,
        rows_html=harem_mod._render_rich_page(
            [{"id": 1, "name": "<Sora>", "anime": "<Show>"}],
            Counter({"1": 2}),
            0,
            7,
            [],
        ),
        has_media=True,
    )

    assert "<h2>📚 &lt;Alice&gt;'s Collection</h2>" in html
    assert "<table><tr><th>Character</th><th>Anime</th><th>ID</th><th>Copies</th></tr>" in html
    assert "<tr><td>&lt;Sora&gt;</td><td>&lt;Show&gt;</td>" in html
    assert "&lt;Sora&gt;" in html
    assert "<footer>" in html
    assert "tg://photo?id=cover" in html
