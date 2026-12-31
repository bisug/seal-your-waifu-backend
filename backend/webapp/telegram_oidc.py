"""Telegram Login via OpenID Connect (authorization code + PKCE).

Kept free of project imports so the signing and claim checks are unit-testable
on their own. Network calls import httpx lazily.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode

AUTHORIZE_URL = "https://oauth.telegram.org/auth"
TOKEN_URL = "https://oauth.telegram.org/token"
JWKS_URL = "https://oauth.telegram.org/.well-known/jwks.json"
ISSUER = "https://oauth.telegram.org"
STATE_TTL = 600

# RSASSA-PKCS1-v1_5 DigestInfo prefix for SHA-256.
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

# Single-process app, so in-memory state is enough; a restart just asks the
# user to press the button again.
_states: dict[str, tuple[str, float]] = {}
_jwks: dict[str, object] = {"keys": None, "expires": 0.0}


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


def _prune_states(now: float) -> None:
    for key, (_, expires) in list(_states.items()):
        if expires < now:
            _states.pop(key, None)


def create_state(ttl: int = STATE_TTL) -> tuple[str, str]:
    now = time.time()
    _prune_states(now)
    state = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(64)
    _states[state] = (verifier, now + ttl)
    return state, verifier


def take_state(state: str) -> str | None:
    entry = _states.pop(state, None)
    if not entry:
        return None
    verifier, expires = entry
    return verifier if expires >= time.time() else None


def code_challenge(verifier: str) -> str:
    return _b64url_encode(hashlib.sha256(verifier.encode()).digest())


def authorization_url(client_id: str, redirect_uri: str, state: str, verifier: str) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid profile",
        "state": state,
        "code_challenge": code_challenge(verifier),
        "code_challenge_method": "S256",
    }
    return f"{AUTHORIZE_URL}?{urlencode(params)}"


def _rs256_valid(signing_input: bytes, signature: bytes, jwk: dict) -> bool:
    """RSASSA-PKCS1-v1_5 verification with SHA-256, using only the stdlib."""
    try:
        modulus = int.from_bytes(_b64url_decode(str(jwk["n"])), "big")
        exponent = int.from_bytes(_b64url_decode(str(jwk["e"])), "big")
    except KeyError, ValueError:
        return False
    size = (modulus.bit_length() + 7) // 8
    if len(signature) != size or not modulus or not exponent:
        return False
    encoded = pow(int.from_bytes(signature, "big"), exponent, modulus).to_bytes(size, "big")
    digest = hashlib.sha256(signing_input).digest()
    padding = size - len(digest) - len(_SHA256_DIGEST_INFO) - 3
    if padding < 8:
        return False
    expected = b"\x00\x01" + b"\xff" * padding + b"\x00" + _SHA256_DIGEST_INFO + digest
    return hmac.compare_digest(encoded, expected)


async def _get_jwks() -> list[dict]:
    now = time.time()
    if _jwks["keys"] and float(_jwks["expires"]) > now:  # type: ignore[arg-type]
        return _jwks["keys"]  # type: ignore[return-value]
    import httpx

    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.get(JWKS_URL)
        response.raise_for_status()
        keys = response.json().get("keys", [])
    _jwks["keys"] = keys
    _jwks["expires"] = now + 3600
    return keys


async def validate_id_token(id_token: str, client_id: str, now: float | None = None) -> dict | None:
    if not id_token or not client_id:
        return None
    try:
        header_b64, payload_b64, signature_b64 = id_token.split(".")
        header = json.loads(_b64url_decode(header_b64))
        payload = json.loads(_b64url_decode(payload_b64))
        if header.get("alg") != "RS256":
            return None
        keys = await _get_jwks()
        jwk = next((key for key in keys if key.get("kid") == header.get("kid")), None)
        if not jwk:
            return None
        if not _rs256_valid(
            f"{header_b64}.{payload_b64}".encode(), _b64url_decode(signature_b64), jwk
        ):
            return None
        moment = time.time() if now is None else now
        if payload.get("iss") != ISSUER:
            return None
        if str(payload.get("aud")) != str(client_id):
            return None
        expires = payload.get("exp")
        if not isinstance(expires, (int, float)) or expires < moment:
            return None
        if not payload.get("id"):
            return None
        return payload
    except Exception:
        return None


async def exchange_code(
    client_id: str, client_secret: str, redirect_uri: str, code: str, verifier: str
) -> dict | None:
    if not client_id or not client_secret:
        return None
    import httpx

    basic = base64.b64encode(f"{client_id}:{client_secret}".encode()).decode()
    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": redirect_uri,
        "client_id": client_id,
        "code_verifier": verifier,
    }
    async with httpx.AsyncClient(timeout=15.0) as client:
        response = await client.post(
            TOKEN_URL, data=data, headers={"Authorization": f"Basic {basic}"}
        )
        if response.status_code != 200:
            return None
        return response.json()
