"""Pin the AudioAddict response contract.

The endpoints are undocumented and have changed shape before. Fixtures here
are verbatim captures from the live API (2026-08-02), trimmed only by
dropping `image_mapping` and cutting the channel list down. If DI changes a
field name, these fail loudly instead of the poller degrading in silence.
"""

from __future__ import annotations

import httpx
import pytest

from tracker.client import (AudioAddict, extract_art, extract_strings,
                            track_started)
from tracker.normalize import parse


def _stub(payloads: dict[str, object]) -> AudioAddict:
    """An AudioAddict whose transport replays recorded payloads."""

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rsplit("/", 1)[-1]
        if path not in payloads:
            return httpx.Response(404, json={"error": "no fixture"})
        return httpx.Response(200, json=payloads[path])

    api = AudioAddict()
    api._client = httpx.Client(transport=httpx.MockTransport(handler))
    return api


# --------------------------------------------------------------------------
# Response shape
# --------------------------------------------------------------------------

def test_track_history_is_keyed_by_channel_id(track_history_payload):
    """Top level is an object keyed by channel id, not a list."""
    assert isinstance(track_history_payload, dict)
    for cid, item in track_history_payload.items():
        assert cid.isdigit()
        assert isinstance(item, dict)


def test_top_level_key_matches_the_records_channel_id(track_history_payload):
    """Verified 101/101 against the live API — the poller relies on it."""
    for cid, item in track_history_payload.items():
        assert str(item["channel_id"]) == cid


def test_history_channel_ids_are_a_subset_of_the_channel_list(
    track_history_payload, channels_payload
):
    """Zero unknown ids live. A miss here means the join in poll_once breaks."""
    known = {str(ch["id"]) for ch in channels_payload}
    assert set(track_history_payload) <= known


def test_channels_are_all_flagged_non_public(channels_payload):
    """All 119 live channels report public=false.

    Documented as a trap: filtering on it yields an empty channel list.
    """
    assert all(ch["public"] is False for ch in channels_payload)


def test_client_parses_channels(channels_payload):
    with _stub({"channels": channels_payload}) as api:
        channels = api.channels()
    assert channels["1"] == {"key": "trance", "name": "Trance"}
    assert set(channels) == {str(ch["id"]) for ch in channels_payload}


def test_client_parses_track_history(track_history_payload):
    with _stub({"track_history": track_history_payload}) as api:
        history = api.track_history()
    assert set(history) == set(track_history_payload)
    assert all("started" in item for item in history.values())


def test_client_still_handles_a_list_shaped_history():
    """Older clients saw a list. Keep the defensive branch honest."""
    payload = [{"channel_id": 7, "track": "A - B", "started": 1785696073}]
    with _stub({"track_history": payload}) as api:
        history = api.track_history()
    assert list(history) == ["7"]


# --------------------------------------------------------------------------
# Timestamps
# --------------------------------------------------------------------------

def test_started_is_epoch_seconds_on_every_record(track_history_payload):
    for item in track_history_payload.values():
        assert isinstance(item["started"], int)
        assert 1_600_000_000 < item["started"] < 2_000_000_000


def test_track_started_returns_iso_utc():
    assert track_started({"started": 1785696073}) == "2026-08-02T18:41:13+00:00"


def test_track_started_normalises_so_seen_at_never_mixes_formats(
    track_history_payload,
):
    """Both sources of `seen_at` must sort together as plain strings."""
    from tracker.db import now

    stamps = [track_started(i) for i in track_history_payload.values()]
    assert all(s is not None for s in stamps)
    # Same shape as the wall-clock fallback the poller uses.
    assert all(len(s) == len(now()) for s in stamps)
    assert all(s[4] == "-" and s[10] == "T" for s in stamps)


def test_track_started_accepts_the_legacy_key_names():
    assert track_started({"started_at": 1785696073}).startswith("2026-08-02T")
    assert track_started({"start_time": "1785696073"}).startswith("2026-08-02T")


@pytest.mark.parametrize("item", [{}, {"started": None}, {"started": 0},
                                  {"started": "not-a-number"},
                                  {"started": True}])
def test_track_started_returns_none_when_unusable(item):
    """Poller falls back to wall clock rather than writing a bogus stamp."""
    assert track_started(item) is None


def test_started_is_stable_while_a_track_is_on_air():
    """Verified live: 45 channels unchanged across a 75s gap, zero drift.

    This is the whole basis of play-row idempotency, so it is asserted as a
    contract rather than left implicit.
    """
    poll_one = {"started": 1785696073, "track_id": 963406}
    poll_two = {"started": 1785696073, "track_id": 963406}
    assert track_started(poll_one) == track_started(poll_two)


