"""Read-only web view over the listening log, plus star/own/hide toggles."""

from __future__ import annotations

import base64
import binascii
import csv
import io
import json
import os
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import cache, db, ytmusic
from .logging_config import configure

DB_PATH = os.environ.get("DIFM_DB", "data/tracker.db")
STATIC = Path(__file__).parent / "static"
# A poll is due every DIFM_INTERVAL (60s). Allow several misses before
# calling it stale, so one slow DI response is not an outage.
STALE_AFTER = int(os.environ.get("DIFM_STALE_AFTER", "300"))

app = FastAPI(title="DI Log", docs_url=None, redoc_url=None)


@asynccontextmanager
async def _lifespan(_: FastAPI):
    configure()
    db.init(DB_PATH)
    # The whole-log aggregates take seconds on a big log; compute them now so
    # the first page load finds them hot instead of paying for them.
    path = DB_PATH
    if os.environ.get("DIFM_CACHE_WARM", "1") != "0":
        cache.warm([
            (("channels", path), lambda: _channels_compute(path)),
            (("signal", path), lambda: _signal_compute(path)),
            (("timeline", path), lambda: _timeline_raw(path)),
        ])
    yield


app.router.lifespan_context = _lifespan


@app.get("/healthz")
def healthz(response: Response):
    """Liveness of the *poller*, not of this process.

    The web container answering requests says nothing about whether metadata
    is still being collected — a wedged poller is the failure that actually
    loses data. So health is judged on how long ago `last_poll` was written.
    Returns 503 when stale so a container healthcheck can act on it.
    """
    with db.connect(DB_PATH) as conn:
        last_poll = db.get_meta(conn, "last_poll")
        last_rollup = db.get_meta(conn, "last_rollup")

    age = None
    if last_poll:
        try:
            age = (datetime.now(timezone.utc)
                   - datetime.fromisoformat(last_poll)).total_seconds()
        except ValueError:
            age = None

    ok = age is not None and age <= STALE_AFTER
    if not ok:
        response.status_code = 503
    return {
        "ok": ok,
        "last_poll": last_poll or None,
        "last_poll_age_s": round(age) if age is not None else None,
        "stale_after_s": STALE_AFTER,
        "last_rollup": last_rollup or None,
        "reason": None if ok else ("never polled" if not last_poll
                                   else "poller stale"),
    }


class Flag(BaseModel):
    value: bool


# Each sort maps to the SQL expression to order by and the row field holding
# the same value, so a cursor can be built from a row without re-querying.
SORTS = {
    "first_seen": ("t.first_seen", "first_seen"),
    "last_seen": ("t.last_seen", "last_seen"),
    "plays": ("t.play_count", "play_count"),
    "artist": ("t.artist COLLATE NOCASE", "artist"),
    "title": ("t.title COLLATE NOCASE", "title"),
}


def _query(sort: str, direction: str) -> str:
    expr, _ = SORTS.get(sort, SORTS["first_seen"])
    order = "ASC" if direction.lower() == "asc" else "DESC"
    # track_key breaks ties so the ordering is total — without it a keyset
    # cursor can skip or repeat rows that share a sort value.
    return f"{expr} {order}, t.track_key {order}"


def _encode_cursor(value, key: str) -> str:
    raw = json.dumps([value, key], separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str):
    try:
        pad = "=" * (-len(cursor) % 4)
        value, key = json.loads(base64.urlsafe_b64decode(cursor + pad))
    except (ValueError, binascii.Error, TypeError):
        raise HTTPException(400, "Malformed cursor")
    if not isinstance(key, str):
        raise HTTPException(400, "Malformed cursor")
    return value, key


