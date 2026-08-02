"""Bulk resolution.

The per-row control is one click, one lookup. This is the pass that makes a
CSV of a few thousand rows possible. Nothing here touches the network.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tracker import db, resolve, ytmusic
from tracker.normalize import parse


def _stamp(seq=0) -> str:
    return (datetime.now(timezone.utc).replace(microsecond=0)
            - timedelta(seconds=seq)).isoformat(timespec="seconds")


class FakeYT:
    def __init__(self, raises=False):
        self.raises, self.calls = raises, 0

    def search(self, query, filter=None, limit=5):
        self.calls += 1
        if self.raises:
            raise RuntimeError("provider down")
        return [{"videoId": f"v{self.calls}", "title": query,
                 "artists": [{"name": query.split()[0]}],
                 "album": None, "duration_seconds": 300}]


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "r.db")
    db.init(p)
    with db.connect(p) as conn:
        db.upsert_channel(conn, "trance", "Trance")
        for i in range(6):
            parsed = parse(f"Artist {i} - Song {i}")
            db.record_play(conn, parsed, "trance", _stamp(i), duration_s=300)
            if i < 2:
                conn.execute("UPDATE tracks SET starred = 1 WHERE track_key = ?",
                             (parsed.key,))
    return p


def _res(**kw):
    return ytmusic.Resolver(FakeYT(**kw), fetch=lambda u, timeout=12.0: b"")


def test_resolves_up_to_the_limit(path):
    out = resolve.run(path, limit=3, delay=0, resolver=_res())
    assert out["attempted"] == 3
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM matches").fetchone()["n"] == 3


def test_a_second_pass_continues_rather_than_restarting(path):
    resolve.run(path, limit=3, delay=0, resolver=_res())
    yt = _res()
    out = resolve.run(path, limit=10, delay=0, resolver=yt)
    assert out["attempted"] == 3, "already-resolved tracks must be skipped"
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM matches").fetchone()["n"] == 6


def test_nothing_left_to_do_is_not_an_error(path):
    resolve.run(path, limit=10, delay=0, resolver=_res())
    assert resolve.run(path, limit=10, delay=0, resolver=_res())["attempted"] == 0


def test_redo_reresolves_everything(path):
    resolve.run(path, limit=10, delay=0, resolver=_res())
    out = resolve.run(path, limit=10, delay=0, redo=True, resolver=_res())
    assert out["attempted"] == 6


def test_starred_only_narrows_the_pass(path):
    out = resolve.run(path, limit=10, starred_only=True, delay=0, resolver=_res())
    assert out["attempted"] == 2


def test_a_provider_outage_is_not_cached(path):
    """Otherwise a bad ten minutes would poison rows permanently."""
    out = resolve.run(path, limit=3, delay=0, resolver=_res(raises=True))
    assert out["verdicts"] == {"unavailable": 3}
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM matches").fetchone()["n"] == 0

    resolve.run(path, limit=3, delay=0, resolver=_res())
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM matches").fetchone()["n"] == 3


def test_hidden_tracks_are_skipped(path):
    with db.connect(path) as conn:
        conn.execute("UPDATE tracks SET hidden = 1")
    assert resolve.run(path, limit=10, delay=0, resolver=_res())["attempted"] == 0


def test_the_verdict_tally_is_reported(path):
    out = resolve.run(path, limit=4, delay=0, resolver=_res())
    assert sum(out["verdicts"].values()) == 4


def test_starred_tracks_are_resolved_first(path):
    """A partial run should cover what you actually care about."""
    resolve.run(path, limit=2, delay=0, resolver=_res())
    with db.connect(path) as conn:
        rows = conn.execute(
            "SELECT t.starred FROM matches m JOIN tracks t"
            " ON t.track_key = m.track_key").fetchall()
    assert all(r["starred"] == 1 for r in rows)


# --------------------------------------------------------------------------
# Daemon mode
# --------------------------------------------------------------------------

def test_loop_clears_the_backlog(path):
    out = resolve.loop(path, batch=2, delay=0, idle=0, rounds=5, resolver=_res())
    assert out["attempted"] == 6
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM matches").fetchone()["n"] == 6


def test_loop_picks_up_tracks_added_after_it_started(path):
    resolve.loop(path, batch=10, delay=0, idle=0, rounds=1, resolver=_res())
    with db.connect(path) as conn:
        db.record_play(conn, parse("Latecomer - Arrived Later"), "trance",
                       _stamp(), duration_s=300)
    out = resolve.loop(path, batch=10, delay=0, idle=0, rounds=1, resolver=_res())
    assert out["attempted"] == 1


def test_loop_stops_when_asked(path):
    resolve._stop = True
    try:
        out = resolve.loop(path, batch=10, delay=0, idle=0, resolver=_res())
        assert out["attempted"] == 0
    finally:
        resolve._stop = False


# --------------------------------------------------------------------------
# added_at
# --------------------------------------------------------------------------

def test_added_at_records_when_we_saw_it_not_when_it_aired(path):
    """DI's airplay time can be minutes old, or hours on a stale snapshot."""
    aired = "2026-01-01T00:00:00+00:00"
    with db.connect(path) as conn:
        parsed = parse("Old Broadcast - Ancient Track")
        db.record_play(conn, parsed, "trance", aired)
        row = conn.execute(
            "SELECT first_seen, added_at FROM tracks WHERE track_key = ?",
            (parsed.key,)).fetchone()
    assert row["first_seen"] == aired
    assert row["added_at"] > aired
    assert row["added_at"].startswith("20")


def test_added_at_is_not_rewritten_on_a_later_play(path):
    with db.connect(path) as conn:
        parsed = parse("Repeat - Offender")
        db.record_play(conn, parsed, "trance", _stamp(50))
        first = conn.execute("SELECT added_at FROM tracks WHERE track_key = ?",
                             (parsed.key,)).fetchone()["added_at"]
        db.record_play(conn, parsed, "house", _stamp(0))
        again = conn.execute("SELECT added_at FROM tracks WHERE track_key = ?",
                             (parsed.key,)).fetchone()["added_at"]
    assert first == again
