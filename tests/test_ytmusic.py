"""Matching a logged track to a YouTube Music entry.

Every test here stubs the catalogue. Nothing in this suite touches the
network, so a YouTube change breaks the app loudly at runtime rather than
turning CI red for unrelated reasons.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from tracker import app as app_module
from tracker import db, ytmusic
from tracker.normalize import parse


def _stamp(day=0, seq=0) -> str:
    return (datetime.now(timezone.utc).replace(microsecond=0)
            - timedelta(days=day, seconds=seq)).isoformat(timespec="seconds")


class FakeYT:
    """Stands in for ytmusicapi. `raises` simulates the provider going away."""

    def __init__(self, results, raises=False):
        self.results, self.raises, self.calls = results, raises, 0

    def search(self, query, filter=None, limit=5):
        self.calls += 1
        if self.raises:
            raise RuntimeError("provider unavailable")
        return self.results[:limit]


def yt_song(title, artists, seconds, album=None, vid="abc123"):
    return {"videoId": vid, "title": title,
            "artists": [{"name": a} for a in artists],
            "album": {"name": album} if album else None,
            "duration_seconds": seconds}


TRACK = {"artist": "Loui & Scibi", "title": "Believe Me",
         "mix": "Hot Sand Remix", "release": "Believe Me (Remixes)",
         "duration_s": 346,
         "search_query": "Loui & Scibi Believe Me Hot Sand Remix"}


# --------------------------------------------------------------------------
# Duration parsing
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value, expected", [
    ("5:46", 346), ("0:45", 45), ("1:02:03", 3723), (346, 346),
    ("", 0), (None, 0), ("nonsense", 0), (0, 0), (-5, 0),
])
def test_duration_parsing(value, expected):
    assert ytmusic._seconds(value) == expected


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------

def test_the_right_remix_outscores_the_original():
    """The whole reason the dedupe key keeps the mix descriptor."""
    remix = ytmusic._normalise(yt_song(
        "Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, "Believe Me (Remixes)"))
    original = ytmusic._normalise(yt_song(
        "Believe Me (Extended Mix)", ["Loui & Scibi"], 259, "Believe Me (Remixes)"))
    assert ytmusic.score(TRACK, remix)[0] > ytmusic.score(TRACK, original)[0]


def test_an_exact_duration_is_decisive():
    close = ytmusic._normalise(yt_song("Believe Me (Hot Sand Remix)",
                                       ["Loui & Scibi"], 346))
    far = ytmusic._normalise(yt_song("Believe Me (Hot Sand Remix)",
                                     ["Loui & Scibi"], 600))
    near, _ = ytmusic.score(TRACK, close)
    away, reasons = ytmusic.score(TRACK, far)
    assert near > away
    assert any("duration off by" in r for r in reasons)


def test_a_matching_title_alone_does_not_reach_strong():
    """An artist's discography is full of same-titled tracks."""
    wrong_artist = ytmusic._normalise(yt_song(
        "Believe Me (Hot Sand Remix)", ["Someone Else Entirely"], 999))
    conf, _ = ytmusic.score(TRACK, wrong_artist)
    assert ytmusic.verdict_for(conf) != "strong"


def test_an_artist_match_alone_does_not_reach_strong():
    wrong_title = ytmusic._normalise(yt_song(
        "A Completely Different Song", ["Loui & Scibi"], 999))
    conf, _ = ytmusic.score(TRACK, wrong_title)
    assert ytmusic.verdict_for(conf) != "strong"