@app.get("/api/tracks")
def tracks(
    q: str = "",
    channel: str = "",
    starred: bool = False,
    unowned: bool = False,
    include_hidden: bool = False,
    sort: str = "first_seen",
    direction: str = "desc",
    limit: int = Query(200, le=2000),
    offset: int = 0,
    cursor: str = "",
):
    where = []
    params: list = []

    if not include_hidden:
        where.append("t.hidden = 0")
    if starred:
        where.append("t.starred = 1")
    if unowned:
        where.append("t.owned = 0")
    if q:
        where.append("(t.artist LIKE ? OR t.title LIKE ? OR t.mix LIKE ? OR t.label LIKE ?)")
        params += [f"%{q}%"] * 4
    if channel:
        # Query the two tiers directly: going through the play_totals view
        # forces SQLite to materialise a GROUP BY over every play.
        where.append(
            "(EXISTS (SELECT 1 FROM plays p WHERE p.track_key = t.track_key "
            "AND p.channel_key = ?) OR EXISTS (SELECT 1 FROM play_daily d "
            "WHERE d.track_key = t.track_key AND d.channel_key = ?))"
        )
        params += [channel, channel]

    # The count must not see the cursor predicate, or `total` would shrink as
    # you page. Snapshot the filter clause before the cursor is applied.
    count_clause = f"WHERE {' AND '.join(where)}" if where else ""
    count_params = list(params)

    expr, row_field = SORTS.get(sort, SORTS["first_seen"])
    if cursor:
        value, last_key = _decode_cursor(cursor)
        # Keyset pagination: "everything ordered after this row" rather than
        # "skip N rows". Immune to the poller inserting underneath the page.
        cmp = "<" if direction.lower() != "asc" else ">"
        where.append(
            f"({expr} {cmp} ? OR ({expr} = ? AND t.track_key {cmp} ?))"
        )
        params += [value, value, last_key]
        offset = 0

    clause = f"WHERE {' AND '.join(where)}" if where else ""

    sql = f"""
        SELECT t.*, m.video_id AS m_video, m.verdict AS m_verdict,
               m.confidence AS m_conf, m.title AS m_title, m.artist AS m_artist
          FROM tracks t
          LEFT JOIN matches m ON m.track_key = t.track_key
          {clause}
      ORDER BY {_query(sort, direction)}
         LIMIT ? OFFSET ?
    """

    with db.connect(DB_PATH) as conn:
        # Fetch one extra to learn whether another page exists without a
        # second round trip.
        rows = conn.execute(sql, [*params, limit + 1, offset]).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM tracks t {count_clause}", count_params
        ).fetchone()["n"]
        # Channels for just this page, via idx_plays_track / idx_daily_track.
        # A per-row subquery on the play_totals view re-aggregated every play
        # for every row (~40s for 40 rows on a 600k-play log).
        page_keys = [r["track_key"] for r in rows[:limit]]
        chan_of: dict = {}
        if page_keys:
            marks = ",".join("?" * len(page_keys))
            for r in conn.execute(
                f"""SELECT track_key, channel_key FROM plays
                     WHERE track_key IN ({marks})
                    UNION
                    SELECT track_key, channel_key FROM play_daily
                     WHERE track_key IN ({marks})""",
                page_keys + page_keys,
            ):
                chan_of.setdefault(r["track_key"], []).append(r["channel_key"])
        chan = {
            r["key"]: (r["hue"], r["name"])
            for r in conn.execute("SELECT key, hue, name FROM channels").fetchall()
        }

    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = (
        _encode_cursor(rows[-1][row_field], rows[-1]["track_key"])
        if has_more and rows
        else None
    )

    items = []
    for r in rows:
        chans = sorted(chan_of.get(r["track_key"], []))
        items.append({
            "key": r["track_key"],
            "artist": r["artist"],
            "title": r["title"],
            "mix": r["mix"],
            "featuring": r["featuring"],
            "label": r["label"],
            "release": r["release"],
            # Sized at render time: the stored URL is the 700x700 original.
            "art": (r["art_url"] + "?size=96x96") if r["art_url"] else "",
            "plays": r["play_count"],
            "first_seen": r["first_seen"],
            "last_seen": r["last_seen"],
            # When DI aired it vs when we recorded it — different questions.
            "added_at": r["added_at"] or r["first_seen"],
            "starred": bool(r["starred"]),
            "owned": bool(r["owned"]),
            "hidden": bool(r["hidden"]),
            "match": ({
                "video_id": r["m_video"],
                "url": ytmusic.WATCH + r["m_video"] if r["m_video"] else "",
                "verdict": r["m_verdict"],
                "confidence": r["m_conf"],
                "title": r["m_title"],
                "artist": r["m_artist"],
            } if r["m_verdict"] else None),
            "channels": [
                {"key": c,
                 "hue": chan.get(c, (0, c))[0],
                 "name": chan.get(c, (0, c))[1]}
                for c in chans if c
            ],
        })
    return {
        "total": total,
        "items": items,
        "next_cursor": next_cursor,
        "has_more": has_more,
    }


class Pin(BaseModel):
    video_id: str


