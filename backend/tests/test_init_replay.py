from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException

from backend.webapp import auth
from backend.webapp.routes import auth as route_auth


@pytest.mark.asyncio
async def test_init_nonce_is_single_use():
    cache = SimpleNamespace(set=AsyncMock(side_effect=[True, None]))
    init_data = "auth_date=123&hash=abc"
    with patch.object(auth, "r", cache):
        assert await auth.consume_init_nonce(init_data) is True
        assert await auth.consume_init_nonce(init_data) is False

    assert cache.set.await_args_list[0].kwargs["nx"] is True
    assert cache.set.await_args_list[0].args[0] == "init:nonce:123:abc"


@pytest.mark.asyncio
async def test_init_without_nonce_is_rejected():
    with patch.object(auth, "r", None):
        assert await auth.consume_init_nonce("auth_date=1") is False
        assert await auth.consume_init_nonce("hash=abc") is False


def test_init_user_id_from_json():
    init_data = 'auth_date=123&hash=abc&user={"id": 42, "first_name": "A"}'
    assert auth.init_data_user_id(init_data) == 42
    assert auth.init_data_user_id("auth_date=123&hash=abc") is None


@pytest.mark.asyncio
async def test_secure_init_rejects_replayed_login():
    request = route_auth.SecureInitRequest(initData="auth_date=123&hash=abc&user={\"id\": 42}")
    with (
        patch.object(route_auth, "validate_init_data", return_value={"id": 42}),
        patch.object(route_auth, "consume_init_nonce", AsyncMock(return_value=False)),
    ):
        with pytest.raises(HTTPException) as error:
            await route_auth.auth(request, None)

    assert error.value.status_code == 403
    assert "already used" in error.value.detail


@pytest.mark.asyncio
async def test_revoke_session_deletes_token_and_user_keys():
    cache = SimpleNamespace(delete=AsyncMock())
    sessions = SimpleNamespace(delete_many=AsyncMock())
    with (
        patch.object(auth, "r", cache),
        patch.object(auth, "sessions_collection", sessions),
        patch.object(auth, "get_user_id_from_token", AsyncMock(return_value="42")),
    ):
        await auth.revoke_session("token-123")

    keys = cache.delete.await_args.args
    assert auth._token_key("token-123") in keys
    assert "user_session:42" in keys
    sessions.delete_many.assert_awaited_once()
