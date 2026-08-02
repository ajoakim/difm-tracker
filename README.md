# DI Log

A personal listening journal for DI.FM. Polls the public now-playing metadata
for every channel, normalizes the messy `Artist - Title` strings, and keeps a
searchable log of everything it hears.

**Metadata only.** No audio is fetched, recorded, or stored. This answers
"what did DI play that I haven't heard before?" — nothing more.

## Run it

    docker compose up -d --build

Then open http://localhost:8080. The log starts empty and fills as DI plays.

## Environment

| Variable                | Default           | Meaning                        |
|-------------------------|-------------------|--------------------------------|
| `DIFM_DB`               | `data/tracker.db` | SQLite path                    |
| `DIFM_NETWORK`          | `di`              | AudioAddict network slug       |
| `DIFM_INTERVAL`         | `60`              | Seconds between polls          |
| `DIFM_CHANNEL_REFRESH`  | `3600`            | Seconds between channel reloads|
| `DIFM_RETAIN_DAYS`      | `90`              | Days of raw play rows to keep  |
| `DIFM_ROLLUP_EVERY`     | `86400`           | Seconds between retention runs |
| `DIFM_STALE_AFTER`      | `300`             | Seconds before the poller reads stale |
| `DIFM_BACKUP_KEEP`      | `7`               | Snapshots to retain            |
| `DIFM_LOG_FORMAT`       | `json`            | `json` or `text`               |

One poll per minute covers all 100+ channels in a single request. Don't lower
the interval — you gain nothing and it's rude.

## API

| Endpoint                 | What it answers                                  |
|--------------------------|--------------------------------------------------|
| `/api/tracks`            | The log. Cursor-paginated — pass `next_cursor` back as `cursor`. |
| `/api/timeline?days=N`   | New tracks per day, gaps filled. The decay curve. |
| `/api/channels/signal`   | Per channel: tracks, starred, star rate.          |
| `/api/stats`             | Totals and last poll time.                        |
| `/healthz`               | Poller liveness. 503 once `last_poll` goes stale. |

## Operations

    make backup   # consistent snapshot via SQLite's online backup API
    make rollup   # fold old play rows into daily buckets
    make health   # is the poller still alive?

`plays` grows without limit, so the rollup folds rows older than
`DIFM_RETAIN_DAYS` into `play_daily`, one row per (track, channel, day). It
keeps the channel, because the UI's channel spectrum is built from
track/channel pairs — a per-track count alone would erase where old
discoveries came from. A `play_totals` view unions both tiers, so every read
query sees the same numbers before and after a rollup.

Back up with `make backup`, never `cp`. The database runs in WAL mode, so the
newest commits sit in `tracker.db-wal` until a checkpoint; a file copy loses
them or catches a torn page.

## Exports

- `/api/export.csv` — full log with play counts and timestamps
- `/api/export.m3u` — titles-only want-list, no file paths

## Caveats

The AudioAddict endpoints are undocumented and reverse-engineered. They have
changed before. `client.py` parses defensively; if the log stops filling,
check the raw response shape first. `tests/fixtures/` holds verbatim captures
of both endpoints, so `tests/test_client.py` fails loudly on a shape change.

Two field traps worth remembering, both verified against the live API:

- A record carries `artist`/`title` *and* `display_artist`/`display_title`.
  The first pair is AudioAddict's own normalisation and is lossy — it drops
  the mix descriptor, the `feat.`, and all but one collaborator. Always parse
  the `display_*` pair (or `track`, which equals them joined by `" - "`).
- Every channel reports `"public": false`. Filtering on it returns nothing.

DI occasionally serves a stale snapshot, so a channel's `started` can jump by
several minutes between consecutive polls. Play rows are keyed on
`(track, channel, started)`, so a repeated stale snapshot is ignored rather
than double-counted.
