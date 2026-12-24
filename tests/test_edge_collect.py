"""Pass A: the real strategies' signals, and the in-universe rows with the rate read as each event is consumed."""

from datetime import timedelta
from decimal import Decimal

from edge_helpers import write_series
from memecoin_helpers import NOW
from operator_helpers import op_settings

from prediction_engine.memecoin.edge.collect import collect
from prediction_engine.memecoin.edge.series import SeriesStore
from prediction_engine.memecoin.operator_run import replay_range
from prediction_engine.memecoin.operator_storage import OperatorStore, to_json
from prediction_engine.memecoin.slots import slot_of, slot_start
from prediction_engine.storage import Database

BASE = slot_of(NOW)
SEED = 20261012
POOLS = {"poolY": "mintY", "poolZ": "mintZ", "poolW": "mintW"}      # W is never in the universe


def moves(pool, k):
    """Y breaks its 24 h high at k=300; Z drops 15 % at k=300; everything else is flat."""
    if k == 300 and pool == "poolY":
        return "1.03"
    if k == 300 and pool == "poolZ":
        return "0.85"
    return "1.00"


def scenario(tmp_path):
    db = Database.open(tmp_path / "feed.db")
    write_series(db, POOLS, range(303), price=moves, universe=lambda k: ["mintY", "mintZ"],
                 rate=lambda k: None if k == 300 else "150")             # no reference in the batch of the signals
    start = slot_start(BASE + 300)                                       # the signals are the FIRST slot of the range
    return db, start, start + timedelta(seconds=3 * 300)


def run_collect(db, start, end, tmp_path, name="s.db"):
    series = SeriesStore(tmp_path / name)
    return collect(op_settings(), db, series, start=start, end=end, seed=SEED), series


def test_the_signals_are_the_ones_replay_range_gives_with_the_same_json(tmp_path):
    db, start, end = scenario(tmp_path)
    result, series = run_collect(db, start, end, tmp_path)
    target = Database.open(tmp_path / "replay.db")
    replay_range(op_settings(), db, target, run_id="r", start=start, end=end)
    operator_side = {row["signal_id"]: row["record_json"] for row in OperatorStore(target).signals("r")
                     if row["strategy"] in ("breakout_24h", "dip_reversion")}
    mine = {entry.record.signal_id: entry.record_json for entry in result.entries}
    assert set(mine) == {f"breakout_24h|mintY|{BASE + 300}", f"dip_reversion|mintZ|{BASE + 300}"}      # not vacuous
    assert mine == operator_side
    assert all(entry.record_json == to_json(entry.record) for entry in result.entries)
    assert all(entry.record.price_sol is not None for entry in result.entries)    # the rate carried over the priming
    assert [e.record.signal_id for e in result.entries] == sorted(mine)           # (decided_at, signal_id) order
    series.close()


def test_only_in_universe_rows_are_dumped_with_the_rate_read_when_consumed(tmp_path):
    db, start, end = scenario(tmp_path)
    result, series = run_collect(db, start, end, tmp_path)
    assert series.pools() == {"poolY", "poolZ"}                                   # W is out of the universe
    assert result.rows_added == 6 and result.first_snapshot_id is not None
    row = series.get("poolY", BASE + 300)
    assert (row.mint, row.price_usd, row.sol_usd) == ("mintY", Decimal("1.03"), Decimal(150))   # carried, not absent
    assert series.get("poolY", BASE + 299) is None                                # before the range: priming only
    series.close()


def test_a_stale_rate_is_zero_in_the_row_not_absent(tmp_path):
    db = Database.open(tmp_path / "feed.db")
    write_series(db, {"poolY": "mintY"}, range(290, 302), rate=lambda k: None if k >= 295 else "150")
    result, series = run_collect(db, slot_start(BASE + 290), slot_start(BASE + 302), tmp_path)
    rates = {r.slot - BASE: r.sol_usd for r in series.rows_after("poolY", BASE + 289)}
    assert [rates[k] for k in (294, 295, 297)] == [150, 150, 150]                 # 900 s old is still valid
    assert [rates[k] for k in (298, 299, 301)] == [0, 0, 0]                       # older than 900 s: no valid rate
    assert result.entries == ()
    series.close()


def test_a_run_without_signals_or_data_is_empty(tmp_path):
    db = Database.open(tmp_path / "feed.db")
    result, series = run_collect(db, slot_start(BASE), slot_start(BASE + 5), tmp_path)
    assert result.entries == () and result.rows_added == 0 and result.first_snapshot_id is None
    series.close()


