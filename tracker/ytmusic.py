"""Resolve a logged track to a YouTube Music entry, on request.

**Metadata only.** This searches a catalogue and stores an id and a URL. It
does not fetch, stream, or store audio, and nothing here is a downloader.
That line is the project's, and it holds.

Why on demand rather than in the poller: the log grows by hundreds of tracks
a day, and no catalogue lookup should run at that rate unasked. One click,
one lookup, cached forever after.

`ytmusicapi` talks to YouTube Music's internal endpoint. It needs no key and
has no published quota, but it is unofficial and can change without notice —
so every failure path here degrades to a plain search URL rather than an
error, and the search-link fallback needs no network at all.
"""

from __future__ import annotations

import json
import logging
import re

from .normalize import _fold

log = logging.getLogger(__name__)

WATCH = "https://music.youtube.com/watch?v="
SEARCH = "https://music.youtube.com/search?q="

# Duration agreement is the strongest single signal, so it is scored on a
# ramp rather than a threshold: dead on is decisive, a few seconds out is
# still good (radio edits and fades differ), a minute out means wrong track.
_EXACT_S = 2
_CLOSE_S = 6
_LOOSE_S = 20

# Cover art, measured against real matches: strong matches averaged a hash
# distance of 4, weak ones 25. But a correct match can legitimately carry
# different art — a single reissued on a compilation, or a YouTube video
# thumbnail instead of the sleeve — and one weak text match turned out right
# with a distance of 1. So agreement is rewarded and disagreement is never
# punished; art rescues a bad string match, it never condemns a good one.
_ART_SAME = 6
_ART_NEAR = 12


def art_hash(data: bytes) -> str:
    """64-bit difference hash of an image, as hex. Empty when unreadable."""
    try:
        from PIL import Image
    except ImportError:                                  # optional dependency
        return ""
    import io
    try:
        img = Image.open(io.BytesIO(data)).convert("L").resize((9, 8))
    except Exception:                                    # noqa: BLE001
        return ""
    px = img.tobytes()          # row-major grayscale; getdata() is deprecated
    bits = 0
    for row in range(8):
        for col in range(8):
            bits = (bits << 1) | (px[row * 9 + col] < px[row * 9 + col + 1])
    return f"{bits:016x}"


def art_distance(a: str, b: str) -> int | None:
    """Hamming distance between two art hashes, or None if either is absent."""
    if not a or not b:
        return None
    try:
        return bin(int(a, 16) ^ int(b, 16)).count("1")
    except ValueError:
        return None


def search_url(query: str) -> str:
    from urllib.parse import quote_plus
    return SEARCH + quote_plus(query)


def _seconds(value) -> int:
    """YT Music gives `duration_seconds`, or a "m:ss" / "h:mm:ss" string."""
    if isinstance(value, int):
        return value if 0 < value < 24 * 3600 else 0
    if not isinstance(value, str) or not re.fullmatch(r"[\d:]+", value or ""):
        return 0
    total = 0
    for part in value.split(":"):
        total = total * 60 + int(part or 0)
    return total if 0 < total < 24 * 3600 else 0


def _tokens(text: str) -> set[str]:
    return {t for t in _fold(text).split() if t}


def _overlap(a: str, b: str) -> float:
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def score(track: dict, cand: dict) -> tuple[float, list[str]]:
    """Confidence 0..1 that `cand` is `track`, plus the reasons why.

    Weighted so no single field can carry a match on its own: a title that
    matches with a wildly wrong duration is a different recording, and an
    artist match alone is just a discography.
    """
    reasons: list[str] = []
    total = 0.0

    want_title = f"{track.get('title', '')} {track.get('mix', '')}".strip()
    t_sim = _overlap(want_title, cand.get("title", ""))
    total += t_sim * 0.40
    if t_sim >= 0.8:
        reasons.append("title matches")
    elif t_sim < 0.35:
        reasons.append("title differs")

    a_sim = _overlap(track.get("artist", ""), cand.get("artist", ""))
    total += a_sim * 0.30
    if a_sim >= 0.6:
        reasons.append("artist matches")
    elif a_sim < 0.25:
        reasons.append("artist differs")

    want_s, got_s = track.get("duration_s") or 0, cand.get("duration_s") or 0
    if want_s and got_s:
        delta = abs(want_s - got_s)
        if delta <= _EXACT_S:
            total += 0.25; reasons.append(f"duration exact ({delta}s)")
        elif delta <= _CLOSE_S:
            total += 0.18; reasons.append(f"duration within {delta}s")
        elif delta <= _LOOSE_S:
            total += 0.07; reasons.append(f"duration off by {delta}s")
        else:
            total -= 0.12; reasons.append(f"duration off by {delta}s")
    else:
        # Unknown rather than disagreeing — do not reward or punish.
        total += 0.10
        reasons.append("duration unknown")

    if track.get("release") and cand.get("album"):
        if _overlap(track["release"], cand["album"]) >= 0.5:
            total += 0.05
            reasons.append("album matches")

    delta = art_distance(track.get("art_hash", ""), cand.get("art_hash", ""))
    if delta is not None:
        if delta <= _ART_SAME:
            total += 0.16
            reasons.append(f"cover art matches ({delta})")
        elif delta <= _ART_NEAR:
            total += 0.06
            reasons.append(f"cover art close ({delta})")
        else:
            reasons.append(f"cover art differs ({delta})")

    return max(0.0, min(1.0, total)), reasons


def verdict_for(confidence: float) -> str:
    if confidence >= 0.80:
        return "strong"
    if confidence >= 0.55:
        return "likely"
    return "weak"


