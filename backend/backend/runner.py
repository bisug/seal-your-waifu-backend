import asyncio

from backend import runtime
from backend.bots.game import game_bot
from backend.bots.main import app
from backend.core.logging import get_logger, install_exception_hooks, setup_logging
from backend.services.roles import sudo_roles, sudo_users

LOGGER = get_logger(__name__)

IS_STARTED = False
STARTUP_STATE = "stopped"
_START_LOCK = None


def _get_start_lock():
    global _START_LOCK
    if _START_LOCK is None:
        _START_LOCK = asyncio.Lock()
    return _START_LOCK


async def _load_sudo_users(status: dict):
    from backend.database import sudo_collection
    from backend.services.roles import MODERATOR_ROLE, normalize_role

    cursor = sudo_collection.find({})
    db_sudos = await cursor.to_list(length=None)

    loaded_count = 0
    for s in db_sudos:
        try:
            user_id = int(s.get("user_id"))
        except (TypeError, ValueError):
            continue
        role = normalize_role(s.get("role")) or MODERATOR_ROLE
        sudo_roles[user_id] = role
        loaded_count += 1
        if role == MODERATOR_ROLE and user_id not in sudo_users:
            sudo_users.append(user_id)
        elif role != MODERATOR_ROLE and user_id in sudo_users:
            sudo_users.remove(user_id)

    status["sudo_users"] = f"loaded:{loaded_count}"
    if loaded_count > 0:
        LOGGER.info("Loaded %s sudo role(s) from database.", loaded_count)


async def _bootstrap_infrastructure(status: dict):
    from backend.database import ensure_indexes, seal_db

    await seal_db.ping()
    LOGGER.info("MongoDB connectivity verified.")

    await ensure_indexes(seal_db)
    status["indexes"] = "ensured"

    from backend.services.waifu import get_pool_size

    status["characters"] = f"available:{await get_pool_size()}"

    await _verify_pokemon_catalog(status)


async def _verify_pokemon_catalog(status: dict):
    """Warn loudly when the Pokémon catalog is empty.

    The catalog is populated out of band by scripts/pokemon_import.py and
    nothing seeds it at deploy time, so a fresh or half-provisioned database
    silently disables the Pokedex and wild spawns. This only reports; a missing
    catalog must not stop the bots from booting.
    """
    from backend.database import pokemon_catalog_collection

    try:
        count = await pokemon_catalog_collection.count_documents({"enabled": {"$ne": False}})
    except Exception as e:
        status["pokemon_catalog"] = f"unknown:{type(e).__name__}"
        LOGGER.warning("Could not verify the Pokémon catalog: %s", e)
        return

    status["pokemon_catalog"] = f"loaded:{count}"
    if count == 0:
        LOGGER.error(
            "Pokémon catalog is empty; the Pokedex and wild Pokémon spawns will not work. "
            "Run `python scripts/pokemon_import.py` once against this database "
            "(needs network access to pokeapi.co)."
        )
    else:
        LOGGER.info("Pokémon catalog verified: %s entries.", count)


def _bot_status(bot, *, state: str) -> dict:
    if not bot:
        return {"state": "disabled"}
    return {
        "state": state,
        "username": getattr(bot, "username", None),
        "id": getattr(bot, "bot_id", None),
        "commands_synced": getattr(bot, "commands_synced", False),
        "command_sync_error": getattr(bot, "command_sync_error", None),
        "modules_loaded": len(getattr(bot, "loaded_modules", []) or []),
        "modules_failed": getattr(bot, "failed_modules", []) or [],
    }


async def _start_game_bot(status: dict, started_bots: list) -> bool:
    """Start GameBot without taking MainBot down when its token is invalid."""
    try:
        await game_bot.start()
    except Exception as e:
        status["game_bot"] = {"state": f"failed:{type(e).__name__}", "error": str(e)}
        LOGGER.error("GameBot failed to start; MainBot keeps running: %s", e)
        try:
            if getattr(game_bot, "is_connected", False):
                await game_bot.stop()
        except Exception as stop_error:
            LOGGER.warning("GameBot cleanup after failed start also failed: %s", stop_error)
        return False
    started_bots.append(game_bot)
    status["game_bot"] = _bot_status(game_bot, state="started")
    return True


async def _notify_startup(status: dict):
    from backend.core.startup import send_startup_report
    from config import config

    if not getattr(app, "is_connected", False):
        return
    try:
        module_count = len(getattr(app, "loaded_modules", []) or [])
        await send_startup_report(app, config.LOG_GROUP_ID, module_count, startup_status=status)
    except Exception as e:
        LOGGER.warning("Failed to send startup report: %s", e)


