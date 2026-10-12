from decimal import Decimal

from prediction_engine.memecoin.edge.rug import RUG_TAG, TWO_64, entry_draw, rugged

RATES = (Decimal("0.005"), Decimal("0.02"), Decimal("0.05"))


def test_entry_draw_is_deterministic_and_matches_the_documented_hash():
    import hashlib

    expected = int.from_bytes(hashlib.sha256(f"7|{RUG_TAG}|breakout|signal|mintA|123".encode()).digest()[:8], "big")
    assert entry_draw(7, "signal", "breakout", "mintA", 123) == expected
    assert entry_draw(7, "signal", "breakout", "mintA", 123) == entry_draw(7, "signal", "breakout", "mintA", 123)


def test_every_hashed_field_changes_the_draw():
    base = entry_draw(7, "signal", "breakout", "mintA", 123)
    others = {
        entry_draw(8, "signal", "breakout", "mintA", 123),
        entry_draw(7, "shadow", "breakout", "mintA", 123),
        entry_draw(7, "signal", "dip", "mintA", 123),
        entry_draw(7, "signal", "breakout", "mintB", 123),
        entry_draw(7, "signal", "breakout", "mintA", 124),
    }
    assert base not in others and len(others) == 5


def test_thresholds_are_nested():
    for slot in range(4000):
        d = entry_draw(1, "shadow", "dip", "m", slot)
        low, mid, high = (rugged(d, r) for r in RATES)
        assert (not low) or mid
        assert (not mid) or high


def test_frequency_tracks_the_rate_with_a_fixed_seed():
    n = 20000
    draws = [entry_draw(20261012, "signal", "breakout", f"mint{i}", i) for i in range(n)]
    for rate, tol in ((Decimal("0.02"), 0.006), (Decimal("0.05"), 0.01)):
        freq = sum(rugged(d, rate) for d in draws) / n
        assert abs(freq - float(rate)) < tol


def test_rugged_edges_are_exact():
    assert not rugged(0, Decimal(0))
    assert rugged(0, Decimal("0.005"))
    assert rugged(TWO_64 - 1, Decimal(1))
    cut = TWO_64 // 4
    assert rugged(cut - 1, Decimal("0.25")) and not rugged(cut, Decimal("0.25"))
