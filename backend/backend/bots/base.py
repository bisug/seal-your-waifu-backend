import asyncio
import importlib
import logging
import re

from pyrogram import Client, StopPropagation, enums, errors, types
from pyrogram.errors import FloodWait
from pyrogram.handlers import MessageHandler

from backend.bots.commands import GAMEBOT_CMDS, MAINBOT_CMDS
from backend.core.constants import MAX_FLOOD_WAIT_SECONDS, PERMISSION_DENIED_ERRORS
from backend.core.tasks import run_background_task
from config import config

LOGGER = logging.getLogger(__name__)

COMMAND_RE = re.compile(r"^/([A-Za-z0-9_]+)(@\S+)?")


def _collect_filter_commands(node, seen=None, found=None):
    """Recursively extract command names from a (possibly composed) filter."""

    if found is None:
        found = set()
    if seen is None:
        seen = set()
    if node is None or id(node) in seen:
        return found
    seen.add(id(node))

    commands = getattr(node, "commands", None)
    if isinstance(commands, (list, tuple, set, frozenset)):
        for cmd in commands:
            if isinstance(cmd, str):
                found.add(cmd.lstrip("/").lower())

    for attr in ("base", "other", "first", "second"):
        _collect_filter_commands(getattr(node, attr, None), seen, found)

    return found


