import asyncio
import json
import logging
import sqlite3
from datetime import UTC, datetime

import httpx
import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from prediction_engine.web.messages import Message
from prediction_engine.web.server import StateCache, WebServer, default_origins

T0 = datetime(2026, 10, 11, 12, tzinfo=UTC)


def msg(kind, ident, second=0):
    return Message(kind=kind, ts=T0.replace(second=second), source="fake", mode="live", data={"id": ident})


class FakeSource:
    """Hands out its batches only once armed, so tests control exactly when deltas appear."""

    def __init__(self, snapshot=(), batches=(), error=False):
        self._snapshot = list(snapshot)
        self._batches = list(batches)
        self.armed = False
        self.error = error
        self.closed = False

    def snapshot(self):
        return list(self._snapshot)

    def poll(self):
        if self.error:
            raise sqlite3.OperationalError("database is locked")
        if self.armed and self._batches:
            return self._batches.pop(0)
        return []

    def status(self):
        return {"source": "fake", "state": "ok"}

    def close(self):
        self.closed = True


def serve_and_run(sources, body, *, static_dir=None, **kwargs):
    async def main():
        server = WebServer(
            sources, mode="live", static_dir=static_dir, poll_interval=0.01, health_interval=0.05,
            **{key: value for key, value in kwargs.items() if key != "allowed_origins"},
        )
        async with server.running("127.0.0.1", 0, allowed_origins=kwargs.get("allowed_origins", ())) as port:
            return await body(port, server)

    return asyncio.run(main())


async def frame_of_type(ws, kind, limit=50):
    for _ in range(limit):
        frame = json.loads(await asyncio.wait_for(ws.recv(), 3))
        if frame["type"] == kind:
            return frame
    raise AssertionError(f"no {kind} frame")


async def raw_http(port, request: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 3)
    writer.close()
    return data


def test_client_gets_a_snapshot_then_only_new_messages():
    source = FakeSource(snapshot=[msg("fill", "f1")], batches=[[msg("fill", "f2")]])

    async def body(port, server):
        async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            snapshot = await frame_of_type(ws, "snapshot")
            source.armed = True
            delta = await frame_of_type(ws, "delta")
            return snapshot, delta

    snapshot, delta = serve_and_run([source], body)
    assert [m["data"]["id"] for m in snapshot["messages"] if m["kind"] == "fill"] == ["f1"]
    assert snapshot["mode"] == "live"
    assert [m["data"]["id"] for m in delta["messages"] if m["kind"] == "fill"] == ["f2"]


def test_http_endpoints_report_health_and_the_cached_snapshot():
    source = FakeSource(snapshot=[msg("fill", "f1")])

    async def body(port, server):
        async with httpx.AsyncClient() as client:
            health = await client.get(f"http://127.0.0.1:{port}/api/health")
            snapshot = await client.get(f"http://127.0.0.1:{port}/api/snapshot")
            return health, snapshot

    health, snapshot = serve_and_run([source], body)
    assert health.status_code == 200 and health.json()["status"] == "ok" and health.json()["mode"] == "live"
    assert health.json()["sources"] == [{"source": "fake", "state": "ok"}]
    assert health.headers["cache-control"] == "no-store"
    assert [m["data"]["id"] for m in snapshot.json()["messages"] if m["kind"] == "fill"] == ["f1"]


def test_health_messages_flow_to_clients():
    async def body(port, server):
        async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            for _ in range(50):
                frame = json.loads(await asyncio.wait_for(ws.recv(), 3))
                health = [m for m in frame["messages"] if m["kind"] == "health" and m["data"]["scope"] == "web"]
                if health:
                    return health[0]
        raise AssertionError("no health message")

    health = serve_and_run([FakeSource()], body)
    assert health["data"]["sources"] == [{"source": "fake", "state": "ok"}] and health["data"]["errors"] == 0


