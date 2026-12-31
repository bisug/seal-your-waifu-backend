import asyncio
import base64
import binascii
import ipaddress
import os
import re
import socket
import tempfile
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

from pyrogram import enums
from pyrogram.errors import FloodWait

# Lazy import (PEP 810): httpx is only needed on the upload paths, so deferring
# it keeps httpx/httpcore/anyio out of the ~1s startup import graph.
lazy import httpx

from backend.core.logging import get_logger
from backend.core.utils import html_escape, send_media_dynamic
from backend.runtime import get_client
from backend.services.waifu import add_character_to_db, upload_media_safely
from config import config

LOGGER = get_logger(__name__)

MAX_UPLOAD_SIZE = config.UPLOAD_MAX_SIZE_MB * 1024 * 1024
ALLOWED_MEDIA_SCHEMES = {"http", "https"}
ALLOWED_MEDIA_PORTS = {80, 443}
MAX_MEDIA_REDIRECTS = 3
CONTENT_TYPE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
}
ALLOWED_EXTENSIONS = set(CONTENT_TYPE_EXTENSIONS.values())
BLOCKED_HOSTNAMES = {"localhost"}


class UploadError(ValueError):
    pass


def _safe_extension(raw_ext: str | None, content_type: str | None = None) -> str:
    ext = (raw_ext or "").lower()
    if ext not in ALLOWED_EXTENSIONS:
        ext = CONTENT_TYPE_EXTENSIONS.get(
            (content_type or "").split(";")[0].strip().lower(), ".jpg"
        )
    return ext if ext in ALLOWED_EXTENSIONS else ".jpg"


def _sanitize_temp_prefix(prefix: str) -> str:

    return re.sub(r"[^A-Za-z0-9_.-]+", "_", prefix or "")[:64] or "tmp"


def _temp_file_path(ext: str) -> str:
    suffix = ext if ext in ALLOWED_EXTENSIONS else ".tmp"
    fd, path = tempfile.mkstemp(prefix="upload_", suffix=suffix, dir=tempfile.gettempdir())
    os.close(fd)
    return path


def temp_download_dir(prefix: str) -> str:

    return tempfile.mkdtemp(prefix=f"{_sanitize_temp_prefix(prefix)}_")


def _is_blocked_ip(address: str) -> bool | None:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return None
    return any(
        (
            ip.is_private,
            ip.is_loopback,
            ip.is_link_local,
            ip.is_multicast,
            ip.is_reserved,
            ip.is_unspecified,
        )
    )


