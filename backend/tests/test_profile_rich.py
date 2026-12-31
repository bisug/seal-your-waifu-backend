from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pyrogram import types

from backend.modules.info import profile as profile_mod

SAMPLE = {
    "user_id": 42,
    "user_name": "Alice",
    "title": "Rookie",
    "rank": 1,
    "total_ranked": 100,
    "percentile": 99.9,
    "role_text": "<b>Role:</b> ⭐ Game Master\n",
    "pass_type": "Premium",
    "level": 7,
    "xp_bar": "▰▰▰▰▱▱▱▱▱▱",
    "xp_current": 400,
    "xp_needed": 1000,
    "total_xp": 5000,
    "user_balance": 12345,
    "unique_count": 3,
    "total_db_chars": 100,
    "progress_percent": 3.0,
    "owned_copies": 5,
    "progress_bar": "▰▱▱▱▱▱▱▱▱▱",
    "fav_name": "Asuna",
    "active_incubations": 1,
    "incubation_slots": 2,
    "achievement_count": 4,
}


def test_render_profile_html_preserves_legacy_output():
    html = profile_mod.render_profile_html(SAMPLE)

    assert html.startswith("<b>Collector Profile</b>\n")
    assert "<b>Alice</b> <code>42</code>" in html
    assert "<b>Rank:</b> <code>#1</code> / <code>100</code> (99.9%)" in html
    assert "<b>Role:</b> ⭐ Game Master" in html
    assert "<b>XP:</b> ▰▰▰▰▱▱▱▱▱▱ <code>400/1,000</code>" in html
    assert "<b>Wallet:</b> <code>12,345</code> Coins" in html


def test_render_profile_rich_html_structured():
    html = profile_mod.render_profile_rich_html(SAMPLE)

    assert html.startswith("<h2>Collector Profile</h2>")
    assert '<img src="tg://photo?id=pfp">' in html
    assert "<p><b>Rank:</b> #1 / 100 (99.9%)</p>" in html
    assert "<p><b>Role:</b> ⭐ Game Master</p>" in html
    assert "<p><b>Wallet:</b> 12,345 Coins</p>" in html
    assert "<footer>" in html


def test_render_profile_rich_html_without_role():
    html = profile_mod.render_profile_rich_html({**SAMPLE, "role_text": ""})

    assert "Game Master" not in html


def _make_message():
    message = MagicMock()
    message.from_user.id = 42
    message.from_user.first_name = "Alice"
    message.chat.type = "private"
    message.reply_text = AsyncMock()
    message.reply_rich = AsyncMock(return_value=MagicMock())
    return message


def _handler_patches(message):
    mock_app = MagicMock()
    mock_app.send_chat_action = AsyncMock()
    reply_media = AsyncMock()
    patches = [
        patch.object(profile_mod, "get_user_data", AsyncMock(return_value={"id": 42})),
        patch.object(profile_mod, "_build_profile_data", AsyncMock(return_value=SAMPLE)),
        patch.object(profile_mod, "app", mock_app),
        patch.object(profile_mod, "reply_media_dynamic", reply_media),
        patch.object(profile_mod.config, "RICH_MESSAGES", True),
        patch.object(profile_mod.config, "PHOTO_URL", ["https://example.com/a.jpg"]),
        patch.object(profile_mod.config, "WEB_APP_URL", ""),
        patch("backend.core.utils._is_duplicate_update", AsyncMock(return_value=False)),
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
    ]
    return patches, reply_media


@pytest.mark.asyncio
async def test_profile_handler_prefers_rich():
    message = _make_message()
    patches, reply_media = _handler_patches(message)

    with ExitStack() as stack:
        for patch_ctx in patches:
            stack.enter_context(patch_ctx)
        await profile_mod.profile_handler(None, message)

    message.reply_rich.assert_awaited_once()
    kwargs = message.reply_rich.await_args.kwargs
    assert isinstance(kwargs["rich_message"], types.InputRichMessage)
    assert kwargs["rich_message"].html.startswith("<h2>Collector Profile</h2>")
    media = kwargs["rich_message"].media
    assert len(media) == 1
    assert isinstance(media[0], types.InputRichMessageMedia)
    assert media[0].id == "pfp"
    reply_media.assert_not_awaited()


@pytest.mark.asyncio
async def test_profile_handler_falls_back_to_media_on_rich_error():
    message = _make_message()
    message.reply_rich = AsyncMock(side_effect=RuntimeError("rich rejected"))
    patches, reply_media = _handler_patches(message)

    with ExitStack() as stack:
        for patch_ctx in patches:
            stack.enter_context(patch_ctx)
        await profile_mod.profile_handler(None, message)

    message.reply_rich.assert_awaited_once()
    reply_media.assert_awaited_once()
    assert reply_media.await_args.kwargs["caption"].startswith("<b>Collector Profile</b>")


@pytest.mark.asyncio
async def test_profile_handler_uses_media_when_rich_disabled():
    message = _make_message()
    patches, reply_media = _handler_patches(message)
    patches[4] = patch.object(profile_mod.config, "RICH_MESSAGES", False)

    with ExitStack() as stack:
        for patch_ctx in patches:
            stack.enter_context(patch_ctx)
        await profile_mod.profile_handler(None, message)

    message.reply_rich.assert_not_awaited()
    reply_media.assert_awaited_once()
