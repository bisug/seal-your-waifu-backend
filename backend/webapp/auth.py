import asyncio
import functools
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import parse_qsl

from cachetools import TTLCache
from fastapi import Depends, HTTPException, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from config import config
from database import r, sessions_collection, user_collection

security = HTTPBearer()
LOGGER = logging.getLogger(__name__)
SESSION_TTL = 3600


@functools.lru_cache(maxsize=8)
def _webapp_secret_key(token: str) -> bytes:
    return hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()


def validate_init_data(init_data: str):

    if not init_data:
        return False

    try:
        vals = dict(parse_qsl(init_data, keep_blank_values=True))
        msg_hash = vals.pop("hash", None)
        if not msg_hash:
            return False

        data_check_string = "\n".join([f"{k}={v}" for k, v in sorted(vals.items())])

        for token in [config.TOKEN, config.SUB_TOKEN]:
            if not token:
                continue
            secret_key = _webapp_secret_key(token)
            h = hmac.new(secret_key, data_check_string.encode(), hashlib.sha256).hexdigest()

            if hmac.compare_digest(h, msg_hash):
                auth_date = int(vals.get("auth_date", 0))
                now = time.time()
                if auth_date > now + 300 or now - auth_date > 86400:
                    return False
                return vals
    except Exception:
        LOGGER.exception("validate_init_data error")
    return False


_MAX_FALLBACK = 5000


def init_data_nonce(init_data: str) -> str | None:
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    auth_date = values.get("auth_date") or ""
    message_hash = values.get("hash") or ""
    if not message_hash or not auth_date.isdigit():
        return None
    return f"{auth_date}:{message_hash}"


_fallback_init_nonces: TTLCache[str, bool] = TTLCache(maxsize=_MAX_FALLBACK, ttl=86400)


async def consume_nonce(nonce: str) -> bool:
    """Reject a repeated login payload, but allow a fresh initData for the same session."""
    if not nonce:
        return False
    key = f"init:nonce:{nonce}"
    if r:
        try:
            return bool(await r.set(key, "1", ex=86400, nx=True))
        except Exception as e:
            LOGGER.warning(f"Init nonce cache write failed: {e}")
    if key in _fallback_init_nonces:
        return False
    _fallback_init_nonces[key] = True
    return True


async def consume_init_nonce(init_data: str) -> bool:
    return await consume_nonce(init_data_nonce(init_data))


def init_data_user_id(init_data: str) -> int | None:
    values = dict(parse_qsl(init_data, keep_blank_values=True))
    try:
        user = json.loads(values.get("user") or "{}")
        user_id = int(user.get("id"))
        return user_id if user_id > 0 else None
    except TypeError, ValueError:
        return None


_fallback_rate_limits: TTLCache[int | str, list[float]] = TTLCache(maxsize=_MAX_FALLBACK, ttl=60)


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _token_key(token: str) -> str:
    return f"auth_token:{_token_digest(token)}"


_LEGACY_TOKEN_KEY_RE = re.compile(r"^auth_token:(?![0-9a-f]{64}$).+$")


async def migrate_legacy_session_keys() -> int:
    """Rewrite old plaintext-keyed sessions before retiring the legacy lookup."""
    migrated = 0
    cursor = sessions_collection.find({"_id": {"$regex": "^auth_token:"}})
    async for doc in cursor:
        key = doc.get("_id")
        if not isinstance(key, str) or not _LEGACY_TOKEN_KEY_RE.fullmatch(key):
            continue
        new_key = _token_key(key.removeprefix("auth_token:"))
        payload = {name: value for name, value in doc.items() if name not in {"_id", "token"}}
        await sessions_collection.update_one({"_id": new_key}, {"$set": payload}, upsert=True)
        await sessions_collection.delete_one({"_id": key})
        if r:
            try:
                await r.delete(key)
            except Exception:
                LOGGER.debug("Could not drop legacy cache key %s", key)
        migrated += 1
    return migrated


async def _store_session_mongo(
    session_key: str, token_key: str, token_digest: str, user_id: int | str
):
    expiry = time.time() + SESSION_TTL
    expiry_dt = datetime.now(UTC) + timedelta(seconds=SESSION_TTL)
    await sessions_collection.update_one(
        {"_id": session_key},
        {
            "$set": {
                "token_digest": token_digest,
                "expires_at": expiry,
                "expires_at_dt": expiry_dt,
            },
            "$unset": {"token": ""},
        },
        upsert=True,
    )
    await sessions_collection.update_one(
        {"_id": token_key},
        {"$set": {"user_id": str(user_id), "expires_at": expiry, "expires_at_dt": expiry_dt}},
        upsert=True,
    )


