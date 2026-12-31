from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core import cache
from backend.core.utils import reply_media_dynamic, send_media_dynamic
from backend.database import connection


@pytest.mark.asyncio
async def test_reply_media_dynamic_fallback_on_error():

    mock_msg = MagicMock()
    mock_msg.reply_photo = AsyncMock(side_effect=Exception("Telegram photo upload failed"))
    mock_msg.reply_text = AsyncMock(return_value="text_sent")

    result = await reply_media_dynamic(
        mock_msg,
        "https://broken.cdn/photo.jpg",
        caption="<b>Test Caption</b>",
        has_spoiler=True,
    )
    assert result == "text_sent"
    mock_msg.reply_photo.assert_awaited_once()
    mock_msg.reply_text.assert_awaited_once_with(text="<b>Test Caption</b>")


@pytest.mark.asyncio
async def test_send_media_dynamic_fallback_on_error():

    mock_client = MagicMock()
    mock_client.send_photo = AsyncMock(side_effect=Exception("Curl failed"))
    mock_client.send_message = AsyncMock(return_value="msg_sent")

    result = await send_media_dynamic(
        mock_client,
        12345,
        "https://broken.cdn/photo.jpg",
        caption="<b>Message Caption</b>",
    )
    assert result == "msg_sent"
    mock_client.send_photo.assert_awaited_once()
    mock_client.send_message.assert_awaited_once_with(12345, text="<b>Message Caption</b>")


@pytest.mark.asyncio
async def test_pokemon_set_active_invalidates_cache():

    import backend.services.pokemon as poke_mod

    with (
        patch.object(
            poke_mod,
            "ensure_user_pokemon_state",
            new=AsyncMock(return_value={"pokemon": [{"dex": 25}], "current_pokemon": None}),
        ),
        patch.object(
            poke_mod.user_collection,
            "update_one",
            new=AsyncMock(return_value=MagicMock(modified_count=1)),
        ),
        patch.object(poke_mod, "invalidate_user_cache", new=AsyncMock()) as mock_inval,
    ):
        success = await poke_mod.set_active_pokemon(123, 25)
        assert success is True
        mock_inval.assert_awaited_once_with(123)


@pytest.mark.asyncio
async def test_pokemon_grant_invalidates_cache():

    import backend.services.pokemon as poke_mod

    with (
        patch.object(
            poke_mod,
            "get_catalog_pokemon",
            new=AsyncMock(return_value={"dex": 1, "name": "Bulbasaur"}),
        ),
        patch.object(
            poke_mod.user_collection,
            "update_one",
            new=AsyncMock(return_value=MagicMock(modified_count=1)),
        ),
        patch.object(poke_mod, "invalidate_user_cache", new=AsyncMock()) as mock_inval,
    ):
        success = await poke_mod.grant_pokemon(456, 1)
        assert success is True
        mock_inval.assert_awaited_once_with(456)


def test_harem_group_and_sort_mixed_ids_and_favorites():

    from backend.modules.collection.harem import _group_and_sort

    chars = [
        {"id": 101, "name": "Rem", "anime": "Re:Zero"},
        {"id": "101", "name": "Rem", "anime": "Re:Zero"},
        {"id": 202, "name": "Asuna", "anime": "SAO"},
        {"id": "303", "name": "Megumin", "anime": "Konosuba"},
    ]
    favorites = ["202"]

    char_counts, unique_chars = _group_and_sort(chars, favorites)

    assert char_counts["101"] == 2
    assert char_counts["202"] == 1
    assert char_counts["303"] == 1
    assert len(unique_chars) == 3

    assert str(unique_chars[0]["id"]) == "202"


@pytest.mark.asyncio
async def test_ensure_user_pokemon_state_projection():

    import backend.services.pokemon as poke_mod

    mock_find_one = AsyncMock(return_value={"id": 999, "pokemon": [], "current_pokemon": None})
    with patch.object(poke_mod.user_collection, "find_one", new=mock_find_one):
        result = await poke_mod.ensure_user_pokemon_state(999)
        assert result["id"] == 999
        mock_find_one.assert_awaited_once_with(
            {"id": 999},
            {"pokemon": 1, "current_pokemon": 1, "id": 1, "first_name": 1, "username": 1},
        )


@pytest.mark.asyncio
async def test_invalidate_user_cache_normalizes_uid():

    import backend.core.cache as cache_mod

    with (
        patch.object(cache_mod, "_cache", MagicMock()),
        patch.object(cache_mod, "cache_delete", new=AsyncMock()) as mock_cache_delete,
    ):
        await cache_mod.invalidate_user_cache(12345)
        mock_cache_delete.assert_awaited_once_with("user:12345", "balance:12345")

    with (
        patch.object(cache_mod, "_cache", MagicMock()),
        patch.object(cache_mod, "cache_delete", new=AsyncMock()) as mock_cache_delete,
    ):
        await cache_mod.invalidate_user_cache("67890")
        mock_cache_delete.assert_awaited_once_with("user:67890", "balance:67890")


