"""Read-only SQLite access. The only module in the web package that opens a database."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote


def open_readonly(path: str | Path, *, immutable: bool = False) -> sqlite3.Connection:
    """Open an existing database without ever being able to write to it.

    A plain read-only open of a WAL database still lets SQLite create empty `-wal` and `-shm` files beside it
    when they are missing (harmless, git-ignored). `immutable=True` creates nothing at all, but ignores any
    uncheckpointed WAL and takes no locks, so it is only for stopped, recorded data (the demo replay).
    """
    database_path = Path(path)
    if not database_path.exists():
        raise FileNotFoundError(f"no database at {database_path}")
    uri = f"file:{quote(database_path.resolve().as_posix())}?mode=ro" + ("&immutable=1" if immutable else "")
    connection = sqlite3.connect(uri, uri=True, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only = ON")
    return connection


def table_names(connection: sqlite3.Connection) -> set[str]:
    return {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def schema_version(connection: sqlite3.Connection) -> int:
    """0 when the database has no migration history (older or foreign files are tolerated, not rejected)."""
    if "schema_migrations" not in table_names(connection):
        return 0
    return connection.execute("SELECT COALESCE(MAX(version), 0) FROM schema_migrations").fetchone()[0]
