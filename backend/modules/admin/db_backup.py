from urllib.parse import urlsplit, urlunsplit

from pymongo import AsyncMongoClient
from pymongo.errors import BulkWriteError
from pyrogram import enums, filters, types

from bots.main import app
from config import config
from core.logging import get_logger
from core.utils import handle_errors, html_escape

LOGGER = get_logger(__name__)

BACKUP_BATCH_SIZE = 500


def _redact_mongo_uri(uri: str) -> str:
    try:
        parts = urlsplit(uri)
        if not parts.scheme or not parts.netloc:
            return "<redacted>"
        host = parts.hostname or ""
        if parts.port:
            host = f"{host}:{parts.port}"
        if "@" in parts.netloc:
            host = f"***:***@{host}"
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except Exception:
        return "<redacted>"


async def _copy_collection(source_collection, dest_collection) -> int:
    copied = 0
    batch = []

    async def flush() -> None:
        nonlocal copied
        try:
            result = await dest_collection.insert_many(batch, ordered=False)
            copied += len(result.inserted_ids)
        except BulkWriteError as e:
            # Duplicate _id values are expected on a repeat backup; count only new docs.
            copied += len(batch) - len(e.details.get("writeErrors", []))
        batch.clear()

    async for document in source_collection.find({}).batch_size(BACKUP_BATCH_SIZE):
        batch.append(document)
        if len(batch) >= BACKUP_BATCH_SIZE:
            await flush()
    if batch:
        await flush()

    for name, spec in (await source_collection.index_information()).items():
        if name == "_id_":
            continue
        options = {
            key: value
            for key, value in spec.items()
            if key in {"unique", "sparse", "expireAfterSeconds", "partialFilterExpression"}
        }
        try:
            await dest_collection.create_index(spec["key"], name=name, **options)
        except Exception:
            LOGGER.warning("Could not copy index %s to backup", name)
    return copied


@app.on_message(filters.command("mongobackup") & filters.user(config.OWNER_ID))
@handle_errors
async def mongo_backup(_, message: types.Message) -> None:
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    if config.LOG_GROUP_ID and chat_id != config.LOG_GROUP_ID:
        await message.reply_text("Restricted to the log group.")
        return
    if len(message.command) != 4:
        await message.reply_text(
            "❌ <b>Invalid command usage.</b>\nUse: <code>/mongobackup &lt;source_mongo&gt; &lt;destination_mongo&gt; &lt;db_name&gt;</code>",
            parse_mode=enums.ParseMode.HTML,
        )
        return
    source_mongo, destination_mongo, db_name = (
        message.command[1],
        message.command[2],
        message.command[3],
    )
    from services.audit import audit_record

    await audit_record(
        actor_id=message.from_user.id,
        action="db.backup",
        target_type="database",
        target_id=db_name,
        summary="Owner started Mongo backup",
        metadata={
            "source": _redact_mongo_uri(source_mongo),
            "destination": _redact_mongo_uri(destination_mongo),
            "db_name": db_name,
        },
        surface="bot",
    )
    source_client = None
    dest_client = None
    try:
        status_msg = await message.reply_text(
            (
                f"⏳ Starting backup of <code>{html_escape(db_name)}</code> from "
                f"<code>{html_escape(_redact_mongo_uri(source_mongo))}</code> to "
                f"<code>{html_escape(_redact_mongo_uri(destination_mongo))}</code>..."
            ),
            parse_mode=enums.ParseMode.HTML,
        )
        source_client = AsyncMongoClient(source_mongo)
        dest_client = AsyncMongoClient(destination_mongo)
        source_db = source_client[db_name]
        dest_db = dest_client[db_name]
        collections = await source_db.list_collection_names()
        total_documents = 0
        for collection_name in collections:
            source_collection = source_db[collection_name]
            dest_collection = dest_db[collection_name]
            total_documents += await _copy_collection(source_collection, dest_collection)
        await status_msg.edit_text(
            (
                f"✅ <b>Backup complete for <code>{html_escape(db_name)}</code>!</b>\n"
                f"Copied <code>{total_documents:,}</code> documents across <code>{len(collections)}</code> collections."
            ),
            parse_mode=enums.ParseMode.HTML,
        )
    except Exception as e:
        # Raw PyMongo errors can embed the connection string and its credentials.
        LOGGER.error(
            "Mongo backup failed from %s to %s: %s",
            _redact_mongo_uri(source_mongo),
            _redact_mongo_uri(destination_mongo),
            type(e).__name__,
        )
        await message.reply_text(
            "❌ <b>Backup failed.</b> Check the server log for details.",
            parse_mode=enums.ParseMode.HTML,
        )
    finally:
        if source_client:
            await source_client.close()
        if dest_client:
            await dest_client.close()