async def get_user_id_from_token(token: str) -> str | None:

    token_key = _token_key(token)
    if r:
        try:
            user_id = await asyncio.wait_for(
                r.get(token_key), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
            )
            if user_id:
                return str(user_id)
        except Exception as e:
            LOGGER.warning(f"Cache auth token lookup failed, using Mongo fallback: {e}")

    token_doc = await sessions_collection.find_one(
        {
            "_id": token_key,
            "$or": [
                {"expires_at": {"$gt": time.time()}},
                {"expires_at_dt": {"$gt": datetime.now(UTC)}},
            ],
        }
    )
    if not token_doc:
        return None
    user_id = str(token_doc.get("user_id", "")).strip() or None
    if user_id and r:
        try:
            expires = token_doc.get("expires_at")
            if expires is None:
                expiry_dt = token_doc.get("expires_at_dt")
                expires = expiry_dt.timestamp() if hasattr(expiry_dt, "timestamp") else None
            ttl = max(1, int(expires - time.time())) if expires else SESSION_TTL
            await r.set(token_key, user_id, ex=ttl)
        except Exception:
            LOGGER.debug("Could not warm auth cache for %s", token_key)
    return user_id


async def create_session(user_data: dict):

    user_id = user_data.get("id")
    if not user_id:
        user_json = json.loads(user_data.get("user", "{}"))
        user_id = user_json.get("id")

    if not user_id:
        return None

    token = str(uuid.uuid4())
    token_digest = _token_digest(token)
    session_key = f"user_session:{user_id}"
    token_key = _token_key(token)

    cache_written = False
    if r:
        try:
            async with r.pipeline(transaction=True) as pipe:
                pipe.set(session_key, token_digest, ex=SESSION_TTL)
                pipe.set(token_key, str(user_id), ex=SESSION_TTL)
                await asyncio.wait_for(
                    pipe.execute(), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
                )
            cache_written = True
        except Exception as e:
            LOGGER.warning(f"Cache auth session write failed, using Mongo fallback: {e}")

    try:
        await _store_session_mongo(session_key, token_key, token_digest, user_id)
    except Exception:
        if cache_written:
            LOGGER.exception("Mongo auth session fallback write failed; Cache session is active")
        else:
            raise

    return token, user_id


async def revoke_session(token: str) -> None:
    user_id = await get_user_id_from_token(token)
    keys = [_token_key(token)]
    if user_id:
        keys.append(f"user_session:{user_id}")
    if r:
        try:
            await r.delete(*keys)
        except Exception as e:
            LOGGER.warning(f"Cache session revoke failed: {e}")
    await sessions_collection.delete_many({"_id": {"$in": keys}})


async def get_current_user(auth: Annotated[HTTPAuthorizationCredentials, Security(security)]):

    token = auth.credentials
    user_id = await get_user_id_from_token(token)
    if not user_id:
        raise HTTPException(status_code=401, detail="Invalid or expired session")

    try:
        from services.global_bans import get_user_gban

        if await get_user_gban(user_id):
            raise HTTPException(status_code=403, detail="Access denied.")
    except HTTPException:
        raise
    except Exception as e:
        LOGGER.warning(f"gban check failed for {user_id}: {e}")
        raise HTTPException(status_code=503, detail="Authorization check unavailable") from None

    now = time.time()
    rate_key = f"rate_limit:{user_id}"

    if r:
        try:
            async with r.pipeline(transaction=True) as pipe:
                pipe.zremrangebyscore(rate_key, 0, now - 60)
                pipe.zadd(rate_key, {str(now): now})
                pipe.zcard(rate_key)
                pipe.expire(rate_key, 60)

                _, _, count, _ = await asyncio.wait_for(
                    pipe.execute(), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
                )

            if count > 60:
                raise HTTPException(
                    status_code=429, detail="Rate limit exceeded. Try again in a minute."
                )
            return int(user_id)
        except HTTPException:
            raise
        except Exception as e:
            LOGGER.warning(f"Cache rate limiting failed, using local fallback: {e}")

    history = _fallback_rate_limits.get(user_id, [])
    history = [ts for ts in history if now - ts < 60]
    if len(history) >= 60:
        _fallback_rate_limits[user_id] = history
        raise HTTPException(status_code=429, detail="Rate limit exceeded. Try again in a minute.")
    history.append(now)
    _fallback_rate_limits[user_id] = history

    return int(user_id)


def is_sudo_user_id(user_id: int | str) -> bool:
    from services.roles import can_edit_character

    return can_edit_character(user_id)


async def require_sudo_user(user_id: Annotated[int, Depends(get_current_user)]):
    if not is_sudo_user_id(user_id):
        raise HTTPException(status_code=403, detail="Moderator access required")
    return user_id


async def require_uploader_user(user_id: Annotated[int, Depends(get_current_user)]):
    from services.roles import can_upload

    if not can_upload(user_id):
        raise HTTPException(status_code=403, detail="Uploader access required")
    return user_id


async def get_current_user_data(user_id: Annotated[int, Depends(get_current_user)]):

    from services.user import add_user_set_on_insert, get_user_data, get_user_filter

    user = await get_user_data(user_id)
    if not user:
        await user_collection.update_one(
            get_user_filter(user_id),
            add_user_set_on_insert({}, user_id),
            upsert=True,
        )
        user = await get_user_data(user_id)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


CurrentUser = Annotated[int, Depends(get_current_user)]
CurrentUserData = Annotated[dict, Depends(get_current_user_data)]
SudoUser = Annotated[int, Depends(require_sudo_user)]
UploaderUser = Annotated[int, Depends(require_uploader_user)]
