"""Wire messages for the read-only web UI.

Money and quantities travel as the decimal text stored in SQLite; the browser formats them and never
recalculates. Timestamps are timezone-aware UTC.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, field_validator

MessageKind = Literal["portfolio", "position", "fill", "decision", "asset_tick", "pipeline_event", "health"]
Mode = Literal["live", "demo", "synthetic"]


class InvalidWireValue(ValueError):
    """A recorded value cannot be shown honestly; the row is skipped and counted, never repaired."""


def parse_timestamp(value: object) -> datetime:
    if not isinstance(value, str):
        raise InvalidWireValue(f"invalid timestamp: {value!r}")
    try:
        moment = datetime.fromisoformat(value)
    except ValueError as exc:
        raise InvalidWireValue(f"invalid timestamp: {value!r}") from exc
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise InvalidWireValue(f"timestamp without timezone: {value!r}")
    return moment.astimezone(UTC)


def decimal_text(value: object) -> str:
    """Validate a decimal and return it unchanged as text; money is never rounded or recomputed here."""
    if value is None or isinstance(value, (bool, float)):
        raise InvalidWireValue(f"money must be decimal text, got {value!r}")
    text = str(value)
    try:
        parsed = Decimal(text)
    except InvalidOperation as exc:
        raise InvalidWireValue(f"invalid decimal: {text!r}") from exc
    if not parsed.is_finite():
        raise InvalidWireValue(f"non-finite decimal: {text!r}")
    return text


class Message(BaseModel):
    """One event for the browser. `mode` says whether it is recorded data, a demo replay or synthetic."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: MessageKind
    ts: AwareDatetime
    source: str
    mode: Mode
    data: dict[str, Any]

    @field_validator("ts")
    @classmethod
    def _to_utc(cls, value: datetime) -> datetime:
        return value.astimezone(UTC)

    @field_validator("data")
    @classmethod
    def _no_floats(cls, value: dict[str, Any]) -> dict[str, Any]:
        def check(item: object, path: str) -> None:
            if isinstance(item, float):
                raise ValueError(f"money must be decimal text, found float at {path}")  # noqa: TRY004
            if isinstance(item, dict):
                for key, child in item.items():
                    check(child, f"{path}.{key}")
            elif isinstance(item, (list, tuple)):
                for index, child in enumerate(item):
                    check(child, f"{path}[{index}]")

        check(value, "data")
        return value

    def to_wire(self) -> dict[str, Any]:
        return self.model_dump(mode="json")