async def _stop_started_bots(started_bots):

    for bot in reversed(started_bots):
        try:
            if bot and getattr(bot, "is_connected", False):
                await bot.stop()
        except Exception as e:
            LOGGER.warning(
                "Failed to stop %s after startup failure: %s",
                getattr(bot, "name", type(bot).__name__),
                e,
            )


async def _cleanup_startup_failure(started_bots):
    from backend.core.resources import stop_resource_monitor
    from backend.core.tasks import cancel_background_tasks

    await stop_resource_monitor()
    await cancel_background_tasks()
    await _stop_started_bots(started_bots)
    # Shared Mongo/cache clients stay open: the web app keeps serving after a bot
    # startup failure. stop_bots() closes them when the process shuts down.


_INLINE_PATCH_DONE = False


def _install_inline_query_patch() -> None:
    """Clear InlineQuery.location so inline replies carry no geo data (pending upstream fix)."""
    global _INLINE_PATCH_DONE
    if _INLINE_PATCH_DONE:
        return

    from pyrogram import types

    _orig = types.InlineQuery._parse

    @staticmethod
    async def _no_geo(client, inline_query, users):
        query = await _orig(client, inline_query, users)
        query.location = None
        return query

    types.InlineQuery._parse = _no_geo
    _INLINE_PATCH_DONE = True


async def start_bots():
    global IS_STARTED, STARTUP_STATE
    setup_logging()
    install_exception_hooks()
    _install_inline_query_patch()
    async with _get_start_lock():
        if IS_STARTED:
            return

        STARTUP_STATE = "starting"
        started_bots = []
        status = {
            "startup": "starting",
            "sudo_users": "pending",
            "indexes": "pending",
            "characters": "pending",
            "main_bot": {"state": "pending"},
            "game_bot": {"state": "pending"},
            "resource_monitor": "pending",
        }

        try:
            try:
                await _load_sudo_users(status)
            except Exception as e:
                status["sudo_users"] = f"failed:{type(e).__name__}"
                LOGGER.error("Failed to load sudo users from DB: %s", e)

            await _bootstrap_infrastructure(status)
            from backend.webapp.auth import migrate_legacy_session_keys

            try:
                migrated = await migrate_legacy_session_keys()
                if migrated:
                    LOGGER.info("Migrated %s legacy auth session key(s).", migrated)
            except Exception as e:
                LOGGER.warning("Legacy auth session migration skipped: %s", e)
            runtime.set_clients(app, game_bot)

            await app.start()
            started_bots.append(app)
            status["main_bot"] = _bot_status(app, state="started")

            game_bot_started = await _start_game_bot(status, started_bots)

            from backend.core.resources import start_resource_monitor

            start_resource_monitor()
            status["resource_monitor"] = "started"
            status["startup"] = "operational" if game_bot_started else "degraded"

            await _notify_startup(status)
            IS_STARTED = True
            STARTUP_STATE = "started"
        except AttributeError as e:
            if "API key is required" in str(e):
                LOGGER.critical(
                    "API_ID and API_HASH are missing or invalid."
                )
                LOGGER.critical("Please set API_ID and API_HASH to start the bot.")
            status["startup"] = f"failed:{type(e).__name__}"
            await _notify_startup(status)
            await _cleanup_startup_failure(started_bots)
            IS_STARTED = False
            STARTUP_STATE = "failed"
            raise
        except Exception as e:
            status["startup"] = f"failed:{type(e).__name__}"
            await _notify_startup(status)
            await _cleanup_startup_failure(started_bots)
            IS_STARTED = False
            STARTUP_STATE = "failed"
            raise


async def stop_bots():
    global IS_STARTED, STARTUP_STATE
    from backend.core.resources import stop_resource_monitor
    from backend.core.tasks import cancel_background_tasks
    from backend.database import close_connections

    await stop_resource_monitor()
    try:
        from backend.services.spawns import (
            flush_message_counts_to_db,
            flush_pending_message_increments,
        )

        await flush_pending_message_increments()
        await flush_message_counts_to_db()
    except Exception as e:
        LOGGER.warning(f"Failed to flush message counts before shutdown: {e}")
    await cancel_background_tasks()

    for bot in (app, game_bot):
        if not bot:
            continue
        try:
            if getattr(bot, "is_connected", False):
                await bot.stop()
        except Exception as e:
            LOGGER.warning(
                f"Failed to stop {getattr(bot, 'name', type(bot).__name__)} cleanly: {e}"
            )
    await close_connections()
    runtime.clear()
    IS_STARTED = False
    STARTUP_STATE = "stopped"