def test_a_full_agreement_is_strong():
    exact = ytmusic._normalise(yt_song(
        "Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, "Believe Me (Remixes)"))
    conf, reasons = ytmusic.score(TRACK, exact)
    assert ytmusic.verdict_for(conf) == "strong"
    assert "title matches" in reasons and "artist matches" in reasons


def test_missing_duration_is_neither_rewarded_nor_punished():
    unknown = ytmusic._normalise(yt_song("Believe Me (Hot Sand Remix)",
                                         ["Loui & Scibi"], 0))
    conf, reasons = ytmusic.score({**TRACK, "duration_s": 0}, unknown)
    assert "duration unknown" in reasons
    assert 0 < conf < 1


@pytest.mark.parametrize("conf, expect", [
    (0.95, "strong"), (0.80, "strong"), (0.70, "likely"),
    (0.55, "likely"), (0.40, "weak"), (0.0, "weak"),
])
def test_verdict_bands(conf, expect):
    assert ytmusic.verdict_for(conf) == expect


# --------------------------------------------------------------------------
# Resolving
# --------------------------------------------------------------------------

def test_resolve_ranks_the_best_candidate_first():
    yt = FakeYT([
        yt_song("Don't Lie (Hot Sand Remix)", ["Loui & Scibi"], 386, vid="wrong"),
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346,
                "Believe Me (Remixes)", vid="right"),
    ])
    out = ytmusic.Resolver(yt).resolve(TRACK)
    assert out["video_id"] == "right"
    assert out["verdict"] == "strong"
    assert out["url"] == "https://music.youtube.com/watch?v=right"
    assert [c["video_id"] for c in out["candidates"]] == ["wrong"]


def test_a_provider_outage_degrades_to_a_search_link(caplog):
    """A failed lookup must still leave the user one click from an answer."""
    out = ytmusic.Resolver(FakeYT([], raises=True)).resolve(TRACK)
    assert out["verdict"] == "unavailable"
    assert out["video_id"] == ""
    assert out["url"].startswith("https://music.youtube.com/search?q=")
    assert "Loui" in out["url"]


def test_no_results_is_distinct_from_an_outage():
    out = ytmusic.Resolver(FakeYT([])).resolve(TRACK)
    assert out["verdict"] == "none"
    assert out["search_url"].startswith("https://music.youtube.com/search?q=")


def test_results_without_a_video_id_are_discarded():
    yt = FakeYT([{"title": "x", "artists": [], "duration_seconds": 10}])
    assert ytmusic.Resolver(yt).resolve(TRACK)["verdict"] == "none"


# --------------------------------------------------------------------------
# API
# --------------------------------------------------------------------------

@pytest.fixture
def client(tmp_path, monkeypatch):
    path = str(tmp_path / "m.db")
    monkeypatch.setattr(app_module, "DB_PATH", path)
    db.init(path)
    with db.connect(path) as conn:
        db.upsert_channel(conn, "trance", "Trance")
        db.record_play(conn, parse("Loui & Scibi - Believe Me (Hot Sand Remix)"),
                       "trance", _stamp(), release="Believe Me (Remixes)",
                       duration_s=346)
    with TestClient(app_module.app) as c:
        yield c


def _install(monkeypatch, yt):
    monkeypatch.setattr(ytmusic.Resolver, "_yt", lambda self: yt)
    return yt


def _key(client):
    return client.get("/api/tracks").json()["items"][0]["key"]


def test_match_endpoint_resolves_and_caches(client, monkeypatch):
    yt = _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346,
                "Believe Me (Remixes)", vid="right")]))
    key = _key(client)

    first = client.post(f"/api/tracks/{key}/match").json()
    assert first["video_id"] == "right" and first["cached"] is False
    assert yt.calls == 1

    second = client.post(f"/api/tracks/{key}/match").json()
    assert second["cached"] is True and second["video_id"] == "right"
    assert yt.calls == 1, "a cached match must not hit the provider again"


def test_refresh_bypasses_the_cache(client, monkeypatch):
    yt = _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="right")]))
    key = _key(client)
    client.post(f"/api/tracks/{key}/match")
    client.post(f"/api/tracks/{key}/match", params={"refresh": True})
    assert yt.calls == 2


def test_an_outage_is_not_cached(client, monkeypatch):
    """Otherwise the next click replays the failure instead of retrying."""
    yt = _install(monkeypatch, FakeYT([], raises=True))
    key = _key(client)
    out = client.post(f"/api/tracks/{key}/match").json()
    assert out["verdict"] == "unavailable"

    _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="right")]))
    again = client.post(f"/api/tracks/{key}/match").json()
    assert again["video_id"] == "right"


def test_matching_an_unknown_track_is_404(client, monkeypatch):
    _install(monkeypatch, FakeYT([]))
    assert client.post("/api/tracks/no|such|/match").status_code == 404


