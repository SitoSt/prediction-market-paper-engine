"""Read-only web server: one port serving a WebSocket feed, two JSON endpoints and the static UI.

The browser first receives a `snapshot` frame (a bounded cache of recent messages) and then `delta` frames.
A client that cannot keep up has its queue replaced by a fresh snapshot. Nothing here can change engine
state: there are no write routes and the sources only read.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import mimetypes
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from itertools import chain
from pathlib import Path
from typing import Any, Protocol

from websockets.asyncio.server import ServerConnection, serve
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

from .messages import Message, Mode

LOGGER = logging.getLogger("prediction_engine.web")
WS_LOGGER = logging.getLogger("prediction_engine.web.ws")  # websockets' own log lines, quietened below
STATIC_DIR = Path(__file__).parent / "static"

CSP = (
    "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "font-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


class _QuietExpectedTraffic(logging.Filter):
    """Moves three routine websockets log lines out of the default output, without touching the library.

    * Plain HTTP answers (static files, JSON) are reported by websockets at INFO as "connection rejected
      (200 OK)", or "HTTP response sent (200 OK)" since 17; they are normal traffic here, so they drop to DEBUG.
    * A request whose method is not GET (HEAD, POST...) is refused. Older websockets do it in their request
      parser, before `process_request` runs, and log it at ERROR with a traceback as "opening handshake
      failed"; since 17 it reaches `process_request`, which answers 405. Both are expected noise for a
      read-only server, so they drop to DEBUG without the traceback.
    * A client that connects and closes without sending anything (port probe, browser preconnect) is logged
      the same way with an EOFError cause; it drops to DEBUG too. Every other handshake failure keeps its level.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.msg if isinstance(record.msg, str) else ""
        demote = False
        if message.startswith(("connection rejected", "HTTP response sent")) and record.args and isinstance(record.args[0], int):
            demote = record.args[0] < 400 or record.args[0] == HTTPStatus.METHOD_NOT_ALLOWED
        elif message == "opening handshake failed" and record.exc_info:
            cause = getattr(record.exc_info[1], "__cause__", None)
            if isinstance(cause, ValueError) and "unsupported HTTP method" in str(cause):
                record.msg, record.args, record.exc_info, record.exc_text = (
                    "request refused: only GET is served (%s)", (cause,), None, None,
                )
                demote = True
            elif isinstance(cause, EOFError):
                # Bare TCP connect-then-close (port probe, browser preconnect): no request was ever sent.
                record.msg, record.args, record.exc_info, record.exc_text = (
                    "connection closed before sending a request (%s)", (type(cause).__name__,), None, None,
                )
                demote = True
        if demote:
            if not WS_LOGGER.isEnabledFor(logging.DEBUG):
                return False
            record.levelno, record.levelname = logging.DEBUG, "DEBUG"
        return True


WS_LOGGER.addFilter(_QuietExpectedTraffic())

# Append-only kinds keep a bounded tail; state kinds (portfolio, position, health) keep the latest message per key.
CACHE_LIMITS = {"pipeline_event": 300, "asset_tick": 600, "fill": 200, "decision": 300}
KEYED_FIELDS = {
    "portfolio": ("run_id",),
    "position": ("run_id", "market_id", "token_id"),
    "health": ("scope", "run_id", "month", "provider"),
}