def test_static_files_are_served_and_path_traversal_is_blocked(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>hola</h1>")
    (static / "app.js").write_text("console.log(1)")
    (tmp_path / "secret.txt").write_text("secret")

    async def body(port, server):
        index = await raw_http(port, b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        script = await raw_http(port, b"GET /app.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        missing = await raw_http(port, b"GET /nope.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        dotdot = await raw_http(port, b"GET /../secret.txt HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        encoded = await raw_http(port, b"GET /%2e%2e/secret.txt HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        return index, script, missing, dotdot, encoded

    index, script, missing, dotdot, encoded = serve_and_run([FakeSource()], body, static_dir=static)
    assert index.startswith(b"HTTP/1.1 200") and b"hola" in index and b"text/html" in index
    assert script.startswith(b"HTTP/1.1 200") and b"javascript" in script
    assert missing.startswith(b"HTTP/1.1 404")
    assert dotdot.startswith(b"HTTP/1.1 404") and b"secret" not in dotdot.split(b"\r\n\r\n", 1)[1]
    assert encoded.startswith(b"HTTP/1.1 404")


def assert_method_refused(response):
    # websockets < 17 drops the connection in its parser; from 17 on the server answers an empty 405.
    if response:
        head, _, content = response.partition(b"\r\n\r\n")
        assert head.startswith(b"HTTP/1.1 405"), response[:60]
        assert b"allow: get" in head.lower() and content == b""


def test_there_is_no_way_to_write_through_the_server():
    async def body(port, server):
        post = await raw_http(port, b"POST /api/snapshot HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        put = await raw_http(port, b"PUT /api/health HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        delete = await raw_http(port, b"DELETE /api/health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        upgrade = await raw_http(port, b"POST /ws HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return post, put, delete, upgrade

    for response in serve_and_run([FakeSource()], body):
        assert_method_refused(response)


def test_websocket_rejects_foreign_origins_and_accepts_listed_ones():
    async def body(port, server):
        with pytest.raises(InvalidStatus) as foreign:
            async with connect(f"ws://127.0.0.1:{port}/ws", origin="http://evil.example"):
                pass
        async with connect(f"ws://127.0.0.1:{port}/ws", origin="http://tunnel.local:9000") as ws:
            await frame_of_type(ws, "snapshot")
        async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            await frame_of_type(ws, "snapshot")
        return foreign.value.response.status_code

    assert serve_and_run([FakeSource()], body, allowed_origins=["http://tunnel.local:9000"]) == 403


def test_default_origins_cover_loopback_names_for_the_bound_port():
    origins = default_origins(8765, ["http://tunnel.local:9000"])
    assert None in origins and "http://127.0.0.1:8765" in origins and "http://localhost:8765" in origins
    assert "http://tunnel.local:9000" in origins
    assert default_origins(0) == [None]


def test_a_slow_client_gets_a_fresh_snapshot_instead_of_a_backlog():
    server = WebServer([], mode="live", queue_size=2, static_dir=None)
    server._cache.add([msg("fill", "f0")])
    queue: asyncio.Queue[str] = asyncio.Queue(maxsize=2)
    server._clients.add(queue)
    for index in range(1, 6):
        server._publish([msg("fill", f"f{index}")])
    assert queue.qsize() <= 2
    frames = [json.loads(queue.get_nowait()) for _ in range(queue.qsize())]
    assert frames[0]["type"] == "snapshot"
    assert {m["data"]["id"] for m in frames[0]["messages"]} >= {"f0", "f1"}


def test_a_failing_source_does_not_lose_other_sources_or_stop_the_loop():
    broken = FakeSource(error=True)
    healthy = FakeSource(batches=[[msg("fill", "ok")]])

    async def body(port, server):
        healthy.armed = True
        async with httpx.AsyncClient() as client:
            for _ in range(100):
                snapshot = (await client.get(f"http://127.0.0.1:{port}/api/snapshot")).json()
                if any(m["data"].get("id") == "ok" for m in snapshot["messages"]):
                    return server.errors
                await asyncio.sleep(0.02)
        raise AssertionError("healthy source message never arrived")

    assert serve_and_run([broken, healthy], body) >= 1


def test_sources_are_closed_when_the_server_stops():
    source = FakeSource()
    serve_and_run([source], lambda port, server: asyncio.sleep(0))
    assert source.closed


def keyed(kind, ident, data, second=0, source="paper"):
    return Message(kind=kind, ts=T0.replace(second=second), source=source, mode="live", data={"id": ident, **data})


def test_cache_keeps_run_scope_health_after_many_web_health_ticks():
    cache = StateCache()
    cache.add([keyed("health", "run", {"scope": "run", "run_id": "r1"}, second=1)])
    cache.add([keyed("health", "api", {"scope": "api_calls", "month": "2026-10", "provider": "gt"}, second=1)])
    cache.add([keyed("health", f"w{i}", {"scope": "web"}, second=i % 60, source="web") for i in range(300)])
    ids = {m.data["id"] for m in cache.snapshot() if m.kind == "health"}
    assert {"run", "api", "w299"} <= ids
    assert sum(1 for m in cache.snapshot() if m.data.get("scope") == "web") == 1


def test_cache_keeps_the_latest_state_per_key_and_a_quiet_position_survives_churn():
    cache = StateCache()
    quiet = {"run_id": "r1", "market_id": "m1", "token_id": "t1"}
    cache.add([keyed("position", "old", quiet, second=1), keyed("portfolio", "p-old", {"run_id": "r1"}, second=1)])
    cache.add([keyed("position", "new", quiet, second=2), keyed("portfolio", "p-new", {"run_id": "r1"}, second=2)])
    cache.add([keyed("position", f"x{i}", {"run_id": "r1", "market_id": f"m{i}", "token_id": "t"}) for i in range(500)])
    cache.add([keyed("fill", f"f{i}", {}) for i in range(500)])
    ids = {m.data["id"] for m in cache.snapshot()}
    assert "new" in ids and "old" not in ids and "p-new" in ids and "p-old" not in ids


def test_state_cache_is_bounded_per_kind_and_sorted_by_time():
    cache = StateCache()
    cache.add([msg("decision", f"h{i}", second=i % 60) for i in range(400)])
    cache.add([msg("fill", "f", second=30)])
    snapshot = cache.snapshot()
    assert sum(1 for m in snapshot if m.kind == "decision") == 300
    assert [m.ts for m in snapshot] == sorted(m.ts for m in snapshot)


def test_server_shuts_down_even_while_a_browser_is_still_connected():
    async def main():
        server = WebServer([FakeSource()], mode="live", static_dir=None, poll_interval=0.01)
        async with server.running("127.0.0.1", 0) as port:
            ws = await connect(f"ws://127.0.0.1:{port}/ws")
            await frame_of_type(ws, "snapshot")
        await ws.close()

    asyncio.run(asyncio.wait_for(main(), 10))


class FlakySource(FakeSource):
    def __init__(self, *args, fail_poll=0, fail_status=False, fail_close=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.fail_poll = fail_poll
        self.fail_status = fail_status
        self.fail_close = fail_close

    def poll(self):
        if self.fail_poll:
            self.fail_poll -= 1
            raise ValueError("bad row")
        return super().poll()

    def status(self):
        if self.fail_status:
            raise KeyError("boom")
        return super().status()

    def close(self):
        self.closed = True
        if self.fail_close:
            raise RuntimeError("close failed")


def test_a_non_sqlite_poll_error_is_counted_and_the_loop_keeps_going():
    flaky = FlakySource(batches=[[msg("fill", "later")]], fail_poll=1)
    flaky.armed = True

    async def body(port, server):
        async with httpx.AsyncClient() as client:
            for _ in range(100):
                snapshot = (await client.get(f"http://127.0.0.1:{port}/api/snapshot")).json()
                if any(m["data"].get("id") == "later" for m in snapshot["messages"]):
                    return server.errors
                await asyncio.sleep(0.02)
        raise AssertionError("later message never arrived")

    assert serve_and_run([flaky], body) >= 1


def test_a_failing_status_does_not_kill_the_loop():
    bad = FlakySource(fail_status=True)
    healthy = FakeSource(batches=[[msg("fill", "ok")]])

    async def body(port, server):
        healthy.armed = True
        async with httpx.AsyncClient() as client:
            for _ in range(100):
                snapshot = (await client.get(f"http://127.0.0.1:{port}/api/snapshot")).json()
                if any(m["data"].get("id") == "ok" for m in snapshot["messages"]):
                    health = await client.get(f"http://127.0.0.1:{port}/api/health")
                    return health.status_code, server.errors
                await asyncio.sleep(0.02)
        raise AssertionError("healthy source message never arrived")

    status, errors = serve_and_run([bad, healthy], body)
    assert status == 200 and errors >= 1


def test_a_nul_byte_in_the_path_is_a_404(tmp_path):
    static = tmp_path / "static"
    static.mkdir()

    async def body(port, server):
        return await raw_http(port, b"GET /a\x00b HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")

    assert serve_and_run([FakeSource()], body, static_dir=static).startswith(b"HTTP/1.1 404")


def test_shutdown_closes_remaining_sources_when_one_close_raises():
    first = FlakySource(fail_close=True)
    second = FakeSource()
    serve_and_run([first, second], lambda port, server: asyncio.sleep(0))
    assert first.closed and second.closed


def test_a_float_in_a_source_status_does_not_break_health_or_shutdown():
    class FloatStatus(FakeSource):
        def status(self):
            return {"source": "fake", "state": "ok", "lag_seconds": 0.5, "nested": {"x": [1.5]}}

    source = FloatStatus()

    async def body(port, server):
        async with connect(f"ws://127.0.0.1:{port}/ws") as ws:
            frame = await frame_of_type(ws, "delta")
            for _ in range(50):
                if any(m["kind"] == "health" for m in frame["messages"]):
                    return server.errors
                frame = await frame_of_type(ws, "delta")
        raise AssertionError("no health")

    serve_and_run([source], body)
    assert source.closed


def test_a_crash_inside_the_loop_body_is_counted_and_shutdown_still_closes_sources():
    source = FakeSource()

    async def body(port, server):
        def boom(now):
            raise RuntimeError("health exploded")

        server._health = boom
        for _ in range(100):
            if server.errors:
                return server.errors
            await asyncio.sleep(0.02)
        raise AssertionError("error never counted")

    assert serve_and_run([source], body) >= 1
    assert source.closed


def test_html_responses_carry_a_csp_and_framing_headers_but_other_files_do_not(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>hola</h1>")
    (static / "app.js").write_text("console.log(1)")

    async def body(port, server):
        index = await raw_http(port, b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        script = await raw_http(port, b"GET /app.js HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        return index, script

    index, script = serve_and_run([FakeSource()], body, static_dir=static)
    head = index.split(b"\r\n\r\n", 1)[0].lower()
    csp = (
        b"content-security-policy: default-src 'self'; connect-src 'self'; img-src 'self' data:; "
        b"style-src 'self' 'unsafe-inline'; font-src 'self'; object-src 'none'; base-uri 'none'; "
        b"frame-ancestors 'none'"
    )
    assert csp in head
    assert b"x-frame-options: deny" in head
    assert b"referrer-policy: no-referrer" in head
    assert b"content-security-policy" not in script.split(b"\r\n\r\n", 1)[0].lower()


def test_unsupported_methods_are_refused_without_an_error_log(caplog):
    # Dropped by the library's parser or answered with a 405, depending on the websockets version. Either
    # way it is expected traffic for a read-only server: nothing at INFO or above about the request.
    async def body(port, server):
        head = await raw_http(port, b"HEAD / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        post = await raw_http(port, b"POST /api/snapshot HTTP/1.1\r\nHost: x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
        return head, post

    with caplog.at_level(logging.INFO, logger="prediction_engine.web.ws"):
        responses = serve_and_run([FakeSource()], body)
    for response in responses:
        assert_method_refused(response)
    assert not [r for r in caplog.records if "(405" in r.getMessage()]
    assert [r for r in caplog.records if r.levelno >= logging.ERROR] == []


def test_bare_tcp_connect_then_close_logs_no_error(caplog):
    # A port probe or a browser preconnect opens the socket and closes it without sending a request: the
    # library reports it as "opening handshake failed / EOFError" at ERROR. That is expected traffic.
    async def body(port, server):
        _reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.close()
        await writer.wait_closed()
        await asyncio.sleep(0.2)

    with caplog.at_level(logging.DEBUG, logger="prediction_engine.web.ws"):
        serve_and_run([FakeSource()], body)
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="prediction_engine.web.ws"):
        serve_and_run([FakeSource()], body)
    assert not [r for r in caplog.records if "closed before sending" in r.getMessage() or "handshake" in r.getMessage()]


def test_static_gets_log_at_debug_not_info(caplog, tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text("<h1>hola</h1>")

    async def body(port, server):
        return await raw_http(port, b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")

    with caplog.at_level(logging.INFO, logger="prediction_engine.web.ws"):
        serve_and_run([FakeSource()], body, static_dir=static)
    assert not [r for r in caplog.records if "(200" in r.getMessage()]
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger="prediction_engine.web.ws"):
        serve_and_run([FakeSource()], body, static_dir=static)
    # "connection rejected (200 OK)" before websockets 17, "HTTP response sent (200 OK)" since.
    answered = [r for r in caplog.records if "(200 OK)" in r.getMessage()]
    assert answered and all(r.levelno == logging.DEBUG for r in answered)
