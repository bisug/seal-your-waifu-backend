import asyncio
import json
import time as _time
from typing import Annotated
from urllib.parse import urlparse

from cachetools import TTLCache
from fastapi import APIRouter, Depends, HTTPException, Request, Security
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from backend.core.logging import get_logger
from backend.database import user_collection
from backend.services.user import add_user_set_on_insert, get_user_filter
from backend.webapp import telegram_oidc as oidc
from backend.webapp.auth import (
    consume_init_nonce,
    create_session,
    get_user_id_from_token,
    init_data_user_id,
    r,
    revoke_session,
    validate_init_data,
)
from config import config

LOGGER = get_logger(__name__)

router = APIRouter()

_MAX_INIT_FALLBACK = 5000
_init_rate_limits: TTLCache[str, list[float]] = TTLCache(
    maxsize=_MAX_INIT_FALLBACK, ttl=60
)


class SecureInitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    initData: str | None = Field(default=None, max_length=16_384)
    token: str | None = Field(default=None, max_length=512)


class SecureInitResponse(BaseModel):
    token: str


class TelegramOIDCStartResponse(BaseModel):
    url: str


class TelegramOIDCCallbackRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(min_length=1, max_length=4096)
    state: str = Field(min_length=1, max_length=256)


def telegram_redirect_uri() -> str:
    return (config.TELEGRAM_LOGIN_REDIRECT_URI or config.WEB_APP_URL).rstrip("/")


async def check_init_rate_limit(request: Request):

    client_ip = request.client.host if request.client else "unknown"
    now = _time.time()
    rate_key = f"rl_init:{client_ip}"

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
            if count > 10:
                raise HTTPException(status_code=429, detail="Too many requests. Try again later.")
            return
        except HTTPException:
            raise
        except Exception:
            pass

    history = [ts for ts in _init_rate_limits.get(client_ip, []) if now - ts < 60]
    if len(history) >= 10:
        _init_rate_limits[client_ip] = history
        raise HTTPException(status_code=429, detail="Too many requests. Try again later.")
    history.append(now)
    _init_rate_limits[client_ip] = history


@router.post("/secure_init", response_model=SecureInitResponse)
async def auth(payload: SecureInitRequest, _: Annotated[None, Depends(check_init_rate_limit)]):
    init_data = payload.initData
    token_provided = payload.token

    user_id = None
    new_token = None
    validated_data = None

    if init_data:
        validated_data = validate_init_data(init_data)
        if not validated_data:
            raise HTTPException(
                status_code=403, detail="Telegram login expired. Reopen the app."
            )
        user_id = init_data_user_id(init_data)
        if not user_id:
            raise HTTPException(status_code=403, detail="Invalid Telegram user in login data.")
        if not await consume_init_nonce(init_data):
            raise HTTPException(
                status_code=403, detail="This Telegram login was already used. Reopen the app."
            )
        session_data = await create_session({"id": user_id})
        if session_data:
            new_token, user_id = session_data

    if not user_id and token_provided:
        user_id = await get_user_id_from_token(token_provided)
        if user_id:
            new_token = token_provided
            user_id = str(user_id)

    if not user_id:
        raise HTTPException(
            status_code=403, detail="Authentication failed. Reopen the app in Telegram."
        )

    sync_key = f"last_sync:{user_id}"
    should_sync = True
    if r:
        try:
            if await asyncio.wait_for(
                r.get(sync_key), timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS
            ):
                should_sync = False
        except Exception as e:
            LOGGER.debug(f"Cache sync check failed: {e}")

    if should_sync:
        updates = {}
        if validated_data:
            try:
                user_json = validated_data.get("user")
                if user_json:
                    uobj = json.loads(user_json)
                    if uobj.get("first_name"):
                        updates["first_name"] = uobj["first_name"]
                    if uobj.get("last_name"):
                        updates["last_name"] = uobj["last_name"]
                    if uobj.get("username"):
                        updates["username"] = uobj["username"]

                    photo_url = uobj.get("photo_url")
                    if isinstance(photo_url, str) and len(photo_url) <= 500:
                        parsed_photo = urlparse(photo_url)
                        if parsed_photo.scheme in ("http", "https") and parsed_photo.netloc:
                            updates["avatar"] = photo_url
            except Exception as e:
                LOGGER.debug(f"InitData payload unparseable: {e}")

        try:
            user_id_int = int(user_id)
        except (TypeError, ValueError):
            user_id_int = user_id
        try:
            user_update = {}
            if updates:
                user_update["$set"] = updates
            add_user_set_on_insert(
                user_update,
                user_id_int,
                first_name=updates.get("first_name"),
                last_name=updates.get("last_name"),
                username=updates.get("username"),
            )
            await user_collection.update_one(
                get_user_filter(user_id_int),
                user_update,
                upsert=True,
            )
            if r:
                try:
                    await asyncio.wait_for(
                        r.set(sync_key, "1", ex=3600),
                        timeout=config.CACHE_OPERATION_TIMEOUT_SECONDS,
                    )
                except Exception as e:
                    LOGGER.debug(f"Cache string write failed: {e}")
        except ValueError:
            raise HTTPException(status_code=403, detail="Invalid user id in session.") from None

    return {"token": new_token}


