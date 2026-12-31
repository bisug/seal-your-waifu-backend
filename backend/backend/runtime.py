"""Registry of the running bot clients, set once by runner.start_bots().

Services resolve a client by bot name here instead of importing the
`app`/`game_bot` singletons, which keeps the import graph acyclic and lets
tests inject fakes via set_clients().
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.bots.base import SealClient

_clients: dict[str, SealClient] = {}


def set_clients(*bots: SealClient) -> None:
    _clients.clear()
    _clients.update({bot.name: bot for bot in bots})


def get_client(bot_name: str) -> SealClient:
    try:
        return _clients[bot_name]
    except KeyError:
        raise RuntimeError(
            f"No client registered for {bot_name!r}; call runtime.set_clients() first"
        ) from None


def clear() -> None:
    _clients.clear()