def _normalise(raw: dict) -> dict:
    artists = raw.get("artists") or []
    album = raw.get("album")
    if isinstance(album, dict):
        album = album.get("name")
    thumbs = raw.get("thumbnails") or []
    return {
        "video_id": raw.get("videoId") or "",
        "title": raw.get("title") or "",
        "artist": ", ".join(a.get("name", "") for a in artists if a.get("name")),
        "album": album or "",
        "duration_s": _seconds(raw.get("duration_seconds") or raw.get("duration")),
        "thumb": (thumbs[-1].get("url") if thumbs else "") or "",
    }


def fetch_bytes(url: str, timeout: float = 12.0) -> bytes:
    import httpx
    r = httpx.get(url, timeout=timeout, follow_redirects=True,
                  headers={"User-Agent": "difm-tracker/0.1 (personal listening log)"})
    r.raise_for_status()
    return r.content


class Resolver:
    """Wraps ytmusicapi so the network client can be swapped in tests."""

    def __init__(self, client=None, fetch=None):
        self._client = client
        # Injected so tests never reach the network, and so an art failure
        # is a missing signal rather than a failed match.
        self._fetch = fetch or fetch_bytes

    def _hash_url(self, url: str) -> str:
        if not url:
            return ""
        try:
            return art_hash(self._fetch(url))
        except Exception as exc:                          # noqa: BLE001
            log.debug("art fetch failed", extra={"url": url, "error": str(exc)})
            return ""

    def _yt(self):
        if self._client is None:
            from ytmusicapi import YTMusic
            self._client = YTMusic()
        return self._client

    def search(self, query: str, limit: int = 5) -> list[dict]:
        # ytmusicapi treats `limit` as a soft minimum and happily returns
        # several times that, so the cap is enforced here.
        raw = self._yt().search(query, filter="songs", limit=limit) or []
        out = [_normalise(r) for r in raw if r.get("videoId")]
        return out[:limit]

    def resolve(self, track: dict, limit: int = 5, compare_art: bool = True) -> dict:
        """Best candidate for `track`, with the alternatives kept.

        A failed lookup is not an error the caller has to handle — it comes
        back as a `weak` result carrying a plain search URL, which is still
        one click from an answer.
        """
        query = track.get("search_query") or f"{track.get('artist','')} {track.get('title','')}"
        query = query.strip()

        try:
            cands = self.search(query, limit=limit)
        except Exception as exc:  # noqa: BLE001 — degrade, never 500
            log.warning("ytmusic search failed", extra={"query": query,
                                                        "error": str(exc)})
            return {"video_id": "", "title": "", "artist": "", "album": "",
                    "duration_s": 0, "confidence": 0.0, "verdict": "unavailable",
                    "reasons": ["lookup failed — search manually"],
                    "url": search_url(query), "search_url": search_url(query),
                    "candidates": []}

        # Only the leading few are worth an image fetch; the tail never wins.
        if compare_art and track.get("art_hash"):
            for c in cands[:3]:
                c["art_hash"] = self._hash_url(c.get("thumb", ""))

        scored = []
        for c in cands:
            conf, reasons = score(track, c)
            scored.append({**c, "confidence": round(conf, 3), "reasons": reasons,
                           "url": WATCH + c["video_id"]})
        scored.sort(key=lambda c: c["confidence"], reverse=True)

        if not scored:
            return {"video_id": "", "title": "", "artist": "", "album": "",
                    "duration_s": 0, "confidence": 0.0, "verdict": "none",
                    "reasons": ["nothing found"], "url": search_url(query),
                    "search_url": search_url(query), "candidates": []}

        best = scored[0]
        return {**best, "verdict": verdict_for(best["confidence"]),
                "search_url": search_url(query),
                "candidates": scored[1:]}


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

def load(conn, track_key: str) -> dict | None:
    row = conn.execute("SELECT * FROM matches WHERE track_key = ?",
                       (track_key,)).fetchone()
    if not row:
        return None
    return {
        "video_id": row["video_id"], "title": row["title"],
        "artist": row["artist"], "album": row["album"],
        "duration_s": row["duration_s"], "confidence": row["confidence"],
        "verdict": row["verdict"], "pinned": bool(row["pinned"]),
        "url": WATCH + row["video_id"] if row["video_id"] else "",
        "candidates": json.loads(row["candidates"] or "[]"),
        "matched_at": row["matched_at"], "cached": True,
    }


def store(conn, track_key: str, result: dict, now: str, pinned: bool = False,
          only_if_unpinned: bool = False) -> bool:
    """Upsert a match. Returns whether a row was written.

    `only_if_unpinned` makes the overwrite conditional *in the same statement*
    (no read-then-write window), so a background re-check can never replace a
    match you pinned by hand — even if you pin it while the check is running.
    """
    guard = "WHERE matches.pinned = 0" if only_if_unpinned else ""
    cur = conn.execute(
        """INSERT INTO matches (track_key, provider, video_id, title, artist,
                                album, duration_s, confidence, verdict,
                                candidates, pinned, matched_at)
           VALUES (?, 'ytmusic', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(track_key) DO UPDATE SET
             video_id = excluded.video_id, title = excluded.title,
             artist = excluded.artist, album = excluded.album,
             duration_s = excluded.duration_s, confidence = excluded.confidence,
             verdict = excluded.verdict, candidates = excluded.candidates,
             pinned = excluded.pinned, matched_at = excluded.matched_at
           """ + guard,
        (track_key, result.get("video_id", ""), result.get("title", ""),
         result.get("artist", ""), result.get("album", ""),
         result.get("duration_s", 0), result.get("confidence", 0.0),
         result.get("verdict", ""), json.dumps(result.get("candidates", [])),
         int(pinned), now),
    )
    return cur.rowcount > 0
