import dataclasses
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.edge.types import (
    EvalParams,
    LegResult,
    PositionResult,
    PositionStatus,
    UnseenPolicy,
)
from prediction_engine.memecoin.simulator import SimConfig


def test_unseen_policy_defaults_match_the_council():
    p = UnseenPolicy()
    assert (p.gap_slots, p.mode, p.surcharge) == (288, "surcharge", Decimal("0.30"))
    assert p.healthy_min_entry_fraction == Decimal("0.5")
    assert p.healthy_min_liquidity_usd == Decimal(50000)
    assert p.healthy_max_sell_impact == Decimal("0.15")


def test_position_status_values():
    assert [s.value for s in PositionStatus] == ["closed", "rejected", "open_at_end"]


def test_types_are_frozen_and_fields_match_the_contract():
    assert [f.name for f in dataclasses.fields(PositionResult)] == [
        "status", "reject_reason", "reasons", "entry_slot", "entry_at", "entry_price_usd", "exit_at", "size_sol",
        "pnl_sol", "ret", "ret_if_rugged", "cost_fee_sol", "cost_network_sol", "cost_impact_sol", "flags", "legs",
    ]
    assert [f.name for f in dataclasses.fields(LegResult)] == [
        "side", "reason", "slot", "at", "quantity", "usd_net", "sol_usd", "fee_usd", "fee_sol", "network_sol",
        "impact_sol",
    ]
    settings = MemecoinSettings()
    params = EvalParams(settings, SimConfig.from_settings(settings), "entry", UnseenPolicy(),
                        datetime(2026, 10, 12, tzinfo=UTC))
    with pytest.raises(dataclasses.FrozenInstanceError):
        params.rug_mode = "pool"  # type: ignore[misc]
