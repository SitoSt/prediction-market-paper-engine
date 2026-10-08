"""Read-only PolyBolt reference price and TWAP feed.

This adapter only reads authenticated reference prices. It contains no order,
signing, or private-key paths. Provider symbol mapping lives here so strategy
code never touches provider-native symbol names.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from pydantic import SecretStr

from prediction_engine.config import ReferenceFeedSettings
from prediction_engine.domain import (
    ReferenceFeedAvailability,
    ReferenceFeedDiagnostic,
    ReferencePrice,
)
from prediction_engine.venues.polymarket import WebSocketConnection, WebSocketTransport

REFERENCE_WS_URL = "wss://ws-live-v2.polymarket.com/ws"
REFERENCE_PROVIDER = "polybolt"
REFERENCE_SOURCE = "polybolt.ws-live-v2"
TWAP_WINDOW_SECONDS = 60
AUTH_RID = "a1"
SUBSCRIBE_RID = "s1"
MAX_REFERENCE_PRICE = Decimal("1e15")

MISSING_CREDENTIALS_REASON = "reference feed credentials are not configured"
AUTH_WAIT_REASON = "waiting for provider authentication"
AUTH_REJECTED_REASON = "provider rejected reference feed authentication"
AUTH_TIMEOUT_REASON = "authentication was not confirmed before timeout"
AUTH_CLOSED_REASON = "connection closed before authentication completed"
DISCONNECTED_REASON = "connection lost; reconnecting"
CLOSED_REASON = "provider closed the connection"
READ_TIMEOUT_REASON = "no data received before read timeout"
PROVIDER_ERROR_REASON = "provider reported an error"

REFERENCE_SYMBOL_MAP: dict[str, str] = {
    "BTC": "btcusd",
    "ETH": "ethusd",
    "SOL": "solusd",
    "XRP": "xrpusd",
    "DOGE": "dogeusd",
    "HYPE": "hypeusd",
    "BNB": "bnbusd",
}

_PROVIDER_TO_INTERNAL = {provider.upper(): asset for asset, provider in REFERENCE_SYMBOL_MAP.items()}


def provider_symbol(symbol: str) -> str:
    """Map an internal asset ticker to the provider's canonical symbol.

    Symbols already in the provider's exact form pass through unchanged, so
    callers may mix internal tickers (``BTC``) and provider symbols
    (``ethusd``); anything else is rejected.
    """
    normalized = str(symbol).strip()
    provider = REFERENCE_SYMBOL_MAP.get(normalized.upper())
    if provider is not None:
        return provider
    if normalized in set(REFERENCE_SYMBOL_MAP.values()):
        return normalized
    raise ValueError(f"unsupported reference symbol: {symbol!r}")


@dataclass(frozen=True)
class ReferenceCredentials:
    """Read-only PolyBolt credentials. Values stay wrapped so repr never exposes them."""

    api_key: SecretStr
    api_secret: SecretStr
    api_passphrase: SecretStr


def credentials_from_settings(settings: ReferenceFeedSettings) -> ReferenceCredentials | None:
    """Build credentials only when the full read-only triple is configured."""
    if settings.api_key and settings.api_secret and settings.api_passphrase:
        return ReferenceCredentials(
            api_key=settings.api_key,
            api_secret=settings.api_secret,
            api_passphrase=settings.api_passphrase,
        )
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _auth_frame(credentials: ReferenceCredentials) -> str:
    """Single place the credential values are read for the wire; never stored or logged."""
    return json.dumps({
        "op": "auth",
        "rid": AUTH_RID,
        "auth": {
            "apiKey": credentials.api_key.get_secret_value(),
            "secret": credentials.api_secret.get_secret_value(),
            "passphrase": credentials.api_passphrase.get_secret_value(),
        },
    })


def _subscribe_frame(provider_symbols: Sequence[str]) -> str:
    subscriptions: list[dict[str, Any]] = []
    for symbol in provider_symbols:
        subscriptions.append({"channel": "price.crypto", "filter": {"symbol": symbol}})
        subscriptions.append({
            "channel": "price.crypto.twap",
            "filter": {"symbol": symbol, "window_seconds": TWAP_WINDOW_SECONDS},
        })
    return json.dumps({"op": "subscribe", "rid": SUBSCRIBE_RID, "subscriptions": subscriptions})


def _provider_symbols(symbols: Sequence[str]) -> list[str]:
    if not symbols:
        raise ValueError("at least one reference symbol is required")
    mapped: list[str] = []
    for symbol in symbols:
        provider = provider_symbol(symbol)
        if provider not in mapped:
            mapped.append(provider)
    return mapped


def _redact(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, str):
        for secret in sorted((item for item in secrets if item), key=len, reverse=True):
            value = value.replace(secret, "[redacted]")
        return value
    if isinstance(value, dict):
        return {
            (key if not isinstance(key, str) else _redact(key, secrets)): _redact(item, secrets)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item, secrets) for item in value]
    return value


def _diagnostic(event_type: str, payload: Any, observed_at: datetime, detail: str | None = None) -> ReferenceFeedDiagnostic:
    if not isinstance(payload, dict):
        payload = {"raw": payload}
    return ReferenceFeedDiagnostic(event_type=event_type, detail=detail, payload=payload, observed_at=observed_at)


def _price_value(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        price = Decimal(str(value))
    except InvalidOperation:
        return None
    if not price.is_finite() or price <= 0 or price > MAX_REFERENCE_PRICE:
        return None
    return price


def _epoch_milliseconds(value: float) -> datetime | None:
    try:
        return datetime.fromtimestamp(value / 1000, UTC)
    except (OverflowError, OSError, ValueError, TypeError):
        return None


def _provider_timestamp(value: Any) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return _epoch_milliseconds(value)
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            try:
                return _epoch_milliseconds(int(text))
            except (OverflowError, OSError, ValueError, TypeError):
                return None
        try:
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                return None
            return parsed.astimezone(UTC)
        except (OverflowError, OSError, ValueError, TypeError):
            return None
    return None


def _value_kind(topic: Any) -> str | None:
    if topic == "prices.crypto":
        return "spot"
    if topic == "prices.crypto.twap":
        return "twap"
    return None


def _build_price(symbol: str, value_kind: str, fields: dict[str, Any], received: datetime, is_snapshot: bool) -> ReferencePrice | None:
    price_value = _price_value(fields.get("value"))
    provider_timestamp = _provider_timestamp(fields.get("timestamp"))
    if price_value is None or provider_timestamp is None:
        return None
    return ReferencePrice(
        symbol=symbol,
        provider=REFERENCE_PROVIDER,
        source=REFERENCE_SOURCE,
        value_kind=value_kind,  # type: ignore[arg-type]
        price=price_value,
        provider_timestamp=provider_timestamp,
        received_timestamp=received,
        is_snapshot=is_snapshot,
    )


def _prices_from_body(symbol: str, value_kind: str, message_type: str, body: dict[str, Any], received: datetime) -> list[ReferencePrice] | None:
    if message_type == "update":
        price = _build_price(symbol, value_kind, body, received, is_snapshot=False)
        return None if price is None else [price]
    data = body.get("data")
    if not isinstance(data, list) or not data:
        return None
    prices: list[ReferencePrice] = []
    for entry in data:
        if not isinstance(entry, dict):
            return None
        price = _build_price(symbol, value_kind, entry, received, is_snapshot=True)
        if price is None:
            return None
        prices.append(price)
    return prices


def normalize_reference_messages(payload: Any, received: datetime) -> list[ReferencePrice | ReferenceFeedDiagnostic]:
    """Turn one provider frame into normalized prices and retained diagnostics.

    Every provider-controlled value is guarded: unusable input yields a
    diagnostic instead of raising, so hostile frames can never stop the feed.
    """
    if isinstance(payload, list):
        items: list[ReferencePrice | ReferenceFeedDiagnostic] = []
        for element in payload:
            items.extend(normalize_reference_messages(element, received))
        return items
    if not isinstance(payload, dict):
        return [_diagnostic("malformed", payload, received)]
    if "op" in payload:
        if payload.get("op") == "error":
            return [_diagnostic("provider_error", payload, received, detail="provider reported an error")]
        return [_diagnostic("unknown_message", payload, received)]
    if "topic" not in payload:
        return [_diagnostic("malformed", payload, received)]
    value_kind = _value_kind(payload.get("topic"))
    if value_kind is None:
        return [_diagnostic("unknown_message", payload, received)]
    message_type = payload.get("type")
    if not isinstance(message_type, str) or message_type not in {"subscribe", "update"}:
        return [_diagnostic("unknown_message", payload, received)]
    body = payload.get("payload")
    if not isinstance(body, dict):
        return [_diagnostic("malformed", payload, received)]
    raw_symbol = body.get("symbol")
    if not isinstance(raw_symbol, str) or not raw_symbol:
        return [_diagnostic("malformed", payload, received)]
    symbol = _PROVIDER_TO_INTERNAL.get(raw_symbol.strip().upper())
    if symbol is None:
        return [_diagnostic("unknown_message", payload, received)]
    prices = _prices_from_body(symbol, value_kind, message_type, body, received)
    if prices is None:
        return [_diagnostic("malformed", payload, received)]
    results: list[ReferencePrice | ReferenceFeedDiagnostic] = list(prices)
    dropped = payload.get("dropped")
    if isinstance(dropped, int) and not isinstance(dropped, bool) and dropped > 0:
        results.append(_diagnostic("dropped_messages", payload, received, detail=f"provider dropped {dropped} messages"))
    return results


def _price_summary(price: ReferencePrice) -> dict[str, Any]:
    return {
        "symbol": price.symbol,
        "value_kind": price.value_kind,
        "price": str(price.price),
        "provider_timestamp": price.provider_timestamp.isoformat(),
    }


async def _heartbeat(connection: WebSocketConnection, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        await connection.send("PING")


class ReferencePriceFeed:
    """Authenticated PolyBolt spot and TWAP price stream.

    ``subscribe`` yields only prices that pass freshness and ordering checks;
    everything rejected or observed on the connection is retained in
    ``diagnostics`` and reflected in ``availability`` so dependent strategies
    can disable themselves while unrelated collection continues.
    """

    def __init__(
        self,
        transport: WebSocketTransport,
        *,
        credentials: ReferenceCredentials | None = None,
        reconnect_initial_seconds: float = 1,
        reconnect_max_seconds: float = 30,
        auth_timeout_seconds: float = 10,
        read_timeout_seconds: float = 30,
        heartbeat_seconds: float = 10,
        max_price_age_seconds: float = 30,
        # Reject provider timestamps more than five minutes ahead of receipt so a
        # future-dated stamp cannot wedge the ordering gate; tolerate normal skew.
        max_future_skew_seconds: float = 300,
        max_diagnostics: int = 1000,
        url: str = REFERENCE_WS_URL,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self.transport = transport
        self.credentials = credentials
        self.reconnect_initial_seconds = reconnect_initial_seconds
        self.reconnect_max_seconds = reconnect_max_seconds
        self.auth_timeout_seconds = auth_timeout_seconds
        self.read_timeout_seconds = read_timeout_seconds
        self.heartbeat_seconds = heartbeat_seconds
        self.max_price_age_seconds = max_price_age_seconds
        self.max_future_skew_seconds = max_future_skew_seconds
        self.url = url
        self._clock = clock
        self._diagnostics: deque[ReferenceFeedDiagnostic] = deque(maxlen=max_diagnostics)
        self._last_accepted: dict[tuple[str, str], datetime] = {}
        initial_reason = AUTH_WAIT_REASON if credentials is not None else MISSING_CREDENTIALS_REASON
        self._availability = ReferenceFeedAvailability(available=False, reason=initial_reason, since=clock())

    @property
    def availability(self) -> ReferenceFeedAvailability:
        return self._availability

    @property
    def diagnostics(self) -> list[ReferenceFeedDiagnostic]:
        return list(self._diagnostics)

    async def subscribe(self, symbols: Sequence[str]) -> AsyncIterator[ReferencePrice]:
        provider_symbols = _provider_symbols(symbols)
        if self.credentials is None:
            self._record(_diagnostic("missing_credentials", {}, self._clock(), detail=MISSING_CREDENTIALS_REASON))
            return
        delay = self.reconnect_initial_seconds
        while True:
            connection: WebSocketConnection | None = None
            heartbeat: asyncio.Task[None] | None = None
            try:
                connection = await self.transport.connect(self.url)
                self._record(_diagnostic("connection_state", {"state": "connected"}, self._clock()))
                if not await self._authenticate(connection):
                    return
                # Ordering memory is per connection: after a reconnect the provider
                # may replay historical snapshots or run a shifted clock, so
                # pre-disconnect timestamps would wrongly reject the replay.
                # Freshness and future-skew checks still bound every price.
                self._last_accepted.clear()
                await connection.send(_subscribe_frame(provider_symbols))
                self._set_availability(True, None)
                heartbeat = asyncio.create_task(_heartbeat(connection, self.heartbeat_seconds))
                delay = self.reconnect_initial_seconds
                while True:
                    async with asyncio.timeout(self.read_timeout_seconds):
                        message = await connection.recv()
                    received = self._clock()
                    items = await self._frame_items(connection, message, received)
                    if items is None:
                        continue
                    for item in items:
                        if isinstance(item, ReferenceFeedDiagnostic):
                            if item.event_type == "provider_error":
                                # Post-auth provider errors concern the subscription;
                                # availability stays down until a fresh connection
                                # re-establishes it, even while prices keep flowing.
                                self._set_availability(False, PROVIDER_ERROR_REASON)
                            self._record(item)
                            continue
                        rejected = self._gate_price(item)
                        if rejected is not None:
                            self._record(rejected)
                            continue
                        yield item
            except StopAsyncIteration:
                self._set_availability(False, CLOSED_REASON)
                return
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                self._set_availability(False, DISCONNECTED_REASON)
                self._record(_diagnostic("connection_state", {"state": "disconnected"}, self._clock(), detail=READ_TIMEOUT_REASON))
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.reconnect_max_seconds)
            except (ConnectionError, OSError) as exc:
                self._set_availability(False, DISCONNECTED_REASON)
                self._record(_diagnostic("connection_state", {"state": "disconnected"}, self._clock(), detail=str(exc)))
                await asyncio.sleep(delay)
                delay = min(delay * 2, self.reconnect_max_seconds)
            finally:
                if heartbeat is not None:
                    heartbeat.cancel()
                    try:
                        await heartbeat
                    except (asyncio.CancelledError, ConnectionError, OSError):
                        pass
                if connection is not None:
                    await connection.close()

    async def _authenticate(self, connection: WebSocketConnection) -> bool:
        if self.credentials is None:
            return False
        await connection.send(_auth_frame(self.credentials))
        try:
            # One deadline covers the whole handshake so trickling junk frames
            # cannot keep the auth window open forever.
            async with asyncio.timeout(self.auth_timeout_seconds):
                while True:
                    message = await connection.recv()
                    received = self._clock()
                    items = await self._frame_items(connection, message, received)
                    if items is None:
                        continue
                    for item in items:
                        if isinstance(item, ReferenceFeedDiagnostic):
                            operation = item.payload.get("op")
                            if operation == "authed":
                                return True
                            if operation == "auth_error" or operation == "error":
                                self._set_availability(False, AUTH_REJECTED_REASON)
                                self._record(_diagnostic("auth_rejected", item.payload, received, detail=AUTH_REJECTED_REASON))
                                return False
                            self._record(item)
                        else:
                            self._record(_diagnostic(
                                "unknown_message",
                                {"symbol": item.symbol, "reason": "price message received before authentication completed"},
                                received,
                            ))
        except TimeoutError:
            self._set_availability(False, AUTH_TIMEOUT_REASON)
            self._record(_diagnostic("connection_state", {"state": "authentication_failed"}, self._clock(), detail=AUTH_TIMEOUT_REASON))
            return False
        except StopAsyncIteration:
            self._set_availability(False, AUTH_CLOSED_REASON)
            self._record(_diagnostic("connection_state", {"state": "authentication_failed"}, self._clock(), detail=AUTH_CLOSED_REASON))
            return False

    async def _frame_items(
        self, connection: WebSocketConnection, message: str | bytes, received: datetime,
    ) -> list[ReferencePrice | ReferenceFeedDiagnostic] | None:
        """Decode one frame; ``None`` means the frame was consumed without items."""
        if isinstance(message, bytes):
            try:
                message = message.decode("utf-8")
            except UnicodeDecodeError:
                raw_bytes = base64.b64encode(message).decode("ascii")
                return [_diagnostic("malformed", {"raw_bytes": raw_bytes}, received)]
        if not isinstance(message, str):
            return [_diagnostic("malformed", message, received)]
        text = message.strip()
        if text in {"PONG", "pong"}:
            return None
        if text in {"PING", "ping"}:
            await connection.send("PONG")
            return None
        try:
            payload = json.loads(message)
        except (TypeError, ValueError, RecursionError):
            payload = message
        try:
            return normalize_reference_messages(payload, received)
        except RecursionError:
            return [_diagnostic("malformed", {"raw": message}, received)]

    def _gate_price(self, price: ReferencePrice) -> ReferenceFeedDiagnostic | None:
        future_seconds = (price.provider_timestamp - price.received_timestamp).total_seconds()
        if future_seconds > self.max_future_skew_seconds:
            return _diagnostic(
                "future_price",
                _price_summary(price),
                price.received_timestamp,
                detail=(
                    f"{price.symbol} {price.value_kind} price is dated {future_seconds:g}s ahead of receipt "
                    f"(limit {self.max_future_skew_seconds:g}s)"
                ),
            )
        age_seconds = (price.received_timestamp - price.provider_timestamp).total_seconds()
        if age_seconds > self.max_price_age_seconds:
            return _diagnostic(
                "stale_price",
                _price_summary(price),
                price.received_timestamp,
                detail=f"{price.symbol} {price.value_kind} price is {age_seconds:g}s old (limit {self.max_price_age_seconds:g}s)",
            )
        key = (price.symbol, price.value_kind)
        previous = self._last_accepted.get(key)
        if previous is not None and price.provider_timestamp < previous:
            return _diagnostic(
                "out_of_order_price",
                _price_summary(price),
                price.received_timestamp,
                detail=(
                    f"{price.symbol} {price.value_kind} price timestamp {price.provider_timestamp.isoformat()} "
                    f"precedes last accepted {previous.isoformat()}"
                ),
            )
        self._last_accepted[key] = price.provider_timestamp
        return None

    def _set_availability(self, available: bool, reason: str | None) -> None:
        self._availability = ReferenceFeedAvailability(available=available, reason=reason, since=self._clock())

    def _secret_values(self) -> tuple[str, ...]:
        if self.credentials is None:
            return ()
        return (
            self.credentials.api_key.get_secret_value(),
            self.credentials.api_secret.get_secret_value(),
            self.credentials.api_passphrase.get_secret_value(),
        )

    def _record(self, diagnostic: ReferenceFeedDiagnostic) -> None:
        secrets = self._secret_values()
        try:
            payload = _redact(diagnostic.payload, secrets)
        except RecursionError:
            payload = {"error": "diagnostic payload omitted: nesting too deep"}
        # Detail is a plain string, so its redaction cannot recurse and must not
        # inherit the payload fallback, which would skip redaction entirely.
        detail = _redact(diagnostic.detail, secrets)
        self._diagnostics.append(ReferenceFeedDiagnostic(
            event_type=diagnostic.event_type,
            detail=detail,
            payload=payload,
            observed_at=diagnostic.observed_at,
        ))
