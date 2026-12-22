"""API tests, with a seeded database.

The pagination tests deliberately insert rows *between* page fetches — that
is the drift offset pagination cannot survive and cursor pagination must.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from tracker import app as app_module
from tracker import db
from tracker.normalize import parse


def _stamp(day_offset: int, seq: int = 0) -> str:
    base = datetime.now(timezone.utc).replace(microsecond=0)
    return (base - timedelta(days=day_offset, seconds=seq)).isoformat(
        timespec="seconds"
    )


@pytest.fixture
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    monkeypatch.setattr(app_module, "DB_PATH", path)
    db.init(path)
    with db.connect(path) as conn:
        for key, name in [("trance", "Trance"), ("house", "House"),
                          ("chillout", "Chillout")]:
            db.upsert_channel(conn, key, name)
    with TestClient(app_module.app) as c:
        yield c


def _seed(path, n=25, channel="trance", day_offset=0, starred=(), prefix="A"):
    """Seed n distinct tracks.

    `prefix` matters: two _seed calls with the same names produce the same
    dedupe keys, so the second call records extra *plays* of the first
    call's tracks rather than new tracks. Vary it when you want new ones.
    """
    with db.connect(path) as conn:
        for i in range(n):
            parsed = parse(f"{prefix} Artist {i:03d} - Song {i:03d}")
            db.record_play(conn, parsed, channel, _stamp(day_offset, i))
            if i in starred:
                conn.execute(
                    "UPDATE tracks SET starred = 1 WHERE track_key = ?",
                    (parsed.key,),
                )


# --------------------------------------------------------------------------
# Cursor pagination
# --------------------------------------------------------------------------

def test_cursor_walks_every_row_exactly_once(client, tmp_path):
    _seed(str(tmp_path / "api.db"), n=25)

    seen, cursor, pages = [], "", 0
    while True:
        r = client.get("/api/tracks", params={"limit": 10, "cursor": cursor})
        body = r.json()
        seen += [i["key"] for i in body["items"]]
        pages += 1
        if not body["next_cursor"]:
            break
        cursor = body["next_cursor"]
        assert pages < 10, "cursor failed to terminate"

    assert len(seen) == 25
    assert len(set(seen)) == 25, "cursor repeated a row"


def test_cursor_does_not_skip_when_rows_are_inserted_underneath(client, tmp_path):
    """The reason for keyset pagination.

    Page 1 is fetched, the poller inserts 10 newer tracks, then page 2 is
    fetched. With OFFSET the newer rows push the window down and rows are
    missed; with a cursor the second page continues from where it stopped.
    """
    path = str(tmp_path / "api.db")
    _seed(path, n=20, day_offset=1)

    first = client.get("/api/tracks", params={"limit": 10}).json()
    page1 = [i["key"] for i in first["items"]]
    assert len(page1) == 10

    # Poller wakes up and inserts newer tracks, which sort to the front.
    with db.connect(path) as conn:
        for i in range(10):
            db.record_play(conn, parse(f"Newcomer {i} - Fresh {i}"),
                           "house", _stamp(0, i))

    page2 = [i["key"] for i in client.get(
        "/api/tracks",
        params={"limit": 10, "cursor": first["next_cursor"]},
    ).json()["items"]]

    assert not set(page1) & set(page2), "cursor repeated rows"
    assert len(set(page1) | set(page2)) == 20

    # Contrast: offset would have skipped rows outright.
    offset_page2 = [i["key"] for i in client.get(
        "/api/tracks", params={"limit": 10, "offset": 10},
    ).json()["items"]]
    assert set(offset_page2) & set(page1), (
        "expected offset pagination to drift back over page 1"
    )


@pytest.mark.parametrize("sort", ["first_seen", "last_seen", "plays",
                                  "artist", "title"])
@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_cursor_works_for_every_sort(client, tmp_path, sort, direction):
    _seed(str(tmp_path / "api.db"), n=15)
    seen, cursor = [], ""
    for _ in range(10):
        body = client.get("/api/tracks", params={
            "limit": 4, "cursor": cursor, "sort": sort, "direction": direction,
        }).json()
        seen += [i["key"] for i in body["items"]]
        if not body["next_cursor"]:
            break
        cursor = body["next_cursor"]
    assert len(seen) == 15
    assert len(set(seen)) == 15


def test_total_does_not_shrink_while_paging(client, tmp_path):
    _seed(str(tmp_path / "api.db"), n=25)
    first = client.get("/api/tracks", params={"limit": 10}).json()
    second = client.get("/api/tracks", params={
        "limit": 10, "cursor": first["next_cursor"]}).json()
    assert first["total"] == second["total"] == 25


def test_last_page_reports_no_cursor(client, tmp_path):
    _seed(str(tmp_path / "api.db"), n=5)
    body = client.get("/api/tracks", params={"limit": 10}).json()
    assert body["has_more"] is False
    assert body["next_cursor"] is None
    assert len(body["items"]) == 5


def test_cursor_respects_filters(client, tmp_path):
    _seed(str(tmp_path / "api.db"), n=20, starred=range(0, 20, 2))
    seen, cursor = [], ""
    for _ in range(10):
        body = client.get("/api/tracks", params={
            "limit": 3, "cursor": cursor, "starred": True}).json()
        seen += body["items"]
        if not body["next_cursor"]:
            break
        cursor = body["next_cursor"]
    assert len(seen) == 10
    assert all(i["starred"] for i in seen)


def test_malformed_cursor_is_rejected(client):
    assert client.get("/api/tracks", params={"cursor": "!!!"}).status_code == 400
    assert client.get("/api/tracks", params={"cursor": "eyJhIjoxfQ"}).status_code == 400


# --------------------------------------------------------------------------
# Timeline
# --------------------------------------------------------------------------

def test_timeline_fills_empty_days(client, tmp_path):
    path = str(tmp_path / "api.db")
    _seed(path, n=3, day_offset=0, prefix="Recent")
    _seed(path, n=2, day_offset=4, channel="house", prefix="Older")

    body = client.get("/api/timeline", params={"days": 7}).json()
    assert len(body["series"]) == 7
    assert [d["day"] for d in body["series"]] == sorted(
        d["day"] for d in body["series"])
    assert sum(d["new_tracks"] for d in body["series"]) == 5
    assert any(d["new_tracks"] == 0 for d in body["series"])


def test_timeline_cumulative_is_monotonic(client, tmp_path):
    path = str(tmp_path / "api.db")
    for offset in (0, 1, 3, 6):
        _seed(path, n=2, day_offset=offset, channel="trance",
              prefix=f"Day{offset}")
    series = client.get("/api/timeline", params={"days": 10}).json()["series"]
    running = [d["cumulative"] for d in series]
    assert running == sorted(running)
    assert running[-1] == sum(d["new_tracks"] for d in series)


def test_timeline_counts_todays_discoveries(client, tmp_path):
    """Regression: the ISO offset suffix made naive date comparisons wrong."""
    _seed(str(tmp_path / "api.db"), n=4, day_offset=0)
    series = client.get("/api/timeline", params={"days": 2}).json()["series"]
    assert series[-1]["new_tracks"] == 4


def test_timeline_rejects_absurd_ranges(client):
    assert client.get("/api/timeline", params={"days": 0}).status_code == 422
    assert client.get("/api/timeline", params={"days": 5000}).status_code == 422


# --------------------------------------------------------------------------
# Channel signal
# --------------------------------------------------------------------------

def test_channel_signal_reports_star_rate(client, tmp_path):
    path = str(tmp_path / "api.db")
    _seed(path, n=10, channel="trance", starred=range(4), prefix="Tr")
    _seed(path, n=10, channel="house", day_offset=2, prefix="Ho")

    by_key = {c["key"]: c for c in client.get("/api/channels/signal").json()}
    assert by_key["trance"]["tracks"] == 10
    assert by_key["trance"]["starred"] == 4
    assert by_key["trance"]["star_rate"] == 0.4
    assert by_key["house"]["star_rate"] == 0.0


def test_channel_signal_includes_channels_with_no_plays(client):
    by_key = {c["key"]: c for c in client.get("/api/channels/signal").json()}
    assert by_key["chillout"]["tracks"] == 0
    assert by_key["chillout"]["star_rate"] == 0.0, "must not divide by zero"


def test_channel_signal_counts_a_shared_track_for_both_channels(client, tmp_path):
    path = str(tmp_path / "api.db")
    with db.connect(path) as conn:
        parsed = parse("Shared Artist - Shared Song")
        db.record_play(conn, parsed, "trance", _stamp(0, 1))
        db.record_play(conn, parsed, "house", _stamp(0, 2))
        conn.execute("UPDATE tracks SET starred = 1 WHERE track_key = ?",
                     (parsed.key,))

    by_key = {c["key"]: c for c in client.get("/api/channels/signal").json()}
    assert by_key["trance"]["tracks"] == by_key["house"]["tracks"] == 1
    assert by_key["trance"]["starred"] == by_key["house"]["starred"] == 1


def test_channel_signal_does_not_double_count_repeat_plays(client, tmp_path):
    path = str(tmp_path / "api.db")
    with db.connect(path) as conn:
        parsed = parse("Repeat Artist - Repeat Song")
        for i in range(5):
            db.record_play(conn, parsed, "trance", _stamp(i, 0))

    trance = next(c for c in client.get("/api/channels/signal").json()
                  if c["key"] == "trance")
    assert trance["tracks"] == 1
    assert trance["plays"] == 5


# --------------------------------------------------------------------------
# Existing surface still works
# --------------------------------------------------------------------------

def test_stats_counts_new_today(client, tmp_path):
    """Regression: compared an offset-bearing ISO string to datetime()."""
    path = str(tmp_path / "api.db")
    _seed(path, n=3, day_offset=0, prefix="Today")
    _seed(path, n=2, day_offset=5, channel="house", prefix="Week")
    body = client.get("/api/stats").json()
    assert body["tracks"] == 5
    assert body["new_today"] == 3


def test_track_flags_round_trip(client, tmp_path):
    _seed(str(tmp_path / "api.db"), n=1)
    key = client.get("/api/tracks").json()["items"][0]["key"]
    assert client.post(f"/api/tracks/{key}/starred",
                       json={"value": True}).status_code == 200
    assert client.get("/api/tracks").json()["items"][0]["starred"] is True


def test_tracks_report_their_hidden_state(client, tmp_path):
    """The UI cannot render the hide toggle correctly without it."""
    _seed(str(tmp_path / "api.db"), n=2)
    key = client.get("/api/tracks").json()["items"][0]["key"]
    client.post(f"/api/tracks/{key}/hidden", json={"value": True})

    body = client.get("/api/tracks", params={"include_hidden": True}).json()
    by_key = {i["key"]: i for i in body["items"]}
    assert by_key[key]["hidden"] is True
    assert all(i["hidden"] is False for k, i in by_key.items() if k != key)

    assert key not in {i["key"] for i in client.get("/api/tracks").json()["items"]}


def test_unknown_track_flag_is_404(client):
    r = client.post("/api/tracks/nope|nope|/starred", json={"value": True})
    assert r.status_code == 404


def test_track_channels_carry_a_display_name(client, tmp_path):
    """The row shows the channel in text — the bars alone are not decodable
    on touch, and a channel outside the coded slots has no bar at all."""
    _seed(str(tmp_path / "api.db"), n=1, channel="trance")
    ch = client.get("/api/tracks").json()["items"][0]["channels"][0]
    assert ch["key"] == "trance"
    assert ch["name"] == "Trance"
    assert isinstance(ch["hue"], int)


def test_unknown_channel_falls_back_to_its_key(client, tmp_path):
    path = str(tmp_path / "api.db")
    with db.connect(path) as conn:
        db.record_play(conn, parse("Orphan - Song"), "not-in-channels", _stamp(0))
    ch = client.get("/api/tracks").json()["items"][0]["channels"][0]
    assert ch["name"] == "not-in-channels"


def test_new_today_never_exceeds_the_visible_track_count(client, tmp_path):
    """They are shown side by side in the header; a hidden track counted in
    one and not the other reads as a bug."""
    path = str(tmp_path / "api.db")
    _seed(path, n=5, day_offset=0)
    key = client.get("/api/tracks").json()["items"][0]["key"]
    client.post(f"/api/tracks/{key}/hidden", json={"value": True})

    body = client.get("/api/stats").json()
    assert body["new_today"] <= body["tracks"]
    assert body["tracks"] == 4 and body["new_today"] == 4


def test_timeline_window_is_built_in_utc_not_local_time(client, tmp_path, monkeypatch):
    """first_seen is UTC. Building the window from the local date drops the
    newest day for every timezone west of Greenwich, for part of each day."""
    import time as _time
    _seed(str(tmp_path / "api.db"), n=4, day_offset=0, prefix="UTCNow")

    monkeypatch.setenv("TZ", "America/Los_Angeles")
    if hasattr(_time, "tzset"):
        _time.tzset()
    try:
        series = client.get("/api/timeline", params={"days": 3}).json()["series"]
        assert sum(d["new_tracks"] for d in series) == 4, (
            "today's tracks fell outside the window")
    finally:
        monkeypatch.delenv("TZ", raising=False)
        if hasattr(_time, "tzset"):
            _time.tzset()


# --------------------------------------------------------------------------
# Aggregate cache
# --------------------------------------------------------------------------

def test_channel_signal_is_cached_and_refreshes_after_a_star(client, tmp_path):
    import time

    path = str(tmp_path / "api.db")
    _seed(path, n=4, channel="trance", prefix="Ca")

    first = {c["key"]: c for c in client.get("/api/channels/signal").json()}
    assert first["trance"]["starred"] == 0

    # Written behind the API's back: a cached read must not see it yet.
    with db.connect(path) as conn:
        conn.execute("UPDATE tracks SET starred = 1")
    again = {c["key"]: c for c in client.get("/api/channels/signal").json()}
    assert again["trance"]["starred"] == 0

    # Toggling a flag through the API marks the aggregate stale; the old value
    # is still served instantly and the refresh lands in the background.
    key = client.get("/api/tracks").json()["items"][0]["key"]
    assert client.post(f"/api/tracks/{key}/starred", json={"value": True}).status_code == 200
    for _ in range(100):
        got = {c["key"]: c for c in client.get("/api/channels/signal").json()}
        if got["trance"]["starred"] == 4:
            break
        time.sleep(0.02)
    assert got["trance"]["starred"] == 4


def test_timeline_ranges_share_one_cached_aggregate(client, tmp_path, monkeypatch):
    path = str(tmp_path / "api.db")
    _seed(path, n=5, channel="trance", prefix="Tl")
    calls = []
    real = app_module._timeline_raw
    monkeypatch.setattr(app_module, "_timeline_raw",
                        lambda p: calls.append(p) or real(p))

    a = client.get("/api/timeline", params={"days": 45}).json()
    b = client.get("/api/timeline", params={"days": 365}).json()
    assert len(a["series"]) == 45 and len(b["series"]) == 365
    assert a["series"][-1]["new_tracks"] == b["series"][-1]["new_tracks"] == 5
    assert len(calls) == 1, "a different range must not recompute the aggregate"


def test_updated_matches_lists_newest_first_with_ids(client, tmp_path):
    path = str(tmp_path / "api.db")
    _seed(path, n=2, channel="trance", prefix="Um")
    with db.connect(path) as conn:
        keys = [r["track_key"] for r in conn.execute(
            "SELECT track_key FROM tracks ORDER BY track_key")]
        for i, k in enumerate(keys):
            conn.execute(
                "INSERT INTO match_changes (track_key, changed_at, old_video_id,"
                " new_video_id, old_conf, new_conf) VALUES (?,?,?,?,?,?)",
                (k, f"2026-12-2{i}T00:00:00+00:00", f"old{i}", f"new{i}", 0.2, 0.9))
    body = client.get("/api/matches/updated").json()
    assert body["total"] == 2
    assert [i["video_id"] for i in body["items"]] == ["new1", "new0"]
    top = body["items"][0]
    assert top["old_video_id"] == "old1" and top["conf"] == 0.9
    assert top["url"].endswith("watch?v=new1")


def test_updated_matches_is_empty_before_any_recheck(client):
    assert client.get("/api/matches/updated").json() == {"total": 0, "items": []}
