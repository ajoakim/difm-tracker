"""Read-only web view over the listening log, plus star/own/hide toggles."""

from __future__ import annotations

import csv
import io
import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db

DB_PATH = os.environ.get("DIFM_DB", "data/tracker.db")
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="DI Log", docs_url=None, redoc_url=None)


@app.on_event("startup")
def _startup() -> None:
    db.init(DB_PATH)


class Flag(BaseModel):
    value: bool


def _query(sort: str, direction: str) -> str:
    columns = {
        "first_seen": "t.first_seen",
        "last_seen": "t.last_seen",
        "plays": "t.play_count",
        "artist": "t.artist COLLATE NOCASE",
        "title": "t.title COLLATE NOCASE",
    }
    col = columns.get(sort, "t.first_seen")
    order = "ASC" if direction.lower() == "asc" else "DESC"
    return f"{col} {order}"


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
        where.append(
            "EXISTS (SELECT 1 FROM plays p WHERE p.track_key = t.track_key "
            "AND p.channel_key = ?)"
        )
        params.append(channel)

    clause = f"WHERE {' AND '.join(where)}" if where else ""

    sql = f"""
        SELECT t.*,
               (SELECT GROUP_CONCAT(DISTINCT p.channel_key)
                  FROM plays p WHERE p.track_key = t.track_key) AS channels
          FROM tracks t
          {clause}
      ORDER BY {_query(sort, direction)}
         LIMIT ? OFFSET ?
    """

    with db.connect(DB_PATH) as conn:
        rows = conn.execute(sql, [*params, limit, offset]).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM tracks t {clause}", params
        ).fetchone()["n"]
        hues = {
            r["key"]: r["hue"]
            for r in conn.execute("SELECT key, hue FROM channels").fetchall()
        }

    items = []
    for r in rows:
        chans = (r["channels"] or "").split(",") if r["channels"] else []
        items.append({
            "key": r["track_key"],
            "artist": r["artist"],
            "title": r["title"],
            "mix": r["mix"],
            "featuring": r["featuring"],
            "label": r["label"],
            "plays": r["play_count"],
            "first_seen": r["first_seen"],
            "last_seen": r["last_seen"],
            "starred": bool(r["starred"]),
            "owned": bool(r["owned"]),
            "channels": [{"key": c, "hue": hues.get(c, 0)} for c in chans if c],
        })
    return {"total": total, "items": items}


@app.get("/api/channels")
def channels():
    with db.connect(DB_PATH) as conn:
        rows = conn.execute(
            """SELECT c.key, c.name, c.hue,
                      (SELECT COUNT(DISTINCT p.track_key) FROM plays p
                        WHERE p.channel_key = c.key) AS tracks
                 FROM channels c
             ORDER BY c.name COLLATE NOCASE"""
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/stats")
def stats():
    with db.connect(DB_PATH) as conn:
        row = conn.execute(
            """SELECT (SELECT COUNT(*) FROM tracks WHERE hidden = 0)  AS tracks,
                      (SELECT COUNT(*) FROM tracks WHERE starred = 1) AS starred,
                      (SELECT COUNT(*) FROM plays)                    AS plays,
                      (SELECT COUNT(*) FROM tracks
                        WHERE first_seen > datetime('now', '-1 day'))  AS new_today"""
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


def _export_rows(starred_only: bool):
    clause = "WHERE hidden = 0" + (" AND starred = 1" if starred_only else "")
    with db.connect(DB_PATH) as conn:
        return conn.execute(
            f"""SELECT artist, title, mix, featuring, label, play_count,
                       first_seen, last_seen, starred, owned
                  FROM tracks {clause} ORDER BY first_seen DESC"""
        ).fetchall()


@app.get("/api/export.m3u", response_class=PlainTextResponse)
def export_m3u(starred: bool = False):
    """Titles-only playlist. Points at no files — it's a want-list."""
    lines = ["#EXTM3U"]
    for r in _export_rows(starred):
        name = f"{r['artist']} - {r['title']}"
        if r["mix"]:
            name += f" ({r['mix']})"
        lines.append(f"#EXTINF:-1,{name}")
        lines.append(f"# {name}")
    return "\n".join(lines) + "\n"


@app.get("/api/export.csv", response_class=PlainTextResponse)
def export_csv(starred: bool = False):
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["artist", "title", "mix", "featuring", "label",
                     "plays", "first_seen", "last_seen", "starred", "owned"])
    for r in _export_rows(starred):
        writer.writerow([r[k] for k in r.keys()])
    return buf.getvalue()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
