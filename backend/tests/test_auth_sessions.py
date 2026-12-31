import time
import unittest

from backend.webapp import auth


class FakeCache:
    def __init__(self, values):
        self.values = values
        self.expires = {}
        self.keys = []

    async def get(self, key):
        self.keys.append(key)
        return self.values.get(key)

    async def set(self, key, value, ex=None):
        self.values[key] = value
        self.expires[key] = ex

    async def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)


class FakeSessionsCollection:
    def __init__(self, document=None):
        self.document = document
        self.query = None

    async def find_one(self, query):
        self.query = query
        return self.document


class AuthSessionTokenTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.original_cache = auth.r
        self.original_sessions = auth.sessions_collection

    def tearDown(self):
        auth.r = self.original_cache
        auth.sessions_collection = self.original_sessions

    def test_token_key_uses_digest(self):
        token = "session-token-123"
        token_key = auth._token_key(token)

        self.assertTrue(token_key.startswith("auth_token:"))
        self.assertNotIn(token, token_key)
        self.assertEqual(token_key, auth._token_key(token))
        self.assertEqual(len(token_key), len("auth_token:") + 64)

    async def test_cache_lookup_uses_hashed_key(self):
        token = "session-token-123"
        hashed_key = auth._token_key(token)
        fake_cache = FakeCache({hashed_key: "42"})
        auth.r = fake_cache
        auth.sessions_collection = FakeSessionsCollection()

        user_id = await auth.get_user_id_from_token(token)

        self.assertEqual(user_id, "42")
        self.assertEqual(fake_cache.keys, [hashed_key])

    async def test_mongo_lookup_uses_hashed_key(self):
        token = "session-token-123"
        auth.r = None
        fake_sessions = FakeSessionsCollection({"user_id": "99"})
        auth.sessions_collection = fake_sessions

        user_id = await auth.get_user_id_from_token(token)

        self.assertEqual(user_id, "99")
        self.assertEqual(fake_sessions.query["_id"], auth._token_key(token))

    async def test_mongo_hit_warms_hashed_cache_key(self):
        token = "session-token-123"
        hashed_key = auth._token_key(token)
        fake_cache = FakeCache({})
        auth.r = fake_cache
        auth.sessions_collection = FakeSessionsCollection(
            {"user_id": "99", "expires_at": time.time() + 120}
        )

        user_id = await auth.get_user_id_from_token(token)

        self.assertEqual(user_id, "99")
        self.assertEqual(fake_cache.values[hashed_key], "99")
        self.assertLessEqual(fake_cache.expires[hashed_key], 120)