@pytest.mark.asyncio
async def test_sync_user_to_cache_uses_user_id_query():

    import backend.services.leaderboard as lb_mod

    mock_find = AsyncMock(
        return_value={
            "id": 100,
            "xp": 50,
            "char_count": 5,
            "balance": 1000,
            "guess_count": 2,
        }
    )
    mock_pipe = MagicMock()
    mock_pipe.zadd = MagicMock()
    mock_pipe.delete = MagicMock()
    mock_pipe.execute = AsyncMock()

    mock_cache = MagicMock()
    mock_cache.pipeline.return_value = mock_pipe

    with (
        patch.object(lb_mod, "_cache", mock_cache),
        patch("backend.database.user_collection.find_one", new=mock_find),
        patch.object(lb_mod, "publish_leaderboard_update", new=AsyncMock()),
    ):
        await lb_mod.sync_user_to_cache(100)

        mock_find.assert_awaited_once_with(
            {"id": 100},
            {"xp": 1, "char_count": 1, "balance": 1, "guess_count": 1},
        )
        mock_pipe.delete.assert_called_once_with("user:100", "balance:100")
        mock_pipe.execute.assert_awaited_once()


@pytest.mark.asyncio
async def test_roles_grant_upload_reward_invalidates_cache_and_syncs():

    import backend.services.roles as roles_mod

    with (
        patch.object(roles_mod, "get_user_role", return_value="uploader"),
        patch(
            "backend.database.user_collection.update_one",
            new=AsyncMock(return_value=MagicMock(matched_count=1)),
        ),
        patch("backend.core.cache.invalidate_user_cache", new=AsyncMock()) as mock_inval,
        patch("backend.services.leaderboard.sync_user_to_cache", new=AsyncMock()) as mock_sync,
    ):
        res = await roles_mod.grant_upload_reward(55555)
        assert res is not None
        assert res["balance"] == 500
        mock_inval.assert_awaited_once_with(55555)
        mock_sync.assert_awaited_once_with(55555)


@pytest.mark.asyncio
async def test_sell_character_from_user_invalidates_cache():

    import backend.modules.economy.sell as sell_mod

    user_data = {
        "id": 777,
        "characters": [{"id": 99, "name": "Aqua"}],
        "locked": [],
        "version": 1,
        "balance": 0,
        "char_count": 1,
    }

    with (
        patch.object(sell_mod.user_collection, "find_one", new=AsyncMock(return_value=user_data)),
        patch.object(
            sell_mod.user_collection,
            "update_one",
            new=AsyncMock(return_value=MagicMock(modified_count=1)),
        ),
        patch.object(sell_mod, "sync_user_to_cache", new=AsyncMock()) as mock_sync,
        patch.object(sell_mod, "invalidate_user_cache", new=AsyncMock()) as mock_inval,
    ):
        sale = await sell_mod.sell_character_from_user(777, "99")
        assert sale is not None
        mock_sync.assert_awaited_once_with(777)
        mock_inval.assert_awaited_once_with(777)


@pytest.mark.asyncio
async def test_activate_pass_tier_invalidates_cache():

    import backend.services.pass_payments as pp_mod

    user_doc = {"id": 888, "pass_type": "free"}
    order = {"order_id": "po_test123", "tier": "premium"}

    with (
        patch("backend.database.user_collection.find_one", new=AsyncMock(return_value=user_doc)),
        patch(
            "backend.database.user_collection.update_one",
            new=AsyncMock(return_value=MagicMock(modified_count=1)),
        ),
        patch.object(pp_mod, "sync_user_to_cache", new=AsyncMock()) as mock_sync,
        patch.object(pp_mod, "invalidate_user_cache", new=AsyncMock()) as mock_inval,
    ):
        activated = await pp_mod._activate_pass_tier(888, order, 24, "XTR", "charge_1")
        assert activated is True
        mock_sync.assert_awaited_once_with(888)
        mock_inval.assert_awaited_once_with(888)


@pytest.mark.asyncio
async def test_webapp_claim_quest_invalidates_cache():

    import backend.webapp.routes.progression as prog_mod

    user_quests = {"catch_master": {"progress": 2, "claimed": False}}

    with (
        patch.object(prog_mod, "get_user_quests", new=AsyncMock(return_value=user_quests)),
        patch.object(
            prog_mod.user_collection,
            "update_one",
            new=AsyncMock(return_value=MagicMock(modified_count=1)),
        ),
        patch.object(prog_mod, "add_xp", new=AsyncMock()),
        patch.object(prog_mod, "sync_user_to_cache", new=AsyncMock()) as mock_sync,
        patch.object(prog_mod, "invalidate_user_cache", new=AsyncMock()) as mock_inval,
    ):
        res = await prog_mod.claim_quest("catch_master", user_id=1234)
        assert res["success"] is True
        mock_sync.assert_awaited_once_with(1234)
        mock_inval.assert_awaited_once_with(1234)


