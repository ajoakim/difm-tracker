"""Re-check tracks whose YouTube Music match is missing, weak or unsure.

`resolve` writes a match once and never looks again. But the catalogue moves:
a track that was nowhere on YouTube Music in August can be there by December,
and a `weak` guess can be beaten by a newer upload. This is the periodic sweep
that gives those rows another go. It is a one-shot, meant to be started by a
timer (see deploy/), not a loop.

What it will and will not do:

* It only re-checks `none`, `weak` and `likely` rows. `strong` is left alone.
* It never touches a match you pinned by hand — the write itself is
  conditional on `pinned = 0`, so even a pin made mid-sweep survives.
* It never downgrades. A new answer replaces the old one only if it scores
  higher (or the old row found nothing and the new one found something).
  Otherwise the row is just stamped as re-checked, which moves it to the back
  of the queue so the next sweep reaches different tracks.
* A failed lookup (`unavailable`) changes nothing, and a run of them stops
  the sweep: the provider is down, so hammering it would only waste the batch.

Nothing here downloads audio.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import time
from datetime import datetime, timedelta, timezone

from . import db, ytmusic

log = logging.getLogger(__name__)

BATCH = int(os.environ.get("DIFM_REMATCH_BATCH", "1000"))
MIN_AGE_DAYS = float(os.environ.get("DIFM_REMATCH_MIN_AGE_DAYS", "14"))
DELAY_S = float(os.environ.get("DIFM_RESOLVE_DELAY", "0.4"))
VERDICTS = tuple(
    v.strip() for v in
    os.environ.get("DIFM_REMATCH_VERDICTS", "none,weak,likely").split(",")
    if v.strip()
)
# Consecutive provider failures before the sweep gives up for this run.
GIVE_UP_AFTER = 5
# A re-score must beat the old one by this much to count as better, so rounding
# noise does not churn rows.
EPSILON = 0.005

_stop = False


def _handle_signal(*_):
    global _stop
    _stop = True
    log.info("rematch shutting down after the current track")


def due(conn, limit: int, min_age_days: float = MIN_AGE_DAYS,
        verdicts: tuple[str, ...] = VERDICTS, now: datetime | None = None
        ) -> list[dict]:
    """Tracks to re-check, longest-since-checked first (starred before the rest)."""
    if not verdicts:
        return []
    cutoff = ((now or datetime.now(timezone.utc))
              - timedelta(days=min_age_days)).isoformat(timespec="seconds")
    marks = ",".join("?" * len(verdicts))
    rows = conn.execute(
        f"""SELECT t.track_key, t.artist, t.title, t.mix, t.release,
                   t.duration_s, t.search_query, t.art_url, t.art_hash,
                   m.video_id AS old_video, m.confidence AS old_conf,
                   m.verdict AS old_verdict
              FROM tracks t
              JOIN matches m ON m.track_key = t.track_key
             WHERE t.hidden = 0
               AND m.pinned = 0
               AND m.verdict IN ({marks})
               AND m.matched_at <= ?
          ORDER BY t.starred DESC, m.matched_at ASC, t.track_key
             LIMIT ?""",
        (*verdicts, cutoff, limit),
    ).fetchall()
    return [dict(r) for r in rows]


def _better(track: dict, out: dict) -> bool:
    new_conf = float(out.get("confidence") or 0.0)
    if track["old_verdict"] == "none" or not track["old_video"]:
        return bool(out.get("video_id"))
    return new_conf > float(track["old_conf"] or 0.0) + EPSILON


def run(path: str | None = None, limit: int = BATCH,
        min_age_days: float = MIN_AGE_DAYS, delay: float = DELAY_S,
        compare_art: bool = True, dry_run: bool = False,
        resolver: ytmusic.Resolver | None = None, progress=None,
        verdicts: tuple[str, ...] = VERDICTS) -> dict:
    path = path or os.environ.get("DIFM_DB", "data/tracker.db")
    res = resolver or ytmusic.Resolver()
    tally = {"improved": 0, "unchanged": 0, "unavailable": 0, "skipped": 0}

    db.init(path)   # idempotent; makes sure match_changes exists on an old log
    with db.connect(path) as conn:
        todo = due(conn, limit, min_age_days, verdicts)

    failures = 0
    for i, track in enumerate(todo, 1):
        if _stop:
            break

        if compare_art and track["art_url"] and not track["art_hash"]:
            try:
                track["art_hash"] = ytmusic.art_hash(
                    ytmusic.fetch_bytes(track["art_url"]))
            except Exception:                              # noqa: BLE001
                track["art_hash"] = ""

        out = res.resolve(track, compare_art=compare_art)

        if out.get("verdict") == "unavailable":
            tally["unavailable"] += 1
            failures += 1
            if progress:
                progress(i, len(todo), track, out, "unavailable")
            if failures >= GIVE_UP_AFTER:
                log.warning("rematch giving up: provider unavailable",
                            extra={"after": i})
                break
            if delay:
                time.sleep(delay)
            continue
        failures = 0

        better = _better(track, out)
        outcome = "improved" if better else "unchanged"
        if not dry_run:
            with db.connect(path) as conn:
                if track["art_hash"]:
                    conn.execute(
                        "UPDATE tracks SET art_hash = ? WHERE track_key = ?",
                        (track["art_hash"], track["track_key"]))
                if better:
                    written = ytmusic.store(conn, track["track_key"], out,
                                            db.now(), only_if_unpinned=True)
                    if not written:           # pinned while we were looking
                        outcome = "skipped"
                    else:
                        conn.execute(
                            """INSERT INTO match_changes
                                   (track_key, changed_at, old_video_id,
                                    new_video_id, old_conf, new_conf)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            (track["track_key"], db.now(),
                             track["old_video"] or "",
                             out.get("video_id", ""),
                             float(track["old_conf"] or 0.0),
                             float(out.get("confidence") or 0.0)))
                else:
                    # Not better: keep the old answer, but record that we
                    # looked, so the next sweep moves on to other tracks.
                    conn.execute(
                        "UPDATE matches SET matched_at = ? "
                        "WHERE track_key = ? AND pinned = 0",
                        (db.now(), track["track_key"]))
        tally[outcome] += 1

        if progress:
            progress(i, len(todo), track, out, outcome)
        if delay and i < len(todo):
            time.sleep(delay)

    return {"attempted": sum(tally.values()), "due": len(todo), **tally}


