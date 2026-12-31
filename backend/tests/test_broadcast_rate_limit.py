import asyncio
import time

import pytest

from backend.modules.admin import broadcast


@pytest.mark.asyncio
async def test_send_slot_enforces_global_spacing_even_for_concurrent_calls():
    original_delay = broadcast._SEND_DELAY
    loop = asyncio.get_running_loop()
    broadcast._SEND_DELAY = 0.02
    broadcast._last_send_at = loop.time()
    try:
        started = time.monotonic()
        await asyncio.gather(
            broadcast._wait_for_send_slot(),
            broadcast._wait_for_send_slot(),
            broadcast._wait_for_send_slot(),
        )
        elapsed = time.monotonic() - started
        assert elapsed >= 0.035
    finally:
        broadcast._SEND_DELAY = original_delay
        broadcast._last_send_at = 0.0