class SealClient(Client):
    def __init__(
        self,
        name="backend",
        bot_token=None,
        session_string=None,
        module_pkg="backend.modules",
        module_list_attr="ALL_MODULES",
    ):
        self.module_pkg = module_pkg
        self.module_list_attr = module_list_attr

        actual_bot_token = bot_token if not session_string else None
        if not actual_bot_token and not session_string:
            actual_bot_token = config.TOKEN

        super().__init__(
            name=name,
            api_id=config.API_ID,
            api_hash=config.API_HASH,
            bot_token=actual_bot_token,
            session_string=session_string,
            app_version="Seal-Bot v2",
            device_model="Seal-Server",
            system_version="Linux",
            workdir="backend",
        )
        self._kurigram_error_handler_registered = False
        self._modules_loaded = False
        self.loaded_modules = []
        self.failed_modules = []
        self.commands_synced = False
        self.command_sync_error = None
        self.handled_commands = set()
        self._register_command_guard()
        self._register_kurigram_error_handler()

    def add_handler(self, handler, group=0):
        """Track command names registered by modules so the guard can enforce them."""

        if isinstance(handler, MessageHandler):
            try:
                self.handled_commands |= _collect_filter_commands(getattr(handler, "filters", None))
            except Exception as e:
                LOGGER.debug("[%s] Could not inspect handler filters: %s", self.name, e)
        return super().add_handler(handler, group)

    async def _command_guard(self, client, message):
        """Ignore commands that are not meant for (or registered to) this bot.

        - `/cmd@OtherBot` is always ignored (addressed to another bot).
        - In groups/channels, bare `/cmd` is ignored unless this client has a
          handler registered for it (prevents reacting to foreign bots' commands).
        - Private chats are untouched.
        """

        if not isinstance(message, types.Message):
            return
        text = message.text or message.caption or ""
        match = COMMAND_RE.prefixmatch(text.strip())
        if not match:
            return

        command = match.group(1).lower()
        mention = match.group(2)

        if mention:
            target = mention[1:].lower().split()[0] if mention[1:] else ""
            own_username = (getattr(self, "username", None) or "").lower()
            if target != own_username:
                raise StopPropagation
            return

        chat_type = message.chat.type if message.chat else None
        if chat_type in (enums.ChatType.PRIVATE, enums.ChatType.BOT):
            return

        if command not in self.handled_commands:
            raise StopPropagation

    def _register_command_guard(self):
        super().add_handler(MessageHandler(self._command_guard), group=-1)

    def _register_kurigram_error_handler(self):

        if self._kurigram_error_handler_registered or not hasattr(self, "on_error"):
            return

        @self.on_error(group=-1)
        async def _log_kurigram_handler_error(client, exception, handler, *raw_args):
            callback = getattr(handler, "callback", None)
            handler_name = getattr(callback, "__qualname__", type(handler).__name__)
            update_type = type(raw_args[0]).__name__ if raw_args else "unknown"
            exc_info = (type(exception), exception, exception.__traceback__)

            LOGGER.error(
                "[%s] Unhandled Kurigram handler error in %s for %s",
                getattr(client, "name", self.name),
                handler_name,
                update_type,
                exc_info=exc_info,
            )

        self._kurigram_error_handler_registered = True

    async def resolve_peer_safe(self, chat_id):

        try:
            if isinstance(chat_id, int):
                await self.get_chat(chat_id)
                return True
        except Exception:
            pass
        return False

    async def _guarded_call(
        self,
        method,
        *args,
        label: str,
        handle_slowmode: bool = False,
        resolve_peer: bool = False,
        suppress_not_modified: bool = False,
        max_flood_retries: int = 3,
        _retries: int = 0,
        **kwargs,
    ):

        try:
            return await method(*args, **kwargs)
        except FloodWait as e:
            if _retries >= max_flood_retries or e.seconds > MAX_FLOOD_WAIT_SECONDS:
                LOGGER.error(f"[{self.name}] FloodWait ({e.seconds}s) exceeded limit for {args[0]}")
                return None
            LOGGER.warning(f"[{self.name}] FloodWait detected: Sleeping for {e.seconds}s")
            await asyncio.sleep(e.seconds)
            return await self._guarded_call(
                method,
                *args,
                label=label,
                handle_slowmode=handle_slowmode,
                resolve_peer=resolve_peer,
                suppress_not_modified=suppress_not_modified,
                max_flood_retries=max_flood_retries,
                _retries=_retries + 1,
                **kwargs,
            )
        except errors.SlowmodeWait as e:
            if not handle_slowmode or _retries >= max_flood_retries:
                return None
            LOGGER.warning(f"[{self.name}] SlowmodeWait for {args[0]}: {e.seconds}s")
            await asyncio.sleep(e.seconds)
            return await self._guarded_call(
                method,
                *args,
                label=label,
                handle_slowmode=handle_slowmode,
                resolve_peer=resolve_peer,
                suppress_not_modified=suppress_not_modified,
                max_flood_retries=max_flood_retries,
                _retries=_retries + 1,
                **kwargs,
            )
        except (errors.PeerIdInvalid, errors.ChannelInvalid) as e:
            if resolve_peer and _retries == 0:
                LOGGER.info(f"[{self.name}] Resolving peer {args[0]} after {type(e).__name__}")
                await self.resolve_peer_safe(args[0])
                return await self._guarded_call(
                    method,
                    *args,
                    label=label,
                    handle_slowmode=handle_slowmode,
                    resolve_peer=resolve_peer,
                    suppress_not_modified=suppress_not_modified,
                    max_flood_retries=max_flood_retries,
                    _retries=1,
                    **kwargs,
                )
            if _retries > 0:
                LOGGER.error(f"[{self.name}] Peer resolution failed for {args[0]}: {e}")
            return None
        except errors.MessageNotModified:
            return None
        except PERMISSION_DENIED_ERRORS as e:
            LOGGER.debug(f"[{self.name}] Permission denied in {args[0]}: {e}")
            return None
        except errors.BadRequest as e:
            if not (suppress_not_modified and "MESSAGE_NOT_MODIFIED" in str(e)):
                LOGGER.error(f"[{self.name}] {label} in {args[0]}: {e}")
            return None
        except Exception as e:
            LOGGER.error(f"[{self.name}] {label} for {args[0]}: {e}")
            return None

    async def send_message_safe(self, chat_id, text, *args, **kwargs):

        auto_delete = kwargs.pop("auto_delete", 0)
        msg = await self._guarded_call(
            self.send_message,
            chat_id,
            text,
            *args,
            label="Failed to send message",
            handle_slowmode=True,
            resolve_peer=True,
            **kwargs,
        )
        if msg and auto_delete:
            from backend.services.deletion import schedule_deletion

            await schedule_deletion(chat_id, msg.id, auto_delete, bot_name=self.name)
        return msg

    async def send_media_safe(self, chat_id, media_url, *args, **kwargs):

        auto_delete = kwargs.pop("auto_delete", 0)

        from functools import partial

        from backend.core.utils import send_media_dynamic

        msg = await self._guarded_call(
            partial(send_media_dynamic, self),
            chat_id,
            media_url,
            *args,
            label="Failed to send media",
            handle_slowmode=True,
            resolve_peer=True,
            max_flood_retries=2,
            **kwargs,
        )
        if msg and auto_delete:
            from backend.services.deletion import schedule_deletion

            await schedule_deletion(chat_id, msg.id, auto_delete, bot_name=self.name)
        return msg

    async def edit_message_text_safe(self, chat_id, message_id, text, *args, **kwargs):

        return await self._guarded_call(
            self.edit_message_text,
            chat_id,
            message_id,
            text,
            *args,
            label="Error editing message text",
            suppress_not_modified=True,
            **kwargs,
        )

    async def edit_message_caption_safe(self, chat_id, message_id, caption, *args, **kwargs):

        return await self._guarded_call(
            self.edit_message_caption,
            chat_id,
            message_id,
            caption,
            *args,
            label="Error editing message caption",
            suppress_not_modified=True,
            **kwargs,
        )

    async def edit_message_reply_markup_safe(
        self, chat_id, message_id, reply_markup, *args, **kwargs
    ):

        return await self._guarded_call(
            self.edit_message_reply_markup,
            chat_id,
            message_id,
            reply_markup,
            *args,
            label="Error editing message markup",
            suppress_not_modified=True,
            **kwargs,
        )

    def _load_modules(self):

        if self._modules_loaded:
            return

        pkg = importlib.import_module(self.module_pkg)
        module_names = getattr(pkg, self.module_list_attr)

        loaded = []
        failed = []
        for module_name in module_names:
            try:
                module = importlib.import_module(f"{self.module_pkg}.{module_name}")
                if hasattr(module, "load_handlers"):
                    module.load_handlers(self)
                    LOGGER.info("Loaded (Explicit): %s", module_name)
                else:
                    LOGGER.info("Loaded (Decorator): %s", module_name)
                loaded.append(module_name)
            except Exception as e:
                failed.append({"module": module_name, "error": f"{type(e).__name__}: {e}"})
                LOGGER.exception("Failed to load %s", module_name)

        self.loaded_modules = loaded
        self.failed_modules = failed
        self._modules_loaded = True
        LOGGER.info("Loaded %s/%s modules for %s.", len(loaded), len(module_names), self.name)

    async def start(self, *args, **kwargs):
        self._load_modules()
        await super().start(*args, **kwargs)

        # Client.start() already resolved self.me; reusing it avoids a second
        # users.GetFullUser round trip on every boot.
        me = self.me
        self.username = me.username
        self.bot_id = me.id
        self.first_name = me.first_name

        if self.name == "MainBot":
            config.BOT_USERNAME = me.username
            config.BOT_ID = me.id
            config.BOT_NAME = me.first_name
        else:
            config.GAME_BOT_USERNAME = me.username

        await self._set_commands_internal()

        if self.name == "MainBot":
            from backend.services.deletion import deletion_worker

            run_background_task(deletion_worker(), name="deletion-worker")

            from backend.services.spawns import flush_cache_to_db

            run_background_task(flush_cache_to_db(), name="spawn-cache-flush")

            try:
                await self.set_chat_menu_button(
                    menu_button=types.MenuButtonWebApp(
                        text="Shop", web_app=types.WebAppInfo(url=f"{config.WEB_APP_URL}#shop")
                    )
                )
                LOGGER.info("Mini App Menu button configured.")
            except Exception as e:
                LOGGER.error(f"Failed to configure Mini App Menu button: {e}")

        LOGGER.info(f"SealClient started as {me.first_name} (@{me.username}).")

    async def _set_commands_internal(self, *, _retry: bool = False):
        self.commands_synced = False
        self.command_sync_error = None
        try:
            commands = []

            target_cmds = GAMEBOT_CMDS if self.name == "GameBot" else MAINBOT_CMDS

            for cmd, desc in target_cmds.items():
                commands.append(types.BotCommand(command=cmd, description=desc))

            if commands:
                await self.set_bot_commands(commands)
                self.commands_synced = True
                LOGGER.info(f"Registered {len(commands)} commands for {self.name}.")
            return True
        except FloodWait as e:
            self.command_sync_error = f"FloodWait: {e.seconds}s"
            if not _retry and e.seconds <= 60:
                LOGGER.warning(
                    "[%s] FloodWait while setting commands; retrying after %ss", self.name, e.seconds
                )
                await asyncio.sleep(e.seconds)
                return await self._set_commands_internal(_retry=True)
            LOGGER.error("Failed to set commands for %s: %s", self.name, self.command_sync_error)
            return False
        except Exception as e:
            self.command_sync_error = f"{type(e).__name__}: {e}"
            LOGGER.error(f"Failed to set commands for {self.name}: {e}")
            return False

    async def stop(self, *args, **kwargs):
        # Signature must stay open like Client.stop(block, clear_handlers): the base
        # drops handlers on stop, and a narrow override would TypeError on those kwargs.
        await super().stop(*args, **kwargs)
        LOGGER.info(f"{self.name} stopped.")
