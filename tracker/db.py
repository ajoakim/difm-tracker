"""SQLite store. Two tables: what we've heard, and every time we heard it."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS channels (
    key         TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    hue         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS tracks (
    track_key    TEXT PRIMARY KEY,
    artist       TEXT NOT NULL,
    title        TEXT NOT NULL,
    mix          TEXT NOT NULL DEFAULT '',
    featuring    TEXT NOT NULL DEFAULT '',
    label        TEXT NOT NULL DEFAULT '',
    search_query TEXT NOT NULL DEFAULT '',
    art_url      TEXT NOT NULL DEFAULT '',
    release      TEXT NOT NULL DEFAULT '',
    duration_s   INTEGER NOT NULL DEFAULT 0,
    art_hash     TEXT NOT NULL DEFAULT '',
    added_at     TEXT NOT NULL DEFAULT '',
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    play_count   INTEGER NOT NULL DEFAULT 0,
    starred      INTEGER NOT NULL DEFAULT 0,
    owned        INTEGER NOT NULL DEFAULT 0,
    hidden       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS plays (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    track_key   TEXT NOT NULL REFERENCES tracks(track_key),
    channel_key TEXT NOT NULL,
    seen_at     TEXT NOT NULL,
    UNIQUE(track_key, channel_key, seen_at)
);

CREATE INDEX IF NOT EXISTS idx_plays_track   ON plays(track_key);
CREATE INDEX IF NOT EXISTS idx_plays_channel ON plays(channel_key);
CREATE INDEX IF NOT EXISTS idx_plays_seen    ON plays(seen_at);
CREATE INDEX IF NOT EXISTS idx_tracks_first  ON tracks(first_seen);

-- Rollup target for thinned play rows. One row per (track, channel, day)
-- instead of one per play. Crucially it keeps the channel_key: the UI's
-- channel spectrum is built from track/channel pairs, so collapsing plays
-- down to a per-track count would erase where old discoveries came from.
CREATE TABLE IF NOT EXISTS play_daily (
    track_key   TEXT NOT NULL REFERENCES tracks(track_key),
    channel_key TEXT NOT NULL,
    day         TEXT NOT NULL,
    n           INTEGER NOT NULL,
    PRIMARY KEY (track_key, channel_key, day)
);

CREATE INDEX IF NOT EXISTS idx_daily_track   ON play_daily(track_key);
CREATE INDEX IF NOT EXISTS idx_daily_channel ON play_daily(channel_key);
CREATE INDEX IF NOT EXISTS idx_daily_day     ON play_daily(day);

-- One surface over both storage tiers, so callers never have to know
-- whether a play is still raw or already rolled up.
CREATE VIEW IF NOT EXISTS play_totals AS
    SELECT track_key, channel_key, substr(seen_at, 1, 10) AS day,
           COUNT(*) AS n
      FROM plays
  GROUP BY track_key, channel_key, day
    UNION ALL
    SELECT track_key, channel_key, day, n
      FROM play_daily;

-- Resolved external links, one row per track. Cached because every lookup
-- is a network call the user paid for with a click.
CREATE TABLE IF NOT EXISTS matches (
    track_key   TEXT PRIMARY KEY REFERENCES tracks(track_key),
    provider    TEXT NOT NULL DEFAULT 'ytmusic',
    video_id    TEXT NOT NULL DEFAULT '',
    title       TEXT NOT NULL DEFAULT '',
    artist      TEXT NOT NULL DEFAULT '',
    album       TEXT NOT NULL DEFAULT '',
    duration_s  INTEGER NOT NULL DEFAULT 0,
    confidence  REAL NOT NULL DEFAULT 0,
    verdict     TEXT NOT NULL DEFAULT '',
    candidates  TEXT NOT NULL DEFAULT '',
    pinned      INTEGER NOT NULL DEFAULT 0,
    matched_at  TEXT NOT NULL
);

-- One row each time a background re-check replaced a track's match with a
-- better one. matches only keeps the current answer, so without this there is
-- no way to say what changed, or to show it.
CREATE TABLE IF NOT EXISTS match_changes (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    track_key     TEXT NOT NULL REFERENCES tracks(track_key),
    changed_at    TEXT NOT NULL,
    old_video_id  TEXT NOT NULL DEFAULT '',
    new_video_id  TEXT NOT NULL DEFAULT '',
    old_conf      REAL NOT NULL DEFAULT 0,
    new_conf      REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_changes_at ON match_changes(changed_at);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def channel_hue(key: str) -> int:
    """Stable pseudo-random hue per channel, so colours survive restarts."""
    return sum((i + 1) * ord(c) for i, c in enumerate(key)) % 360


@contextmanager
def connect(path: str | Path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


# Columns added after the first release. CREATE TABLE IF NOT EXISTS is a
# no-op on an existing database, so new columns need an explicit migration
# or a live log would keep the old shape forever.
_MIGRATIONS = (
    ("tracks", "art_url", "TEXT NOT NULL DEFAULT ''"),
    ("tracks", "release", "TEXT NOT NULL DEFAULT ''"),
    ("tracks", "duration_s", "INTEGER NOT NULL DEFAULT 0"),
    ("tracks", "art_hash", "TEXT NOT NULL DEFAULT ''"),
    ("tracks", "added_at", "TEXT NOT NULL DEFAULT ''"),
)


# Indexes over migrated columns. These cannot live in SCHEMA: on an existing
# database executescript() runs before the ALTER TABLE below, so the index
# would be created against a column that is not there yet.
_POST_MIGRATION_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_tracks_added ON tracks(added_at)",
)


def init(path: str | Path) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        for table, column, decl in _MIGRATIONS:
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            if column not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        for statement in _POST_MIGRATION_INDEXES:
            conn.execute(statement)


def upsert_channel(conn, key: str, name: str) -> None:
    conn.execute(
        """INSERT INTO channels (key, name, hue) VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET name = excluded.name""",
        (key, name, channel_hue(key)),
    )


def record_play(conn, parsed, channel_key: str, seen_at: str | None = None,
                art_url: str = "", release: str = "", duration_s: int = 0) -> bool:
    """Insert a play. Returns True when this is a track we've never seen.

    `seen_at` is DI's airplay time and can be minutes old, or hours if the
    API served a stale snapshot. `added_at` is when this row was written.
    They answer different questions — "when did it play" and "when did we
    learn about it" — so both are kept.
    """
    seen_at = seen_at or now()
    row = conn.execute(
        "SELECT track_key, art_url, release, duration_s FROM tracks"
        " WHERE track_key = ?",
        (parsed.key,),
    ).fetchone()
    is_new = row is None

    if is_new:
        conn.execute(
            """INSERT INTO tracks
               (track_key, artist, title, mix, featuring, label, search_query,
                art_url, release, duration_s, first_seen, last_seen,
                added_at, play_count)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
            (parsed.key, parsed.artist, parsed.title, parsed.mix,
             parsed.featuring, parsed.label, parsed.search_query,
             art_url, release, duration_s, seen_at, seen_at, now()),
        )
    else:
        # Backfill only. A track first heard on a channel that sent no art
        # should pick it up later without overwriting what we already have.
        if art_url and not row["art_url"]:
            conn.execute("UPDATE tracks SET art_url = ? WHERE track_key = ?",
                         (art_url, parsed.key))
        if release and not row["release"]:
            conn.execute("UPDATE tracks SET release = ? WHERE track_key = ?",
                         (release, parsed.key))
        if duration_s and not row["duration_s"]:
            conn.execute("UPDATE tracks SET duration_s = ? WHERE track_key = ?",
                         (duration_s, parsed.key))

    cur = conn.execute(
        """INSERT OR IGNORE INTO plays (track_key, channel_key, seen_at)
           VALUES (?, ?, ?)""",
        (parsed.key, channel_key, seen_at),
    )
    if cur.rowcount:
        conn.execute(
            """UPDATE tracks SET play_count = play_count + 1, last_seen = ?
               WHERE track_key = ?""",
            (seen_at, parsed.key),
        )
    return is_new


def set_meta(conn, key: str, value: str) -> None:
    conn.execute(
        """INSERT INTO meta (key, value) VALUES (?, ?)
           ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
        (key, value),
    )


def get_meta(conn, key: str, default: str = "") -> str:
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default
