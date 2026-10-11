from datetime import UTC, datetime

from prediction_engine.memecoin.feed_storage import FeedRepository
from prediction_engine.memecoin.universe import Evaluation
from prediction_engine.storage import Database
from prediction_engine.storage.database import SCHEMA_VERSION

T0 = datetime(2026, 10, 11, 12, 0, tzinfo=UTC)


def ev(mint, passed, reasons=()):
    return Evaluation(mint=mint, symbol=mint.upper(), passed=passed, reasons=tuple(reasons), age_days=30.0,
                      liquidity_usd=1.0, volume_24h_usd=2.0, holder_count=3, mint_disabled=True,
                      freeze_disabled=True, tags=("meme",))


def test_schema_is_v8_with_every_feed_table(tmp_path):
    db = Database.open(tmp_path / "m.db")
    assert SCHEMA_VERSION == 9 and db.schema_version == 9
    assert {"universe_photos", "universe_evaluations", "universe_raw", "universe_pins", "universe_pin_events",
            "feed_watch_state", "feed_coverage", "api_call_counter"} <= db.table_names()
    db.close()


def test_v8_migration_is_idempotent_when_rerun(tmp_path):
    db = Database.open(tmp_path / "m.db")
    db.connection.execute("DELETE FROM schema_migrations WHERE version = 8")
    db.close()
    reopened = Database.open(tmp_path / "m.db")
    assert reopened.schema_version == 9
    reopened.close()


def test_a_photo_keeps_everyone_and_raw_only_for_those_who_pass(tmp_path):
    db = Database.open(tmp_path / "m.db")
    repo = FeedRepository(db)
    photo_id = repo.save_photo(T0, [ev("a", True), ev("b", False, ["too_young"])], {"a": {"id": "a"}}, {"min_age_days": 14})
    latest = repo.latest_photo()
    assert (latest.photo_id, latest.tokens_seen, latest.tokens_passed, latest.taken_at) == (photo_id, 2, 1, T0)
    assert repo.passed_mints(photo_id) == ["a"]
    rows = db.connection.execute("SELECT mint, passed, reasons_json FROM universe_evaluations ORDER BY mint").fetchall()
    assert [(r["mint"], r["passed"], r["reasons_json"]) for r in rows] == [("a", 1, "[]"), ("b", 0, '["too_young"]')]
    assert db.connection.execute("SELECT COUNT(*) FROM universe_raw").fetchone()[0] == 1
    db.close()


def test_latest_photo_is_none_on_an_empty_database(tmp_path):
    db = Database.open(tmp_path / "m.db")
    assert FeedRepository(db).latest_photo() is None
    db.close()


def test_a_failing_save_leaves_no_partial_photo(tmp_path):
    db = Database.open(tmp_path / "m.db")
    repo = FeedRepository(db)
    bad_raw = {"a": {"x": object()}}  # not JSON serialisable: fails after the header and evaluations are written
    try:
        repo.save_photo(T0, [ev("a", True)], bad_raw, {})
    except TypeError:
        pass
    else:
        raise AssertionError("expected the save to fail")
    assert repo.latest_photo() is None
    for table in ("universe_photos", "universe_evaluations", "universe_raw"):
        assert db.connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    db.close()
