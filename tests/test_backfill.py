"""Recovering tracks the poller never saw. Nothing here touches the network."""

from __future__ import annotations

import httpx
import pytest

from tracker import backfill, db
from tracker.client import AudioAddict
from tracker.normalize import parse

CHANNELS = [{"id": 1, "key": "trance", "name": "Trance", "public": False},
            {"id": 2, "key": "house", "name": "House", "public": False}]


def entry(artist, title, started, cid=1):
    return {"channel_id": cid, "display_artist": artist, "display_title": title,
            "track": f"{artist} - {title}", "started": started, "duration": 300,
            "art_url": "//cdn/x.jpg", "release": "An Album"}


def stub(history: dict[str, list], fail: set[str] | None = None) -> AudioAddict:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/channels"):
            return httpx.Response(200, json=CHANNELS)
        cid = path.rsplit("/", 1)[-1]
        if fail and cid in fail:
            return httpx.Response(500, json={})
        return httpx.Response(200, json=history.get(cid, []))

    api = AudioAddict()
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    return api


@pytest.fixture
def path(tmp_path):
    p = str(tmp_path / "b.db")
    db.init(p)
    with db.connect(p) as conn:
        db.upsert_channel(conn, "trance", "Trance")
        db.upsert_channel(conn, "house", "House")
    return p


def test_recovers_tracks_the_poller_never_saw(path):
    api = stub({"1": [entry("A", "One", 1785700000),
                      entry("B", "Two", 1785700400)]})
    out = backfill.run(path, api=api, delay=0)
    assert out["new_tracks"] == 2
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM tracks").fetchone()["n"] == 2


def test_a_second_sweep_double_counts_nothing(path):
    """Plays are keyed on (track, channel, started), exactly as when polling."""
    hist = {"1": [entry("A", "One", 1785700000)]}
    backfill.run(path, api=stub(hist), delay=0)
    out = backfill.run(path, api=stub(hist), delay=0)
    assert out["new_tracks"] == 0
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM plays").fetchone()["n"] == 1
        assert conn.execute(
            "SELECT play_count n FROM tracks").fetchone()["n"] == 1


def test_a_known_track_on_an_unseen_airing_counts_as_recovered(path):
    """Same track, a later play the poller was not up for."""
    backfill.run(path, api=stub({"1": [entry("A", "One", 1785700000)]}), delay=0)
    out = backfill.run(path, api=stub({"1": [entry("A", "One", 1785709999)]}),
                       delay=0)
    assert out["new_tracks"] == 0 and out["recovered_plays"] == 1
    with db.connect(path) as conn:
        assert conn.execute("SELECT COUNT(*) n FROM plays").fetchone()["n"] == 2


def test_channels_outside_the_log_are_never_swept(path):
    """The endpoint serves ids from sister networks; those are not this log."""
    api = stub({"1": [entry("A", "One", 1785700000)],
                "99": [entry("Country Singer", "Not Ours", 1785700000, cid=99)]})
    out = backfill.run(path, api=api, delay=0)
    assert out["channels"] == 2
    with db.connect(path) as conn:
        artists = {r["artist"] for r in conn.execute("SELECT artist FROM tracks")}
    assert "Country Singer" not in artists


def test_one_failing_channel_does_not_abort_the_sweep(path):
    api = stub({"1": [entry("A", "One", 1785700000)],
                "2": [entry("B", "Two", 1785700000, cid=2)]}, fail={"1"})
    out = backfill.run(path, api=api, delay=0)
    assert out["failed"] == 1 and out["new_tracks"] == 1


def test_junk_entries_are_dropped(path):
    api = stub({"1": [entry("", "", 1785700000), entry("A", "One", 1785700001)]})
    assert backfill.run(path, api=api, delay=0)["new_tracks"] == 1


def test_art_and_duration_are_captured_during_backfill(path):
    backfill.run(path, api=stub({"1": [entry("A", "One", 1785700000)]}), delay=0)
    with db.connect(path) as conn:
        row = conn.execute("SELECT art_url, release, duration_s FROM tracks").fetchone()
    assert row["art_url"].startswith("https://") and row["duration_s"] == 300
    assert row["release"] == "An Album"


def test_the_sweep_is_recorded(path):
    backfill.run(path, api=stub({"1": []}), delay=0)
    with db.connect(path) as conn:
        assert db.get_meta(conn, "last_backfill")
