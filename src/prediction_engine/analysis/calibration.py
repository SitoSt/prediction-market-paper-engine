"""Calibration metrics for probability judgments: Brier score, log loss, reliability bins, ECE."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import asdict, dataclass

MIN_PAIRS = 100

Pair = tuple[float, int]


def _validate(pairs: Sequence[Pair]) -> None:
    for probability, outcome in pairs:
        if not 0.0 <= probability <= 1.0 or outcome not in (0, 1):
            raise ValueError(f"invalid (probability, outcome) pair: {(probability, outcome)!r}")


def brier_score(pairs: Sequence[Pair]) -> float | None:
    _validate(pairs)
    if not pairs:
        return None
    return sum((probability - outcome) ** 2 for probability, outcome in pairs) / len(pairs)


def log_loss(pairs: Sequence[Pair], eps: float = 1e-15) -> float | None:
    _validate(pairs)
    if not pairs:
        return None
    total = 0.0
    for probability, outcome in pairs:
        clipped = min(max(probability, eps), 1 - eps)
        total += -math.log(clipped if outcome == 1 else 1 - clipped)
    return total / len(pairs)


@dataclass(frozen=True)
class ReliabilityBin:
    lower: float
    upper: float
    count: int
    mean_predicted: float
    observed_frequency: float


def reliability_bins(pairs: Sequence[Pair], bins: int = 10) -> list[ReliabilityBin]:
    """Non-empty bins only. A probability of exactly 1 belongs to the last bin."""
    _validate(pairs)
    grouped: dict[int, list[Pair]] = {}
    for probability, outcome in pairs:
        index = min(int(probability * bins), bins - 1)
        grouped.setdefault(index, []).append((probability, outcome))
    result = []
    for index in sorted(grouped):
        items = grouped[index]
        result.append(ReliabilityBin(
            lower=index / bins, upper=(index + 1) / bins, count=len(items),
            mean_predicted=sum(p for p, _ in items) / len(items),
            observed_frequency=sum(o for _, o in items) / len(items),
        ))
    return result


def expected_calibration_error(bins: Sequence[ReliabilityBin]) -> float | None:
    total = sum(b.count for b in bins)
    if not total:
        return None
    return sum(b.count * abs(b.mean_predicted - b.observed_frequency) for b in bins) / total


def calibration_report(pairs: Sequence[Pair], bins: int = 10) -> dict:
    binned = reliability_bins(pairs, bins)
    caveats = [] if len(pairs) >= MIN_PAIRS else [
        f"only {len(pairs)} pairs (< {MIN_PAIRS}): calibration estimates are unreliable"
    ]
    return {
        "n": len(pairs), "brier": brier_score(pairs), "log_loss": log_loss(pairs),
        "ece": expected_calibration_error(binned), "bins": [asdict(b) for b in binned], "caveats": caveats,
    }
