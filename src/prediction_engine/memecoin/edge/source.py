"""The evaluator's data source: a finished backup of the feed database, read through a scratch copy.

Contract:
- the original is only READ AS BYTES (sha256 before and after); sqlite never opens it, so no `-shm`/`-wal` appears
  next to it. The copy in the scratch directory is what `Database.open_readonly` opens;
- a non-empty `<original>-wal` next to the original means a live base or an unfinished copy: refused. An empty one is
  tolerated (opening a backup read-only leaves a 0-byte `-wal` behind);
- `first_request_id` is where a read really starts: the reader skips the pool rows that precede the first
  `dexscreener_request` row of its range, so starting mid-batch equals starting at the next request.
"""

from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from prediction_engine.storage import Database

from ..feed import REQUEST_SOURCE


class SourceIsLive(RuntimeError):
    """A non-empty write-ahead log sits next to the source: it is a live database or an unfinished copy."""


class SourceChanged(RuntimeError):
    """The original file's hash differs from the one taken when it was opened."""


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def first_request_id(database: Database, start: datetime) -> int | None:
    """Lowest `snapshot_id` of a request row received at or after `start` (the real start of a read)."""
    row = database.connection.execute(
        "SELECT MIN(snapshot_id) FROM meme_snapshots WHERE source = ? AND received_timestamp >= ?",
        (REQUEST_SOURCE, start.astimezone(UTC).isoformat())).fetchone()
    return None if row[0] is None else int(row[0])


@dataclass
class OpenedSource:
    original_path: Path
    original_sha256: str
    copy_path: Path
    database: Database

    def verify_unchanged(self) -> None:
        now = file_sha256(self.original_path)
        if now != self.original_sha256:
            raise SourceChanged(f"{self.original_path} changed while it was being evaluated")

    def close(self) -> None:
        self.database.connection.close()


def open_source(backup: Path, scratch: Path) -> OpenedSource:
    original = Path(backup)
    if not original.exists():
        raise FileNotFoundError(f"no backup at {original}")
    wal = Path(f"{original}-wal")
    if wal.exists() and wal.stat().st_size > 0:
        raise SourceIsLive(f"{wal} is not empty: this is a live database or an unfinished copy")
    digest = file_sha256(original)
    scratch = Path(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    copy = scratch / f"source-{digest[:16]}.db"
    for stale in (copy, Path(f"{copy}-wal"), Path(f"{copy}-shm")):
        stale.unlink(missing_ok=True)                  # a previous run's copy and its sidecars
    shutil.copyfile(original, copy)
    return OpenedSource(original, digest, copy, Database.open_readonly(copy))
