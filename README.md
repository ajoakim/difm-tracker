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

One poll per minute covers all 90+ channels in a single request. Don't lower
the interval — you gain nothing and it's rude.

## Exports

- `/api/export.csv` — full log with play counts and timestamps
- `/api/export.m3u` — titles-only want-list, no file paths

## Caveats

The AudioAddict endpoints are undocumented and reverse-engineered. They have
changed before. `client.py` parses defensively; if the log stops filling,
check the raw response shape first.