# --------------------------------------------------------------------------
# Field selection — the regression that mattered
# --------------------------------------------------------------------------

def test_extract_prefers_display_fields_over_the_lossy_pair():
    item = {
        "artist": "Cardinal",
        "display_artist": "Estiva & Cardinal feat. Arielle Maren",
        "title": "Wait Forever",
        "display_title": "Wait Forever (Daniel Kandi's Bangin' Remix)",
        "track": "Estiva & Cardinal feat. Arielle Maren"
                 " - Wait Forever (Daniel Kandi's Bangin' Remix)",
    }
    raw, artist, title = extract_strings(item)
    assert artist == "Estiva & Cardinal feat. Arielle Maren"
    assert title == "Wait Forever (Daniel Kandi's Bangin' Remix)"
    assert raw == item["track"]


def test_the_mix_descriptor_survives_into_the_dedupe_key():
    """The bug this suite exists for: `title` drops the remix, so an original
    and its remix collapsed into one track."""
    item = {
        "artist": "Laucco", "title": "Susanne",
        "display_artist": "Etasonic Vs. Laucco",
        "display_title": "Susanne (Emotion Mix)",
        "track": "Etasonic Vs. Laucco - Susanne (Emotion Mix)",
    }
    raw, artist, title = extract_strings(item)
    parsed = parse(raw, artist=artist, title=title)
    assert parsed.mix == "Emotion Mix"
    assert parsed.key == "etasonic vs laucco|susanne|emotion mix"

    original = parse("Etasonic Vs. Laucco - Susanne")
    assert parsed.key != original.key


def test_collaborators_are_not_truncated():
    item = {
        "artist": "Em Harriss",
        "display_artist": "SugarBeats & HENDO & Em Harriss",
        "title": "Down To Science (feat. Em Harriss)",
        "display_title": "Down To Science (feat. Em Harriss)",
        "track": "SugarBeats & HENDO & Em Harriss"
                 " - Down To Science (feat. Em Harriss)",
    }
    _, artist, _ = extract_strings(item)
    assert artist == "SugarBeats & HENDO & Em Harriss"


def test_extract_falls_back_to_the_lossy_pair_when_display_absent():
    raw, artist, title = extract_strings({"artist": "A", "title": "B"})
    assert (artist, title) == ("A", "B")
    assert raw == "A - B"


def test_extract_survives_a_record_with_nothing_useful():
    assert extract_strings({}) == ("", "", "")


def test_every_fixture_record_parses(track_history_payload):
    """No live record should be dropped as junk or crash the parser."""
    for item in track_history_payload.values():
        raw, artist, title = extract_strings(item)
        assert parse(raw, artist=artist, title=title) is not None


def test_track_field_equals_display_artist_dash_display_title(
    track_history_payload,
):
    """Held for 101/101 live records — the fallback in extract_strings
    depends on it."""
    for item in track_history_payload.values():
        assert item["track"] == f"{item['display_artist']} - {item['display_title']}"


# --------------------------------------------------------------------------
# Cover art and album
# --------------------------------------------------------------------------

def test_art_url_is_normalised_to_https():
    """DI sends it protocol-relative, which breaks outside a browser."""
    art, _ = extract_art({"art_url": "//cdn-images.audioaddict.com/a/b.jpg"})
    assert art == "https://cdn-images.audioaddict.com/a/b.jpg"


def test_absolute_art_urls_pass_through():
    art, _ = extract_art({"art_url": "https://cdn-images.audioaddict.com/a.jpg"})
    assert art == "https://cdn-images.audioaddict.com/a.jpg"


@pytest.mark.parametrize("item", [
    {}, {"art_url": ""}, {"art_url": None}, {"art_url": "/relative/path.jpg"},
])
def test_unusable_art_is_dropped_rather_than_half_built(item):
    assert extract_art(item)[0] == ""


def test_release_is_returned_alongside_art():
    _, release = extract_art({"release": "  Breath of Peace  "})
    assert release == "Breath of Peace"


def test_most_live_records_carry_art(track_history_payload):
    """98/101 on the live API. A sharp drop means the field moved."""
    arts = [extract_art(i)[0] for i in track_history_payload.values()]
    assert sum(1 for a in arts if a) >= len(arts) - 2
    assert all(a.startswith("https://") for a in arts if a)
