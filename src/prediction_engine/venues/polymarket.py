"""Public Polymarket discovery and market-feed adapters.

These adapters only discover and collect public data.  They contain no order,
authentication, or signing paths.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

from pydantic import TypeAdapter, ValidationError

from prediction_engine.domain import (
    BookDelta,
    BookSnapshot,
    FeeSchedule,
    Market,
    MarketEvent,
)
from prediction_engine.domain.common import (
    NonNegativeDecimal,
    PositiveDecimal,
    ProbabilityPrice,
)

GAMMA_BASE_URL = "https://gamma-api.polymarket.com"
MARKET_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"


class HttpTransport(Protocol):
    async def get_json(self, path: str, params: dict[str, object]) -> dict[str, Any]: ...


class WebSocketConnection(Protocol):
    async def send(self, message: str) -> None: ...
    async def recv(self) -> str | bytes: ...
    async def close(self) -> None: ...


class WebSocketTransport(Protocol):
    async def connect(self, url: str) -> WebSocketConnection: ...


@dataclass(frozen=True)
class UnknownFee:
    reason: str


class FeeAdapter:
    """Returns only a documented schedule carried by the market metadata."""

    def schedule(self, market: Market) -> FeeSchedule | UnknownFee:
        if market.fee_schedule is None:
            return UnknownFee("provider fee metadata is absent")
        if not market.fee_schedule.metadata.get("version"):
            return UnknownFee("provider fee metadata has no version")
        return market.fee_schedule


def taker_fee(quantity: Decimal, price: Decimal, schedule: FeeSchedule) -> Decimal:
    """Fee for one walked ask level at ``price`` under ``schedule``.

    Implements the published Polymarket crypto taker formula
    ``fee = shares * feeRate * p * (1 - p)`` with ``feeRate`` taken
    exclusively from the market's versioned schedule; no global rate is
    assumed. The schedule's free-text ``formula`` and version are audit
    metadata carried through reporting, not inputs to this calculation.
    Arithmetic follows the caller's ``decimal`` context.
    """
    return quantity * schedule.rate * price * (Decimal(1) - price)


class MarketDiscovery:
    def __init__(self, transport: HttpTransport, page_size: int = 100):
        self.transport = transport
        self.page_size = page_size

    async def list_active_assets(self, assets: list[str]) -> AsyncIterator[Market]:
        requested = {asset.upper() for asset in assets}
        cursor: str | None = None
        while True:
            params: dict[str, object] = {"closed": "false", "limit": self.page_size}
            if cursor:
                params["after_cursor"] = cursor
            page = await self.transport.get_json("/markets/keyset", params)
            if not isinstance(page, dict):
                return
            raw_markets = page.get("markets", [])
            if not isinstance(raw_markets, list):
                raw_markets = []
            for raw in raw_markets:
                market = _market_from_provider(raw)
                if market is not None and _is_target_market(raw, market, requested):
                    yield market
            cursor = page.get("next_cursor")
            if not cursor:
                return


class MarketFeed:
    def __init__(
        self,
        transport: WebSocketTransport,
        *,
        reconnect_initial_seconds: float = 1,
        reconnect_max_seconds: float = 30,
        heartbeat_seconds: float = 10,
        url: str = MARKET_WS_URL,
    ):
        self.transport = transport
        self.reconnect_initial_seconds = reconnect_initial_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.url = url
        self._asset_ids: list[str] = []
        self._connection: WebSocketConnection | None = None

    async def update_assets(self, *, add: Sequence[str] = (), remove: Sequence[str] = ()) -> None:
        """Change the subscribed token set while the feed is running.

        Assumption (Polymarket market channel, documented dynamic
        subscription): a live connection accepts
        ``{"assets_ids": [...], "operation": "subscribe" | "unsubscribe"}``
        after the initial subscription, so no reconnect is needed; a newly
        subscribed token is answered with a fresh ``book`` snapshot. The
        tracked set is always updated first, so a reconnect (or a send that
        fails on a dying connection) resubscribes the full current set.
        """
        removed = [asset for asset in dict.fromkeys(remove) if asset in self._asset_ids]
        added = [asset for asset in dict.fromkeys(add) if asset not in self._asset_ids]
        self._asset_ids = [asset for asset in self._asset_ids if asset not in removed] + added
        connection = self._connection
        if connection is None:
            return
        for operation, assets in (("subscribe", added), ("unsubscribe", removed)):
            if not assets:
                continue
            try:
                await connection.send(json.dumps({
                    "assets_ids": assets, "operation": operation, "custom_feature_enabled": True,
                }))
            except (ConnectionError, OSError, TimeoutError):
                return  # the receive loop reports the dead connection and resubscribes

    async def subscribe(self, markets: list[Market]) -> AsyncIterator[MarketEvent]:
        self._asset_ids = list(dict.fromkeys(token_id for market in markets for token_id in market.token_ids))
        delay = self.reconnect_initial_seconds
        arrival_counter = 0
        reconnecting = False
        while True:
            connection: WebSocketConnection | None = None
            heartbeat: asyncio.Task[None] | None = None
            ready_assets: set[str] = set()
            try:
                connection = await self.transport.connect(self.url)
                yield _connection_event("connected")
                await connection.send(json.dumps({
                    "assets_ids": list(self._asset_ids),
                    "type": "market",
                    "custom_feature_enabled": True,
                }))
                self._connection = connection
                heartbeat = asyncio.create_task(_heartbeat(connection, self.heartbeat_seconds))
                if reconnecting:
                    yield _connection_event("resync_required")
                delay = self.reconnect_initial_seconds
                while True:
                    message = await connection.recv()
                    received = datetime.now(UTC)
                    if isinstance(message, bytes):
                        try:
                            message = message.decode("utf-8")
                        except UnicodeDecodeError:
                            raw_bytes = base64.b64encode(message).decode("ascii")
                            yield _event("malformed", {"raw_bytes": raw_bytes}, received)
                            continue
                    if message == "PONG":
                        continue
                    try:
                        payload = json.loads(message)
                    except (TypeError, ValueError, RecursionError):
                        payload = message
                    events = normalize_market_messages(payload, received, arrival_counter + 1)
                    arrival_counter += len(events)
                    for event in events:
                        asset_ids_in_event = _asset_ids(event.raw_payload)
                        if event.event_type == "book_snapshot":
                            ready_assets.update(asset_ids_in_event)
                        if event.event_type == "book_delta" and any(asset_id not in ready_assets for asset_id in asset_ids_in_event):
                            continue
                        yield event
            except StopAsyncIteration:
                return
            except asyncio.CancelledError:
                raise
            except (ConnectionError, OSError, TimeoutError) as exc:
                yield _connection_event("disconnected", str(exc))
                reconnecting = True
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.reconnect_max_seconds)
            finally:
                self._connection = None
                if heartbeat is not None:
                    heartbeat.cancel()
                    try:
                        await heartbeat
                    except (asyncio.CancelledError, ConnectionError, OSError):
                        pass
                if connection is not None:
                    await connection.close()


async def _heartbeat(connection: WebSocketConnection, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await connection.send("PING")


def normalize_market_message(payload: Any, received: datetime, arrival_counter: int) -> MarketEvent:
    if not isinstance(payload, dict):
        return _event("malformed", {"raw": payload}, received)
    event_type = payload.get("event_type") or payload.get("type")
    if not isinstance(event_type, str):
        return _event("malformed", dict(payload), received)
    normalized_type = {
        "book": "book_snapshot",
        "price_change": "book_delta",
        "last_trade_price": "last_trade",
        "tick_size_change": "tick_size_change",
        "market_resolved": "market_resolved",
        "new_market": "new_market",
    }.get(event_type, "unknown")
    if normalized_type != "unknown" and not _has_valid_structure(normalized_type, payload):
        return _event("malformed", dict(payload), received)
    raw = dict(payload)
    if normalized_type in {"book_snapshot", "book_delta"}:
        raw["local_arrival_counter"] = arrival_counter
    if normalized_type == "book_delta":
        raw["sequence_kind"] = "synthetic_local_arrival_only"
    return _event(normalized_type, raw, received)


def normalize_market_messages(payload: Any, received: datetime, first_arrival_counter: int) -> list[MarketEvent]:
    """Split a provider price-change batch into locally ordered deltas.

    The numbers are arrival order only. They cannot identify messages missed on
    the network, so reconnect always waits for another book snapshot.
    """
    if not isinstance(payload, dict) or (payload.get("event_type") or payload.get("type")) != "price_change":
        return [normalize_market_message(payload, received, first_arrival_counter)]
    changes = payload.get("price_changes") or payload.get("priceChanges") or []
    if not isinstance(changes, list) or not changes:
        return [normalize_market_message(payload, received, first_arrival_counter)]
    events = []
    for index, change in enumerate(changes):
        single_change_payload = dict(payload)
        single_change_payload["price_changes"] = [change]
        single_change_payload.pop("priceChanges", None)
        events.append(normalize_market_message(single_change_payload, received, first_arrival_counter + index))
    return events


def book_snapshot_from_event(event: MarketEvent) -> BookSnapshot:
    """Convert a documented `book` event to the initial local book state."""
    if event.event_type != "book_snapshot":
        raise ValueError("market event is not a book snapshot")
    raw = event.raw_payload
    asset_ids = _asset_ids(raw)
    if len(asset_ids) != 1:
        raise ValueError("book snapshot requires one outcome identifier")
    return BookSnapshot(
        token_id=asset_ids[0], sequence=raw["local_arrival_counter"],
        bids={level["price"]: level["size"] for level in raw.get("bids", [])},
        asks={level["price"]: level["size"] for level in raw.get("asks", [])},
    )


def book_deltas_from_event(event: MarketEvent) -> list[BookDelta]:
    """Convert price changes using a local ordering counter, never a provider sequence."""
    if event.event_type != "book_delta":
        raise ValueError("market event is not a book delta")
    counter = event.raw_payload.get("local_arrival_counter")
    if not isinstance(counter, int):
        raise TypeError("book delta has no local arrival counter")
    changes = event.raw_payload.get("price_changes") or event.raw_payload.get("priceChanges") or []
    return [
        BookDelta(
            token_id=str(change.get("asset_id") or change.get("assetId")), sequence=counter,
            side="bid" if str(change["side"]).upper() == "BUY" else "ask",
            price=change["price"], size=change["size"],
        )
        for change in changes
    ]


def _event(event_type: str, raw: dict[str, Any], received: datetime) -> MarketEvent:
    return MarketEvent(
        event_type=event_type,
        raw_payload=raw,
        provider_timestamp=_provider_timestamp(raw.get("timestamp"), received),
        received_timestamp=received,
        source="polymarket.market_ws",
        schema_version="public-market-ws-v1",
        event_id=_event_id(raw),
    )


def _event_id(raw: dict[str, Any]) -> str | None:
    """Scalar provider ids are stringified; containers are dropped as unusable."""
    value = raw.get("hash") or raw.get("transaction_hash") or raw.get("transactionHash")
    if isinstance(value, (str, int, float, bool)):
        return str(value)
    return None


def _connection_event(state: str, detail: str | None = None) -> MarketEvent:
    now = datetime.now(UTC)
    raw: dict[str, Any] = {"state": state}
    if detail:
        raw["detail"] = detail
    return MarketEvent(event_type="connection_state", raw_payload=raw, provider_timestamp=now, received_timestamp=now, source="polymarket.market_ws", schema_version="public-market-ws-v1")


def _provider_timestamp(value: Any, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        try:
            return datetime.fromtimestamp(int(value) / 1000, UTC)
        except (OverflowError, OSError, ValueError, TypeError):
            return fallback
    try:
        return datetime.fromisoformat(str(value)).astimezone(UTC)
    except ValueError:
        return fallback


def _market_from_provider(raw: dict[str, Any]) -> Market | None:
    if not isinstance(raw, dict):
        return None
    try:
        outcomes = _list_field(raw.get("outcomes"))
        token_ids = _list_field(raw.get("clobTokenIds")) or _list_field(raw.get("positionIds"))
        if not token_ids and isinstance(raw.get("outcomes"), dict):
            values = raw["outcomes"]
            if not all(isinstance(values.get(name), dict) for name in ("yes", "no")):
                return None
            outcomes = ["Yes", "No"]
            token_ids = [values[name].get("tokenId") or values[name].get("positionId") for name in ("yes", "no")]
        if len(token_ids) != 2 or any(value is None for value in token_ids):
            return None
        fee_schedule = _fee_schedule(raw)
        return Market(
            market_id=str(raw["id"]), token_ids=[str(value) for value in token_ids], outcomes=[str(value) for value in outcomes],
            title=str(raw.get("question") or raw.get("title") or raw.get("slug") or raw["id"]),
            rules=str(raw.get("description") or "provider rules unavailable"),
            resolution_source=str(raw.get("resolutionSource") or raw.get("resolution_source") or "provider resolution source unavailable"),
            tick_size=raw.get("tickSize") or raw.get("tick_size"),
            minimum_size=raw.get("minimumOrderSize") or raw.get("minimum_order_size"),
            fee_schedule=fee_schedule, status="open", asset=_asset_from_text(raw),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _fee_schedule(raw: dict[str, Any]) -> FeeSchedule | None:
    bps = _usable_fee_bps(raw)
    if bps is None:
        return None
    rate = Decimal(str(bps)) / Decimal(10000)
    return FeeSchedule(rate=str(rate), formula="shares * rate * p * (1-p)", metadata={"version": f"provider:{bps}"})


def _usable_fee_bps(raw: dict[str, Any]) -> Any | None:
    """First fee key holding a finite Decimal; empty/absent keys fall through."""
    for key in ("feeRateBps", "fee_rate_bps"):
        value = raw.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        try:
            number = Decimal(str(value))
        except InvalidOperation:
            continue
        if not number.is_finite():
            return None
        return value
    return None


def _has_value(payload: Any, *keys: str) -> bool:
    return isinstance(payload, dict) and any(payload.get(key) is not None for key in keys)


def _has_all_values(payload: Any, *keys: str) -> bool:
    return isinstance(payload, dict) and all(payload.get(key) is not None for key in keys)


_PROBABILITY_PRICE = TypeAdapter(ProbabilityPrice)
_POSITIVE_DECIMAL = TypeAdapter(PositiveDecimal)
_NON_NEGATIVE_DECIMAL = TypeAdapter(NonNegativeDecimal)


def _is_valid_decimal(value: Any, adapter: TypeAdapter) -> bool:
    try:
        adapter.validate_python(value)
    except ValidationError:
        return False
    return True


def _valid_book_level(level: Any) -> bool:
    return (
        _has_all_values(level, "price", "size")
        and _is_valid_decimal(level["price"], _PROBABILITY_PRICE)
        and _is_valid_decimal(level["size"], _POSITIVE_DECIMAL)
    )


def _valid_price_change(change: Any) -> bool:
    return (
        _has_value(change, "asset_id", "assetId")
        and _has_all_values(change, "price", "size", "side")
        and _is_valid_decimal(change["price"], _PROBABILITY_PRICE)
        and _is_valid_decimal(change["size"], _NON_NEGATIVE_DECIMAL)
    )


def _has_valid_structure(normalized_type: str, payload: dict[str, Any]) -> bool:
    """Check a message against the venue's documented market-feed schema.

    The field lists are pinned to Polymarket's published message shapes;
    numerics are only checked for Decimal parseability and domain range.
    Domain models still own strict validation when events are converted
    downstream.
    """
    if normalized_type == "book_snapshot":
        bids = payload.get("bids")
        asks = payload.get("asks")
        return (
            _has_value(payload, "asset_id", "assetId")
            and isinstance(bids, list) and isinstance(asks, list)
            and all(_valid_book_level(level) for level in [*bids, *asks])
        )
    if normalized_type == "book_delta":
        changes = payload.get("price_changes") or payload.get("priceChanges") or []
        return (
            isinstance(changes, list) and bool(changes)
            and all(_valid_price_change(change) for change in changes)
        )
    if normalized_type == "last_trade":
        return _has_value(payload, "asset_id", "assetId") and _has_value(payload, "price")
    if normalized_type == "tick_size_change":
        return _has_all_values(payload, "old_tick_size", "new_tick_size")
    if normalized_type == "new_market":
        assets_ids = payload.get("assets_ids")
        return _has_value(payload, "id") and isinstance(assets_ids, list) and bool(assets_ids)
    if normalized_type == "market_resolved":
        return _has_all_values(payload, "market", "winning_asset_id")
    return True


def _list_field(value: Any) -> list[Any]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, RecursionError):
            return []
    return value if isinstance(value, list) else []


def _asset_from_text(raw: dict[str, Any]) -> str | None:
    text = " ".join(str(raw.get(key, "")) for key in ("question", "title", "slug")).upper()
    for asset, name in {"BTC": "BITCOIN", "ETH": "ETHEREUM", "SOL": "SOLANA", "XRP": "XRP", "DOGE": "DOGE", "HYPE": "HYPE", "BNB": "BNB"}.items():
        if asset in text or name in text:
            return asset
    return None


def _is_target_market(raw: dict[str, Any], market: Market, requested: set[str]) -> bool:
    text = " ".join(str(raw.get(key, "")) for key in ("question", "title", "slug", "duration")).lower()
    return market.asset in requested and "up or down" in text and ("5m" in text or "5-minute" in text or "5 minutes" in text)


def _asset_ids(raw: dict[str, Any]) -> list[str]:
    asset_id = raw.get("asset_id") or raw.get("assetId")
    if asset_id:
        return [str(asset_id)]
    changes = raw.get("price_changes") or raw.get("priceChanges") or []
    if not isinstance(changes, list):
        return []
    return [str(change.get("asset_id") or change.get("assetId"))
            for change in changes
            if isinstance(change, dict) and (change.get("asset_id") or change.get("assetId"))]
