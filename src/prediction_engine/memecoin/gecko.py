"""CoinGecko / GeckoTerminal client: top pools for pinning and a second-source pool check. Hard monthly call cap."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal

from pydantic import SecretStr

from .feed_storage import FeedRepository
from .http import AnyJsonHttp
from .secondary import SecondaryResult, SecondaryStatus

KEYED_BASE = "https://api.coingecko.com/api/v3/onchain"
KEYLESS_BASE = "https://api.geckoterminal.com/api/v2"
NETWORK = "solana"
MAX_MINTS = 30


class CapReached(Exception):
    """The month's call budget for this provider is spent."""


@dataclass(frozen=True)
class PoolChoice:
    mint: str
    pool_address: str
    liquidity_usd: Decimal | None
    base_is_token: bool


class MonthlyCallCounter:
    """Calls per UTC month, persisted. CoinGecko Demo allows 10,000 per month and has no usage endpoint."""

    def __init__(self, repo: FeedRepository, cap: int, provider: str = "coingecko"):
        self._repo, self._cap, self._provider = repo, cap, provider

    @staticmethod
    def _month(now: datetime) -> str:
        return now.astimezone(UTC).strftime("%Y-%m")

    def used(self, now: datetime) -> int:
        return self._repo.counter_get(self._month(now), self._provider)

    def allow(self, now: datetime) -> bool:
        return self.used(now) < self._cap

    def record(self, now: datetime) -> None:
        self._repo.counter_add(self._month(now), self._provider)


def _strip(identifier: object) -> str | None:
    prefix = f"{NETWORK}_"
    return identifier[len(prefix):] if isinstance(identifier, str) and identifier.startswith(prefix) else None


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _decimal(value: object) -> Decimal | None:
    """A finite Decimal, or None for None, NaN, inf, huge or otherwise unconvertible values."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = Decimal(str(value))
        if not parsed.is_finite() or abs(parsed.adjusted()) > 30:
            return None
    except Exception:  # noqa: BLE001 - provider values are untrusted; anything odd means "unknown"
        return None
    return parsed


class CoinGeckoClient:
    def __init__(self, http: AnyJsonHttp, api_key: SecretStr | None, counter: MonthlyCallCounter, *,
                 dead_liquidity_usd: float, clock: Callable[[], datetime] | None = None):
        self._http, self._key, self._counter = http, api_key, counter
        self._dead = Decimal(str(dead_liquidity_usd))
        self._clock = clock or (lambda: datetime.now(UTC))

    def _request(self) -> tuple[str, dict[str, str] | None]:
        if self._key:
            return KEYED_BASE, {"x-cg-demo-api-key": self._key.get_secret_value()}
        return KEYLESS_BASE, None

    async def _get(self, path: str) -> object:
        now = self._clock()
        if not self._counter.allow(now):
            raise CapReached(self._counter.used(now))
        self._counter.record(now)                         # count BEFORE sending: a failed request may still be billed
        base, headers = self._request()
        return await self._http.get_any(f"{base}{path}", headers=headers)

    async def top_pools(self, mints: list[str]) -> dict[str, PoolChoice]:
        """Raises only CapReached, transport errors, or ValueError (bad batch size / payload not a JSON object)."""
        if not 1 <= len(mints) <= MAX_MINTS:
            raise ValueError("top_pools takes between 1 and 30 mints per call")
        payload = await self._get(f"/networks/{NETWORK}/tokens/multi/{','.join(mints)}?include=top_pools")
        if not isinstance(payload, dict):
            raise ValueError("unexpected CoinGecko payload: expected a JSON object")  # noqa: TRY004 - the contract is ValueError
        pools: dict[str, dict] = {}
        for item in _list(payload.get("included")):
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                pools[item["id"]] = item
        found: dict[str, PoolChoice] = {}
        for token in _list(payload.get("data")):
            if not isinstance(token, dict):
                continue
            mint = _strip(token.get("id"))
            top = _list(_dict(_dict(token.get("relationships")).get("top_pools")).get("data"))
            first = top[0] if top else None
            pool_id = first.get("id") if isinstance(first, dict) else None
            pool = pools.get(pool_id) if isinstance(pool_id, str) else None
            attributes = _dict(pool.get("attributes")) if pool is not None else {}
            address = attributes.get("address")
            if not mint or pool is None or not isinstance(address, str) or not address:
                continue
            base = _strip(_dict(_dict(_dict(pool.get("relationships")).get("base_token")).get("data")).get("id"))
            found[mint] = PoolChoice(mint, address, _decimal(attributes.get("reserve_in_usd")), base == mint)
        return found

    async def check_pool(self, pool_address: str) -> SecondaryResult:
        """Never raises: cap reached or any failure is UNAVAILABLE; an omitted or shallow pool is DEAD."""
        try:
            payload = await self._get(f"/networks/{NETWORK}/pools/multi/{pool_address}")
            if not isinstance(payload, dict):
                return SecondaryResult(SecondaryStatus.UNAVAILABLE)
            items = [item for item in _list(payload.get("data")) if isinstance(item, dict)]
            item = next((i for i in items if _dict(i.get("attributes")).get("address") == pool_address), None)
            if item is None:
                return SecondaryResult(SecondaryStatus.DEAD)
            attributes = _dict(item.get("attributes"))
            liquidity = _decimal(attributes.get("reserve_in_usd"))
            if liquidity is None:
                return SecondaryResult(SecondaryStatus.UNAVAILABLE)
            price = _decimal(attributes.get("base_token_price_usd"))
            status = SecondaryStatus.DEAD if liquidity < self._dead else SecondaryStatus.ALIVE
            return SecondaryResult(status, float(liquidity), price)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - cap reached or a provider failure means "cannot tell", never "dead"
            return SecondaryResult(SecondaryStatus.UNAVAILABLE)
