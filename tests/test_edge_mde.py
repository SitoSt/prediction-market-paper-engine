import inspect
import random
from datetime import date, timedelta
from decimal import Decimal

import pytest

from prediction_engine.memecoin.edge.stats import is_inconclusive, mde_from_shadows

D0 = date(2026, 11, 1)


def shadows(rng: random.Random, days: int = 10, signals: int = 4, k: int = 20, scale: float = 0.1):
    return {
        (D0 + timedelta(days=d)).isoformat(): [
            [Decimal(str(round(rng.gauss(0, scale), 4))) for _ in range(k)] for _ in range(signals)
        ]
        for d in range(days)
    }


def test_mde_signature_has_no_signal_argument():
    params = inspect.signature(mde_from_shadows).parameters
    assert list(params) == ["shadow_returns", "seed", "bootstrap", "power_factor"]
    assert [p.kind for p in params.values()][1:] == [inspect.Parameter.KEYWORD_ONLY] * 3
    assert params["bootstrap"].default == 10000 and params["power_factor"].default == Decimal("3.1")


def test_mde_is_deterministic_and_order_invariant():
    data = shadows(random.Random(5))
    a = mde_from_shadows(data, seed=1, bootstrap=400)
    assert a == mde_from_shadows(data, seed=1, bootstrap=400)
    reordered = {k: [list(reversed(s)) for s in reversed(v)] for k, v in reversed(list(data.items()))}
    assert a == mde_from_shadows(reordered, seed=1, bootstrap=400)
    assert a != mde_from_shadows(data, seed=2, bootstrap=400)


def test_mde_known_cases():
    flat = {(D0 + timedelta(days=d)).isoformat(): [[Decimal("0.02")] * 20] for d in range(8)}
    assert mde_from_shadows(flat, seed=1, bootstrap=200) == Decimal(0)        # identical shadows: no noise
    base = shadows(random.Random(6), days=8, signals=3, k=5)
    doubled = {k: [[2 * r for r in s] for s in v] for k, v in base.items()}
    one = mde_from_shadows(base, seed=1, bootstrap=300)
    assert one > 0
    assert abs(mde_from_shadows(doubled, seed=1, bootstrap=300) - 2 * one) < Decimal("1e-25")   # scale equivariance (`2 * one` rounds at the global prec 28)
    assert abs(mde_from_shadows(base, seed=1, bootstrap=300, power_factor=Decimal("6.2")) - 2 * one) < Decimal("1e-25")


def test_mde_skips_signals_with_fewer_than_two_shadows_and_rejects_empty():
    with pytest.raises(ValueError):
        mde_from_shadows({}, seed=1, bootstrap=10)
    with pytest.raises(ValueError):
        mde_from_shadows({"2026-11-01": [[Decimal(1)]]}, seed=1, bootstrap=10)


def test_mde_scale_for_realistic_noise_is_a_few_points():
    data = shadows(random.Random(7), days=28, signals=18, k=20, scale=0.15)
    mde = mde_from_shadows(data, seed=20261012)               # default 10 000 resamples
    assert 0 < mde < Decimal("0.1")


def test_is_inconclusive_boundary_is_strict():
    assert is_inconclusive(Decimal("0.0301"))
    assert not is_inconclusive(Decimal("0.03"))
    assert is_inconclusive(Decimal("0.05"), Decimal("0.04"))
