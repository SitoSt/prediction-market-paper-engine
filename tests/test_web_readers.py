import sqlite3
from pathlib import Path

import pytest
from web_helpers import make_database

from prediction_engine.web.readers import open_readonly, schema_version, table_names


def test_readonly_connection_reads_but_never_writes(tmp_path):
    database = make_database(tmp_path)
    connection = open_readonly(tmp_path / "paper.db")
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("DELETE FROM runs")
    with pytest.raises(sqlite3.OperationalError):
        connection.execute("CREATE TABLE intruder(a)")
    assert database.connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1


def test_readonly_open_works_on_a_wal_database_with_no_wal_or_shm_files(tmp_path):
    database = make_database(tmp_path)
    database.close()  # closing the last connection checkpoints and removes -wal/-shm
    assert not Path(f"{tmp_path / 'paper.db'}-wal").exists() or Path(f"{tmp_path / 'paper.db'}-wal").stat().st_size == 0
    connection = open_readonly(tmp_path / "paper.db")
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    connection.close()


def test_readonly_open_sees_rows_written_by_a_live_writer(tmp_path):
    database = make_database(tmp_path)
    connection = open_readonly(tmp_path / "paper.db")
    database.connection.execute(
        "INSERT INTO runs(run_id, strategy, strategy_version, started_at, bankroll, status, metrics_json, created_at) "
        "VALUES ('run-2', 's', '1', '2026-10-11T11:00:00+00:00', '1', 'running', '{}', '2026-10-11T11:00:00+00:00')"
    )
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 2


def test_missing_file_is_reported_not_created(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_readonly(tmp_path / "nope.db")
    assert not (tmp_path / "nope.db").exists()


def test_paths_with_special_characters_open(tmp_path):
    folder = tmp_path / "a b#c"
    folder.mkdir()
    make_database(folder).close()
    assert open_readonly(folder / "paper.db").execute("SELECT 1").fetchone()[0] == 1


def test_schema_version_and_tables_tolerate_foreign_or_old_files(tmp_path):
    path = tmp_path / "old.db"
    raw = sqlite3.connect(path)
    raw.execute("CREATE TABLE something(a)")
    raw.commit()
    raw.close()
    connection = open_readonly(path)
    assert schema_version(connection) == 0
    assert table_names(connection) == {"something"}
    make_database(tmp_path).close()
    assert schema_version(open_readonly(tmp_path / "paper.db")) >= 7


def test_immutable_open_creates_no_sidecar_files(tmp_path):
    make_database(tmp_path).close()
    before = sorted(path.name for path in tmp_path.iterdir())
    connection = open_readonly(tmp_path / "paper.db", immutable=True)
    assert connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 1
    connection.close()
    assert sorted(path.name for path in tmp_path.iterdir()) == before
