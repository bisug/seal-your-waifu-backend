import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from bots.game import game_bot as _game_bot
from bots.main import app as _app
from services import roles as roles_mod
from services.audit import _sanitize_metadata, audit_record

_shared_loop = asyncio.new_event_loop()
_app._loop = _shared_loop
_game_bot._loop = _shared_loop

from modules.admin import eval as eval_mod
from modules.admin import update_char as uc_mod
from webapp.routes import progression as prog_mod


class FakeQuery:
    def __init__(self, from_user_id: int):
        self.from_user = MagicMock()
        self.from_user.id = from_user_id
        self.answer = AsyncMock()
        self.message = MagicMock()
        self.message.delete = AsyncMock()
        self.message.edit_text = AsyncMock()


@pytest.mark.asyncio
async def test_update_callback_rejects_non_staff():

    query = FakeQuery(666666)
    query.data = "upd_cnf:deadbeef"
    with (
        patch.object(uc_mod, "cache_get", new=AsyncMock(return_value=None)),
        patch.object(uc_mod, "_pending_updates", new={}),
    ):
        await uc_mod.update_callback_handler(None, query)
    query.answer.assert_awaited_once()
    assert query.message.edit_text.await_count == 0


@pytest.mark.asyncio
async def test_update_callback_allows_staff():

    query = FakeQuery(roles_mod.config.OWNER_ID)
    query.data = "upd_cnf:deadbeef"
    proposal = {"char_id": "1234", "updates": {"name": "New"}, "old": {"name": "Old"}}
    app_mock = MagicMock()
    status_msg = MagicMock()
    status_msg.edit_text = AsyncMock()
    app_mock.send_message_safe = AsyncMock(return_value=status_msg)
    coll = MagicMock()
    coll.update_one = AsyncMock(return_value=MagicMock(matched_count=1, modified_count=1))
    with (
        patch.object(uc_mod, "cache_get", new=AsyncMock(return_value=json.dumps(proposal))),
        patch.object(uc_mod, "app", new=app_mock),
        patch.object(uc_mod, "collection", new=coll),
        patch.object(uc_mod, "cache_delete", new=AsyncMock()),
        patch.object(
            uc_mod,
            "get_character_by_id",
            new=AsyncMock(return_value={"message_id": None, "name": "New"}),
        ),
        patch("services.audit.audit_record", new=AsyncMock()) as mock_audit,
    ):
        await uc_mod.update_callback_handler(None, query)
    coll.update_one.assert_awaited_once_with({"id": "1234"}, {"$set": {"name": "New"}})
    assert status_msg.edit_text.await_count >= 1
    mock_audit.assert_awaited_once()


@pytest.mark.asyncio
async def test_eval_rejects_non_log_group_chat():

    message = MagicMock()
    message.chat.id = 12345
    message.from_user.id = roles_mod.config.OWNER_ID
    message.text = "/eval print(1)"
    message.reply_text = AsyncMock()
    with (
        patch.object(roles_mod.config, "LOG_GROUP_ID", -100999, create=True),
        patch("core.utils._is_duplicate_update", new=AsyncMock(return_value=False)),
        patch("services.audit.audit_record", new=AsyncMock()) as mock_audit,
    ):
        await eval_mod.evaluate_or_execute(None, message)
    message.reply_text.assert_awaited_once()
    assert "restricted" in message.reply_text.await_args.args[0]
    mock_audit.assert_not_awaited()


