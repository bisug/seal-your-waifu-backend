import asyncio
import os
import tempfile
from pathlib import Path
from typing import ClassVar
from unittest.mock import AsyncMock, patch

import pytest

from backend.modules.admin import update_char
from backend.services import uploads


class _FakeStream:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self.response

    async def __aexit__(self, *args):
        return False


class _FakeResponse:
    status_code = 200
    headers: ClassVar[dict[str, str]] = {"Content-Type": "image/png", "Content-Length": "8"}
    url = "https://example.test/pic.png"

    async def aiter_bytes(self):
        yield b"abcd"
        yield b"efgh"


class _FakeClient:
    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    def stream(self, *args, **kwargs):
        return _FakeStream(_FakeResponse())


@pytest.mark.asyncio
async def test_download_media_url_writes_chunks_off_loop(tmp_path: Path):
    target = tmp_path / "pic.png"
    real_to_thread = asyncio.to_thread

    async def spy_to_thread(func, *args, **kwargs):
        if getattr(func, "__name__", None) == "write":
            writes.append(args[0])
        return await real_to_thread(func, *args, **kwargs)

    writes = []
    with (
        patch.object(uploads, "_validate_public_media_url", AsyncMock(side_effect=lambda url: url)),
        patch.object(uploads, "_temp_file_path", return_value=str(target)),
        patch.object(uploads.httpx, "AsyncClient", _FakeClient),
        patch.object(asyncio, "to_thread", spy_to_thread),
    ):
        path = await uploads.download_media_url("https://example.test/pic.png")

    assert path == str(target)
    assert target.read_bytes() == b"abcdefgh"
    assert writes == [b"abcd", b"efgh"]


def test_write_temp_image_writes_all_bytes():
    fd, path = tempfile.mkstemp(prefix="test_img_", suffix=".img")
    try:
        update_char._write_temp_image(fd, b"image bytes")
        assert Path(path).read_bytes() == b"image bytes"
    finally:
        if os.path.exists(path):
            os.remove(path)
