"""End-to-end check that a still-playing track is recorded once, not once
per poll. This is what the `started` fix buys, so it is asserted directly."""

from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from tracker import db, poller
from tracker.client import AudioAddict


@pytest.fixture
def wired(tmp_path, monkeypatch, track_history_payload, channels_payload):
    monkeypatch.setattr(poller, "DB_PATH", str(tmp_path / "t.db"))
    db.init(poller.DB_PATH)

    # Real polls are 60s apart; a test loop runs inside one second. Without
    # an advancing clock the wall-clock fallback returns the same string
    # every sweep and the UNIQUE constraint dedupes for the wrong reason —
    # which makes these tests pass even against the original bug. Advance it.
    clock = {"t": 1785696000}

    def fake_now() -> str:
        clock["t"] += poller.INTERVAL
        return (
            datetime.fromtimestamp(clock["t"], tz=timezone.utc)
            .isoformat(timespec="seconds")
        )

    monkeypatch.setattr(db, "now", fake_now)

    state = {"history": dict(track_history_payload)}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1]
        if path == "channels":
            return httpx.Response(200, json=channels_payload)
        return httpx.Response(200, json=state["history"])

    api = AudioAddict()
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    channels = poller.load_channels(api)
    return api, channels, state


def _counts():
    with db.connect(poller.DB_PATH) as conn:
        return (
            conn.execute("SELECT COUNT(*) c FROM tracks").fetchone()["c"],
            conn.execute("SELECT COUNT(*) c FROM plays").fetchone()["c"],
        )


def test_repolling_the_same_tracks_adds_no_play_rows(wired):
    api, channels, _ = wired

    new, plays = poller.poll_once(api, channels)
    assert new == 10
    first = _counts()

    # Five more sweeps, nothing on air has changed.
    for _ in range(5):
        again, _ = poller.poll_once(api, channels)
        assert again == 0

    assert _counts() == first, "a still-playing track produced duplicate rows"


def test_play_count_does_not_inflate_across_polls(wired):
    api, channels, _ = wired
    for _ in range(4):
        poller.poll_once(api, channels)

    with db.connect(poller.DB_PATH) as conn:
        counts = [r["play_count"] for r in
                  conn.execute("SELECT play_count FROM tracks")]
    assert set(counts) == {1}


def test_a_genuine_track_change_is_recorded(wired):
    api, channels, state = wired
    poller.poll_once(api, channels)
    before_tracks, before_plays = _counts()

    cid = next(iter(state["history"]))
    state["history"][cid] = dict(
        state["history"][cid],
        display_artist="Someone New",
        display_title="A Different Song (Club Mix)",
        track="Someone New - A Different Song (Club Mix)",
        started=1785700000,
        track_id=999999,
    )

    new, _ = poller.poll_once(api, channels)
    assert new == 1
    assert _counts() == (before_tracks + 1, before_plays + 1)


def test_seen_at_is_written_as_iso_not_epoch(wired):
    api, channels, _ = wired
    poller.poll_once(api, channels)

    with db.connect(poller.DB_PATH) as conn:
        stamps = [r["seen_at"] for r in conn.execute("SELECT seen_at FROM plays")]
    assert stamps
    for s in stamps:
        assert s.startswith("20") and "T" in s, f"non-ISO seen_at: {s!r}"


def test_last_poll_meta_is_recorded(wired):
    api, channels, _ = wired
    poller.poll_once(api, channels)
    with db.connect(poller.DB_PATH) as conn:
        assert db.get_meta(conn, "last_poll")
        assert db.get_meta(conn, "last_poll_channels") == "10"
