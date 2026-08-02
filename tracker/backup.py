"""Consistent snapshots of the SQLite file while the poller keeps writing.

`cp tracker.db backup.db` is unsafe here. The database runs in WAL mode, so
committed data lives partly in tracker.db-wal until a checkpoint folds it
back. A plain copy grabs the main file alone and silently loses recent
writes — or catches a torn page mid-write.

sqlite3.Connection.backup() uses SQLite's online backup API, which
coordinates with writers and produces a snapshot that is consistent as of
the moment it finishes.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

KEEP = int(os.environ.get("DIFM_BACKUP_KEEP", "7"))


def backup(
    db_path: str | Path | None = None,
    dest_dir: str | Path | None = None,
    keep: int = KEEP,
) -> Path:
    db_path = Path(db_path or os.environ.get("DIFM_DB", "data/tracker.db"))
    dest_dir = Path(dest_dir or os.environ.get("DIFM_BACKUP_DIR",
                                               str(db_path.parent / "backups")))
    if not db_path.exists():
        raise FileNotFoundError(f"No database at {db_path}")
    dest_dir.mkdir(parents=True, exist_ok=True)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    target = dest_dir / f"tracker-{stamp}.db"
    # Second resolution collides if two runs land in the same second, and a
    # collision would silently overwrite the earlier snapshot. Never clobber.
    seq = 1
    while target.exists():
        target = dest_dir / f"tracker-{stamp}-{seq:02d}.db"
        seq += 1

    source = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        dest = sqlite3.connect(target)
        try:
            # pages=0 would copy in one step and hold the lock throughout;
            # chunking lets the poller commit between batches.
            source.backup(dest, pages=256)
            dest.execute("PRAGMA journal_mode=DELETE")  # single tidy file
            integrity = dest.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dest.close()
    finally:
        source.close()

    if integrity != "ok":
        target.unlink(missing_ok=True)
        raise RuntimeError(f"Backup failed integrity check: {integrity}")

    log.info("backup written", extra={"path": str(target),
                                      "bytes": target.stat().st_size})
    _prune(dest_dir, keep)
    return target


def _prune(dest_dir: Path, keep: int) -> None:
    if keep < 1:
        return
    snapshots = sorted(dest_dir.glob("tracker-*.db"))
    for stale in snapshots[:-keep]:
        stale.unlink(missing_ok=True)
        log.info("pruned old backup", extra={"path": str(stale)})


if __name__ == "__main__":
    from .logging_config import configure

    configure()
    print(backup())
