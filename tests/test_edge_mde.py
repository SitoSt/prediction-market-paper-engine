"""The MDE of the net return: 3.1 standard errors by days, from the shadows alone."""

import inspect
import math
import random
from datetime import date, timedelta
from decimal import Decimal

from prediction_engine.memecoin.edge.stats import (
    day_ratio,
    is_inconclusive,
    mde_from_shadows,
)

D0 = date(2026, 11, 1)


def shadows(rng: random.Random, days: int = 10, signals: int = 4, scale: float = 0.1):
    return {(D0 + timedelta(days=d)).isoformat(): [Decimal(str(round(rng.gauss(0, scale), 4))) for _ in range(signals)]
            for d in range(days)}


def test_the_signature_has_no_signal_argument():
    params = inspect.signature(mde_from_shadows).parameters
    assert list(params) == ["shadow_returns", "power_factor"] and params["power_factor"].default == Decimal("3.1")


def test_it_is_the_factor_times_the_error_between_days():
    data = {(D0 + timedelta(days=2 * d)).isoformat(): [Decimal(d) / 100] * 3 for d in range(10)}      # no neighbouring days
    error = math.sqrt(sum((d / 100 - 0.045) ** 2 for d in range(10)) / 9 / 10)
    assert abs(float(mde_from_shadows(data)) - 3.1 * error) < 1e-12
    assert abs(mde_from_shadows(data, power_factor=Decimal("6.2")) - 2 * mde_from_shadows(data)) < Decimal("1e-25")


def ratio_error(values, step=1):
    return float(day_ratio({D0 + timedelta(days=step * i): [Decimal(str(v))] for i, v in enumerate(values)})[1])


def test_neighbouring_days_that_move_together_widen_the_error_and_never_narrow_it():
    together = [1, 1, 1, -1, -1, -1]                                              # sum of squares 6, neighbour products 3
    assert abs(ratio_error(together) - math.sqrt(6 / 5 * (6 + 2 * 3)) / 6) < 1e-12
    assert abs(ratio_error(together, step=2) - math.sqrt(6 / 5 * 6) / 6) < 1e-12        # a gap day: not neighbours
    alternating = [1, -1, 1, -1, 1, -1]                                           # a negative covariance is not subtracted
    assert ratio_error(alternating) == ratio_error(alternating, step=2)


def test_the_order_does_not_matter_and_identical_returns_have_no_noise():
    data = shadows(random.Random(5))
    assert mde_from_shadows(data) == mde_from_shadows({k: v[::-1] for k, v in reversed(list(data.items()))}) > 0
    assert mde_from_shadows({"2026-11-01": [Decimal("0.02")] * 3, "2026-11-02": [Decimal("0.02")]}) == 0


def test_fewer_than_two_days_give_no_mde():
    assert mde_from_shadows({}) is None and mde_from_shadows({"2026-11-01": [Decimal(1), Decimal(2)]}) is None
    assert day_ratio({D0: [Decimal(1)], D0 + timedelta(days=1): []}) is None                       # a day without entries is not a block


def test_is_inconclusive_boundary_is_strict():
    assert is_inconclusive(Decimal("0.0301")) and not is_inconclusive(Decimal("0.03"))
    assert is_inconclusive(Decimal("0.05"), Decimal("0.04"))