def _track_for_match(conn, key: str) -> dict:
    row = conn.execute(
        """SELECT track_key, artist, title, mix, release, duration_s,
                  search_query, art_url, art_hash
             FROM tracks WHERE track_key = ?""", (key,)
    ).fetchone()
    if not row:
        raise HTTPException(404, "No track with that key")
    track = dict(row)

    # Hash the sleeve once, on the first lookup that needs it. Doing it in
    # the poller would mean an image fetch for every one of the hundreds of
    # tracks a day, almost all of which are never resolved.
    if track["art_url"] and not track["art_hash"]:
        try:
            track["art_hash"] = ytmusic.art_hash(ytmusic.fetch_bytes(track["art_url"]))
        except Exception:                                  # noqa: BLE001
            track["art_hash"] = ""
        if track["art_hash"]:
            conn.execute("UPDATE tracks SET art_hash = ? WHERE track_key = ?",
                         (track["art_hash"], key))
    return track


@app.post("/api/tracks/{key:path}/match")
def match(key: str, refresh: bool = False):
    """Resolve one track to a YouTube Music entry, on request.

    Deliberately not run by the poller: the log grows by hundreds of tracks
    a day and no catalogue lookup should run at that rate unasked. One
    click, one lookup, cached from then on.

    Metadata only — this returns an id and a URL, never audio.
    """
    with db.connect(DB_PATH) as conn:
        track = _track_for_match(conn, key)
        if not refresh:
            cached = ytmusic.load(conn, key)
            if cached:
                return cached

        result = ytmusic.Resolver().resolve(track)
        # An unavailable provider is not worth caching — the next click
        # should try again rather than replay the failure.
        if result.get("verdict") != "unavailable":
            ytmusic.store(conn, key, result, db.now())
        return {**result, "cached": False}


@app.post("/api/tracks/{key:path}/match/pin")
def pin_match(key: str, body: Pin):
    """Accept one of the alternatives as the answer for this track."""
    with db.connect(DB_PATH) as conn:
        _track_for_match(conn, key)
        current = ytmusic.load(conn, key)
        if not current:
            raise HTTPException(409, "Resolve the track before pinning a result")

        pool = [current, *current.get("candidates", [])]
        chosen = next((c for c in pool if c.get("video_id") == body.video_id), None)
        if chosen is None:
            raise HTTPException(404, "That result is not among the candidates")

        others = [c for c in pool if c.get("video_id") != body.video_id]
        ytmusic.store(conn, key, {**chosen, "verdict": "pinned",
                                  "candidates": others}, db.now(), pinned=True)
        return {**chosen, "verdict": "pinned", "pinned": True,
                "candidates": others, "cached": False}


@app.get("/api/matches/updated")
def updated_matches(limit: int = Query(50, ge=1, le=500)):
    """Tracks whose YouTube Music match a background re-check replaced.

    Newest first. Cheap: one indexed read of the change log, no aggregation.
    """
    with db.connect(DB_PATH) as conn:
        rows = conn.execute(
            """SELECT c.id, c.track_key, c.changed_at, c.old_video_id,
                      c.new_video_id, c.old_conf, c.new_conf
                 FROM match_changes c
                 JOIN tracks t ON t.track_key = c.track_key
                ORDER BY c.id DESC LIMIT ?""", (limit,)).fetchall()
        total = conn.execute("SELECT COUNT(*) AS n FROM match_changes"
                             ).fetchone()["n"]
    return {"total": total, "items": [{
        "key": r["track_key"], "changed_at": r["changed_at"],
        "old_video_id": r["old_video_id"], "video_id": r["new_video_id"],
        "old_conf": round(r["old_conf"], 3), "conf": round(r["new_conf"], 3),
        "url": ytmusic.WATCH + r["new_video_id"] if r["new_video_id"] else "",
    } for r in rows]}


@app.get("/api/channels")
def channels():
    path = DB_PATH
    return cache.get(("channels", path), lambda: _channels_compute(path))


