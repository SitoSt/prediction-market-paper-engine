import math
from datetime import timedelta
from decimal import Decimal

import pytest
from memecoin_helpers import NOW, make_snapshot, raw_item

from prediction_engine.analysis.calibration import (
    MIN_PAIRS,
    brier_score,
    calibration_report,
    expected_calibration_error,
    log_loss,
    reliability_bins,
)
from prediction_engine.memecoin.judgments import (
    Judgment,
    JudgmentRepository,
    calibration_pairs,
)
from prediction_engine.memecoin.labels import Label, label_pool
from prediction_engine.memecoin.storage import SnapshotRepository
from prediction_engine.storage import Database


def test_brier_score_by_hand():
    assert brier_score([(1.0, 1), (0.0, 0)]) == 0
    assert brier_score([(0.5, 1), (0.5, 0)]) == 0.25
    assert brier_score([(0.8, 1), (0.8, 0)]) == pytest.approx((0.04 + 0.64) / 2)


def test_log_loss_by_hand_and_clipping():
    assert log_loss([(0.8, 1)]) == pytest.approx(-math.log(0.8))
    assert log_loss([(0.0, 1)]) == pytest.approx(-math.log(1e-15))      # clipped, never infinite
    assert math.isfinite(log_loss([(1.0, 0)]))


def test_empty_inputs_have_no_score():
    assert brier_score([]) is None and log_loss([]) is None
    assert reliability_bins([]) == []
    report = calibration_report([])
    assert report["n"] == 0 and report["brier"] is None and any("pairs" in c for c in report["caveats"])


def test_reliability_bins_and_expected_calibration_error():
    pairs = [(0.1, 0)] * 9 + [(0.1, 1)] + [(0.9, 1)] * 8 + [(0.9, 0)] * 2
    bins = reliability_bins(pairs, bins=10)
    low = next(b for b in bins if b.lower == pytest.approx(0.1))
    high = next(b for b in bins if b.lower == pytest.approx(0.9))
    assert low.count == 10 and low.observed_frequency == pytest.approx(0.1) and low.mean_predicted == pytest.approx(0.1)
    assert high.count == 10 and high.observed_frequency == pytest.approx(0.8)
    assert expected_calibration_error(bins) == pytest.approx((10 * 0.0 + 10 * 0.1) / 20)


def test_probability_one_falls_in_the_last_bin():
    bins = reliability_bins([(1.0, 1)], bins=10)
    assert len(bins) == 1 and bins[0].upper == pytest.approx(1.0)


def test_invalid_probabilities_are_rejected():
    with pytest.raises(ValueError):
        brier_score([(1.2, 1)])
    with pytest.raises(ValueError):
        brier_score([(0.5, 2)])


def test_report_warns_about_small_samples():
    report = calibration_report([(0.5, 1)] * 10)
    assert any(str(MIN_PAIRS) in c for c in report["caveats"])
    assert calibration_report([(0.5, i % 2) for i in range(MIN_PAIRS)])["caveats"] == []


def snaps(*specs):
    return [(i + 1, make_snapshot(at=at, price=price, liquidity=liq)) for i, (at, price, liq) in enumerate(specs)]


def test_forward_return_uses_the_first_snapshot_at_or_after_the_horizon():
    labels = label_pool(snaps((0, "0.01", "9000"), (100, "0.015", "9000"), (300, "0.02", "9000"), (400, "0.04", "9000")), 300)
    assert labels[0].forward_return_pct == Decimal(100)             # 0.01 -> 0.02 at t=300
    assert abs(labels[1].forward_return_pct - Decimal("166.6666666667")) < Decimal("0.0001")   # 0.015 -> 0.04 at t=400
    assert labels[2].forward_return_pct is None and labels[3].forward_return_pct is None
    assert [label.snapshot_id for label in labels] == [1, 2, 3, 4]


def test_rug_label_flags_a_liquidity_collapse_inside_the_horizon():
    labels = label_pool(snaps((0, "0.01", "10000"), (60, "0.001", "2000"), (600, "0.0005", "500")), 300)
    assert labels[0].rug is True and labels[0].forward_return_pct == Decimal(-95)
    assert labels[1].rug is True       # 2000 -> 500 later, still inside the available part of the horizon


def test_no_rug_when_liquidity_holds():
    labels = label_pool(snaps((0, "0.01", "10000"), (120, "0.011", "9000"), (400, "0.012", "9500")), 300)
    assert labels[0].rug is False


def test_labels_never_look_backwards():
    labels = label_pool(snaps((0, "0.01", "1000"), (60, "0.01", "10000")), 30)
    assert labels[0].rug is False, "a liquidity increase later is not a rug"


@pytest.fixture
def database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    yield db
    db.close()


def test_judgments_round_trip_and_join_with_labels(database):
    snapshot_id = SnapshotRepository(database).append("solana", "a", "gt", NOW, raw_item("a"))
    repo = JudgmentRepository(database)
    first = Judgment(
        snapshot_id=snapshot_id, model="jev-latest", model_version="jev-1.13.0", state_hash="abc",
        questions={"rug": {"type": "noul"}}, answers={"rug": {"type": "noul", "probability": 0.8}},
        latency_ms=120, computed_at=NOW + timedelta(hours=1),
    )
    other = first.model_copy(update={"model": "other", "answers": {"rug": {"type": "noul", "probability": 0.1}}})
    repo.record(first)
    repo.record(other)

    loaded = repo.for_model("jev-latest", "jev-1.13.0")
    assert loaded == [first]

    labels = {snapshot_id: Label(snapshot_id, 300, Decimal(-90), True)}
    assert calibration_pairs(loaded, labels, "rug", lambda label: label.rug) == [(0.8, 1)]
    assert calibration_pairs(loaded, {}, "rug", lambda label: label.rug) == []
    assert calibration_pairs(loaded, labels, "missing", lambda label: label.rug) == []
    assert calibration_pairs(loaded, labels, "rug", lambda label: None) == []


def test_choice_answers_are_not_treated_as_noul_pairs(database):
    snapshot_id = SnapshotRepository(database).append("solana", "a", "gt", NOW, raw_item("a"))
    judgment = Judgment(
        snapshot_id=snapshot_id, model="m", model_version="1", state_hash="h", questions={},
        answers={"regime": {"type": "choice", "probabilities": {"up": 0.6, "down": 0.4}}},
        computed_at=NOW,
    )
    labels = {snapshot_id: Label(snapshot_id, 300, Decimal(5), False)}
    assert calibration_pairs([judgment], labels, "regime", lambda label: True) == []
