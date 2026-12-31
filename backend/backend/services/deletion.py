import asyncio
import time

from pyrogram import errors
from pyrogram.errors import FloodWait

from backend.core.logging import get_logger
from backend.database import deletion_queue_collection
from backend.runtime import get_client

LOGGER = get_logger(__name__)


async def schedule_deletion(
    chat_id: int, message_id: int, delay: int = 300, bot_name: str = "MainBot"
):

    delete_at = time.time() + delay
    await deletion_queue_collection.insert_one(
        {"chat_id": chat_id, "message_id": message_id, "delete_at": delete_at, "bot_name": bot_name}
    )


async def deletion_worker():

    LOGGER.info("Persistent Deletion Worker started.")
    while True:
        try:
            from collections import defaultdict

            now = time.time()
            cursor = deletion_queue_collection.find({"delete_at": {"$lte": now}})
            expired_messages = await cursor.to_list(length=100)

            batches = defaultdict(list)
            for msg in expired_messages:
                key = (msg["chat_id"], msg.get("bot_name", "MainBot"))
                batches[key].append(msg)
            processed_ids = []
            for (chat_id, bot_name), msgs in batches.items():
                client = get_client(bot_name)
                msg_ids = [m["message_id"] for m in msgs]
                try:
                    await client.delete_messages(chat_id, msg_ids)
                    await asyncio.sleep(0.05)
                except FloodWait as e:
                    LOGGER.warning(
                        f"FloodWait {e.seconds}s during deletion for {chat_id}, skipping batch this cycle"
                    )
                    continue
                except (errors.Forbidden, errors.MessageDeleteForbidden, errors.Unauthorized):
                    pass
                except errors.SlowmodeWait as e:
                    LOGGER.warning(
                        f"SlowmodeWait {e.seconds}s during deletion in {chat_id}; deferring to next cycle"
                    )
                    continue
                except errors.MessageIdsEmpty:
                    pass
                except errors.BadRequest as e:
                    if "MESSAGE_ID_INVALID" in str(e) or "CHAT_ID_INVALID" in str(e):
                        pass
                    else:
                        LOGGER.debug(f"BadRequest in deletion batch {chat_id}: {e}")
                except Exception as e:
                    LOGGER.debug(f"Failed to delete batch in {chat_id}: {e}")
                processed_ids.extend([m["_id"] for m in msgs])

            if processed_ids:
                await deletion_queue_collection.delete_many({"_id": {"$in": processed_ids}})
        except Exception as e:
            LOGGER.error(f"Error in deletion_worker loop: {e}")
        await asyncio.sleep(60)