@router.get("/telegram_login/start", response_model=TelegramOIDCStartResponse)
async def telegram_login_start(_: Annotated[None, Depends(check_init_rate_limit)]):
    redirect_uri = telegram_redirect_uri()
    if not config.TELEGRAM_LOGIN_CLIENT_ID or not redirect_uri:
        raise HTTPException(status_code=503, detail="Telegram login is not configured.")
    state, verifier = oidc.create_state()
    return {
        "url": oidc.authorization_url(
            config.TELEGRAM_LOGIN_CLIENT_ID, redirect_uri, state, verifier
        )
    }


@router.post("/telegram_login/callback", response_model=SecureInitResponse)
async def telegram_login_callback(
    payload: TelegramOIDCCallbackRequest, _: Annotated[None, Depends(check_init_rate_limit)]
):
    verifier = oidc.take_state(payload.state)
    if not verifier:
        raise HTTPException(status_code=403, detail="Telegram login expired. Try again.")

    tokens = await oidc.exchange_code(
        config.TELEGRAM_LOGIN_CLIENT_ID,
        config.TELEGRAM_LOGIN_CLIENT_SECRET,
        telegram_redirect_uri(),
        payload.code,
        verifier,
    )
    claims = await oidc.validate_id_token(
        (tokens or {}).get("id_token", ""), config.TELEGRAM_LOGIN_CLIENT_ID
    )
    if not claims:
        raise HTTPException(status_code=403, detail="Telegram login could not be verified.")

    user_id = int(claims["id"])
    session_data = await create_session({"id": user_id})
    if not session_data:
        raise HTTPException(status_code=403, detail="Authentication failed.")
    new_token, _session_user = session_data

    first_name = claims.get("given_name") or str(claims.get("name") or "Trainer").split(" ")[0]
    last_name = claims.get("family_name")
    username = claims.get("preferred_username")
    updates = {"first_name": first_name}
    if last_name:
        updates["last_name"] = last_name
    if username:
        updates["username"] = username
    picture = claims.get("picture")
    if isinstance(picture, str):
        parsed_photo = urlparse(picture)
        if parsed_photo.scheme in ("http", "https") and parsed_photo.netloc:
            updates["avatar"] = picture

    user_update = {"$set": updates}
    add_user_set_on_insert(
        user_update,
        user_id,
        first_name=first_name,
        last_name=last_name,
        username=username,
    )
    await user_collection.update_one(get_user_filter(user_id), user_update, upsert=True)
    return {"token": new_token}


@router.post("/logout")
async def logout(
    credentials: Annotated[HTTPAuthorizationCredentials, Security(HTTPBearer())],
):
    await revoke_session(credentials.credentials)
    return {"status": "ok"}
