"""Recover tracks the poller never saw.

`track_history` reports one track per channel — whatever is on air at that
instant. Anything that rotated while the poller was stopped, backing off, or
being served a stale snapshot is gone for good.

`track_history/channel/{id}` returns roughly the last nine tracks for one
channel, so a sweep recovers about forty-five minutes per channel. It costs
one request per channel rather than one for all of them, which is why it is
a command you run rather than part of the polling loop.

Nothing here downloads audio, and nothing here can double-count: plays are
keyed on (track, channel, started) exactly as they are during polling.
"""

from __future__ import annotations

import argparse
import logging
import os
import time

from . import db
from .client import AudioAddict, extract_art, extract_duration, extract_strings, track_started
from .normalize import parse

log = logging.getLogger(__name__)

DELAY_S = float(os.environ.get("DIFM_BACKFILL_DELAY", "0.5"))


def run(path: str | None = None, api: AudioAddict | None = None,
        channels: dict[str, dict] | None = None, delay: float = DELAY_S,
        limit: int | None = None, progress=None) -> dict:
    path = path or os.environ.get("DIFM_DB", "data/tracker.db")
    own = api is None
    api = api or AudioAddict(os.environ.get("DIFM_NETWORK", "di"))

    try:
        if channels is None:
            channels = api.channels()
        # Only channels we actually track. The endpoint will happily serve
        # ids belonging to sister networks, and those are not this log.
        targets = list(channels.items())[:limit] if limit else list(channels.items())

        new = recovered = scanned = failed = 0
        for i, (cid, meta) in enumerate(targets, 1):
            try:
                history = api.channel_history(cid)
            except Exception as exc:                       # noqa: BLE001
                failed += 1
                log.warning("channel history failed",
                            extra={"channel": meta["key"], "error": str(exc)})
                if delay:
                    time.sleep(delay)
                continue

            with db.connect(path) as conn:
                for item in history:
                    raw, artist, title = extract_strings(item)
                    parsed = parse(raw, artist=artist, title=title)
                    if parsed is None:
                        continue
                    scanned += 1
                    art_url, release = extract_art(item)
                    before = conn.execute(
                        "SELECT 1 FROM plays WHERE track_key=? AND channel_key=?"
                        " AND seen_at=?",
                        (parsed.key, meta["key"],
                         track_started(item) or "")).fetchone()
                    is_new = db.record_play(
                        conn, parsed, meta["key"], track_started(item) or db.now(),
                        art_url=art_url, release=release,
                        duration_s=extract_duration(item))
                    if is_new:
                        new += 1
                    elif before is None:
                        recovered += 1          # known track, unseen airing

            if progress:
                progress(i, len(targets), meta["key"], new, recovered)
            if delay and i < len(targets):
                time.sleep(delay)
    finally:
        if own:
            api.close()

    result = {"channels": len(targets), "scanned": scanned, "new_tracks": new,
              "recovered_plays": recovered, "failed": failed}
    with db.connect(path) as conn:
        db.set_meta(conn, "last_backfill", db.now())
    log.info("backfill complete", extra=result)
    return result


def main(argv=None) -> None:
    from .logging_config import configure

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--delay", type=float, default=DELAY_S)
    ap.add_argument("--limit", type=int, default=None,
                    help="only sweep the first N channels")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    configure()

    def show(i, total, key, new, recovered):
        if not args.quiet:
            print(f"  [{i:>3}/{total}] {key:<24} +{new} new  +{recovered} recovered",
                  flush=True)

    out = run(delay=args.delay, limit=args.limit, progress=show)
    print(f"\nswept {out['channels']} channels, {out['scanned']} entries")
    print(f"  new tracks       {out['new_tracks']}")
    print(f"  recovered plays  {out['recovered_plays']}")
    if out["failed"]:
        print(f"  channels failed  {out['failed']}")


if __name__ == "__main__":
    main()
