from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pyrogram.errors import PeerIdInvalid

from backend.modules.info import leaderboard as lb_mod


class FakeTgUser:
    def __init__(self, uid, first_name="Resolved", last_name=None, username=None):
        self.id = uid
        self.first_name = first_name
        self.last_name = last_name
        self.username = username


def _user(uid, name="", **extra):
    row = {"id": uid, "first_name": name}
    row.update(extra)
    return row


@pytest.fixture(autouse=True)
def _clear_unknown_peers():
    lb_mod._unknown_peers.clear()
    yield
    lb_mod._unknown_peers.clear()


def _patch_deps():
    mock_app = MagicMock()
    mock_app.get_users = AsyncMock()
    mock_users = MagicMock()
    mock_users.bulk_write = AsyncMock()
    return (
        patch.object(lb_mod, "app", mock_app),
        patch.object(lb_mod, "user_collection", mock_users),
        mock_app,
        mock_users,
    )


@pytest.mark.asyncio
async def test_resolve_skips_api_when_no_names_missing():
    users = [_user(101, "Alice"), _user(102, "Bob")]
    ctxs = _patch_deps()
    mock_app = ctxs[2]

    with ctxs[0], ctxs[1]:
        result = await lb_mod._resolve_missing_names(users)

    assert result == users
    mock_app.get_users.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_batch_success_updates_db_and_returns_names():
    users = [_user(101, "User"), _user(102, "Alice")]
    ctxs = _patch_deps()
    mock_app, mock_users = ctxs[2], ctxs[3]
    mock_app.get_users.return_value = [FakeTgUser(101, first_name="Resolved", username="r101")]

    with ctxs[0], ctxs[1]:
        result = await lb_mod._resolve_missing_names(users)

    mock_app.get_users.assert_awaited_once_with([101])
    (ops,) = mock_users.bulk_write.await_args.args
    assert mock_users.bulk_write.await_args.kwargs == {"ordered": False}
    (op,) = ops
    assert op._filter == {"id": 101}
    assert op._doc == {"$set": {"first_name": "Resolved", "last_name": None, "username": "r101"}}
    assert result[0]["first_name"] == "Resolved"


@pytest.mark.asyncio
async def test_resolve_batch_fails_then_resolves_per_id():
    """One unknown id poisons the batch; resolvable ids must still be fetched
    individually instead of being shadowed."""

    users = [_user(101, "User"), _user(102, "User")]
    ctxs = _patch_deps()
    mock_app, mock_users = ctxs[2], ctxs[3]
    mock_app.get_users = AsyncMock(side_effect=[PeerIdInvalid(), FakeTgUser(101), PeerIdInvalid()])

    with ctxs[0], ctxs[1], patch.object(lb_mod.time, "monotonic", return_value=1000.0):
        result = await lb_mod._resolve_missing_names(users)

    assert mock_app.get_users.await_args_list[0].args == ([101, 102],)
    assert mock_app.get_users.await_args_list[1].args == (101,)
    assert mock_app.get_users.await_args_list[2].args == (102,)
    assert result[0]["first_name"] == "Resolved"
    assert result[1]["first_name"] == "User"
    assert mock_users.bulk_write.await_count == 1
    assert lb_mod._is_unknown_peer(101, 1000.0) is False  # resolved, not cached
    assert lb_mod._is_unknown_peer(102, 1000.0) is True  # failed, negative-cached


@pytest.mark.asyncio
async def test_resolve_skips_negative_cached_peers():
    users = [_user(101, "User"), _user(102, "Alice")]
    ctxs = _patch_deps()
    mock_app = ctxs[2]

    with (
        ctxs[0],
        ctxs[1],
        patch.object(lb_mod.time, "monotonic", return_value=1000.0),
    ):
        lb_mod._mark_unknown_peer(101, 1000.0)
        await lb_mod._resolve_missing_names(users)

    mock_app.get_users.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_peers_retried_after_cache_expiry():
    users = [_user(101, "User")]
    ctxs = _patch_deps()
    mock_app = ctxs[2]
    mock_app.get_users.return_value = [FakeTgUser(101, first_name="Resolved")]

    with (
        ctxs[0],
        ctxs[1],
        patch.object(lb_mod.time, "monotonic", return_value=1000.0),
    ):
        lb_mod._unknown_peers[101] = 500.0  # expired
        result = await lb_mod._resolve_missing_names(users)

    mock_app.get_users.assert_awaited_once_with([101])
    assert result[0]["first_name"] == "Resolved"


@pytest.mark.asyncio
async def test_resolve_tolerates_non_numeric_ids():
    users = [_user("abc-1", "User"), _user(102, "Alice")]
    ctxs = _patch_deps()
    mock_app = ctxs[2]

    with ctxs[0], ctxs[1]:
        await lb_mod._resolve_missing_names(users)

    mock_app.get_users.assert_not_awaited()