async def _validate_public_media_url(media_url: str) -> str:
    url = str(media_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ALLOWED_MEDIA_SCHEMES:
        raise UploadError("Invalid media URL scheme. Only HTTP/HTTPS URLs are allowed.")
    if not parsed.hostname:
        raise UploadError("Media URL must include a valid hostname.")
    if parsed.username or parsed.password:
        raise UploadError("Media URL must not include credentials.")
    try:
        port = parsed.port
    except ValueError as exc:
        raise UploadError("Media URL uses an invalid port.") from exc
    if port and port not in ALLOWED_MEDIA_PORTS:
        raise UploadError("Media URL uses an unsupported port.")

    hostname = parsed.hostname.strip("[]").lower()
    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(".localhost"):
        raise UploadError("Media URL hostname is not allowed.")
    if _is_blocked_ip(hostname) is True:
        raise UploadError("Media URL address is not allowed.")

    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, hostname, port or None, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise UploadError("Media URL hostname could not be resolved.") from exc

    addresses = {info[4][0] for info in infos if info and info[4]}
    if not addresses or any(_is_blocked_ip(address) is not False for address in addresses):
        raise UploadError("Media URL address is not allowed.")
    return url


def _validate_content_type(content_type: str | None) -> str | None:
    normalized = (content_type or "").split(";")[0].strip().lower()
    if normalized and normalized not in CONTENT_TYPE_EXTENSIONS:
        raise UploadError("Media URL must point to a supported image or video file.")
    return normalized or None


async def download_media_url(media_url: str, *, temp_prefix: str = "upload") -> str:
    current_url = await _validate_public_media_url(media_url)
    temp_path: str | None = None
    downloaded_size = 0

    try:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            for _ in range(MAX_MEDIA_REDIRECTS + 1):
                current_url = await _validate_public_media_url(current_url)

                async with client.stream("GET", current_url, timeout=20.0) as response:
                    if 300 <= response.status_code < 400:
                        location = response.headers.get("Location")
                        if not location:
                            raise UploadError("Media URL redirect is missing a location.")
                        current_url = urllib.parse.urljoin(str(response.url), location)
                        continue

                    parsed = urllib.parse.urlparse(current_url)
                    raw_ext = os.path.splitext(parsed.path)[1].lower()
                    content_type = response.headers.get("Content-Type")
                    normalized_type = _validate_content_type(content_type)
                    if not normalized_type and raw_ext not in ALLOWED_EXTENSIONS:
                        raise UploadError(
                            "Media URL must include a supported extension or content type."
                        )
                    ext = _safe_extension(raw_ext, normalized_type)
                    content_length = response.headers.get("Content-Length")
                    if content_length:
                        try:
                            if int(content_length) > MAX_UPLOAD_SIZE:
                                raise UploadError(
                                    f"File is too large. Max upload size is {config.UPLOAD_MAX_SIZE_MB}MB."
                                )
                        except ValueError:
                            raise UploadError(
                                "Media URL returned an invalid content length."
                            ) from None

                    if response.status_code != 200:
                        raise UploadError(f"Failed to fetch media (HTTP {response.status_code}).")

                    temp_path = _temp_file_path(ext)
                    with open(temp_path, "wb") as file_obj:
                        async for chunk in response.aiter_bytes():
                            downloaded_size += len(chunk)
                            if downloaded_size > MAX_UPLOAD_SIZE:
                                raise UploadError(
                                    f"File reached the {config.UPLOAD_MAX_SIZE_MB}MB limit and was stopped."
                                )
                            await asyncio.to_thread(file_obj.write, chunk)
                    if downloaded_size == 0:
                        remove_temp_file(temp_path)
                        temp_path = None
                        raise UploadError("Media file is empty.")
                    return temp_path
            raise UploadError("Media URL redirected too many times.")
    except Exception:
        if temp_path and os.path.exists(temp_path):
            remove_temp_file(temp_path)
        raise


async def materialize_base64_media(
    media_data: str,
    *,
    filename: str | None = None,
    temp_prefix: str = "upload",
) -> str:
    data = str(media_data or "")
    content_type = None
    payload = data

    if data.startswith("data:"):
        header, sep, payload = data.partition(",")
        if not sep or ";base64" not in header:
            raise UploadError("Media data must be a base64 data URL.")
        content_type = header[5:].split(";")[0]
        _validate_content_type(content_type)

    try:
        media_bytes = base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise UploadError("Media data is not valid base64.") from exc

    if not media_bytes:
        raise UploadError("Media file is empty.")
    if len(media_bytes) > MAX_UPLOAD_SIZE:
        raise UploadError(f"File is too large. Max upload size is {config.UPLOAD_MAX_SIZE_MB}MB.")

    ext = _safe_extension(os.path.splitext(filename or "")[1], content_type)
    temp_path = _temp_file_path(ext)
    try:
        await asyncio.to_thread(_write_bytes, temp_path, media_bytes)
        return temp_path
    except Exception:
        remove_temp_file(temp_path)
        raise


def _write_bytes(path: str, data: bytes) -> None:
    with open(path, "wb") as file_obj:
        file_obj.write(data)


async def materialize_media_input(
    *,
    media_url: str | None = None,
    media_data: str | None = None,
    filename: str | None = None,
    temp_prefix: str = "upload",
) -> str:
    if media_data:
        return await materialize_base64_media(
            media_data, filename=filename, temp_prefix=temp_prefix
        )
    if media_url:
        return await download_media_url(media_url, temp_prefix=temp_prefix)
    raise UploadError("Provide either a media URL or uploaded media file.")


def remove_temp_file(temp_path: str | None) -> None:
    if temp_path:
        try:
            Path(temp_path).unlink(missing_ok=True)
        except OSError:
            LOGGER.debug("Failed to remove upload temp file: %s", temp_path)

        parent = os.path.dirname(temp_path)
        if parent != tempfile.gettempdir():
            try:
                os.rmdir(parent)
            except OSError:
                pass


async def upload_character_from_path(
    temp_path: str,
    *,
    name: str,
    anime: str,
    added_by_id: int,
    added_by_name: str,
) -> dict:
    char_name = str(name or "").strip().title()
    anime_name = str(anime or "").strip().title()
    if not char_name or not anime_name:
        raise UploadError("Character name and anime are required.")

    final_url = await upload_media_safely(temp_path)
    if not final_url:
        raise UploadError("Media upload failed. Catbox/ImgBB rejected the file.")

    caption = (
        f"<b>Character Name:</b> {html_escape(char_name)}\n"
        f"<b>Anime Name:</b> {html_escape(anime_name)}\n"
        f'Added by <a href="tg://user?id={added_by_id}">{html_escape(added_by_name)}</a>'
    )

    try:
        sent_msg = await send_media_dynamic(
            client=get_client("MainBot"),
            chat_id=config.GALLERY_CHANNEL_ID,
            media_url=final_url,
            caption=caption,
            parse_mode=enums.ParseMode.HTML,
        )
    except FloodWait as exc:
        LOGGER.warning("Upload FloodWait %ss; retrying gallery send once.", exc.seconds)
        await asyncio.sleep(exc.seconds + 2)
        sent_msg = await send_media_dynamic(
            client=get_client("MainBot"),
            chat_id=config.GALLERY_CHANNEL_ID,
            media_url=final_url,
            caption=caption,
            parse_mode=enums.ParseMode.HTML,
        )

    char_data = {
        "img_url": final_url,
        "name": char_name,
        "anime": anime_name,
        "message_id": sent_msg.id,
        "added_by_id": int(added_by_id),
        "added_by_name": str(added_by_name or added_by_id),
        "uploaded_at": datetime.now(UTC),
        "rights_confirmed": True,
    }
    char_id = await add_character_to_db(char_data)
    return {**char_data, "id": char_id}
