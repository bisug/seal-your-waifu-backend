import asyncio
from unittest.mock import AsyncMock, patch

import backend.services.waifu as waifu_mod


def _run_sample_claim(characters):
    with (
        patch.object(waifu_mod, "sample_characters", new=AsyncMock(return_value=characters)),
        patch.object(waifu_mod, "_get_recent_reward_ids", new=AsyncMock(return_value=[])),
        patch.object(waifu_mod, "_record_recent_reward", new=AsyncMock()),
    ):
        return asyncio.run(waifu_mod.sample_claim_character(4242))


def test_sample_claim_character_picks_from_catalog():
    char = {"id": "0001", "name": "Test"}

    assert _run_sample_claim([char]) is char


def test_sample_claim_character_returns_none_without_characters():
    assert _run_sample_claim([]) is None