@pytest.mark.asyncio
async def test_handle_errors_does_not_deny_plain_text():
    from backend.core import utils as utils_mod

    class FakeMessage:
        def __init__(self):
            self.text = "just chatting, not a command"
            self.from_user = MagicMock()
            self.from_user.id = 999
            self.from_user.first_name = "Newbie"

    @utils_mod.handle_errors
    async def handler(_, message):
        return "ran"

    msg = FakeMessage()
    with (
        patch.object(utils_mod.types, "Message", FakeMessage),
        patch("backend.services.user.get_cached_user", AsyncMock(return_value=None)),
        patch("backend.database.user_collection.find_one", AsyncMock()) as find_one,
        patch.object(utils_mod, "_deny_unregistered", AsyncMock()) as deny,
    ):
        result = await handler(MagicMock(), msg)
        assert result == "ran"
        find_one.assert_not_awaited()
        deny.assert_not_awaited()


@pytest.mark.asyncio
async def test_handle_errors_denies_unregistered_commands():
    from backend.core import utils as utils_mod

    class FakeMessage:
        def __init__(self):
            self.text = "/balance"
            self.from_user = MagicMock()
            self.from_user.id = 999
            self.from_user.first_name = "Newbie"

    @utils_mod.handle_errors
    async def handler(_, message):
        return "ran"

    msg = FakeMessage()
    with (
        patch.object(utils_mod.types, "Message", FakeMessage),
        patch("backend.services.user.get_cached_user", AsyncMock(return_value=None)),
        patch("backend.database.user_collection.find_one", AsyncMock(return_value=None)),
        patch.object(utils_mod, "_deny_unregistered", AsyncMock()) as deny,
    ):
        result = await handler(MagicMock(), msg)
        assert result is None
        deny.assert_awaited_once()


@pytest.mark.asyncio
async def test_bonus_param_duplicate_key_treated_as_already_claimed():
    from pymongo.errors import DuplicateKeyError

    from backend.modules.info import start as start_mod

    class FakeMessage:
        def __init__(self):
            self.from_user = MagicMock()
            self.from_user.id = 7804972365
            self.reply_text = AsyncMock()

    msg = FakeMessage()
    with (
        patch.object(start_mod.random, "random", MagicMock(return_value=0.9)),
        patch.object(start_mod.random, "randint", MagicMock(return_value=600)),
        patch("backend.modules.info.start.invalidate_user_cache", AsyncMock()),
        patch(
            "backend.database.user_collection.update_one",
            AsyncMock(
                side_effect=DuplicateKeyError(
                    "E11000 dup key",
                    11000,
                    {"keyPattern": {"id": 1}, "keyValue": {"id": 7804972365}},
                )
            ),
        ),
    ):
        result = await start_mod._handle_bonus_param(msg)
        assert result is True
        assert msg.reply_text.await_count == 1
        assert "already claimed" in msg.reply_text.await_args.args[0]


@pytest.mark.asyncio
async def test_free_spin_duplicate_key_treated_as_already_used():
    from pymongo.errors import DuplicateKeyError

    from backend.modules.info import start as start_mod

    query = MagicMock(spec=start_mod.types.CallbackQuery)
    query.from_user = MagicMock()
    query.from_user.id = 7804972365
    query.from_user.first_name = "Collector"
    query.data = "free_spin"
    query.answer = AsyncMock()
    waifu = {
        "_id": "x",
        "id": "w1",
        "name": "Nia",
        "anime": "Xenoblade",
        "img_url": "https://img/1.png",
    }
    with (
        patch("backend.database.user_collection.find_one", AsyncMock(return_value=None)),
        patch.object(start_mod, "sample_claim_character", AsyncMock(return_value=waifu)),
        patch(
            "backend.database.user_collection.update_one",
            AsyncMock(
                side_effect=DuplicateKeyError(
                    "E11000 dup key",
                    11000,
                    {"keyPattern": {"id": 1}, "keyValue": {"id": 7804972365}},
                )
            ),
        ),
    ):
        await start_mod.free_spin_handler(MagicMock(), query)
        assert query.answer.await_count == 1
        assert "already used your free spin" in query.answer.await_args.args[0]


@pytest.mark.asyncio
async def test_pay_rejects_bot_recipient():

    from backend.modules.economy import balance as bal

    msg = MagicMock()
    msg.command = ["pay", "100"]
    msg.from_user = MagicMock(id=111)
    msg.reply_to_message.from_user = MagicMock(id=222, is_bot=True)
    msg.reply_text = AsyncMock()
    mock_create = AsyncMock()

    with (
        patch.object(bal, "get_user_balance", new=AsyncMock(return_value=500)),
        patch.object(bal, "create_session", new=mock_create),
    ):
        await bal.pay_cmd.__wrapped__(None, msg)

    msg.reply_text.assert_awaited_once()
    assert "bot" in msg.reply_text.await_args.args[0].lower()
    mock_create.assert_not_awaited()