# ------------------------------------------------------------------------------------------------ shadows (task 4)

def crowd(count, **extra):
    """Y plus `count` flat candidates; Y breaks its 24 h high at k=300."""
    pools = {"poolY": "mintY"}
    pools.update({f"poolC{i}": f"mintC{i}" for i in range(count)})
    return {**pools, **extra}


def y_breaks(pool, k):
    return "1.03" if pool == "poolY" and k == 300 else "1.00"


def shadow_scenario(tmp_path, pools, *, slots=None, name="feed.db", **kwargs):
    db = Database.open(tmp_path / name)
    write_series(db, pools, range(303) if slots is None else slots, price=kwargs.pop("price", y_breaks), **kwargs)
    return db


def only_signal(result, strategy="breakout_24h"):
    (found,) = [entry for entry in result.entries if entry.record.strategy == strategy]
    return found


def test_a_signal_gets_its_shadows_from_the_universe_in_force(tmp_path):
    db = shadow_scenario(tmp_path, crowd(12))
    result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path)
    entry = only_signal(result)
    assert (entry.status, entry.n_candidates, len(entry.shadows)) == ("ok", 12, 12)
    assert entry.day == slot_start(BASE + 300).date() and "mintY" not in {p.mint for p in entry.shadows}
    assert [p.rank for p in entry.shadows] == list(range(12))
    series.close()


def test_fewer_than_ten_candidates_is_thin_universe(tmp_path):
    db = shadow_scenario(tmp_path, crowd(9))
    result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path)
    entry = only_signal(result)
    assert (entry.status, entry.n_candidates, entry.shadows) == ("thin_universe", 9, ())
    series.close()


def test_the_choice_does_not_depend_on_where_the_signal_row_sits_in_its_batch(tmp_path):
    outcomes = []
    for name, pools in (("first.db", crowd(12)), ("last.db", dict(reversed(list(crowd(12).items()))))):
        db = shadow_scenario(tmp_path, pools, name=name)
        result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path, name + ".s")
        entry = only_signal(result)
        outcomes.append((entry.status, entry.n_candidates, entry.shadows, entry.record_json))
        series.close()
    assert outcomes[0][:2] == ("ok", 12) and outcomes[0] == outcomes[1]


def test_shadows_are_chosen_before_any_candidate_observes_slot_s_plus_2(tmp_path):
    """X is warm at s only through its anchor at slot 0; observing s+2 would drop that anchor from its grid."""
    pools = {"poolX": "mintX", **crowd(10)}                  # X first in each batch
    gaps = {k for k in range(1, 13)} | {301}
    db = shadow_scenario(tmp_path, pools, price=lambda pool, k: None if pool == "poolX" and k in gaps else y_breaks(pool, k))
    result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path)
    entry = only_signal(result)
    assert entry.n_candidates == 11 and "mintX" in {p.mint for p in entry.shadows}
    series.close()


def test_a_signal_on_the_last_slot_of_the_range_is_resolved_at_the_end(tmp_path):
    db = shadow_scenario(tmp_path, crowd(12), slots=range(301))
    result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 301), tmp_path)
    entry = only_signal(result)
    assert (entry.status, entry.n_candidates) == ("ok", 12)
    series.close()


def test_the_universe_is_the_one_at_the_decision_instant_not_at_the_slot_start(tmp_path):
    from test_feed_storage import ev

    from prediction_engine.memecoin.feed_storage import FeedRepository
    db = shadow_scenario(tmp_path, crowd(12))
    others = [ev(m, True) for m in ["mintY", *(f"mintC{i}" for i in range(1, 12))]]          # mintC0 leaves 1 s in
    FeedRepository(db).save_photo(slot_start(BASE + 300) + timedelta(seconds=1.0), others, {}, {})
    result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path)
    entry = only_signal(result)
    assert entry.n_candidates == 11 and "mintC0" not in {p.mint for p in entry.shadows}
    series.close()


def test_rows_that_arrive_after_their_slot_was_resolved_are_counted(tmp_path):
    db = shadow_scenario(tmp_path, crowd(12), slots=[*range(303), 299])          # slot 299 again, at the very end
    result, series = run_collect(db, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path)
    assert result.late_rows == 13                                                  # Y and the 12 candidates
    assert only_signal(result).status == "ok"
    clean = shadow_scenario(tmp_path, crowd(12), name="clean.db")
    assert run_collect(clean, slot_start(BASE + 296), slot_start(BASE + 303), tmp_path, "c.db")[0].late_rows == 0
    series.close()
