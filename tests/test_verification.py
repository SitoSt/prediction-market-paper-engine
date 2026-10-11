from datetime import UTC, datetime, timedelta

from prediction_engine.config import MemecoinSettings
from prediction_engine.memecoin.secondary import SecondaryResult, SecondaryStatus
from prediction_engine.memecoin.verification import PoolWatch, Verifier, VerifyState

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)
S = MemecoinSettings(verification_window_seconds=1800, verification_backoff_seconds=60, miss_threshold=3)
ALIVE = SecondaryResult(SecondaryStatus.ALIVE, 5000.0)
DEAD = SecondaryResult(SecondaryStatus.DEAD, 0.0)
DOWN = SecondaryResult(SecondaryStatus.UNAVAILABLE)


def at(s):
    return T0 + timedelta(seconds=s)


def missing(verifier, watch, n, start=0):
    for i in range(n):
        verifier.primary(watch, False, at(start + i * 30))


def test_three_consecutive_misses_start_verification_and_two_do_not():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    missing(verifier, watch, 2)
    assert watch.state is VerifyState.MISSING
    missing(verifier, watch, 1, 60)
    assert watch.state is VerifyState.VERIFYING and watch.verify_started == at(60)


def test_a_sighting_resets_the_count_and_any_state():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    missing(verifier, watch, 3)
    verifier.secondary(watch, DEAD, at(100))
    assert verifier.primary(watch, True, at(130)) is VerifyState.SEEN
    assert (watch.consecutive_misses, watch.verify_started, watch.dead_since) == (0, None, None)
    missing(verifier, watch, 2, 200)
    assert watch.state is VerifyState.MISSING


def test_dead_needs_dead_verdicts_across_the_whole_window():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    missing(verifier, watch, 3)
    assert verifier.secondary(watch, DEAD, at(100)) is VerifyState.VERIFYING
    assert verifier.secondary(watch, DEAD, at(1000)) is VerifyState.VERIFYING
    assert verifier.secondary(watch, DEAD, at(1900)) is VerifyState.DEAD_CONFIRMED          # 1800 s after the first DEAD


def test_an_alive_verdict_clears_the_dead_clock():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    missing(verifier, watch, 3)
    verifier.secondary(watch, DEAD, at(100))
    verifier.secondary(watch, ALIVE, at(900))
    assert watch.dead_since is None
    assert verifier.secondary(watch, DEAD, at(2000)) is VerifyState.VERIFYING


def test_sources_down_for_the_whole_window_is_indeterminate_never_dead():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    missing(verifier, watch, 3)
    assert verifier.secondary(watch, DOWN, at(100)) is VerifyState.VERIFYING
    assert verifier.secondary(watch, DOWN, at(2000)) is VerifyState.INDETERMINATE


def test_unavailable_does_not_erase_earlier_dead_evidence_but_does_not_confirm_it_either():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    missing(verifier, watch, 3)
    verifier.secondary(watch, DEAD, at(100))
    assert verifier.secondary(watch, DOWN, at(2500)) is VerifyState.INDETERMINATE
    assert watch.dead_since == at(100)


def test_secondary_checks_back_off_and_only_run_while_verifying():
    verifier, watch = Verifier(S), PoolWatch("solana", "P")
    assert not verifier.secondary_due(watch, at(0))
    missing(verifier, watch, 3)
    assert verifier.secondary_due(watch, at(60))
    verifier.secondary(watch, DOWN, at(60))
    assert not verifier.secondary_due(watch, at(60 + 119)) and verifier.secondary_due(watch, at(60 + 120))
    verifier.primary(watch, True, at(300))
    assert not verifier.secondary_due(watch, at(10_000))
