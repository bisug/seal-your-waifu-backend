from unittest.mock import AsyncMock, patch

import pytest

from backend.modules.info.start import _handle_deep_link


class DeepLinkMessage:
    def __init__(self, command: list[str]):
        self.command = command


@pytest.mark.asyncio
@pytest.mark.parametrize("param", ["terms", "privacy", "dmca"])
async def test_legal_deep_links_import_their_actual_handlers(param: str):
    with (
        patch("backend.modules.progression.battlepass.terms_cmd", new=AsyncMock()) as terms,
        patch("backend.modules.info.privacy.privacy_command", new=AsyncMock()) as privacy,
        patch("backend.modules.info.dmca.dmca_command", new=AsyncMock()) as dmca,
    ):
        handled = await _handle_deep_link(
            DeepLinkMessage(["start", param]), param, is_new_user=False
        )

    assert handled is True
    (terms if param == "terms" else privacy if param == "privacy" else dmca).assert_awaited_once()