@pytest.mark.asyncio
async def test_add_char_to_user_rejects_non_dict_payload():

    import backend.services.user as user_mod

    with (
        patch("backend.database.user_collection.find_one_and_update", new=AsyncMock()) as mock_fau,
        patch.object(user_mod, "update_user_rank", new=AsyncMock()),
        patch.object(user_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        await user_mod.add_char_to_user(123, "12345")
        mock_fau.assert_not_called()


@pytest.mark.asyncio
async def test_add_char_to_user_rejects_dict_missing_id():

    import backend.services.user as user_mod

    with (
        patch("backend.database.user_collection.find_one_and_update", new=AsyncMock()) as mock_fau,
        patch.object(user_mod, "update_user_rank", new=AsyncMock()),
        patch.object(user_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        await user_mod.add_char_to_user(123, {"name": "NoID"})
        mock_fau.assert_not_called()


@pytest.mark.asyncio
async def test_achievements_single_award_under_concurrency():

    import backend.modules.progression.achievements as ach_mod

    user_doc = {"id": 555, "achievements": [], "balance": 0, "xp": 0, "guess_count": 20}
    original = ach_mod.ACHIEVEMENTS
    ach_mod.ACHIEVEMENTS = {
        "test_guess": {
            "name": "Sharp Eye Test",
            "description": "Guess 10",
            "condition": lambda u: u.get("guess_count", 0) >= 10,
            "reward_xp": 200,
            "reward_shards": 2000,
            "title": "Observer",
            "symbol": "🔍",
        }
    }
    try:
        with (
            patch(
                "backend.database.user_collection.find_one",
                new=AsyncMock(return_value=user_doc),
            ),
            patch(
                "backend.database.user_collection.update_one",
                new=AsyncMock(
                    side_effect=[
                        MagicMock(modified_count=1),  # first claim
                        MagicMock(modified_count=1),  # balance $inc
                        MagicMock(modified_count=0),  # concurrent claim loses
                    ]
                ),
            ),
            patch.object(ach_mod, "add_xp", new=AsyncMock()) as mock_xp,
        ):
            # First invocation claims & rewards the achievement.
            first = await ach_mod.check_achievements(555)
            # The exposed user doc still shows an empty achievements array, so a
            # concurrent caller recomputes the same candidate. The atomic guard
            # must yield no duplicate reward.
            second = await ach_mod.check_achievements(555)
            assert first == ["test_guess"]
            assert second == []
            assert mock_xp.await_count == 1
    finally:
        ach_mod.ACHIEVEMENTS = original


@pytest.mark.asyncio
async def test_egg_sell_filter_uses_elemmatch_not_positional_in_query():

    import backend.modules.economy.hunt as hunt_mod

    mock_update = AsyncMock(return_value=MagicMock(modified_count=1))
    with (
        patch(
            "backend.database.user_collection.find_one",
            AsyncMock(
                return_value={"id": 7, "eggs": [{"id": "e1", "tier": "common", "status": "fresh"}]}
            ),
        ),
        patch("backend.database.user_collection.update_one", new=mock_update),
        patch.object(hunt_mod, "sync_user_to_cache", new=AsyncMock()),
        patch.object(hunt_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        ok, msg, price = await hunt_mod.process_egg_sell(7, "e1")
        assert ok is True
        assert price > 0
    filter_used = mock_update.await_args.args[0]
    assert "eggs.$.status" not in filter_used
    assert filter_used["eggs"] == {"$elemMatch": {"id": "e1", "status": "fresh"}}


@pytest.mark.asyncio
async def test_egg_purify_filter_uses_elemmatch_not_positional_in_query():

    import backend.modules.economy.hunt as hunt_mod

    mock_update = AsyncMock(return_value=MagicMock(modified_count=1))
    with (
        patch(
            "backend.database.user_collection.find_one",
            AsyncMock(
                return_value={
                    "id": 8,
                    "balance": 10000,
                    "eggs": [{"id": "e2", "tier": "gold", "status": "fresh", "is_corrupted": True}],
                }
            ),
        ),
        patch("backend.database.user_collection.update_one", new=mock_update),
        patch.object(hunt_mod, "sync_user_to_cache", new=AsyncMock()),
        patch.object(hunt_mod, "invalidate_user_cache", new=AsyncMock()),
    ):
        ok, msg = await hunt_mod.process_egg_purify(8, "e2")
        assert ok is True
    filter_used = mock_update.await_args.args[0]
    assert "eggs.$.is_corrupted" not in filter_used
    assert filter_used["eggs"] == {"$elemMatch": {"id": "e2", "is_corrupted": True}}


@pytest.mark.asyncio
async def test_duplicate_update_ignores_callback_queries():
    """Sequential button presses on the SAME inline message must not be
    swallowed by message re-delivery dedup (dedup key = source message id)."""

    from backend.core import utils as utils_mod

    class FakeCache:
        async def set(self, *args, **kwargs):
            return None  # simulate the dedup key already being present

    fake_query = MagicMock()
    fake_query.message.chat.id = 42
    fake_query.message.id = 7

    orig_cache = utils_mod._cache
    utils_mod._cache = FakeCache()
    try:
        result = await utils_mod._is_duplicate_update(fake_query)
        assert result is False
    finally:
        utils_mod._cache = orig_cache


@pytest.mark.asyncio
async def test_duplicate_update_ignores_ephemeral_messages():
    """Ephemeral messages (kurigram 2.2.26 / Bot API 10.2) always carry id=0,
    so the regular dedup key would collapse distinct ephemeral messages in
    the same chat; they must bypass dedup entirely."""

    from pyrogram import enums
    from pyrogram.types import Chat, Message

    from backend.core import utils as utils_mod

    class FakeCache:
        async def set(self, *args, **kwargs):
            return None  # simulate the dedup key already being present

    ephemeral = Message(
        id=0,
        chat=Chat(id=42, type=enums.ChatType.PRIVATE),
        text="/ping",
        ephemeral_message_id=5,
    )

    orig_cache = utils_mod._cache
    utils_mod._cache = FakeCache()
    try:
        assert await utils_mod._is_duplicate_update(ephemeral) is False
    finally:
        utils_mod._cache = orig_cache


@pytest.mark.asyncio
async def test_duplicate_update_dedupes_regular_messages():
    from pyrogram import enums
    from pyrogram.types import Chat, Message

    from backend.core import utils as utils_mod

    class FakeCache:
        async def set(self, *args, **kwargs):
            return None  # simulate the dedup key already being present

    regular = Message(
        id=7,
        chat=Chat(id=42, type=enums.ChatType.PRIVATE),
        text="/ping",
    )

    orig_cache = utils_mod._cache
    utils_mod._cache = FakeCache()
    try:
        assert await utils_mod._is_duplicate_update(regular) is True
    finally:
        utils_mod._cache = orig_cache


def test_mongo_database_pool_options():
    with patch("backend.database.connection.AsyncMongoClient") as mock_mongo:
        connection.Database("mongodb://localhost:27017")
        mock_mongo.assert_called_once()
        kwargs = mock_mongo.call_args.kwargs
        assert kwargs.get("maxIdleTimeMS") == 45000
        assert kwargs.get("waitQueueTimeoutMS") == 5000


@pytest.mark.asyncio
async def test_cooldown_fail_closed_when_key_exists_and_ttl_fails():
    class FakeCacheCooldown:
        async def set(self, key, value, ex=None, nx=None):
            return None  # Key exists, user is already on cooldown

        async def ttl(self, key):
            raise TimeoutError("Cache socket timeout")

    orig_cache = cache._cache
    cache._cache = FakeCacheCooldown()
    try:
        on_cd, ttl_remaining = await cache.is_on_cooldown("test_domain", 99999, 60)
        assert on_cd is True
        assert ttl_remaining == 60
    finally:
        cache._cache = orig_cache


@pytest.mark.asyncio
async def test_ensure_indexes_registers_unique_and_new_indexes():
    from backend.database.indexes import ensure_indexes

    mock_db = MagicMock()
    mock_db.users = MagicMock()
    mock_db.anime_characters = MagicMock()
    mock_db.spawns = MagicMock()
    mock_db.message_counts = MagicMock()
    mock_db.deletion_queue = MagicMock()
    mock_db.group_user_totals = MagicMock()
    mock_db.groups = MagicMock()
    mock_db.sudo_users = MagicMock()
    mock_db.quiz_questions = MagicMock()
    mock_db.sessions = MagicMock()
    mock_db.daily_shop = MagicMock()
    mock_db.star_orders = MagicMock()
    mock_db.global_user_bans = MagicMock()
    mock_db.global_group_bans = MagicMock()
    mock_db.pokemon_catalog = MagicMock()
    mock_db.audit_log = MagicMock()

    created_indexes = []

    def make_creator(name):
        mock_col = MagicMock()
        mock_col.name = name

        async def create_index(keys, **kwargs):
            created_indexes.append((name, keys, kwargs))

        mock_col.create_index = create_index
        return mock_col

    mock_db.spawns = make_creator("active_spawns")
    mock_db.group_user_totals = make_creator("group_user_totals")
    mock_db.sudo_users = make_creator("sudos")
    mock_db.quiz_questions = make_creator("quiz_questions")
    mock_db.sessions = make_creator("active_sessions")
    mock_db.star_orders = make_creator("star_orders")
    mock_db.star_orders.drop_index = AsyncMock()

    for attr in [
        "users",
        "anime_characters",
        "message_counts",
        "deletion_queue",
        "groups",
        "daily_shop",
        "global_user_bans",
        "global_group_bans",
        "pokemon_catalog",
        "audit_log",
    ]:
        setattr(mock_db, attr, make_creator(attr))

    await ensure_indexes(mock_db)

    # Verify unique=True on spawns chat_id (sparse to avoid collisions with pokespawn:_id docs)
    assert ("active_spawns", "chat_id", {"unique": True, "sparse": True}) in created_indexes
    # Verify compound index on spawns (chat_id, message_id)
    assert (
        "active_spawns",
        [("chat_id", 1), ("message_id", 1)],
        {"sparse": True},
    ) in created_indexes
    # Verify unique=True on group_user_totals (group_id, user_id)
    assert (
        "group_user_totals",
        [("group_id", 1), ("user_id", 1)],
        {"unique": True},
    ) in created_indexes
    # Verify sudo_users unique index
    assert ("sudos", "user_id", {"unique": True}) in created_indexes
    # Verify quiz_questions unique index
    assert ("quiz_questions", "question", {"unique": True}) in created_indexes
    # Verify sessions compound index without receiver_id
    assert (
        "active_sessions",
        [("type", 1), ("sender_id", 1), ("status", 1)],
        {},
    ) in created_indexes
    # Verify star_orders paid_at reconciliation index
    assert ("star_orders", [("status", 1), ("paid_at", 1)], {}) in created_indexes


@pytest.mark.asyncio
async def test_upgrade_index_to_unique_transitions_legacy_index():
    from backend.database.indexes import _upgrade_index_to_unique

    mock_col = MagicMock()
    mock_col.name = "active_spawns"
    mock_col.index_information = AsyncMock(
        return_value={"chat_id_1": {"key": [("chat_id", 1)]}}  # non-unique
    )
    mock_col.drop_index = AsyncMock()
    mock_dedup = AsyncMock(return_value=2)

    await _upgrade_index_to_unique(mock_col, "chat_id_1", mock_dedup)

    mock_dedup.assert_awaited_once_with(mock_col)
    mock_col.drop_index.assert_awaited_once_with("chat_id_1")


@pytest.mark.asyncio
async def test_upgrade_index_to_unique_skips_when_already_unique():
    from backend.database.indexes import _upgrade_index_to_unique

    mock_col = MagicMock()
    mock_col.name = "active_spawns"
    mock_col.index_information = AsyncMock(
        return_value={"chat_id_1": {"key": [("chat_id", 1)], "unique": True, "sparse": True}}
    )
    mock_col.drop_index = AsyncMock()
    mock_dedup = AsyncMock()

    await _upgrade_index_to_unique(mock_col, "chat_id_1", mock_dedup, require_sparse=True)

    mock_dedup.assert_not_awaited()
    mock_col.drop_index.assert_not_awaited()


@pytest.mark.asyncio
async def test_deduplicate_spawns_keeps_newest():
    from backend.database.indexes import _deduplicate_spawns

    class FakeCursor:
        def __init__(self, items):
            self.items = items

        def __aiter__(self):
            self.it = iter(self.items)
            return self

        async def __anext__(self):
            try:
                return next(self.it)
            except StopIteration:
                raise StopAsyncIteration from None

    mock_col = MagicMock()
    mock_col.aggregate = MagicMock(
        return_value=FakeCursor([{"_id": 12345, "ids": ["doc1", "doc2", "doc3"], "count": 3}])
    )
    delete_res = MagicMock()
    delete_res.deleted_count = 2
    mock_col.delete_many = AsyncMock(return_value=delete_res)
    mock_col.update_one = AsyncMock()

    removed = await _deduplicate_spawns(mock_col)

    assert removed == 4
    assert mock_col.delete_many.await_count == 2
    mock_col.delete_many.assert_any_await(
        {
            "_id": {"$not": {"$regex": "^pokespawn:"}},
            "kind": {"$ne": "pokemon"},
            "$or": [{"chat_id": None}, {"chat_id": {"$exists": False}}],
        }
    )
    mock_col.delete_many.assert_any_await({"_id": {"$in": ["doc1", "doc2"]}})


@pytest.mark.asyncio
async def test_deduplicate_group_user_totals_merges_counts():
    from backend.database.indexes import _deduplicate_group_user_totals

    class FakeCursor:
        def __init__(self, items):
            self.items = items

        def __aiter__(self):
            self.it = iter(self.items)
            return self

        async def __anext__(self):
            try:
                return next(self.it)
            except StopIteration:
                raise StopAsyncIteration from None

    mock_col = MagicMock()
    mock_col.aggregate = MagicMock(
        return_value=FakeCursor(
            [
                {
                    "_id": {"group_id": 100, "user_id": 200},
                    "ids": ["idA", "idB"],
                    "total_count": 55,
                    "count": 2,
                }
            ]
        )
    )
    mock_col.update_one = AsyncMock()
    delete_res = MagicMock()
    delete_res.deleted_count = 1
    mock_col.delete_many = AsyncMock(return_value=delete_res)

    removed = await _deduplicate_group_user_totals(mock_col)

    assert removed == 2
    mock_col.update_one.assert_awaited_once_with({"_id": "idA"}, {"$set": {"count": 55}})
    assert mock_col.delete_many.await_count == 2
    mock_col.delete_many.assert_any_await(
        {
            "$or": [
                {"group_id": None},
                {"user_id": None},
                {"group_id": {"$exists": False}},
                {"user_id": {"$exists": False}},
            ]
        }
    )
    mock_col.delete_many.assert_any_await({"_id": {"$in": ["idB"]}})


@pytest.mark.asyncio
async def test_ensure_indexes_code_86_reactive_recovery():
    from pymongo.errors import OperationFailure

    from backend.database.indexes import ensure_indexes

    mock_db = MagicMock()
    for attr in [
        "users",
        "anime_characters",
        "message_counts",
        "deletion_queue",
        "groups",
        "daily_shop",
        "global_user_bans",
        "global_group_bans",
        "pokemon_catalog",
        "audit_log",
        "sudo_users",
        "quiz_questions",
        "sessions",
        "star_orders",
        "spawns",
        "group_user_totals",
    ]:
        col = MagicMock()
        col.name = attr
        col.index_information = AsyncMock(return_value={})
        col.drop_index = AsyncMock()
        col.create_index = AsyncMock()
        col.delete_many = AsyncMock()
        col.update_one = AsyncMock()
        setattr(mock_db, attr, col)

    # Simulate spawns failing with IndexKeySpecsConflict code 86 on first attempt
    error_msg = (
        'An existing index has the same name as the requested index. '
        'Requested index: { v: 2, unique: true, key: { chat_id: 1 }, name: "chat_id_1" }, '
        'existing index: { v: 2, key: { chat_id: 1 }, name: "chat_id_1" }'
    )
    mock_db.spawns.create_index.side_effect = [
        OperationFailure(error_msg, code=86),
        "chat_id_1",
        "chat_id_1_message_id_1",
    ]

    await ensure_indexes(mock_db)

    # spawns.drop_index was invoked for chat_id_1 to resolve code 86
    mock_db.spawns.drop_index.assert_awaited_with("chat_id_1")
    # create_index was retried after dropping
    assert mock_db.spawns.create_index.await_count == 3


@pytest.mark.asyncio
async def test_ensure_indexes_code_11000_duplicate_key_recovery():
    from pymongo.errors import OperationFailure

    from backend.database.indexes import ensure_indexes

    mock_db = MagicMock()
    for attr in [
        "users",
        "anime_characters",
        "message_counts",
        "deletion_queue",
        "groups",
        "daily_shop",
        "global_user_bans",
        "global_group_bans",
        "pokemon_catalog",
        "audit_log",
        "sudo_users",
        "quiz_questions",
        "sessions",
        "star_orders",
        "spawns",
        "group_user_totals",
    ]:
        col = MagicMock()
        col.name = attr
        col.index_information = AsyncMock(return_value={})
        col.drop_index = AsyncMock()
        col.create_index = AsyncMock()
        col.delete_many = AsyncMock()
        col.update_one = AsyncMock()
        setattr(mock_db, attr, col)

    # Simulate spawns failing with DuplicateKey code 11000 on first attempt
    error_msg = "E11000 duplicate key error collection: active_spawns index: chat_id_1 dup key: { chat_id: null }"
    mock_db.spawns.create_index.side_effect = [
        OperationFailure(error_msg, code=11000),
        "chat_id_1",
        "chat_id_1_message_id_1",
    ]

    await ensure_indexes(mock_db)

    # create_index was retried after deduplication
    assert mock_db.spawns.create_index.await_count == 3




def test_cachetools_integration_and_eviction():
    from cachetools import LRUCache, TLRUCache, TTLCache

    from backend.core import cache as core_cache
    from backend.modules.admin import eval as admin_eval
    from backend.modules.admin import update_char
    from backend.modules.info import char_search, leaderboard
    from backend.services import global_bans, pokemon, spawns
    from backend.webapp import auth as webapp_auth
    from backend.webapp.routes import auth as route_auth
    from backend.webapp.routes import harem

    # Global bans TTLCache
    assert isinstance(global_bans._user_cache, TTLCache)
    assert isinstance(global_bans._group_cache, TTLCache)
    global_bans._user_cache[99999] = {"banned": True}
    assert global_bans._user_cache[99999] == {"banned": True}

    # Harem TTLCache
    assert isinstance(harem._gallery_count_cache, TTLCache)

    # Spawns TTLCache
    assert isinstance(spawns._chat_freq_cache, TTLCache)

    # Leaderboard LRUCache
    assert isinstance(leaderboard._unknown_peers, LRUCache)
    leaderboard._mark_unknown_peer(12345, 1000.0)
    assert leaderboard._is_unknown_peer(12345, 1000.0) is True
    assert leaderboard._is_unknown_peer(99999, 1000.0) is False

    # Core cache fallback cooldowns per-item TTL cache
    assert isinstance(core_cache._fallback_cooldowns, TLRUCache)
    core_cache._fallback_cooldowns["test_key"] = 123456789.0
    assert core_cache._fallback_cooldowns["test_key"] == 123456789.0

    # Pokemon catalog TTL cache
    assert isinstance(pokemon._CATALOG_CACHE, TTLCache)

    # Webapp auth fallback TTL cache
    assert isinstance(webapp_auth._fallback_rate_limits, TTLCache)

    # Webapp route auth fallback TTL cache
    assert isinstance(route_auth._init_rate_limits, TTLCache)

    # Admin module LRUCaches
    assert isinstance(char_search._search_fallback, LRUCache)
    assert isinstance(admin_eval.namespaces, LRUCache)

    assert isinstance(update_char._pending_updates, LRUCache)
    update_char._remember_update("prop_1", {"name": "Test"})
    assert update_char._pending_updates.get("prop_1") == {"name": "Test"}
    update_char._forget_update("prop_1")
    assert "prop_1" not in update_char._pending_updates


@pytest.mark.asyncio
async def test_on_left_chat_member_cleans_up_group_and_spawns():
    from backend.modules.social.chat_logs import on_left_chat_member

    mock_me = MagicMock()
    mock_me.id = 12345
    mock_app = AsyncMock()
    mock_app.get_me.return_value = mock_me

    message = MagicMock()
    message.chat.id = -100999
    message.left_chat_member.id = 12345

    with (
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
        patch("backend.modules.social.chat_logs.app", mock_app),
        patch("backend.modules.social.chat_logs.group_collection.delete_one", new_callable=AsyncMock) as del_grp,
        patch("backend.modules.social.chat_logs.spawns_collection.delete_one", new_callable=AsyncMock) as del_spw,
        patch("backend.modules.social.chat_logs.message_counts_collection.delete_one", new_callable=AsyncMock) as del_msg,
    ):
        await on_left_chat_member(None, message)
        del_grp.assert_awaited_once_with({"group_id": -100999})
        del_spw.assert_awaited_once_with({"chat_id": -100999})
        del_msg.assert_awaited_once_with({"chat_id": "-100999"})


@pytest.mark.asyncio
async def test_on_new_chat_members_registers_group_when_bot_added():
    from backend.modules.social.chat_logs import on_new_chat_members

    mock_client = MagicMock()
    mock_client.me.id = 12345

    message = MagicMock()
    message.chat.id = -100888
    message.chat.title = "Test Group"
    bot_user = MagicMock()
    bot_user.id = 12345
    message.new_chat_members = [bot_user]

    with (
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
        patch(
            "backend.modules.social.chat_logs.group_collection.find_one",
            AsyncMock(return_value=None),
        ),
        patch(
            "backend.modules.social.chat_logs.group_collection.insert_one",
            new_callable=AsyncMock,
        ) as ins_grp,
    ):
        await on_new_chat_members(mock_client, message)
        ins_grp.assert_awaited_once_with({"group_id": -100888, "group_name": "Test Group"})


@pytest.mark.asyncio
async def test_on_new_chat_members_ignores_other_users():
    from backend.modules.social.chat_logs import on_new_chat_members

    mock_client = MagicMock()
    mock_client.me.id = 12345

    message = MagicMock()
    message.chat.id = -100888
    message.chat.title = "Test Group"
    other_user = MagicMock()
    other_user.id = 67890
    message.new_chat_members = [other_user]

    with (
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
        patch(
            "backend.modules.social.chat_logs.group_collection.find_one",
            new_callable=AsyncMock,
        ) as find_grp,
        patch(
            "backend.modules.social.chat_logs.group_collection.insert_one",
            new_callable=AsyncMock,
        ) as ins_grp,
    ):
        await on_new_chat_members(mock_client, message)
        find_grp.assert_not_awaited()
        ins_grp.assert_not_awaited()


@pytest.mark.asyncio
async def test_chat_logs_does_not_call_get_me_when_cached():
    from backend.modules.social.chat_logs import on_new_chat_members

    mock_client = MagicMock()
    mock_client.me.id = 12345
    mock_client.get_me = AsyncMock()

    message = MagicMock()
    message.chat.id = -100888
    message.chat.title = "Test Group"
    message.new_chat_members = [MagicMock(id=99999)]

    with (
        patch("backend.core.utils.ensure_registered", AsyncMock(return_value=True)),
        patch(
            "backend.modules.social.chat_logs.group_collection.find_one",
            AsyncMock(return_value=None),
        ),
    ):
        await on_new_chat_members(mock_client, message)
        mock_client.get_me.assert_not_awaited()




