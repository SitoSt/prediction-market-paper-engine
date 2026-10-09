"""Real HTTP and WebSocket transports for the CLI runtime.

Adapters are thin so feeds keep taking injected transports in tests; the CLI is
the only place these are constructed, so no live network is required to test the
orchestration logic.
"""

from __future__ import annotations

from typing import Any

import httpx
import websockets
from websockets.exceptions import WebSocketException

from prediction_engine.venues.polymarket import GAMMA_BASE_URL


class HttpxTransport:
    """``HttpTransport`` over a shared ``httpx.AsyncClient``."""

    def __init__(self, client: httpx.AsyncClient | None = None, *, timeout: float = 30.0):
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None

    async def get_json(self, path: str, params: dict[str, object]) -> dict[str, Any]:
        response = await self._client.get(f"{GAMMA_BASE_URL}{path}", params={key: str(value) for key, value in params.items()})
        response.raise_for_status()
        payload = response.json()
        return payload if isinstance(payload, dict) else {}

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


class WebsocketsProtocolError(ConnectionError):
    """A websockets protocol-level failure, surfaced as a reconnectable ``ConnectionError``.

    ``WebSocketException`` subclasses (closed connections, failed handshakes)
    do not inherit from ``OSError``, so the feeds' reconnect loops would let
    them escape and end the session.
    """


class WebsocketsConnection:
    def __init__(self, connection: Any):
        self._connection = connection

    async def send(self, message: str) -> None:
        try:
            await self._connection.send(message)
        except WebSocketException as exc:
            raise WebsocketsProtocolError(f"{type(exc).__name__}: {exc}") from exc

    async def recv(self) -> str | bytes:
        try:
            return await self._connection.recv()
        except WebSocketException as exc:
            raise WebsocketsProtocolError(f"{type(exc).__name__}: {exc}") from exc

    async def close(self) -> None:
        try:
            await self._connection.close()
        except WebSocketException:
            pass


class WebsocketsTransport:
    """``WebSocketTransport`` over the ``websockets`` async client."""

    def __init__(self, *, open_timeout: float = 30.0):
        self._open_timeout = open_timeout

    async def connect(self, url: str) -> WebsocketsConnection:
        try:
            connection = await websockets.connect(url, open_timeout=self._open_timeout)
        except WebSocketException as exc:
            raise WebsocketsProtocolError(f"{type(exc).__name__}: {exc}") from exc
        return WebsocketsConnection(connection)