def _channels_compute(path: str):
    with db.connect(path) as conn:
        rows = conn.execute(
            """SELECT c.key, c.name, c.hue,
                      (SELECT COUNT(DISTINCT p.track_key) FROM play_totals p
                        WHERE p.channel_key = c.key) AS tracks
                 FROM channels c
             ORDER BY c.name COLLATE NOCASE"""
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/channels/signal")
def channel_signal():
    path = DB_PATH
    return cache.get(("signal", path), lambda: _signal_compute(path))


def _signal_compute(path: str):
    """Per channel: how much it plays, and how much of it you actually keep.

    `star_rate` is the metric that says which channels to weight later, but
    it is meaningless at low volume — one star out of two tracks is not a
    90% channel. `tracks` is returned alongside so the caller can require a
    sample size before believing the rate.
    """
    with db.connect(path) as conn:
        rows = conn.execute(
            """SELECT c.key, c.name, c.hue,
                      COUNT(DISTINCT p.track_key)                        AS tracks,
                      COUNT(DISTINCT CASE WHEN t.starred = 1
                                          THEN p.track_key END)          AS starred,
                      COUNT(DISTINCT CASE WHEN t.owned = 1
                                          THEN p.track_key END)          AS owned,
                      COALESCE(SUM(p.n), 0)                              AS plays,
                      COUNT(DISTINCT CASE WHEN t.hidden = 1
                                          THEN p.track_key END)          AS hidden
                 FROM channels c
                 LEFT JOIN play_totals p ON p.channel_key = c.key
                 LEFT JOIN tracks      t ON t.track_key   = p.track_key
             GROUP BY c.key, c.name, c.hue
             ORDER BY tracks DESC, c.name COLLATE NOCASE"""
        ).fetchall()

    out = []
    for r in rows:
        tracks = r["tracks"] or 0
        out.append({
            "key": r["key"],
            "name": r["name"],
            "hue": r["hue"],
            "tracks": tracks,
            "starred": r["starred"] or 0,
            "owned": r["owned"] or 0,
            "hidden": r["hidden"] or 0,
            "plays": r["plays"] or 0,
            "star_rate": round((r["starred"] or 0) / tracks, 4) if tracks else 0.0,
        })
    return out


TIMELINE_MAX_DAYS = 730  # the `days` ceiling below


@app.get("/api/timeline")
def timeline(days: int = Query(30, ge=1, le=TIMELINE_MAX_DAYS)):
    """New tracks per day — the discovery decay curve.

    The expensive part is the per-day aggregate over the whole log, so that is
    computed once for the widest window and cached; each request just slices
    it into the `days` it asked for. Any range is therefore as fast as any
    other, and one warm-up covers them all.

    Days with no discoveries are emitted as zeroes so the curve has no gaps.
    """
    path = DB_PATH
    raw = cache.get(("timeline", path), lambda: _timeline_raw(path))
    # first_seen is written in UTC, so the window must be built in UTC too.
    # date.today() is local: west of Greenwich it lags UTC for part of every
    # day, and the newest tracks fall off the end of the range.
    today = datetime.now(timezone.utc).date()
    start = today - timedelta(days=days - 1)

    series = []
    running = 0
    for i in range(days):
        day = (start + timedelta(days=i)).isoformat()
        n = raw["new"].get(day, 0)
        running += n
        series.append({
            "day": day,
            "new_tracks": n,
            "plays": raw["plays"].get(day, 0),
            "cumulative": running,
        })
    return {"days": days, "start": start.isoformat(),
            "end": today.isoformat(), "series": series}


def _timeline_raw(path: str):
    """Per-day new-track and play counts for the widest window.

    Grouped on substr(first_seen, 1, 10) rather than SQLite's date(): the
    column holds ISO strings with a "+00:00" offset, which date() parses
    inconsistently. The first ten characters are the UTC date either way.
    """
    today = datetime.now(timezone.utc).date()
    start = (today - timedelta(days=TIMELINE_MAX_DAYS - 1)).isoformat()

    with db.connect(path) as conn:
        rows = conn.execute(
            """SELECT substr(first_seen, 1, 10) AS day, COUNT(*) AS n
                 FROM tracks
                WHERE hidden = 0 AND substr(first_seen, 1, 10) >= ?
             GROUP BY day""",
            (start,),
        ).fetchall()
        plays = conn.execute(
            """SELECT day, SUM(n) AS n
                 FROM play_totals
                WHERE day >= ?
             GROUP BY day""",
            (start,),
        ).fetchall()

    return {"new": {r["day"]: r["n"] for r in rows},
            "plays": {r["day"]: r["n"] for r in plays}}


@app.get("/api/stats")
def stats():
    with db.connect(DB_PATH) as conn:
        row = conn.execute(
            """SELECT (SELECT COUNT(*) FROM tracks WHERE hidden = 0)  AS tracks,
                      (SELECT COUNT(*) FROM tracks WHERE starred = 1) AS starred,
                      ((SELECT COUNT(*) FROM plays)
                       + (SELECT COALESCE(SUM(n), 0) FROM play_daily)) AS plays,
                      -- first_seen is written as "...T..+00:00"; SQLite's
                      -- datetime() renders "... ..." with no offset, and the
                      -- two compare lexicographically at the 'T'. Build the
                      -- bound in the same shape instead.
                      (SELECT COUNT(*) FROM tracks
                        WHERE hidden = 0
                          AND first_seen >= strftime('%Y-%m-%dT%H:%M:%S+00:00',
                                                     'now', '-1 day'))  AS new_today"""
        ).fetchone()
        last_poll = db.get_meta(conn, "last_poll")
    return {**dict(row), "last_poll": last_poll}


def _set_flag(key: str, column: str, value: bool):
    with db.connect(DB_PATH) as conn:
        cur = conn.execute(
            f"UPDATE tracks SET {column} = ? WHERE track_key = ?",
            (int(value), key),
        )
        if not cur.rowcount:
            raise HTTPException(404, "No track with that key")
    # Star/own/hide feed the per-channel counts; refresh them off-request.
    cache.mark_stale("signal")
    cache.mark_stale("timeline")  # hidden tracks drop out of new-track counts
    return {"ok": True}


@app.post("/api/tracks/{key:path}/starred")
def set_starred(key: str, flag: Flag):
    return _set_flag(key, "starred", flag.value)


@app.post("/api/tracks/{key:path}/owned")
def set_owned(key: str, flag: Flag):
    return _set_flag(key, "owned", flag.value)


@app.post("/api/tracks/{key:path}/hidden")
def set_hidden(key: str, flag: Flag):
    return _set_flag(key, "hidden", flag.value)


def _export_rows(starred_only: bool, matched_only: bool = False,
                 unowned_only: bool = False):
    clause = "WHERE t.hidden = 0"
    if starred_only:
        clause += " AND t.starred = 1"
    if unowned_only:
        clause += " AND t.owned = 0"
    if matched_only:
        clause += " AND m.video_id IS NOT NULL AND m.video_id <> ''"
    with db.connect(DB_PATH) as conn:
        return conn.execute(
            f"""SELECT t.artist, t.title, t.mix, t.featuring, t.label, t.release,
                       t.play_count, t.first_seen, t.last_seen, t.added_at,
                       t.starred,
                       t.owned, m.video_id, m.verdict, m.confidence
                  FROM tracks t
                  LEFT JOIN matches m ON m.track_key = t.track_key
                  {clause} ORDER BY t.first_seen DESC"""
        ).fetchall()


@app.get("/api/export.m3u", response_class=PlainTextResponse)
def export_m3u(starred: bool = False):
    """Titles-only playlist. Points at no files — it's a want-list.

    A resolved YouTube Music link rides along as a comment rather than as
    the entry itself. Making it the entry would turn this file into a
    playable playlist, which is the playlist-generation step the project
    has deliberately deferred.
    """
    lines = ["#EXTM3U"]
    for r in _export_rows(starred):
        name = f"{r['artist']} - {r['title']}"
        if r["mix"]:
            name += f" ({r['mix']})"
        lines.append(f"#EXTINF:-1,{name}")
        lines.append(f"# {name}")
        if r["video_id"]:
            lines.append(f"# {ytmusic.WATCH}{r['video_id']}  ({r['verdict']})")
    return "\n".join(lines) + "\n"


@app.get("/api/export.csv", response_class=PlainTextResponse)
def export_csv(starred: bool = False, matched: bool = False,
               unowned: bool = False):
    """The log as a sheet.

    `matched=true` drops rows with no resolved link, which is what you want
    when the point of the export is the links; `unowned=true` narrows it to
    a shopping list.
    """
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["artist", "title", "mix", "featuring", "label", "release",
                     "plays", "first_seen", "last_seen", "added_at",
                     "starred", "owned",
                     "yt_music_url", "match_verdict", "match_confidence"])
    for r in _export_rows(starred, matched, unowned):
        writer.writerow([
            r["artist"], r["title"], r["mix"], r["featuring"], r["label"],
            r["release"], r["play_count"], r["first_seen"], r["last_seen"],
            r["added_at"], r["starred"], r["owned"],
            ytmusic.WATCH + r["video_id"] if r["video_id"] else "",
            r["verdict"] or "", r["confidence"] if r["confidence"] is not None else "",
        ])
    return buf.getvalue()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
