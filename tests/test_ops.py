"""Retention, backup and health checks."""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from tracker import app as app_module
from tracker import backup as backup_mod
from tracker import db, retention
from tracker.normalize import parse


def _stamp(day_offset: int, seq: int = 0) -> str:
    base = datetime.now(timezone.utc).replace(microsecond=0)
    return (base - timedelta(days=day_offset, seconds=seq)).isoformat(
        timespec="seconds"
    )


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "ops.db")
    db.init(p)
    with db.connect(p) as conn:
        for key, name in [("trance", "Trance"), ("house", "House")]:
            db.upsert_channel(conn, key, name)
    return p


def _plays(path):
    with db.connect(path) as conn:
        return conn.execute("SELECT COUNT(*) n FROM plays").fetchone()["n"]


def _seed_history(path):
    """Old plays on two channels, plus a couple of recent ones."""
    with db.connect(path) as conn:
        for i in range(6):
            parsed = parse(f"Old Artist {i} - Old Song {i}")
            db.record_play(conn, parsed, "trance", _stamp(200, i))
            db.record_play(conn, parsed, "house", _stamp(199, i))
        for i in range(3):
            db.record_play(conn, parse(f"New Artist {i} - New Song {i}"),
                           "trance", _stamp(0, i))


# --------------------------------------------------------------------------
# Retention
# --------------------------------------------------------------------------

def test_rollup_thins_old_rows_and_keeps_recent_ones(path):
    _seed_history(path)
    assert _plays(path) == 15

    with db.connect(path) as conn:
        result = retention.rollup(conn, retain_days=90)

    assert result["rows_folded"] == 12
    assert _plays(path) == 3, "recent plays must survive"


def test_rollup_preserves_which_channels_played_a_track(path):
    """The channel spectrum is built from these pairs — losing them would
    erase where old discoveries came from."""
    _seed_history(path)

    with db.connect(path) as conn:
        before = {
            (r["track_key"], r["channel_key"])
            for r in conn.execute(
                "SELECT DISTINCT track_key, channel_key FROM play_totals")
        }
        retention.rollup(conn, retain_days=90)
        after = {
            (r["track_key"], r["channel_key"])
            for r in conn.execute(
                "SELECT DISTINCT track_key, channel_key FROM play_totals")
        }
    assert before == after


def test_rollup_preserves_total_play_counts(path):
    _seed_history(path)
    with db.connect(path) as conn:
        before = conn.execute(
            "SELECT COALESCE(SUM(n), 0) n FROM play_totals").fetchone()["n"]
        retention.rollup(conn, retain_days=90)
        after = conn.execute(
            "SELECT COALESCE(SUM(n), 0) n FROM play_totals").fetchone()["n"]
    assert before == after == 15


def test_rollup_is_idempotent(path):
    _seed_history(path)
    with db.connect(path) as conn:
        retention.rollup(conn, retain_days=90)
        totals = conn.execute(
            "SELECT COALESCE(SUM(n), 0) n FROM play_totals").fetchone()["n"]
        second = retention.rollup(conn, retain_days=90)
        again = conn.execute(
            "SELECT COALESCE(SUM(n), 0) n FROM play_totals").fetchone()["n"]
    assert second["rows_folded"] == 0
    assert totals == again == 15


def test_rollup_accumulates_rather_than_overwriting_a_bucket(path):
    """Two rollups covering the same day must sum, not replace."""
    with db.connect(path) as conn:
        parsed = parse("Repeat Artist - Repeat Song")
        db.record_play(conn, parsed, "trance", _stamp(200, 1))
        retention.rollup(conn, retain_days=90)
        # A late-arriving play landing on the same already-folded day.
        db.record_play(conn, parsed, "trance", _stamp(200, 2))
        retention.rollup(conn, retain_days=90)
        n = conn.execute(
            "SELECT SUM(n) n FROM play_daily").fetchone()["n"]
    assert n == 2


def test_rollup_leaves_tracks_and_play_count_alone(path):
    _seed_history(path)
    with db.connect(path) as conn:
        before = [dict(r) for r in conn.execute(
            "SELECT track_key, play_count, first_seen FROM tracks "
            "ORDER BY track_key")]
        retention.rollup(conn, retain_days=90)
        after = [dict(r) for r in conn.execute(
            "SELECT track_key, play_count, first_seen FROM tracks "
            "ORDER BY track_key")]
    assert before == after


def test_rollup_rejects_a_zero_day_cutoff(path):
    with db.connect(path) as conn:
        with pytest.raises(ValueError):
            retention.rollup(conn, retain_days=0)


def test_rollup_records_meta(path):
    _seed_history(path)
    retention.run(path, retain_days=90)
    with db.connect(path) as conn:
        assert db.get_meta(conn, "last_rollup")