@pytest.mark.asyncio
async def test_claim_quest_missing_reward_xp_does_not_500():

    user_quests = {"broken_quest": {"progress": 5, "claimed": False}}
    fake_info = {"name": "Broken", "target": 5}

    with (
        patch.object(prog_mod, "get_user_quests", new=AsyncMock(return_value=user_quests)),
        patch.object(prog_mod, "QUEST_POOL", new={"broken_quest": fake_info}),
        patch.object(prog_mod, "WEEKLY_POOL", new={}),
        patch.object(prog_mod, "PASS_MISSIONS", new={}),
        patch.object(
            prog_mod.user_collection,
            "update_one",
            new=AsyncMock(return_value=MagicMock(modified_count=1)),
        ),
        patch.object(prog_mod, "add_xp", new=AsyncMock()) as mock_xp,
        patch.object(prog_mod, "sync_user_to_cache", new=AsyncMock()),
        patch.object(prog_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        res = await prog_mod.claim_quest("broken_quest", user_id=1234)

    assert res["success"] is True
    assert res["reward_xp"] == 0
    mock_xp.assert_awaited_once_with(1234, 0, "quest_broken_quest")


class FakeSessions:
    def __init__(self, token: str):
        self.doc = {
            "_id": f"auth_token:{token}",
            "user_id": "424242",
            "expires_at": time.time() + 30,
            "expires_at_dt": datetime.now(UTC) + timedelta(seconds=30),
        }
        self.writes = []

    async def find_one(self, query):
        return self.doc

    async def update_one(self, filt, update, upsert=False):
        self.writes.append((filt, update))


@pytest.mark.asyncio
async def test_get_user_id_from_token_keeps_absolute_expiry():

    from webapp import auth

    token = "legacy-token-abc"
    fake_cache = type("R", (), {})()
    fake_cache.get = AsyncMock(return_value=None)
    fake_coll = FakeSessions(token)

    orig_r, orig_coll = auth.r, auth.sessions_collection
    auth.r, auth.sessions_collection = fake_cache, fake_coll
    try:
        user_id = await auth.get_user_id_from_token(token)
        assert user_id == "424242"
        assert fake_coll.writes == [], "sessions must not renew their expiry on every request"
    finally:
        auth.r, auth.sessions_collection = orig_r, orig_coll


@pytest.mark.asyncio
async def test_audit_record_persists_and_sanitizes_metadata():

    with patch("database.audit_collection", new=MagicMock()) as coll:
        coll.insert_one = AsyncMock()
        ok = await audit_record(
            actor_id=123,
            action="character.set",
            target_type="character",
            target_id="3",
            summary="Set character field name = Ultra Rare",
            metadata={"field": "name", "value": "Ultra Rare", "weird": object()},
            surface="webapp",
        )
    assert ok is True
    doc = coll.insert_one.await_args.args[0]
    assert doc["actor_id"] == 123
    assert doc["action"] == "character.set"
    assert doc["surface"] == "webapp"
    assert doc["metadata"]["weird"].startswith("<object")


@pytest.mark.asyncio
async def test_audit_record_raises_without_db():

    with patch("database.audit_collection", new=MagicMock()) as coll:
        coll.insert_one = AsyncMock(side_effect=RuntimeError("db down"))
        with pytest.raises(RuntimeError, match="Audit log write failed"):
            await audit_record(actor_id=1, action="x", summary="y")


def test_sanitize_metadata_strs_non_json():
    clean = _sanitize_metadata({"a": 1, "b": None, "c": {"nested": 2}})
    assert clean == {"a": 1, "b": None, "c": "{'nested': 2}"}


def test_is_sudo_or_owner_role_matrix():
    assert roles_mod.is_sudo_or_owner(roles_mod.config.OWNER_ID) is True
    assert roles_mod.is_sudo_or_owner(None) is False
    assert roles_mod.is_sudo_or_owner(999999999) is False


@pytest.mark.asyncio
async def test_get_current_user_fails_closed_when_gban_check_errors():
    from fastapi import HTTPException
    from fastapi.security import HTTPAuthorizationCredentials

    from webapp import auth

    creds = HTTPAuthorizationCredentials(scheme="Bearer", credentials="tok")
    with (
        patch.object(auth, "get_user_id_from_token", new=AsyncMock(return_value="123")),
        patch(
            "services.global_bans.get_user_gban",
            new=AsyncMock(side_effect=RuntimeError("db down")),
        ),
    ):
        with pytest.raises(HTTPException) as exc:
            await auth.get_current_user(creds)

    assert exc.value.status_code == 503
    assert exc.value.detail == "Authorization check unavailable"
