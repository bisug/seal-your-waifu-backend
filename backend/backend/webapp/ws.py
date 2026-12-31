import asyncio
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend.core.logging import get_logger
from backend.core.tasks import run_background_task
from backend.database import r
from backend.webapp.auth import get_user_id_from_token
from config import config

LOGGER = get_logger(__name__)

router = APIRouter()


def _origin_allowed(origin: str | None) -> bool:
    if not config.WEB_APP_URL or not origin:
        return True
    return urlparse(origin).netloc == urlparse(config.WEB_APP_URL).netloc


async def _ws_send(websocket: WebSocket, text: str) -> None:
    lock = getattr(websocket.state, "send_lock", None)
    if lock is None:
        lock = asyncio.Lock()
        websocket.state.send_lock = lock
    async with lock:
        await websocket.send_text(text)


def _split_subprotocols(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _extract_token_from_subprotocol(value: str | None) -> str | None:
    protocols = _split_subprotocols(value)
    for index, protocol in enumerate(protocols):
        if protocol.startswith("seal-token."):
            return protocol.removeprefix("seal-token.").strip() or None
        if protocol == "seal-auth" and index + 1 < len(protocols):
            return protocols[index + 1].strip() or None
    return None


class LeaderboardPubSubHub:
    def __init__(self):
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None

    async def register(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.add(ws)
            if self._task is None or self._task.done():
                self._task = run_background_task(
                    self._listen_loop(), name="leaderboard-pubsub-listener"
                )

    async def unregister(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)
            if not self._clients and self._task and not self._task.done():
                self._task.cancel()
                self._task = None

    async def broadcast(self, data: str) -> None:
        dead = set()
        for ws in list(self._clients):
            try:
                await _ws_send(ws, data)
            except Exception:
                dead.add(ws)
        if dead:
            async with self._lock:
                for ws in dead:
                    self._clients.discard(ws)

    async def _listen_loop(self) -> None:
        while True:
            pubsub = r.pubsub()
            try:
                await pubsub.subscribe("leaderboard_updates")
                async for message in pubsub.listen():
                    if message.get("type") == "message":
                        data = message.get("data")
                        if data:
                            text = data if isinstance(data, str) else data.decode()
                            await self.broadcast(text)
            except asyncio.CancelledError:
                try:
                    await pubsub.unsubscribe("leaderboard_updates")
                except Exception:
                    pass
                break
            except Exception as e:
                LOGGER.warning("Leaderboard pubsub error in hub listener: %s", e)
                await asyncio.sleep(2.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    pass


_hub = LeaderboardPubSubHub()


@router.websocket("/ws/leaderboard")
async def leaderboard_ws(websocket: WebSocket):
    if not _origin_allowed(websocket.headers.get("origin")):
        await websocket.close(code=4003)
        return

    requested_protocols = _split_subprotocols(websocket.headers.get("sec-websocket-protocol"))
    token = _extract_token_from_subprotocol(websocket.headers.get("sec-websocket-protocol"))
    if not token or not await get_user_id_from_token(token):
        await websocket.close(code=4001)
        return

    accepted_protocol = "seal-auth" if "seal-auth" in requested_protocols else None
    await websocket.accept(subprotocol=accepted_protocol)
    await _hub.register(websocket)

    async def listen_client():

        try:
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass

    async def heartbeat():

        try:
            while True:
                await asyncio.sleep(25)
                await _ws_send(websocket, '{"type":"ping"}')
        except Exception:
            pass

    try:
        async with asyncio.TaskGroup() as tasks:
            client_task = tasks.create_task(listen_client())
            heartbeat_task = tasks.create_task(heartbeat())
            _, pending = await asyncio.wait(
                [client_task, heartbeat_task], return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
    finally:
        await _hub.unregister(websocket)
        try:
            await websocket.close()
        except Exception as e:
            LOGGER.debug(f"Websocket close error: {e}")