def sanitize(value: Any) -> Any:
    """Make a status payload safe for `Message`: floats become text (non-finite ones are dropped)."""
    if isinstance(value, float):
        return str(value) if math.isfinite(value) else None
    if isinstance(value, dict):
        return {key: sanitize(child) for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [sanitize(child) for child in value]
    return value


class Source(Protocol):
    def snapshot(self) -> list[Message]: ...

    def poll(self) -> list[Message]: ...

    def status(self) -> dict[str, Any]: ...


class StateCache:
    """What a newly connected browser receives: the latest state per key plus a bounded tail of events."""

    def __init__(self) -> None:
        self._tails: dict[str, deque[Message]] = {kind: deque(maxlen=limit) for kind, limit in CACHE_LIMITS.items()}
        self._state: dict[tuple, Message] = {}

    def add(self, messages: Sequence[Message]) -> None:
        for message in messages:
            fields = KEYED_FIELDS.get(message.kind)
            if fields is None:
                self._tails[message.kind].append(message)
            else:
                key = (message.kind, message.source, *(message.data.get(name) for name in fields))
                self._state[key] = message

    def snapshot(self) -> list[Message]:
        everything = chain(chain.from_iterable(self._tails.values()), self._state.values())
        return sorted(everything, key=lambda message: message.ts)


def default_origins(port: int, extra: Sequence[str] = ()) -> list[str | None]:
    """Origins allowed to open the WebSocket. No Origin header (non-browser clients) is allowed; foreign sites are not."""
    origins: list[str | None] = [None]
    if port:
        origins += [f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"]
    return origins + list(extra)


class WebServer:
    def __init__(
        self, sources: Sequence[Source], *, mode: Mode, static_dir: Path | None = STATIC_DIR,
        poll_interval: float = 0.5, health_interval: float = 2.0, queue_size: int = 1000,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._sources = list(sources)
        self._mode = mode
        self._static_dir = static_dir
        self._poll_interval = poll_interval
        self._health_interval = health_interval
        self._queue_size = queue_size
        self._clock = clock
        self._cache = StateCache()
        self._clients: set[asyncio.Queue[str]] = set()
        self.errors = 0

    @asynccontextmanager
    async def running(
        self, host: str = "127.0.0.1", port: int = 0, *, allowed_origins: Sequence[str] = (),
    ) -> AsyncIterator[int]:
        """Start serving and polling; yields the bound port."""
        for source in self._sources:
            self._cache.add(source.snapshot())
        server = await serve(
            self._client, host, port, process_request=self._process_request,
            origins=default_origins(port, allowed_origins), max_size=1024, logger=WS_LOGGER,
        )
        bound = server.sockets[0].getsockname()[1]
        task = asyncio.create_task(self._poll_loop())
        try:
            yield bound
        finally:
            task.cancel()
            try:
                with suppress(asyncio.CancelledError, Exception):
                    await task
            finally:
                try:
                    server.close()
                    await server.wait_closed()
                finally:
                    self._close_sources()

    def _close_sources(self) -> None:
        for source in self._sources:
            close = getattr(source, "close", None)
            if close is not None:
                try:
                    close()
                except Exception as exc:  # noqa: BLE001 - one bad source must not stop the server
                    LOGGER.warning("event=web_close_error error=%s", exc)

    async def run(self, host: str, port: int, stop_event: asyncio.Event, *, allowed_origins: Sequence[str] = ()) -> None:
        async with self.running(host, port, allowed_origins=allowed_origins) as bound:
            LOGGER.info("event=web_listening host=%s port=%s mode=%s", host, bound, self._mode)
            await stop_event.wait()

    def _frame(self, kind: str, messages: Sequence[Message]) -> str:
        payload = {"type": kind, "mode": self._mode, "messages": [message.to_wire() for message in messages]}
        return json.dumps(payload, separators=(",", ":"))

    def _statuses(self) -> list[dict[str, Any]]:
        statuses: list[dict[str, Any]] = []
        for source in self._sources:
            try:
                statuses.append(sanitize(source.status()))
            except Exception as exc:  # noqa: BLE001 - one bad source must not stop the server
                self.errors += 1
                LOGGER.warning("event=web_status_error error=%s", exc)
                statuses.append({"source": type(source).__name__, "state": "error"})
        return statuses

    def _health(self, now: datetime) -> Message:
        data = {
            "scope": "web", "sources": self._statuses(), "errors": self.errors,
            "clients": len(self._clients),
        }
        return Message(kind="health", ts=now, source="web", mode=self._mode, data=data)

    def _publish(self, messages: Sequence[Message]) -> None:
        if not messages:
            return
        self._cache.add(messages)
        delta = self._frame("delta", messages)
        for queue in tuple(self._clients):
            try:
                queue.put_nowait(delta)
            except asyncio.QueueFull:
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(self._frame("snapshot", self._cache.snapshot()))

    async def _poll_loop(self) -> None:
        delay = self._poll_interval
        next_health = self._clock()
        while True:
            failed = False
            try:
                batch: list[Message] = []
                for source in self._sources:
                    try:
                        batch.extend(source.poll())
                    except Exception as exc:  # noqa: BLE001 - CancelledError is a BaseException and still propagates
                        failed = True
                        self.errors += 1
                        LOGGER.warning("event=web_poll_error error=%s", exc)
                now = self._clock()
                if now >= next_health:
                    next_health = now + timedelta(seconds=self._health_interval)
                    batch.append(self._health(now))
                self._publish(batch)
            except Exception as exc:  # noqa: BLE001 - the loop must outlive any single bad iteration
                failed = True
                self.errors += 1
                LOGGER.warning("event=web_loop_error error=%s", exc)
            delay = min(delay * 2, 10.0) if failed else self._poll_interval
            await asyncio.sleep(delay)

    async def _client(self, connection: ServerConnection) -> None:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=self._queue_size)
        self._clients.add(queue)

        async def writer() -> None:
            await connection.send(self._frame("snapshot", self._cache.snapshot()))
            while True:
                await connection.send(await queue.get())

        async def reader() -> None:
            # The browser sends nothing we act on; reading only notices when the socket closes, so the
            # writer is never left blocked on an empty queue (which would hang server shutdown).
            async for _ in connection:
                pass

        tasks = [asyncio.create_task(writer()), asyncio.create_task(reader())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._clients.discard(queue)

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        # websockets < 17 has no `Request.method`: its parser already refused anything but GET.
        if getattr(request, "method", "GET") != "GET":
            refused = _response(HTTPStatus.METHOD_NOT_ALLOWED, b"", "text/plain; charset=utf-8")
            refused.headers["Allow"] = "GET"
            return refused
        path = request.path.split("?", 1)[0]
        if "\x00" in path:
            return _response(HTTPStatus.NOT_FOUND, b"not found", "text/plain; charset=utf-8")
        if path == "/ws":
            return None
        if path == "/api/health":
            payload = {
                "status": "ok", "mode": self._mode, "now": self._clock().isoformat(), "errors": self.errors,
                "clients": len(self._clients), "sources": self._statuses(),
            }
            return _response(HTTPStatus.OK, json.dumps(payload).encode(), "application/json")
        if path == "/api/snapshot":
            return _response(
                HTTPStatus.OK, self._frame("snapshot", self._cache.snapshot()).encode(), "application/json",
            )
        return self._static(path)

    def _static(self, path: str) -> Response:
        if self._static_dir is None:
            return _response(HTTPStatus.NOT_FOUND, b"not found", "text/plain; charset=utf-8")
        root = self._static_dir.resolve()
        target = (root / ("index.html" if path in ("", "/") else path.lstrip("/"))).resolve()
        if not target.is_relative_to(root) or not target.is_file():
            return _response(HTTPStatus.NOT_FOUND, b"not found", "text/plain; charset=utf-8")
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return _response(HTTPStatus.OK, target.read_bytes(), content_type, html=content_type.startswith("text/html"))


def _response(status: HTTPStatus, body: bytes, content_type: str, *, html: bool = False) -> Response:
    headers = Headers([
        ("Content-Type", content_type), ("Content-Length", str(len(body))), ("Cache-Control", "no-store"),
        ("X-Content-Type-Options", "nosniff"), ("Referrer-Policy", "no-referrer"), ("Connection", "close"),
    ])
    if html:
        headers["Content-Security-Policy"] = CSP
        headers["X-Frame-Options"] = "DENY"
    return Response(status.value, status.phrase, headers, body)
