import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import HTTPException

from backend.webapp import main as web_main
from backend.webapp import ws
from backend.webapp.routes import progression, social


class _Cursor:
    def __init__(self, documents):
        self.documents = documents

    async def to_list(self, length=None):
        return self.documents[:length]


@pytest.mark.asyncio
async def test_leaderboard_hub_tracks_cache_listener_for_shutdown():
    hub = ws.LeaderboardPubSubHub()
    websocket = MagicMock()
    listener_task = MagicMock()
    listener_task.done.return_value = False

    def start_listener(coro, *, name):
        coro.close()
        assert name == "leaderboard-pubsub-listener"
        return listener_task

    with (
        patch.object(ws, "r", object()),
        patch.object(ws, "run_background_task", side_effect=start_listener) as start_task,
    ):
        await hub.register(websocket)

    start_task.assert_called_once()
    assert hub._task is listener_task


@pytest.mark.asyncio
async def test_leaderboard_listener_closes_pubsub_once_on_cancel():
    pubsub = MagicMock()
    pubsub.subscribe = AsyncMock()
    pubsub.unsubscribe = AsyncMock()
    pubsub.aclose = AsyncMock()

    async def listen():
        raise asyncio.CancelledError
        yield  # pragma: no cover

    pubsub.listen = listen
    hub = ws.LeaderboardPubSubHub()

    with patch.object(ws, "r", SimpleNamespace(pubsub=lambda: pubsub)):
        await hub._listen_loop()

    pubsub.unsubscribe.assert_awaited_once_with("leaderboard_updates")
    pubsub.aclose.assert_awaited_once()


@pytest.mark.asyncio
async def test_readiness_is_unavailable_before_bots_start():
    mongo = MagicMock()
    mongo.ping = AsyncMock()
    with (
        patch.object(web_main, "seal_db", mongo),
        patch.object(web_main.runner, "STARTUP_STATE", "starting"),
        patch.object(
            web_main,
            "get_resource_snapshot",
            return_value=MagicMock(
                rss_mb=1, available_mb=1, task_count=0, fd_count=1, soft_limit_mb=0, hard_limit_mb=0
            ),
        ),
        patch.object(web_main, "pressure_reason", return_value=None),
    ):
        response = await web_main.readiness_check()

    assert response.status_code == 503
    assert response.body
    assert b'"bots":"starting"' in response.body


@pytest.mark.asyncio
async def test_claim_quest_rejects_negative_shard_reward():
    with (
        patch.object(
            progression,
            "get_user_quests",
            new=AsyncMock(return_value={"bad": {"progress": 1, "claimed": False}}),
        ),
        patch.object(
            progression,
            "QUEST_POOL",
            new={"bad": {"target": 1, "reward_xp": 0, "reward_shards": -1}},
        ),
        patch.object(progression, "WEEKLY_POOL", new={}),
        patch.object(progression, "PASS_MISSIONS", new={}),
    ):
        with pytest.raises(HTTPException, match="invalid shard reward"):
            await progression.claim_quest("bad", user_id=1)


@pytest.mark.asyncio
async def test_trade_deletes_offer_in_transaction():
    session = MagicMock()
    session.start_transaction = AsyncMock()
    transaction = MagicMock()
    transaction.__aenter__ = AsyncMock(return_value=None)
    transaction.__aexit__ = AsyncMock(return_value=None)
    session.start_transaction.return_value = transaction
    session_context = MagicMock()
    session_context.__aenter__ = AsyncMock(return_value=session)
    session_context.__aexit__ = AsyncMock(return_value=None)

    mongo_client = MagicMock()
    mongo_client.start_session = MagicMock(return_value=session_context)
    offer = {
        "id": "trade-1",
        "type": "trade_offer",
        "receiver_id": 2,
        "sender_id": 1,
        "sender_char": {"id": "a"},
        "receiver_char": {"id": "b"},
        "status": "processing",
    }
    user_update = MagicMock(modified_count=1)
    delete = AsyncMock(return_value=MagicMock(deleted_count=1))

    with (
        patch.object(social, "client", mongo_client),
        patch.object(social.sessions_collection, "find_one", new=AsyncMock(return_value=offer)),
        patch.object(
            social.sessions_collection, "find_one_and_update", new=AsyncMock(return_value=offer)
        ),
        patch.object(social.sessions_collection, "delete_one", delete),
        patch.object(social.user_collection, "update_one", new=AsyncMock(return_value=user_update)),
        patch.object(social, "sync_user_to_cache", new=AsyncMock()),
        patch.object(social, "invalidate_user_cache", new=AsyncMock()),
    ):
        result = await social.respond_to_trade("trade-1", user_id=2, action="accept")

    assert result == {"status": "accepted"}
    delete.assert_awaited_once_with(
        {"id": "trade-1", "type": "trade_offer", "status": "processing"},
        session=session,
    )
