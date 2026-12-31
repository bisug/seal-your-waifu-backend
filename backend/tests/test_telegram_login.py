from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from backend.webapp import telegram_oidc as oidc
from backend.webapp.routes import auth as route_auth

# Signed with a throwaway RSA key; exp is year 2100.
JWK = {
    "kty": "RSA",
    "kid": "test-key",
    "n": "v7zR8assOI2mzcVGPP6KhQjOMGGdr-zOpxefmJIiRzrVj6fCYdEZkyJEUAZFHUHvfepDLJmX2z7ZYJCZ8k_HHBGJTvuD7pTb3WgTC_Zum4FA4z645py4GvvMX1dsCe6Jz_4KH6NYUXwVRuQaF3jg057XNTz4okVwkU67Rhlee2Tz00x2RvWLfPSqUVnl3KwmTX6D7lwTVkclhJES2QdpsaiViyWvBMuyU0Hw3UJslRZHDRwWzTFIKlpQNi7yM_uRNUxqRyjlEYJipvmQ1yeaQD06YV32iobl8LTxZjjICeqtXKIm0ihf2vc1_NN1td_DQmeI3fGkRQbTKE-8nrxAeQ",
    "e": "AQAB",
}
ID_TOKEN = (
    "eyJhbGciOiJSUzI1NiIsImtpZCI6InRlc3Qta2V5IiwidHlwIjoiSldUIn0."
    "eyJpc3MiOiJodHRwczovL29hdXRoLnRlbGVncmFtLm9yZyIsImF1ZCI6IjEyMzQ1Njc4OSIsImV4cCI6NDEwMjQ0NDgwMCwiaWF0IjoxNzAwMDAwMDAwLCJpZCI6OTg3NjU0MzIxLCJuYW1lIjoiVGVzdCBVc2VyIiwiZ2l2ZW5fbmFtZSI6IlRlc3QiLCJwcmVmZXJyZWRfdXNlcm5hbWUiOiJ0ZXN0dXNlciJ9."
    "Bst8DDOuMM2Yj1t20LoHbxroiPWuZGQilJEdjidDWl4W4ceMoq95cOWFoSrYlcVGThbNQDr4aY60YELvKDMT1LeRtSsckxhI8OiBgvzuEI6elYP2ytTYLdOi1ajqo4vdU8NMF4HMKURQbmB3ENw2goNAJvDEqVyzFEXsAP8QENcs8n3OJRXluo7JzfvY6qPkiFu0eR0vgJLUbYpt070KFqatWR0yKXiB5iB9DKI8vGeYnemgKTOJz-WNMnjXJamQsVoXkMWYyAIszYo0nGomCA2pChBpNCnpl2Kd9QPa-axdjngLXNZp7enQV-WP2_uQMSduDTmzwfTu-B4pR3Hkfw"
)
CLIENT_ID = "123456789"


def test_state_is_single_use():
    state, verifier = oidc.create_state()
    assert oidc.take_state(state) == verifier
    assert oidc.take_state(state) is None


def test_expired_state_is_rejected():
    state, _ = oidc.create_state(ttl=-1)
    assert oidc.take_state(state) is None


def test_authorization_url_carries_pkce():
    url = oidc.authorization_url("123", "https://example.test", "state1", "verifier1")
    assert "code_challenge_method=S256" in url
    assert "scope=openid+profile" in url
    assert "state=state1" in url
    assert "redirect_uri=https%3A%2F%2Fexample.test" in url


@pytest.mark.asyncio
async def test_validate_id_token_accepts_signed_token():
    with patch.object(oidc, "_get_jwks", AsyncMock(return_value=[JWK])):
        claims = await oidc.validate_id_token(ID_TOKEN, CLIENT_ID)
    assert claims is not None
    assert claims["id"] == 987654321


@pytest.mark.asyncio
async def test_validate_id_token_rejects_wrong_audience():
    with patch.object(oidc, "_get_jwks", AsyncMock(return_value=[JWK])):
        assert await oidc.validate_id_token(ID_TOKEN, "999") is None


@pytest.mark.asyncio
async def test_validate_id_token_rejects_tampered_token():
    token = ID_TOKEN[:-4] + ("AAAA" if ID_TOKEN[-4:] != "AAAA" else "BBBB")
    with patch.object(oidc, "_get_jwks", AsyncMock(return_value=[JWK])):
        assert await oidc.validate_id_token(token, CLIENT_ID) is None


@pytest.mark.asyncio
async def test_start_requires_configuration():
    settings = SimpleNamespace(
        TELEGRAM_LOGIN_CLIENT_ID="",
        TELEGRAM_LOGIN_REDIRECT_URI="",
        WEB_APP_URL="",
    )
    with patch.object(route_auth, "config", settings):
        with pytest.raises(HTTPException) as error:
            await route_auth.telegram_login_start(None)
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_start_builds_authorization_url():
    settings = SimpleNamespace(
        TELEGRAM_LOGIN_CLIENT_ID="123",
        TELEGRAM_LOGIN_REDIRECT_URI="",
        WEB_APP_URL="https://example.test/",
    )
    with patch.object(route_auth, "config", settings):
        result = await route_auth.telegram_login_start(None)
    assert "client_id=123" in result["url"]
    assert "redirect_uri=https%3A%2F%2Fexample.test" in result["url"]


@pytest.mark.asyncio
async def test_callback_rejects_unknown_state():
    payload = route_auth.TelegramOIDCCallbackRequest(code="code", state="state")
    with patch.object(route_auth.oidc, "take_state", return_value=None):
        with pytest.raises(HTTPException) as error:
            await route_auth.telegram_login_callback(payload, None)
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_callback_rejects_invalid_id_token():
    payload = route_auth.TelegramOIDCCallbackRequest(code="code", state="state")
    with (
        patch.object(route_auth.oidc, "take_state", return_value="verifier"),
        patch.object(route_auth.oidc, "exchange_code", AsyncMock(return_value={"id_token": "bad"})),
        patch.object(route_auth.oidc, "validate_id_token", AsyncMock(return_value=None)),
    ):
        with pytest.raises(HTTPException) as error:
            await route_auth.telegram_login_callback(payload, None)
    assert error.value.status_code == 403
    assert "could not be verified" in error.value.detail


@pytest.mark.asyncio
async def test_callback_creates_session_and_profile():
    payload = route_auth.TelegramOIDCCallbackRequest(code="code", state="state")
    users = SimpleNamespace(update_one=AsyncMock())
    claims = {
        "id": 42,
        "given_name": "Aria",
        "preferred_username": "aria",
        "picture": "https://example.test/avatar.png",
    }
    with (
        patch.object(route_auth.oidc, "take_state", return_value="verifier"),
        patch.object(route_auth.oidc, "exchange_code", AsyncMock(return_value={"id_token": "t"})),
        patch.object(route_auth.oidc, "validate_id_token", AsyncMock(return_value=claims)),
        patch.object(route_auth, "create_session", AsyncMock(return_value=("session-token", "42"))),
        patch.object(route_auth, "user_collection", users),
    ):
        result = await route_auth.telegram_login_callback(payload, None)

    assert result == {"token": "session-token"}
    users.update_one.assert_awaited_once()
    update = users.update_one.await_args.args[1]
    assert update["$set"]["avatar"] == "https://example.test/avatar.png"
    assert update["$set"]["username"] == "aria"
