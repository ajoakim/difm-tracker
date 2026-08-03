"""Thin client for AudioAddict's undocumented metadata endpoints.

Everything here is reverse-engineered from open-source clients, so parsing is
deliberately defensive: response shapes have changed before and will again.
No audio is fetched — only the now-playing metadata DI already shows publicly.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from typing import Any

import httpx

log = logging.getLogger(__name__)

API = "https://api.audioaddict.com/v1"

# The batch endpoint expects a Basic header. It is not an account
# credential: AudioAddict bakes one fixed value into every public client,
# so it identifies the client, not you. It is deliberately not committed —
# set DIFM_AUTH to the value any maintained open-source AudioAddict client
# uses, or read it out of the network tab on the site itself.
#
#   export DIFM_AUTH="Basic <base64 of the shared user:pass>"
AUTH = os.environ.get("DIFM_AUTH", "")

HEADERS = {
    "User-Agent": "difm-tracker/0.1 (metadata-only listening log)",
    "Accept": "application/json",
}
if AUTH:
    HEADERS["Authorization"] = AUTH


class AudioAddict:
    def __init__(self, network: str = "di", timeout: float = 20.0):
        self.network = network
        self._client = httpx.Client(headers=HEADERS, timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _get(self, path: str) -> Any:
        url = f"{API}/{self.network}/{path}"
        resp = self._client.get(url)
        resp.raise_for_status()
        return resp.json()

    def channels(self) -> dict[str, dict]:
        """Map channel id (as str) -> {key, name}."""
        out: dict[str, dict] = {}
        for ch in self._get("channels") or []:
            cid = str(ch.get("id", "")).strip()
            if not cid:
                continue
            out[cid] = {
                "key": ch.get("key") or ch.get("channel_director") or cid,
                "name": ch.get("name") or ch.get("key") or cid,
            }
        return out

    def track_history(self) -> dict[str, dict]:
        """Latest track per channel. Returns channel id (str) -> track dict.

        Seen in the wild as either a dict keyed by channel id, or a list of
        objects carrying a channel_id. Handle both.
        """
        raw = self._get("track_history")
        out: dict[str, dict] = {}

        if isinstance(raw, dict):
            for cid, entry in raw.items():
                item = entry[0] if isinstance(entry, list) and entry else entry
                if isinstance(item, dict):
                    out[str(cid)] = item
        elif isinstance(raw, list):
            for item in raw:
                if not isinstance(item, dict):
                    continue
                cid = item.get("channel_id") or item.get("channel", {}).get("id")
                if cid is not None:
                    out[str(cid)] = item
        else:
            log.warning("Unexpected track_history payload: %s", type(raw))

        return out


    def channel_history(self, channel_id: str | int) -> list[dict]:
        """Recent tracks for one channel, newest first.

        The batch `track_history` endpoint gives only what is on air right
        now, so anything that rotated while the poller was down is lost.
        This returns roughly the last nine, about forty-five minutes of
        cover — but it costs one request per channel instead of one for all
        of them, so it is for recovery and backfill, never for polling.
        """
        raw = self._get(f"track_history/channel/{channel_id}")
        if isinstance(raw, dict):                    # defensive: seen as both
            raw = raw.get("tracks") or list(raw.values())
        return [item for item in (raw or []) if isinstance(item, dict)]


def extract_strings(item: dict) -> tuple[str, str, str]:
    """Pull (raw, artist, title) out of a track object, whatever shape it is.

    Field choice here is load-bearing, so it is worth spelling out. A live
    record carries five strings that look interchangeable and are not:

        artist         "Cardinal"
        display_artist "Estiva & Cardinal feat. Arielle Maren"
        title          "Wait Forever"
        display_title  "Wait Forever (Daniel Kandi's Bangin' Remix)"
        track          "Estiva & Cardinal feat. Arielle Maren - Wait Forever (...)"

    `artist`/`title` are AudioAddict's own normalisation: they drop the mix
    descriptor, the `feat.`, and all but one collaborator. Feeding those to
    the parser silently merges an original and its remix into one dedupe key
    — exactly the distinction the key exists to preserve. So we prefer the
    `display_*` pair, and treat `artist`/`title` as a last resort.

    `track` is verifiably `display_artist + " - " + display_title`, so it is
    the right fallback when the split fields are missing.
    """
    artist = (item.get("display_artist") or "").strip()
    title = (item.get("display_title") or "").strip()

    raw = item.get("track")
    if isinstance(raw, dict):
        # Never seen live, but an older shape nested the strings one level
        # down. Cheap to keep handling.
        artist = artist or (raw.get("display_artist") or raw.get("artist") or "").strip()
        title = title or (raw.get("display_title") or raw.get("title") or "").strip()
        raw = ""
    raw = str(raw or "").strip()

    if not (artist or title):
        # Fall back to the lossy pair only when the display fields are absent.
        artist = (item.get("artist") or "").strip()
        title = (item.get("title") or "").strip()

    if not raw:
        raw = f"{artist} - {title}".strip(" -") if (artist or title) else ""

    return raw, artist, title


def extract_duration(item: dict) -> int:
    """Track length in seconds, or 0.

    This is the single best confirmation signal when matching against an
    external catalogue: artist and title are guesswork, artist and title
    plus a duration inside a few seconds is near-certain.
    """
    for field in ("duration", "length"):
        try:
            n = int(item.get(field) or 0)
        except (TypeError, ValueError):
            continue
        if 0 < n < 24 * 3600:
            return n
    return 0


def extract_art(item: dict) -> tuple[str, str]:
    """Return (art_url, release) — cover art and the album it came from.

    `art_url` arrives protocol-relative ("//cdn-images..."), which breaks the
    moment it is used outside a browser context, so it is normalised to https
    on the way in.

    The full asset is ~280KB at 700x700. The CDN resizes via `?size=WxH`,
    which drops a thumbnail to ~2KB; the size is chosen at render time rather
    than baked in here, so one stored URL serves any display size.
    """
    art = item.get("art_url") or ""
    if isinstance(art, dict):                       # older shape
        art = art.get("default") or art.get("url") or ""
    art = str(art).strip()
    if art.startswith("//"):
        art = "https:" + art
    elif art and not art.startswith(("http://", "https://")):
        art = ""                                    # relative path we can't resolve

    release = str(item.get("release") or "").strip()
    return art, release


def track_started(item: dict) -> str | None:
    """The moment this track began, as an ISO-8601 UTC string.

    DI sends `started` as Unix epoch seconds. It stays byte-identical for as
    long as the track is on air, which is what makes it usable as an
    idempotency anchor: a track spanning several polls yields one play row,
    not one per poll.

    We convert to ISO here rather than storing the raw epoch, because
    `seen_at` is also written from `db.now()` on the fallback path and a
    column holding both "1785696073" and "2026-08-02T18:42:24+00:00" sorts
    incoherently — which would quietly corrupt every date-range query.
    """
    for field in ("started", "started_at", "start_time"):
        value = item.get(field)
        if value is None or isinstance(value, bool):
            continue
        try:
            epoch = int(value)
        except (TypeError, ValueError):
            continue
        if epoch <= 0:
            continue
        return (
            datetime.fromtimestamp(epoch, tz=timezone.utc)
            .isoformat(timespec="seconds")
        )
    return None