def test_api_output_is_unchanged_by_a_rollup(path, monkeypatch):
    """The whole point: thinning storage must be invisible to the reader."""
    _seed_history(path)
    monkeypatch.setattr(app_module, "DB_PATH", path)

    with TestClient(app_module.app) as c:
        before = {
            "tracks": c.get("/api/tracks", params={"limit": 100}).json(),
            "channels": c.get("/api/channels").json(),
            "signal": c.get("/api/channels/signal").json(),
            "stats": c.get("/api/stats").json(),
        }
        retention.run(path, retain_days=90)
        after = {
            "tracks": c.get("/api/tracks", params={"limit": 100}).json(),
            "channels": c.get("/api/channels").json(),
            "signal": c.get("/api/channels/signal").json(),
            "stats": c.get("/api/stats").json(),
        }

    assert before["tracks"] == after["tracks"]
    assert before["channels"] == after["channels"]
    assert before["signal"] == after["signal"]
    assert before["stats"]["plays"] == after["stats"]["plays"]


def test_channel_filter_still_finds_rolled_up_tracks(path, monkeypatch):
    _seed_history(path)
    monkeypatch.setattr(app_module, "DB_PATH", path)
    retention.run(path, retain_days=90)

    with TestClient(app_module.app) as c:
        body = c.get("/api/tracks", params={"channel": "house"}).json()
    assert body["total"] == 6, "rolled-up plays vanished from the channel filter"


# --------------------------------------------------------------------------
# Backup
# --------------------------------------------------------------------------

def test_backup_produces_a_readable_snapshot(path, tmp_path):
    _seed_history(path)
    target = backup_mod.backup(path, tmp_path / "backups")

    assert target.exists()
    conn = sqlite3.connect(target)
    try:
        assert conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 9
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_backup_captures_writes_still_sitting_in_the_wal(path, tmp_path):
    """The reason cp is unsafe: in WAL mode the newest commits are not in
    the main file yet."""
    with db.connect(path) as conn:
        db.record_play(conn, parse("Fresh Artist - Fresh Song"),
                       "trance", _stamp(0))

    target = backup_mod.backup(path, tmp_path / "backups")
    conn = sqlite3.connect(target)
    try:
        n = conn.execute(
            "SELECT COUNT(*) FROM tracks WHERE artist = 'Fresh Artist'"
        ).fetchone()[0]
    finally:
        conn.close()
    assert n == 1


def test_backup_succeeds_while_another_connection_writes(path, tmp_path):
    _seed_history(path)
    stop = threading.Event()

    def writer():
        i = 0
        while not stop.is_set() and i < 200:
            with db.connect(path) as conn:
                db.record_play(conn, parse(f"Live {i} - Song {i}"),
                               "trance", _stamp(0, i))
            i += 1

    t = threading.Thread(target=writer)
    t.start()
    try:
        target = backup_mod.backup(path, tmp_path / "backups")
    finally:
        stop.set()
        t.join()

    conn = sqlite3.connect(target)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_backup_prunes_to_the_keep_limit(path, tmp_path):
    _seed_history(path)
    dest = tmp_path / "backups"
    for _ in range(5):
        backup_mod.backup(path, dest, keep=3)
    assert len(list(dest.glob("tracker-*.db"))) == 3


def test_backup_on_a_missing_database_is_an_error(tmp_path):
    with pytest.raises(FileNotFoundError):
        backup_mod.backup(tmp_path / "nope.db", tmp_path / "backups")


# --------------------------------------------------------------------------
# Health
# --------------------------------------------------------------------------

