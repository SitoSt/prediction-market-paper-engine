"""Regression tests for the real network transports and the feeds' reconnect.

A protocol-level websockets failure (``ConnectionClosedError``,
``InvalidStatus``, ...) is not an ``OSError``/``ConnectionError``/``TimeoutError``
by inheritance, so the feeds would let it escape their reconnect loops and end
the session. These tests run a throwaway localhost server and assert the feeds
reconnect instead of escaping.
"""

import asyncio

import pytest
from pydantic import SecretStr
from websockets.asyncio.server import serve

from prediction_engine.domain import FeeSchedule, Market
from prediction_engine.feeds.reference import ReferenceCredentials, ReferencePriceFeed
from prediction_engine.venues.polymarket import MarketFeed
from prediction_engine.venues.transports import WebsocketsTransport


def _market() -> Market:
    return Market(
        market_id="m1",
        token_ids=["t1", "t2"],
        outcomes=["Yes", "No"],
        title="Up or Down",
        rules="rules",
        resolution_source="source",
        tick_size="0.01",
        minimum_size="1",
        fee_schedule=FeeSchedule(rate="0.01", formula="f", metadata={"version": "v"}),
        status="open",
    )


async def _consume(feed, market, states):
    async for event in feed.subscribe([market]):
        if event.event_type == "connection_state":
            states.append(event.raw_payload["state"])
            if event.raw_payload["state"] == "disconnected":
                break


@pytest.mark.asyncio
async def test_market_feed_reconnects_after_protocol_close():
    async def handler(connection):
        await connection.close(code=1011, reason="boom")

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        feed = MarketFeed(
            WebsocketsTransport(open_timeout=2.0),
            url=f"ws://127.0.0.1:{port}",
            reconnect_initial_seconds=0.01,
            reconnect_max_seconds=0.02,
            heartbeat_seconds=60,
        )
        states = []
        async with asyncio.timeout(5):
            await _consume(feed, _market(), states)
    finally:
        server.close()
        await server.wait_closed()

    assert states[0] == "connected"
    assert "disconnected" in states, "a protocol-level close must be treated as a reconnectable disconnect"


@pytest.mark.asyncio
async def test_market_feed_reconnects_after_failed_handshake():
    async def http_500(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(http_500, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        feed = MarketFeed(
            WebsocketsTransport(open_timeout=2.0),
            url=f"ws://127.0.0.1:{port}",
            reconnect_initial_seconds=0.01,
            reconnect_max_seconds=0.02,
            heartbeat_seconds=60,
        )
        states = []
        async with asyncio.timeout(5):
            await _consume(feed, _market(), states)
    finally:
        server.close()
        await server.wait_closed()

    assert "disconnected" in states, "a failed HTTP handshake must be treated as a reconnectable disconnect"


@pytest.mark.asyncio
async def test_reference_feed_reconnects_after_protocol_close():
    async def handler(connection):
        await connection.close(code=1011, reason="boom")

    server = await serve(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def consume():
        async for _price in feed.subscribe(["BTC"]):
            pass

    feed = ReferencePriceFeed(
        WebsocketsTransport(open_timeout=2.0),
        credentials=ReferenceCredentials(
            api_key=SecretStr("read-key-abc"), api_secret=SecretStr("read-secret-xyz"),
            api_passphrase=SecretStr("read-pass-123"),
        ),
        url=f"ws://127.0.0.1:{port}",
        reconnect_initial_seconds=0.01,
        reconnect_max_seconds=0.02,
        auth_timeout_seconds=0.5,
        read_timeout_seconds=0.5,
        heartbeat_seconds=60,
    )
    task = asyncio.create_task(consume())
    try:
        async with asyncio.timeout(5):
            while sum(
                1 for diagnostic in feed.diagnostics
                if diagnostic.event_type == "connection_state" and diagnostic.payload.get("state") == "connected"
            ) < 2:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_reference_feed_reconnects_after_failed_handshake():
    async def http_500(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        writer.write(b"HTTP/1.1 500 Internal Server Error\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(http_500, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    async def consume():
        async for _price in feed.subscribe(["BTC"]):
            pass

    feed = ReferencePriceFeed(
        WebsocketsTransport(open_timeout=2.0),
        credentials=ReferenceCredentials(
            api_key=SecretStr("read-key-abc"), api_secret=SecretStr("read-secret-xyz"),
            api_passphrase=SecretStr("read-pass-123"),
        ),
        url=f"ws://127.0.0.1:{port}",
        reconnect_initial_seconds=0.01,
        reconnect_max_seconds=0.02,
        auth_timeout_seconds=0.5,
        read_timeout_seconds=0.5,
        heartbeat_seconds=60,
    )
    task = asyncio.create_task(consume())
    try:
        async with asyncio.timeout(5):
            while not [
                diagnostic for diagnostic in feed.diagnostics
                if diagnostic.event_type == "connection_state" and diagnostic.payload.get("state") == "disconnected"
            ]:
                await asyncio.sleep(0.01)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        server.close()
        await server.wait_closed()
