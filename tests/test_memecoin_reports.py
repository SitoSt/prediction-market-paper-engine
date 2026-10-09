from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, raw_item
from test_memecoin_models import trade

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.replay import run_replay
from prediction_engine.memecoin.reports import (
    MIN_POSITIONS,
    build_meme_report,
    rug_sensitivity,
    summarize_trades,
)
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database

S = MemecoinSettings()


def position_trades(pid, buy_usd, sell_usd=None, *, mark=None, stuck=False, fee="0", nfee="0"):
    out = [trade(trade_id=f"{pid}-b", position_id=pid, side="buy", usd_amount=Decimal(buy_usd),
                 fee_usd=Decimal(fee), network_fee_usd=Decimal(nfee))]
    if sell_usd is not None:
        out.append(trade(trade_id=f"{pid}-s", position_id=pid, side="sell", usd_amount=Decimal(sell_usd),
                         fee_usd=Decimal(fee), network_fee_usd=Decimal(nfee)))
    if mark is not None or stuck:
        out.append(trade(trade_id=f"{pid}-m", position_id=pid, side="mark", status="marked",
                         usd_amount=Decimal(mark or 0), network_fee_usd=Decimal(0 if stuck else nfee),
                         reason="unsellable_at_end" if stuck else "open_at_end"))
    return out


def test_summary_matches_a_hand_calculation():
    trades = (
        position_trades("a", "10", "15")                    # +5
        + position_trades("b", "10", "4")                   # -6
        + position_trades("c", "10", mark="7")              # -3 marked
        + position_trades("d", "10", stuck=True)            # -10 stuck, rug-like
    )
    summary = summarize_trades(trades, S)
    assert summary["positions"] == {"opened": 4, "closed": 2, "open_marked": 1, "stuck": 1}
    assert summary["pnl"]["total"] == "-14"
    assert summary["pnl"]["mean"] == "-3.5"
    assert summary["pnl"]["best"] == "5" and summary["pnl"]["worst"] == "-10"
    assert summary["pnl"]["win_rate"] == "0.25"
    assert summary["pnl"]["worst_five"] == ["-10", "-6", "-3", "5"]
    assert summary["rug_like"] == 1


def test_costs_and_rejections_are_reported_and_rejected_trades_cost_nothing():
    trades = position_trades("a", "10", "12", fee="0.05", nfee="0.05")
    trades.append(trade(trade_id="r1", position_id="z", status="rejected", reason="slippage", quantity=Decimal(0)))
    trades.append(trade(trade_id="r2", position_id="y", status="rejected", reason="slippage", quantity=Decimal(0)))
    trades.append(trade(trade_id="r3", position_id="x", status="rejected", reason="insufficient_cash", quantity=Decimal(0)))
    summary = summarize_trades(trades, S)
    assert summary["costs"] == {"dex_fees": "0.10", "network_fees": "0.10"}
    assert summary["rejections"] == {"insufficient_cash": 1, "slippage": 2}
    assert summary["positions"]["opened"] == 1


def test_empty_summary_is_safe_and_caveated():
    summary = summarize_trades([], S)
    assert summary["positions"]["opened"] == 0
    assert summary["pnl"]["total"] == "0" and summary["pnl"]["mean"] is None and summary["pnl"]["win_rate"] is None
    assert any("positions" in caveat for caveat in summary["caveats"])


def test_caveats_flag_small_samples_days_and_never_report_sharpe():
    trades = position_trades("a", "10", "12")
    summary = summarize_trades(trades, S)
    joined = " ".join(summary["caveats"])
    assert f"{MIN_POSITIONS}" in joined and "UTC day" in joined and "sharpe" in joined.lower()
    assert "sharpe" not in {key.lower() for key in summary}
    many = []
    for i in range(MIN_POSITIONS):
        many += position_trades(f"p{i}", "10", "11")
    assert not any("only" in c and "positions" in c for c in summarize_trades(many, S)["caveats"])


def test_assumptions_always_state_the_rug_rate_and_the_pool_model():
    summary = summarize_trades([], MemecoinSettings(rug_rate=0.25, seed=9, latency_seconds=7))
    text = " ".join(summary["assumptions"])
    assert "0.25" in text and "unsellable" in text and "7" in text and "liquidity" in text and "seed 9" in text


@pytest.fixture
def source(tmp_path):
    database = Database.open(tmp_path / "memecoin.db")
    repo = SnapshotRepository(database)
    for pool in ("p1", "p2", "p3"):
        for seconds, price in [(0, "0.01"), (10, "0.01"), (30, "0.02"), (60, "0.02"), (90, "0.02")]:
            repo.append("solana", pool, "geckoterminal", NOW + timedelta(seconds=seconds), raw_item(pool, price=price))
    yield database
    database.close()


def test_build_report_from_a_replayed_run(tmp_path, source):
    settings = MemecoinSettings(rug_rate=0, max_slippage=0.5, max_open_positions=5)
    run_replay(settings, "new_pool_momentum", source, NOW - timedelta(hours=1), NOW + timedelta(hours=1),
               target_path=tmp_path / "r.db", run_id="meme-1")
    target = Database.open_readonly(tmp_path / "r.db")
    report = build_meme_report(target, "meme-1", settings)
    target.connection.close()
    assert report["run_id"] == "meme-1" and report["status"] == "completed"
    assert report["strategy"] == "meme:new_pool_momentum"
    assert report["positions"]["opened"] == 3 and report["positions"]["closed"] == 3
    assert Decimal(report["pnl"]["total"]) > 20


def test_unknown_run_raises(tmp_path):
    database = Database.open(tmp_path / "x.db")
    with pytest.raises(KeyError):
        build_meme_report(database, "missing", S)
    database.close()


def test_rug_sensitivity_lists_every_rate_in_request_order(source):
    settings = MemecoinSettings(max_slippage=0.5, max_open_positions=5)
    rows = rug_sensitivity(settings, "new_pool_momentum", source, NOW - timedelta(hours=1), NOW + timedelta(hours=1), [1.0, 0.0, 0.5])
    assert [row["rug_rate"] for row in rows] == [1.0, 0.0, 0.5]
    by_rate = {row["rug_rate"]: Decimal(row["total_pnl"]) for row in rows}
    assert by_rate[1.0] < by_rate[0.0], "every exit unsellable must cost more than none"
    assert all(set(row) == {"rug_rate", "positions", "stuck", "total_pnl", "worst", "rejections"} for row in rows)


def test_assumptions_declare_the_collection_coverage_bias():
    text = " ".join(summarize_trades([], MemecoinSettings(track_min_liquidity_usd=2500))["assumptions"])
    assert "2500" in text and "launch thin" in text


def test_sensitivity_rows_show_stuck_positions_and_rejections(source):
    settings = MemecoinSettings(max_slippage=0.5, max_open_positions=1)
    rows = rug_sensitivity(settings, "new_pool_momentum", source, NOW - timedelta(hours=1), NOW + timedelta(hours=1), [0.0, 1.0])
    assert all({"stuck", "rejections"} <= set(row) for row in rows)
    assert rows[0]["stuck"] == 0 and rows[1]["stuck"] >= 1
