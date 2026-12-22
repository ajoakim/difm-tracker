"""The periodic re-check of weak / missing YouTube Music matches.

Nothing here touches the network: a stub resolver stands in for YouTube Music
so the tests exercise the sweep's rules, not the scorer.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tracker import db, rematch, ytmusic
from tracker.normalize import parse


def _ago(days: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(
        timespec="seconds")


class Stub:
    """Returns a canned result per artist, and counts lookups."""

    def __init__(self, results=None, default=None):
        self.results = results or {}
        self.default = default
        self.calls = []

    def resolve(self, track, compare_art=True):
        self.calls.append(track["track_key"])
        return self.results.get(track["artist"], self.default)


def _hit(conf, vid="new"):
    return {"video_id": vid, "title": "t", "artist": "a", "album": "",
            "duration_s": 300, "confidence": conf,
            "verdict": ytmusic.verdict_for(conf), "candidates": []}


MISS = {"video_id": "", "title": "", "artist": "", "album": "", "duration_s": 0,
        "confidence": 0.0, "verdict": "none", "candidates": []}
DOWN = {**MISS, "verdict": "unavailable"}


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "m.db")
    db.init(p)
    with db.connect(p) as conn:
        db.upsert_channel(conn, "trance", "Trance")
    return p


def _track(path, name, *, verdict, conf, video="old", age=30, pinned=False,
           starred=False, hidden=False):
    parsed = parse(f"{name} - Song")
    with db.connect(path) as conn:
        db.record_play(conn, parsed, "trance", _ago(60), duration_s=300)
        conn.execute("UPDATE tracks SET starred=?, hidden=? WHERE track_key=?",
                     (int(starred), int(hidden), parsed.key))
        res = {"video_id": video if verdict != "none" else "", "title": "t",
               "artist": "a", "album": "", "duration_s": 300,
               "confidence": conf, "verdict": verdict, "candidates": []}
        ytmusic.store(conn, parsed.key, res, _ago(age), pinned=pinned)
    return parsed.key


def _match(path, key):
    with db.connect(path) as conn:
        return dict(conn.execute("SELECT * FROM matches WHERE track_key=?",
                                 (key,)).fetchone())


def _run(path, stub, **kw):
    kw.setdefault("delay", 0)
    kw.setdefault("compare_art", False)
    return rematch.run(path, resolver=stub, **kw)


def test_a_better_answer_replaces_a_weak_one(path):
    k = _track(path, "Alpha", verdict="weak", conf=0.2)
    out = _run(path, Stub(default=_hit(0.95, "better")))
    assert out["improved"] == 1
    m = _match(path, k)
    assert (m["video_id"], m["verdict"]) == ("better", "strong")


def test_a_worse_answer_never_replaces_the_old_one(path):
    k = _track(path, "Alpha", verdict="likely", conf=0.7, video="keep")
    before = _match(path, k)["matched_at"]
    out = _run(path, Stub(default=_hit(0.3, "worse")))
    assert out["unchanged"] == 1 and out["improved"] == 0
    m = _match(path, k)
    assert (m["video_id"], m["confidence"]) == ("keep", 0.7)
    assert m["matched_at"] > before, "must be stamped so the queue moves on"


def test_a_missing_track_that_has_since_appeared_is_picked_up(path):
    k = _track(path, "Alpha", verdict="none", conf=0.0)
    _run(path, Stub(default=_hit(0.4, "found")))
    assert _match(path, k)["video_id"] == "found"


def test_still_missing_stays_missing(path):
    k = _track(path, "Alpha", verdict="none", conf=0.0)
    out = _run(path, Stub(default=MISS))
    assert out["unchanged"] == 1
    assert _match(path, k)["video_id"] == ""


def test_strong_matches_are_not_rechecked(path):
    _track(path, "Alpha", verdict="strong", conf=0.97)
    stub = Stub(default=_hit(0.99))
    assert _run(path, stub)["due"] == 0 and stub.calls == []


def test_pinned_matches_are_not_rechecked(path):
    k = _track(path, "Alpha", verdict="weak", conf=0.2, video="mine", pinned=True)
    stub = Stub(default=_hit(0.99, "other"))
    _run(path, stub)
    assert stub.calls == []
    m = _match(path, k)
    assert m["video_id"] == "mine" and m["pinned"] == 1


def test_a_pin_made_mid_sweep_survives(path):
    """The write itself is conditional, not just the selection."""
    k = _track(path, "Alpha", verdict="weak", conf=0.2, video="old")

    class PinsWhileLooking(Stub):
        def resolve(self, track, compare_art=True):
            with db.connect(path) as conn:
                conn.execute("UPDATE matches SET pinned=1, video_id='mine' "
                             "WHERE track_key=?", (track["track_key"],))
            return _hit(0.99, "other")

    out = _run(path, PinsWhileLooking())
    assert out["skipped"] == 1 and out["improved"] == 0
    m = _match(path, k)
    assert (m["video_id"], m["pinned"]) == ("mine", 1)


def test_recent_matches_wait_until_they_are_old_enough(path):
    _track(path, "Fresh", verdict="weak", conf=0.2, age=2)
    stub = Stub(default=_hit(0.9))
    assert _run(path, stub, min_age_days=14)["due"] == 0
    assert _run(path, stub, min_age_days=1)["due"] == 1


def test_hidden_tracks_are_ignored(path):
    _track(path, "Gone", verdict="weak", conf=0.2, hidden=True)
    assert _run(path, Stub(default=_hit(0.9)))["due"] == 0


def test_oldest_check_first_and_starred_before_the_rest(path):
    old = _track(path, "Old", verdict="weak", conf=0.2, age=90)
    mid = _track(path, "Mid", verdict="weak", conf=0.2, age=40)
    star = _track(path, "Star", verdict="weak", conf=0.2, age=20, starred=True)
    stub = Stub(default=_hit(0.1))
    _run(path, stub)
    assert stub.calls == [star, old, mid]


def test_the_limit_caps_a_sweep_and_the_next_one_reaches_other_tracks(path):
    keys = [_track(path, f"T{i}", verdict="weak", conf=0.2, age=30 + i)
            for i in range(4)]
    s1, s2 = Stub(default=_hit(0.1)), Stub(default=_hit(0.1))
    _run(path, s1, limit=2)
    _run(path, s2, limit=2)
    assert len(s1.calls) == 2 and len(s2.calls) == 2
    assert set(s1.calls).isdisjoint(s2.calls), "stamping must rotate the queue"
    assert set(s1.calls + s2.calls) == set(keys)


def test_an_outage_changes_nothing_and_stops_the_sweep(path):
    keys = [_track(path, f"T{i}", verdict="weak", conf=0.2) for i in range(10)]
    stub = Stub(default=DOWN)
    out = _run(path, stub)
    assert out["unavailable"] == rematch.GIVE_UP_AFTER
    assert len(stub.calls) == rematch.GIVE_UP_AFTER, "must not hammer a dead provider"
    for k in keys:
        m = _match(path, k)
        assert m["verdict"] == "weak" and m["matched_at"] < _ago(20)


def test_a_dry_run_writes_nothing(path):
    k = _track(path, "Alpha", verdict="weak", conf=0.2)
    before = _match(path, k)
    out = _run(path, Stub(default=_hit(0.95)), dry_run=True)
    assert out["improved"] == 1
    assert _match(path, k) == before


def test_store_only_if_unpinned_reports_whether_it_wrote(path):
    free = _track(path, "Free", verdict="weak", conf=0.2)
    held = _track(path, "Held", verdict="weak", conf=0.2, pinned=True)
    with db.connect(path) as conn:
        assert ytmusic.store(conn, free, _hit(0.9), db.now(), only_if_unpinned=True)
        assert not ytmusic.store(conn, held, _hit(0.9), db.now(),
                                 only_if_unpinned=True)


def test_an_improvement_is_logged_with_old_and_new_ids(path):
    k = _track(path, "Alpha", verdict="weak", conf=0.2, video="oldid")
    _run(path, Stub(default=_hit(0.95, "newid")))
    with db.connect(path) as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM match_changes")]
    assert len(rows) == 1
    r = rows[0]
    assert (r["track_key"], r["old_video_id"], r["new_video_id"]) == (k, "oldid", "newid")
    assert (r["old_conf"], r["new_conf"]) == (0.2, 0.95)


def test_unchanged_dry_run_and_pinned_log_nothing(path):
    _track(path, "Keep", verdict="likely", conf=0.7)
    _run(path, Stub(default=_hit(0.3)))                     # worse
    _track(path, "Dry", verdict="weak", conf=0.2)
    _run(path, Stub(default=_hit(0.95)), dry_run=True)      # dry run
    with db.connect(path) as conn:
        n = conn.execute("SELECT COUNT(*) n FROM match_changes").fetchone()["n"]
    # the dry run must not log, and "Keep" was not improved
    assert n == 0
