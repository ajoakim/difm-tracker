"""Poll every channel's now-playing metadata on an interval and log it."""

from __future__ import annotations

import logging
import os
import signal
import time

from . import db, retention
from .client import (AudioAddict, extract_art, extract_duration,
                     extract_strings, track_started)
from .logging_config import configure
from .normalize import parse

log = logging.getLogger(__name__)

DB_PATH = os.environ.get("DIFM_DB", "data/tracker.db")
NETWORK = os.environ.get("DIFM_NETWORK", "di")
INTERVAL = int(os.environ.get("DIFM_INTERVAL", "60"))
# Channel list changes rarely; refresh it hourly, not every tick.
CHANNEL_REFRESH = int(os.environ.get("DIFM_CHANNEL_REFRESH", "3600"))
# How often to fold old raw play rows into daily buckets.
ROLLUP_EVERY = int(os.environ.get("DIFM_ROLLUP_EVERY", "86400"))

_stop = False


def _handle_signal(*_):
    global _stop
    _stop = True
    log.info("Shutdown requested, finishing current cycle")


def poll_once(api: AudioAddict, channels: dict[str, dict]) -> tuple[int, int]:
    """One sweep across all channels. Returns (new_tracks, plays_recorded)."""
    history = api.track_history()
    new_count = 0
    play_count = 0

    with db.connect(DB_PATH) as conn:
        for cid, item in history.items():
            meta = channels.get(cid)
            if not meta:
                continue

            raw, artist, title = extract_strings(item)
            parsed = parse(raw, artist=artist, title=title)
            if parsed is None:
                continue

            # DI gives a start timestamp per track. Using it instead of wall
            # clock means a track spanning two polls is recorded once, not
            # twice — the UNIQUE constraint on plays does the rest.
            seen_at = track_started(item) or db.now()

            art_url, release = extract_art(item)
            if db.record_play(conn, parsed, meta["key"], seen_at,
                              art_url=art_url, release=release,
                              duration_s=extract_duration(item)):
                new_count += 1
                log.info("new track", extra={
                    "track": parsed.display,
                    "channel": meta["key"],
                    "track_key": parsed.key,
                })
            play_count += 1

        db.set_meta(conn, "last_poll", db.now())
        db.set_meta(conn, "last_poll_channels", str(len(history)))

    return new_count, play_count


def load_channels(api: AudioAddict) -> dict[str, dict]:
    channels = api.channels()
    with db.connect(DB_PATH) as conn:
        for meta in channels.values():
            db.upsert_channel(conn, meta["key"], meta["name"])
    log.info("Loaded %d channels", len(channels))
    return channels


def run() -> None:
    configure()
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    db.init(DB_PATH)

    with AudioAddict(NETWORK) as api:
        channels = load_channels(api)
        last_refresh = time.monotonic()
        last_rollup = time.monotonic()
        backoff = INTERVAL

        while not _stop:
            try:
                if time.monotonic() - last_refresh > CHANNEL_REFRESH:
                    channels = load_channels(api)
                    last_refresh = time.monotonic()

                new, plays = poll_once(api, channels)
                if new:
                    log.info("cycle complete", extra={
                        "new_tracks": new, "channels_polled": plays})
                backoff = INTERVAL

                if time.monotonic() - last_rollup > ROLLUP_EVERY:
                    # Retention runs in the poller rather than as a cron so
                    # there is only ever one writer against the database.
                    retention.run(DB_PATH)
                    last_rollup = time.monotonic()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                # Back off on failure so a DI outage doesn't hammer them.
                backoff = min(backoff * 2, 900)
                log.warning("poll failed; backing off", extra={
                    "error": str(exc), "retry_in_s": backoff}, exc_info=True)

            slept = 0
            while slept < backoff and not _stop:
                time.sleep(1)
                slept += 1

    log.info("Stopped")


if __name__ == "__main__":
    run()