def test_healthz_is_unhealthy_before_the_first_poll(path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", path)
    with TestClient(app_module.app) as c:
        r = c.get("/healthz")
    assert r.status_code == 503
    assert r.json()["ok"] is False
    assert r.json()["reason"] == "never polled"


def test_healthz_is_healthy_after_a_recent_poll(path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", path)
    with db.connect(path) as conn:
        db.set_meta(conn, "last_poll", db.now())

    with TestClient(app_module.app) as c:
        r = c.get("/healthz")
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert r.json()["last_poll_age_s"] < 5


def test_healthz_goes_503_once_the_poller_goes_quiet(path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", path)
    monkeypatch.setattr(app_module, "STALE_AFTER", 300)
    stale = (datetime.now(timezone.utc) - timedelta(seconds=901)).isoformat(
        timespec="seconds")
    with db.connect(path) as conn:
        db.set_meta(conn, "last_poll", stale)

    with TestClient(app_module.app) as c:
        r = c.get("/healthz")
    assert r.status_code == 503
    assert r.json()["reason"] == "poller stale"
    assert r.json()["last_poll_age_s"] >= 900


def test_healthz_survives_a_corrupt_timestamp(path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", path)
    with db.connect(path) as conn:
        db.set_meta(conn, "last_poll", "not-a-timestamp")
    with TestClient(app_module.app) as c:
        r = c.get("/healthz")
    assert r.status_code == 503
    assert r.json()["ok"] is False


# --------------------------------------------------------------------------
# Structured logging
# --------------------------------------------------------------------------

def test_json_formatter_promotes_extra_fields():
    import json
    import logging

    from tracker.logging_config import JsonFormatter

    record = logging.LogRecord("t", logging.INFO, __file__, 1,
                               "new track", (), None)
    record.channel = "trance"
    record.track_key = "a|b|"
    payload = json.loads(JsonFormatter().format(record))

    assert payload["msg"] == "new track"
    assert payload["level"] == "INFO"
    assert payload["channel"] == "trance"
    assert payload["track_key"] == "a|b|"
    assert payload["ts"].startswith("20")


# --------------------------------------------------------------------------
# Schema migration
# --------------------------------------------------------------------------

def test_init_adds_art_columns_to_a_pre_existing_database(tmp_path):
    """CREATE TABLE IF NOT EXISTS is a no-op on a live log, so new columns
    only arrive if init migrates them."""
    p = str(tmp_path / "old.db")
    legacy = """
    CREATE TABLE tracks (
        track_key TEXT PRIMARY KEY, artist TEXT NOT NULL, title TEXT NOT NULL,
        mix TEXT NOT NULL DEFAULT '', featuring TEXT NOT NULL DEFAULT '',
        label TEXT NOT NULL DEFAULT '', search_query TEXT NOT NULL DEFAULT '',
        first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
        play_count INTEGER NOT NULL DEFAULT 0, starred INTEGER NOT NULL DEFAULT 0,
        owned INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0);
    """
    conn = sqlite3.connect(p)
    conn.executescript(legacy)
    conn.execute("INSERT INTO tracks (track_key, artist, title, first_seen, last_seen)"
                 " VALUES ('a|b|', 'A', 'B', '2026-01-01T00:00:00+00:00',"
                 " '2026-01-01T00:00:00+00:00')")
    conn.commit(); conn.close()

    db.init(p)

    with db.connect(p) as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(tracks)")}
        assert {"art_url", "release"} <= cols
        row = c.execute("SELECT art_url, release FROM tracks").fetchone()
        assert row["art_url"] == "" and row["release"] == ""


def test_init_migration_is_idempotent(path):
    db.init(path)
    db.init(path)
    with db.connect(path) as c:
        cols = [r["name"] for r in c.execute("PRAGMA table_info(tracks)")]
    assert cols.count("art_url") == 1


def test_art_is_stored_and_backfilled_without_overwriting(path):
    parsed = parse("Artist One - Song One")
    with db.connect(path) as conn:
        # First sighting on a channel that sent no art.
        db.record_play(conn, parsed, "trance", _stamp(2), art_url="", release="")
        # Later sighting that does carry it.
        db.record_play(conn, parsed, "house", _stamp(1),
                       art_url="https://cdn/x.jpg", release="An Album")
        row = conn.execute("SELECT art_url, release FROM tracks").fetchone()
        assert row["art_url"] == "https://cdn/x.jpg"
        assert row["release"] == "An Album"

        # A later empty payload must not wipe it.
        db.record_play(conn, parsed, "house", _stamp(0), art_url="", release="")
        row = conn.execute("SELECT art_url, release FROM tracks").fetchone()
        assert row["art_url"] == "https://cdn/x.jpg"


def test_api_returns_a_sized_art_url(path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", path)
    with db.connect(path) as conn:
        db.record_play(conn, parse("Art Artist - Art Song"), "trance", _stamp(0),
                       art_url="https://cdn/y.jpg", release="Album Y")
    with TestClient(app_module.app) as c:
        item = c.get("/api/tracks").json()["items"][0]
    assert item["art"] == "https://cdn/y.jpg?size=96x96"
    assert item["release"] == "Album Y"


def test_api_returns_empty_art_when_none_stored(path, monkeypatch):
    monkeypatch.setattr(app_module, "DB_PATH", path)
    with db.connect(path) as conn:
        db.record_play(conn, parse("No Art - No Song"), "trance", _stamp(0))
    with TestClient(app_module.app) as c:
        item = c.get("/api/tracks").json()["items"][0]
    assert item["art"] == ""


def test_http_client_logging_is_quieted():
    """Resolving thousands of tracks fetches several images each; at INFO
    that buries every line worth reading."""
    import logging

    from tracker.logging_config import configure

    configure()
    for noisy in ("httpx", "httpcore", "urllib3"):
        assert logging.getLogger(noisy).level >= logging.WARNING


def test_migration_survives_indexes_over_new_columns(tmp_path):
    """An index on a migrated column cannot live in SCHEMA: executescript
    runs before the ALTER TABLE, so it would target a column that is not
    there yet. This is the shape of a live database mid-upgrade."""
    p = str(tmp_path / "legacy.db")
    conn = sqlite3.connect(p)
    conn.executescript("""
        CREATE TABLE tracks (
            track_key TEXT PRIMARY KEY, artist TEXT NOT NULL, title TEXT NOT NULL,
            first_seen TEXT NOT NULL, last_seen TEXT NOT NULL,
            play_count INTEGER NOT NULL DEFAULT 0, starred INTEGER NOT NULL DEFAULT 0,
            owned INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0);
    """)
    conn.commit(); conn.close()

    db.init(p)          # must not raise
    db.init(p)          # and must stay idempotent

    with db.connect(p) as c:
        cols = {r["name"] for r in c.execute("PRAGMA table_info(tracks)")}
        assert {"added_at", "art_hash", "art_url", "release", "duration_s"} <= cols
        idx = {r["name"] for r in c.execute("PRAGMA index_list(tracks)")}
        assert "idx_tracks_added" in idx
