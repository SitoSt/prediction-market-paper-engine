"""Minimal rate-limited JSON GET client for the public GeckoTerminal API."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Protocol

import httpx

USER_AGENT = "prediction-engine-research/0.1"


class RateLimitedError(Exception):
    def __init__(self, retry_after: float):
        super().__init__(f"rate limited; retry after {retry_after}s")
        self.retry_after = retry_after


class AnyJsonHttp(Protocol):
    async def get_any(self, url: str, *, headers: dict[str, str] | None = None) -> object: ...


class JsonHttp(Protocol):
    async def get_json(self, url: str) -> dict: ...


class HttpxJsonClient:
    """Spaces requests by `min_interval_seconds` and maps HTTP 429 to `RateLimitedError`."""

    def __init__(
        self, *, min_interval_seconds: float, client: httpx.AsyncClient | None = None, timeout: float = 15.0,
        monotonic: Callable[[], float] = time.monotonic, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._client = client or httpx.AsyncClient(timeout=timeout)
        self._owns_client = client is None
        self._interval = min_interval_seconds
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_allowed = 0.0
        self._lock = asyncio.Lock()

    async def get_any(self, url: str, *, headers: dict[str, str] | None = None) -> object:
        async with self._lock:
            wait = self._next_allowed - self._monotonic()
            if wait > 0:
                await self._sleep(wait)
            try:
                request_headers = {"accept": "application/json", "user-agent": USER_AGENT, **(headers or {})}
                response = await self._client.get(url, headers=request_headers)
            finally:
                self._next_allowed = self._monotonic() + self._interval
        if response.status_code == 429:
            try:
                retry_after = float(response.headers.get("retry-after", "30"))
            except ValueError:
                retry_after = 30.0
            raise RateLimitedError(retry_after)
        response.raise_for_status()
        return response.json()

    async def get_json(self, url: str) -> dict:
        payload = await self.get_any(url)
        if not isinstance(payload, dict):
            raise ValueError("unexpected payload: expected a JSON object")  # noqa: TRY004
        return payload

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
