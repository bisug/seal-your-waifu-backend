"""Regression tests for SealClient's overrides against the pinned kurigram Client API.

The overrides must stay signature-compatible with kurigram, otherwise startup or
shutdown raises TypeError/AttributeError at runtime instead of at import time.
"""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pyrogram
import pytest
from pyrogram import errors, filters
from pyrogram.errors import BadMsgNotification
from pyrogram.session import Session

from backend.bots.base import SealClient, _collect_filter_commands


def test_stop_forwards_kurigram_kwargs():
    """Client.stop(block=..., clear_handlers=...) must not TypeError through the override."""
    kinds = {p.kind for p in inspect.signature(SealClient.stop).parameters.values()}

    assert inspect.Parameter.VAR_POSITIONAL in kinds, "stop() must forward *args"
    assert inspect.Parameter.VAR_KEYWORD in kinds, "stop() must forward **kwargs"


def test_start_reuses_me_resolved_by_kurigram():
    """Client.start() already sets self.me; a second get_me() is a wasted RPC."""
    source = inspect.getsource(SealClient.start)

    assert "me = self.me" in source
    assert "await self.get_me()" not in source


def test_command_guard_tracks_commands_from_composed_filters():
    """filters.command keeps names on a .commands attribute reachable through & and |."""
    composed = filters.command(["Start", "help"], prefixes="/") & filters.private

    assert _collect_filter_commands(composed) == {"start", "help"}
    assert _collect_filter_commands(filters.command("hunt") | filters.command("eggs")) == {
        "hunt",
        "eggs",
    }
    assert _collect_filter_commands(filters.private) == set()


def test_error_classes_caught_by_guarded_call_are_exported():
    """Every error the guarded call catches must still exist in kurigram."""
    for name in (
        "FloodWait",
        "SlowmodeWait",
        "PeerIdInvalid",
        "ChannelInvalid",
        "MessageNotModified",
        "Forbidden",
        "Unauthorized",
        "ChatWriteForbidden",
        "ChatAdminRequired",
        "ChannelPrivate",
    ):
        assert hasattr(errors, name), f"pyrogram.errors.{name} disappeared"


def test_client_exposes_documented_lifecycle_hooks():
    for name in ("start", "stop", "add_handler", "on_message", "on_callback_query", "on_error"):
        assert hasattr(pyrogram.Client, name), f"Client.{name} is gone from kurigram"


def test_guarded_call_uses_seconds_not_deprecated_value_source():
    """Kurigram 2.2.27: FloodWait/SlowmodeWait expose .seconds; .value is the
    generic RPCError property (parameter/raw_text), not the wait duration."""
    source = inspect.getsource(SealClient._guarded_call)
    assert "e.seconds" in source
    assert "e.value" not in source


def test_removed_reply_shim_is_gone():
    """reply_to_message_id is deprecated in kurigram 2.2.27 in favour of
    reply_parameters; the compat shim must not be reintroduced."""
    assert not hasattr(SealClient, "_normalize_reply_kwargs")
    assert "reply_to_message_id" not in inspect.getsource(SealClient)


def _fake_session(send: AsyncMock) -> Session:
    session = object.__new__(Session)
    session.client = SimpleNamespace(name="test")
    session.is_started = asyncio.Event()
    session.is_started.set()
    session.send = send
    return session


_QUERY = SimpleNamespace(QUALNAME="functions.test.Ping")


@pytest.mark.asyncio
async def test_bad_msg_resendable_code_retries_without_extra_sleep():
    """Kurigram 2.2.28 retries wrong msg_seqno inside invoke; project code must not sleep again."""
    session = _fake_session(AsyncMock(side_effect=[BadMsgNotification(33), "ok"]))

    with patch("asyncio.sleep", AsyncMock()) as sleep:
        result = await Session.invoke(session, _QUERY, retries=3)

    assert result == "ok"
    assert session.send.await_count == 2
    sleep.assert_not_awaited()


@pytest.mark.asyncio
async def test_bad_msg_non_resendable_code_is_raised():
    session = _fake_session(AsyncMock(side_effect=BadMsgNotification(48)))

    with pytest.raises(BadMsgNotification):
        await Session.invoke(session, _QUERY, retries=3)

    assert session.send.await_count == 1
