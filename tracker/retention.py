"""Thin raw play rows without losing the aggregates the UI reads.

`plays` grows by roughly one row per channel per track change, forever. The
rollup folds rows older than a cutoff into `play_daily`, keeping one row per
(track, channel, day).

What survives a rollup:
  * every track, untouched
  * tracks.play_count, which is maintained incrementally and never recomputed
  * which channels played a track, and on which day, and how many times

What is lost:
  * the exact second a play happened, beyond the cutoff

That last point is also why the cutoff must stay well clear of the polling
window: `plays` has UNIQUE(track_key, channel_key, seen_at), and that
constraint is what makes re-polling a still-airing track idempotent. Deleting
a row removes its guard, so a track whose `started` is older than the cutoff
and is *still on air* could be recorded twice. At any sane cutoff (days) and
DI's track lengths (minutes) that cannot happen.
"""

from __future__ import annotations

import logging
import os
from datetime import date, timedelta

from . import db

log = logging.getLogger(__name__)

# Days of raw, second-resolution play rows to keep.
RETAIN_DAYS = int(os.environ.get("DIFM_RETAIN_DAYS", "90"))


def rollup(conn, retain_days: int = RETAIN_DAYS) -> dict[str, int]:
    """Fold plays older than `retain_days` into play_daily. Idempotent."""
    if retain_days < 1:
        raise ValueError("retain_days must be at least 1")

    cutoff = (date.today() - timedelta(days=retain_days)).isoformat()

    before = conn.execute(
        "SELECT COUNT(*) AS n FROM plays WHERE substr(seen_at, 1, 10) < ?",
        (cutoff,),
    ).fetchone()["n"]
    if not before:
        return {"cutoff": cutoff, "rows_folded": 0, "buckets": 0}

    # Add to any bucket that already exists rather than replacing it, so
    # running the rollup twice cannot lose counts.
    conn.execute(
        """INSERT INTO play_daily (track_key, channel_key, day, n)
           SELECT track_key, channel_key, substr(seen_at, 1, 10) AS day,
                  COUNT(*)
             FROM plays
            WHERE substr(seen_at, 1, 10) < ?
         GROUP BY track_key, channel_key, day
           ON CONFLICT(track_key, channel_key, day)
           DO UPDATE SET n = n + excluded.n""",
        (cutoff,),
    )
    buckets = conn.execute(
        "SELECT COUNT(*) AS n FROM play_daily WHERE day < ?", (cutoff,)
    ).fetchone()["n"]

    conn.execute(
        "DELETE FROM plays WHERE substr(seen_at, 1, 10) < ?", (cutoff,)
    )

    log.info(
        "rollup folded %d play rows older than %s into %d buckets",
        before, cutoff, buckets,
        extra={"rows_folded": before, "cutoff": cutoff, "buckets": buckets},
    )
    return {"cutoff": cutoff, "rows_folded": before, "buckets": buckets}


def run(path: str | None = None, retain_days: int = RETAIN_DAYS) -> dict:
    path = path or os.environ.get("DIFM_DB", "data/tracker.db")
    with db.connect(path) as conn:
        result = rollup(conn, retain_days)
        db.set_meta(conn, "last_rollup", db.now())
    return result


if __name__ == "__main__":
    from .logging_config import configure

    configure()
    print(run())