def test_a_candidate_can_be_pinned(client, monkeypatch):
    _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="right"),
        yt_song("Believe Me (Extended Mix)", ["Loui & Scibi"], 259, vid="alt"),
    ]))
    key = _key(client)
    client.post(f"/api/tracks/{key}/match")

    pinned = client.post(f"/api/tracks/{key}/match/pin",
                         json={"video_id": "alt"}).json()
    assert pinned["video_id"] == "alt" and pinned["verdict"] == "pinned"

    again = client.post(f"/api/tracks/{key}/match").json()
    assert again["video_id"] == "alt" and again["pinned"] is True
    assert "right" in [c["video_id"] for c in again["candidates"]]


def test_pinning_something_not_offered_is_rejected(client, monkeypatch):
    _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="right")]))
    key = _key(client)
    client.post(f"/api/tracks/{key}/match")
    r = client.post(f"/api/tracks/{key}/match/pin", json={"video_id": "made-up"})
    assert r.status_code == 404


def test_pinning_before_resolving_is_rejected(client, monkeypatch):
    _install(monkeypatch, FakeYT([]))
    key = _key(client)
    r = client.post(f"/api/tracks/{key}/match/pin", json={"video_id": "x"})
    assert r.status_code == 409


def test_tracks_carry_a_resolved_match(client, monkeypatch):
    """So an already-resolved row shows its link without another click."""
    _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="right")]))
    key = _key(client)

    assert client.get("/api/tracks").json()["items"][0]["match"] is None
    client.post(f"/api/tracks/{key}/match")

    m = client.get("/api/tracks").json()["items"][0]["match"]
    assert m["video_id"] == "right"
    assert m["verdict"] == "strong"
    assert m["url"] == "https://music.youtube.com/watch?v=right"


def test_the_candidate_list_is_capped(client, monkeypatch):
    """ytmusicapi treats limit as a soft minimum and over-returns; an
    uncapped list bloats both the cache row and the UI."""
    many = [yt_song(f"Believe Me {i}", ["Loui & Scibi"], 346, vid=f"v{i}")
            for i in range(20)]
    yt = FakeYT(many)
    monkeypatch.setattr(FakeYT, "search",
                        lambda self, q, filter=None, limit=5: many)  # ignore limit
    out = ytmusic.Resolver(yt).resolve(TRACK, limit=5)
    assert len(out["candidates"]) == 4      # 5 returned, best promoted


# --------------------------------------------------------------------------
# Exports
# --------------------------------------------------------------------------

def test_csv_export_carries_the_resolved_link(client, monkeypatch):
    """The export is the want-list you take elsewhere; without the link it
    is half the answer."""
    _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346,
                "Believe Me (Remixes)", vid="right")]))
    key = _key(client)

    head, row = client.get("/api/export.csv").text.splitlines()[:2]
    assert "yt_music_url" in head and "match_verdict" in head
    assert row.endswith(",,")          # unresolved: empty link columns

    client.post(f"/api/tracks/{key}/match")
    row = client.get("/api/export.csv").text.splitlines()[1]
    assert "https://music.youtube.com/watch?v=right" in row
    assert "strong" in row


def test_m3u_keeps_the_link_as_a_comment(client, monkeypatch):
    """Making it the entry would turn a want-list into a playable playlist,
    which is the deferred step."""
    _install(monkeypatch, FakeYT([
        yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="right")]))
    key = _key(client)
    client.post(f"/api/tracks/{key}/match")

    body = client.get("/api/export.m3u").text
    assert "# https://music.youtube.com/watch?v=right  (strong)" in body
    for line in body.splitlines():
        if line.startswith("#"):
            continue
        assert "music.youtube.com" not in line, "link must not be a playable entry"


def test_export_includes_the_album(client, monkeypatch):
    _install(monkeypatch, FakeYT([]))
    head = client.get("/api/export.csv").text.splitlines()[0]
    assert "release" in head


# --------------------------------------------------------------------------
# Cover art as a confidence signal
# --------------------------------------------------------------------------

