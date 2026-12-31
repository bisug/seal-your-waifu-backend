from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.core import utils as core_utils
from backend.modules.admin import giveaway
from backend.webapp import auth


class _Cursor:
    def __init__(self, docs):
        self.docs = docs

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for doc in self.docs:
            yield doc


class _Sessions:
    def __init__(self, docs):
        self.docs = docs
        self.updated = []
        self.deleted = []

    def find(self, _query):
        return _Cursor(self.docs)

    async def update_one(self, query, update, upsert=False):
        self.updated.append((query, update))

    async def delete_one(self, query):
        self.deleted.append(query)


@pytest.mark.asyncio
async def test_legacy_session_keys_are_migrated_once():
    token = "plain-token"
    legacy = {"_id": f"auth_token:{token}", "user_id": "42", "token": token}
    hashed = {"_id": auth._token_key("already-migrated"), "user_id": "7"}
    sessions = _Sessions([legacy, hashed])
    cache = SimpleNamespace(delete=AsyncMock())

    with patch.object(auth, "sessions_collection", sessions), patch.object(auth, "r", cache):
        assert await auth.migrate_legacy_session_keys() == 1

    assert sessions.updated[0][0] == {"_id": auth._token_key(token)}
    assert "token" not in sessions.updated[0][1]["$set"]
    assert sessions.deleted == [{"_id": legacy["_id"]}]
    cache.delete.assert_awaited_once_with(legacy["_id"])


def test_html_escape_quotes_attributes():
    assert core_utils.html_escape('a"b') == "a&quot;b"
    assert core_utils.html_escape(None) == ""


def test_safe_numeric_id_caps_length():
    assert core_utils.safe_numeric_id("42") == 42
    assert core_utils.safe_numeric_id("9" * 5000, "fallback") == "fallback"
    assert core_utils.safe_numeric_id("abc", 0) == 0
    assert core_utils.safe_numeric_id("²", 0) == 0


@pytest.mark.asyncio
async def test_drop_rejects_non_positive_quantity():
    message = SimpleNamespace(
        command=["drop", "c1", "0"], reply_text=AsyncMock(), from_user=SimpleNamespace(id=1)
    )
    with patch.object(giveaway.collection, "find_one", AsyncMock()) as find:
        await giveaway.drop_waifu.__wrapped__(None, message)

    find.assert_not_awaited()
    message.reply_text.assert_awaited_once()