def main(argv=None) -> None:
    from .logging_config import configure

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=BATCH,
                    help="most tracks to re-check this run")
    ap.add_argument("--min-age-days", type=float, default=MIN_AGE_DAYS,
                    help="only re-check matches at least this old")
    ap.add_argument("--delay", type=float, default=DELAY_S)
    ap.add_argument("--no-art", action="store_true")
    ap.add_argument("--dry-run", action="store_true",
                    help="look up and report, but write nothing")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)

    configure()
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    def show(i, total, track, out, outcome):
        if args.quiet:
            return
        pct = int((out.get("confidence") or 0) * 100)
        was = int((track["old_conf"] or 0) * 100)
        print(f"  [{i:>4}/{total}] {outcome:<11}{was:>3}% -> {pct:>3}%  "
              f"{track['artist'][:28]} — {track['title'][:28]}", flush=True)

    result = run(limit=args.limit, min_age_days=args.min_age_days,
                 delay=args.delay, compare_art=not args.no_art,
                 dry_run=args.dry_run, progress=show)
    log.info("rematch sweep", extra=result)
    print(f"\nre-checked {result['attempted']} of {result['due']} due"
          + ("  (dry run — nothing written)" if args.dry_run else ""))
    for k in ("improved", "unchanged", "skipped", "unavailable"):
        print(f"  {k:<12} {result[k]:>5}")


if __name__ == "__main__":
    main()
