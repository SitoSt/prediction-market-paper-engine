import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from prediction_engine.web.messages import (
    InvalidWireValue,
    Message,
    decimal_text,
    parse_timestamp,
)

NOW = datetime(2026, 10, 11, 12, tzinfo=UTC)


def test_decimal_text_keeps_the_recorded_text_verbatim():
    assert decimal_text("0.4000") == "0.4000"
    assert decimal_text(3) == "3"
    assert decimal_text("1E-7") == "1E-7"


@pytest.mark.parametrize("bad", [None, True, 0.1, "abc", "NaN", "Infinity", ""])
def test_decimal_text_rejects_values_that_cannot_be_shown_honestly(bad):
    with pytest.raises(InvalidWireValue):
        decimal_text(bad)


def test_parse_timestamp_accepts_offsets_and_z_and_returns_utc():
    assert parse_timestamp("2026-10-11T15:06:48.066919+00:00") == datetime(2026, 10, 11, 15, 6, 48, 66919, tzinfo=UTC)
    assert parse_timestamp("2026-10-11T12:00:00Z") == NOW
    assert parse_timestamp("2026-10-11T14:00:00+02:00") == NOW


@pytest.mark.parametrize("bad", ["2026-10-11T12:00:00", "yesterday", None, 12])
def test_parse_timestamp_rejects_naive_and_invalid(bad):
    with pytest.raises(InvalidWireValue):
        parse_timestamp(bad)


def test_message_serialises_money_as_text_and_time_as_iso():
    message = Message(kind="fill", ts=NOW, source="paper", mode="live", data={"price": "0.10"})
    wire = json.loads(json.dumps(message.to_wire()))
    assert wire["data"]["price"] == "0.10"
    assert wire["ts"].startswith("2026-10-11T12:00:00")
    assert wire["mode"] == "live" and wire["kind"] == "fill"


def test_message_rejects_naive_time_unknown_kind_and_extra_fields():
    with pytest.raises(ValidationError):
        Message(kind="fill", ts=datetime(2026, 10, 11, 12), source="paper", mode="live", data={})  # noqa: DTZ001
    with pytest.raises(ValidationError):
        Message(kind="order", ts=NOW, source="paper", mode="live", data={})
    with pytest.raises(ValidationError):
        Message(kind="fill", ts=NOW, source="paper", mode="live", data={}, extra="x")


def test_message_rejects_floats_anywhere_in_data():
    for data in ({"price": 1.5}, {"a": {"b": [1, {"c": 0.1}]}}, {"a": [2.0]}):
        with pytest.raises(ValidationError):
            Message(kind="asset_tick", ts=datetime(2026, 10, 11, tzinfo=UTC), source="s", mode="demo", data=data)
    ok = Message(kind="asset_tick", ts=datetime(2026, 10, 11, tzinfo=UTC), source="s", mode="demo",
                 data={"price": "1.5", "n": 3, "flag": True, "none": None, "l": ["x", 1]})
    assert ok.data["price"] == "1.5"


def test_message_normalises_timestamp_to_utc():
    from datetime import timedelta, timezone
    local = datetime(2026, 10, 11, 14, tzinfo=timezone(timedelta(hours=2)))
    message = Message(kind="health", ts=local, source="s", mode="demo", data={})
    assert message.ts.utcoffset() == timedelta(0) and message.ts.hour == 12
    assert message.to_wire()["ts"].endswith(("Z", "+00:00"))