def _png(shade: int) -> bytes:
    """A tiny solid-colour PNG, so hashing has something real to chew on."""
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("L", (16, 16), shade).save(buf, format="PNG")
    return buf.getvalue()


def _gradient(flip: bool = False) -> bytes:
    from PIL import Image
    import io
    img = Image.new("L", (16, 16))
    for x in range(16):
        for y in range(16):
            img.putpixel((x, y), (255 - x * 16) if flip else x * 16)
    buf = io.BytesIO(); img.save(buf, format="PNG")
    return buf.getvalue()


def test_identical_art_has_zero_distance():
    h = ytmusic.art_hash(_gradient())
    assert h and ytmusic.art_distance(h, h) == 0


def test_different_art_is_far_apart():
    a, b = ytmusic.art_hash(_gradient()), ytmusic.art_hash(_gradient(flip=True))
    assert ytmusic.art_distance(a, b) > 12


def test_unreadable_art_yields_no_hash_rather_than_an_error():
    assert ytmusic.art_hash(b"definitely not an image") == ""
    assert ytmusic.art_distance("", "abc") is None
    assert ytmusic.art_distance("zz", "abc") is None


def test_matching_art_lifts_a_weak_text_match():
    """Measured on real data: one 38% text match had a cover distance of 1
    and was correct. Art has to be able to rescue that."""
    h = ytmusic.art_hash(_gradient())
    track = {**TRACK, "art_hash": h}
    cand = ytmusic._normalise(yt_song("Something Else", ["Other Artist"], 999))
    without, _ = ytmusic.score(track, cand)
    with_art, reasons = ytmusic.score(track, {**cand, "art_hash": h})
    assert with_art > without
    assert any("cover art matches" in r for r in reasons)


def test_differing_art_never_lowers_the_score():
    """A correct match can carry different art — a single reissued on a
    compilation, or a video thumbnail instead of a sleeve."""
    a, b = ytmusic.art_hash(_gradient()), ytmusic.art_hash(_gradient(flip=True))
    cand = ytmusic._normalise(yt_song("Believe Me (Hot Sand Remix)",
                                      ["Loui & Scibi"], 346))
    plain, _ = ytmusic.score(TRACK, cand)
    clashing, reasons = ytmusic.score({**TRACK, "art_hash": a},
                                      {**cand, "art_hash": b})
    assert clashing >= plain, "art disagreement must not be a penalty"
    assert any("cover art differs" in r for r in reasons)


def test_art_is_only_fetched_for_the_leading_candidates():
    """Image fetches cost time; the tail of the list never wins anyway."""
    calls = []
    def fake_fetch(url, timeout=12.0):
        calls.append(url)
        return _gradient()
    many = [yt_song(f"T{i}", ["A"], 300, vid=f"v{i}") for i in range(5)]
    for i, m in enumerate(many):
        m["thumbnails"] = [{"url": f"http://img/{i}.png", "width": 120}]
    r = ytmusic.Resolver(FakeYT(many), fetch=fake_fetch)
    r.resolve({**TRACK, "art_hash": ytmusic.art_hash(_gradient())})
    assert len(calls) == 3


def test_a_failed_art_fetch_does_not_break_the_match():
    def boom(url, timeout=12.0):
        raise OSError("network gone")
    song = yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="ok")
    song["thumbnails"] = [{"url": "http://img/x.png", "width": 120}]
    out = ytmusic.Resolver(FakeYT([song]), fetch=boom).resolve(
        {**TRACK, "art_hash": "ffff0000ffff0000"})
    assert out["video_id"] == "ok" and out["verdict"] in {"strong", "likely"}


def test_art_comparison_can_be_switched_off():
    calls = []
    song = yt_song("Believe Me (Hot Sand Remix)", ["Loui & Scibi"], 346, vid="ok")
    song["thumbnails"] = [{"url": "http://img/x.png", "width": 120}]
    r = ytmusic.Resolver(FakeYT([song]),
                         fetch=lambda u, timeout=12.0: calls.append(u) or _gradient())
    r.resolve({**TRACK, "art_hash": "ff"}, compare_art=False)
    assert calls == []
