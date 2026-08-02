"""Resolve many tracks to YouTube Music in one pass.

The per-row control in the UI is one click, one lookup. That is right for
browsing and useless for producing a CSV of a few thousand rows, which is
what this is for.

Deliberately polite and interruptible: a fixed delay between lookups, a
default limit, and it skips anything already resolved so a second run
carries on rather than starting over. Nothing here downloads audio.
"""

from __future__ import annotations

import argparse
import logging
import os
import time

from . import db, ytmusic

log = logging.getLogger(__name__)

DELAY_S = float(os.environ.get("DIFM_RESOLVE_DELAY", "0.4"))

SELECT = """
    SELECT t.track_key, t.artist, t.title, t.mix, t.release, t.duration_s,
           t.search_query, t.art_url, t.art_hash
      FROM tracks t
      LEFT JOIN matches m ON m.track_key = t.track_key
     WHERE t.hidden = 0
       {only_starred}
       {only_unmatched}
  ORDER BY t.starred DESC, t.play_count DESC, t.first_seen DESC
     LIMIT ?
"""


def pending(conn, limit: int, starred_only: bool, redo: bool) -> list[dict]:
    sql = SELECT.format(
        only_starred="AND t.starred = 1" if starred_only else "",
        only_unmatched="" if redo else "AND m.track_key IS NULL",
    )
    return [dict(r) for r in conn.execute(sql, (limit,)).fetchall()]


def run(path: str | None = None, limit: int = 200, starred_only: bool = False,
        redo: bool = False, delay: float = DELAY_S, compare_art: bool = True,
        resolver: ytmusic.Resolver | None = None, progress=None) -> dict:
    path = path or os.environ.get("DIFM_DB", "data/tracker.db")
    res = resolver or ytmusic.Resolver()
    tally: dict[str, int] = {}

    with db.connect(path) as conn:
        todo = pending(conn, limit, starred_only, redo)

    for i, track in enumerate(todo, 1):
        # Hash the sleeve once so art can weigh in, then keep it.
        if compare_art and track["art_url"] and not track["art_hash"]:
            try:
                track["art_hash"] = ytmusic.art_hash(
                    ytmusic.fetch_bytes(track["art_url"]))
            except Exception:                              # noqa: BLE001
                track["art_hash"] = ""

        out = res.resolve(track, compare_art=compare_art)
        verdict = out.get("verdict", "none")
        tally[verdict] = tally.get(verdict, 0) + 1

        # A provider outage is transient; caching it would poison the row.
        if verdict != "unavailable":
            with db.connect(path) as conn:
                if track["art_hash"]:
                    conn.execute(
                        "UPDATE tracks SET art_hash = ? WHERE track_key = ?",
                        (track["art_hash"], track["track_key"]))
                ytmusic.store(conn, track["track_key"], out, db.now())

        if progress:
            progress(i, len(todo), track, out)
        if delay and i < len(todo):
            time.sleep(delay)

    return {"attempted": len(todo), "verdicts": tally}


def main(argv=None) -> None:
    from .logging_config import configure

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=200)
    ap.add_argument("--starred", action="store_true",
                    help="only tracks you have starred")
    ap.add_argument("--redo", action="store_true",
                    help="re-resolve tracks that already have a match")
    ap.add_argument("--delay", type=float, default=DELAY_S)
    ap.add_argument("--no-art", action="store_true",
                    help="skip cover-art comparison (faster, less accurate)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    configure()

    def show(i, total, track, out):
        if args.quiet:
            return
        pct = int((out.get("confidence") or 0) * 100)
        print(f"  [{i:>4}/{total}] {out.get('verdict','?'):<8}{pct:>4}%  "
              f"{track['artist'][:30]} — {track['title'][:30]}", flush=True)

    result = run(limit=args.limit, starred_only=args.starred, redo=args.redo,
                 delay=args.delay, compare_art=not args.no_art, progress=show)

    print(f"\nattempted {result['attempted']}")
    for verdict, n in sorted(result["verdicts"].items(),
                             key=lambda kv: -kv[1]):
        print(f"  {verdict:<12} {n:>4}  ({n / max(1, result['attempted']) * 100:.0f}%)")


if __name__ == "__main__":
    main()
