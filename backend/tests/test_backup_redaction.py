import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pymongo.errors import BulkWriteError

from modules.admin import db_backup
from modules.admin.db_backup import _redact_mongo_uri


class BackupRedactionTests(unittest.TestCase):
    def test_redacts_credentials_and_query_params(self):
        redacted = _redact_mongo_uri(
            "mongodb+srv://user:secret@example.mongodb.net/db?retryWrites=true"
        )

        self.assertEqual(redacted, "mongodb+srv://***:***@example.mongodb.net/db")
        self.assertNotIn("user", redacted)
        self.assertNotIn("secret", redacted)
        self.assertNotIn("retryWrites", redacted)

    def test_invalid_uri_returns_redacted_placeholder(self):
        self.assertEqual(_redact_mongo_uri("not-a-uri"), "<redacted>")


class _Cursor:
    def __init__(self, docs):
        self.docs = docs

    def batch_size(self, _size):
        return self

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for doc in self.docs:
            yield doc


class _Source:
    def __init__(self, docs):
        self.docs = docs

    def find(self, _query):
        return _Cursor(self.docs)

    async def index_information(self):
        return {
            "_id_": {"key": [("_id", 1)]},
            "chat_id_1": {"key": [("chat_id", 1)], "unique": True},
        }


class _Dest:
    def __init__(self, error=None):
        self.error = error
        self.indexes = []

    async def insert_many(self, docs, ordered):
        if self.error:
            raise self.error
        return SimpleNamespace(inserted_ids=list(range(len(docs))))

    async def create_index(self, keys, name, **options):
        self.indexes.append((name, keys, options))


@pytest.mark.asyncio
async def test_backup_counts_only_inserted_documents_and_copies_indexes():
    dest = _Dest()
    copied = await db_backup._copy_collection(_Source([{"id": 1}, {"id": 2}]), dest)

    assert copied == 2
    assert dest.indexes == [("chat_id_1", [("chat_id", 1)], {"unique": True})]


@pytest.mark.asyncio
async def test_backup_does_not_count_duplicate_documents():
    error = BulkWriteError({"writeErrors": [{"index": 0}], "nInserted": 1})
    copied = await db_backup._copy_collection(_Source([{"id": 1}, {"id": 2}]), _Dest(error=error))
    assert copied == 1


@pytest.mark.asyncio
async def test_backup_failure_message_does_not_echo_connection_string():
    message = SimpleNamespace(
        chat=SimpleNamespace(id=-1002913644675),
        from_user=SimpleNamespace(id=42),
        reply_text=AsyncMock(),
        reply_to_message=None,
        command=["mongobackup", "mongodb://user:secret@source", "mongodb://user:secret@dest", "db"],
    )
    with (
        patch.object(db_backup, "AsyncMongoClient", side_effect=RuntimeError("secret")),
        patch.object(db_backup.config, "OWNER_ID", 42),
        patch.object(db_backup.config, "LOG_GROUP_ID", -1002913644675),
        patch("services.audit.audit_record", new=AsyncMock()),
    ):
        await db_backup.mongo_backup(None, message)

    text = message.reply_text.await_args.args[0]
    assert "secret" not in text
    assert "mongobackup" not in text
