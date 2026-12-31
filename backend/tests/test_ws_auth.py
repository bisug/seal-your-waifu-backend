import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from webapp import ws
from webapp.ws import _extract_token_from_subprotocol


class WebSocketAuthTests(unittest.TestCase):
    def test_extracts_token_from_named_subprotocol_pair(self):
        self.assertEqual(
            _extract_token_from_subprotocol("seal-auth, 2d1f3c9a-9260-4028-9d83-c02ecf2ba87a"),
            "2d1f3c9a-9260-4028-9d83-c02ecf2ba87a",
        )

    def test_extracts_token_from_prefixed_subprotocol(self):
        self.assertEqual(
            _extract_token_from_subprotocol("chat, seal-token.abc123"),
            "abc123",
        )

    def test_returns_none_without_token(self):
        self.assertIsNone(_extract_token_from_subprotocol("chat, updates"))


def test_origin_allowed_matches_configured_app():
    with patch.object(ws.config, "WEB_APP_URL", "https://app.example.com/mini"):
        assert ws._origin_allowed("https://app.example.com/mini") is True
        assert ws._origin_allowed("https://evil.example.com") is False
        assert ws._origin_allowed(None) is False


def test_origin_allowed_when_unconfigured():
    with patch.object(ws.config, "WEB_APP_URL", ""):
        assert ws._origin_allowed(None) is True
        assert ws._origin_allowed("https://any.example.com") is True


@pytest.mark.asyncio
async def test_websocket_without_token_is_closed_before_accept():
    socket = SimpleNamespace(
        headers={
            "origin": "https://app.example.com",
            "sec-websocket-protocol": "seal-auth",
        },
        close=AsyncMock(),
        accept=AsyncMock(),
    )
    with patch.object(ws.config, "WEB_APP_URL", "https://app.example.com"):
        await ws.leaderboard_ws(socket)

    socket.close.assert_awaited_once_with(code=4001)
    socket.accept.assert_not_awaited()


@pytest.mark.asyncio
async def test_websocket_missing_origin_rejected_when_configured():
    socket = SimpleNamespace(
        headers={"sec-websocket-protocol": "seal-auth, tok"},
        close=AsyncMock(),
        accept=AsyncMock(),
    )
    with patch.object(ws.config, "WEB_APP_URL", "https://app.example.com"):
        await ws.leaderboard_ws(socket)

    socket.close.assert_awaited_once_with(code=4003)
    socket.accept.assert_not_awaited()
