# Claude Code handoff — DI Log

Paste this as your opening message in Claude Code, from the repo root.

---

## Context

I have a working scaffold for a personal listening log built on DI.FM's
public now-playing metadata. It polls every channel on a one-minute interval,
normalizes the free-text `Artist - Title` strings into stable keys, and stores
what it hears in SQLite. There is a FastAPI backend and a single-page frontend.

**Important framing:** this project records *metadata only* — no audio is ever
fetched, stored, or transcoded. It is a discovery journal that answers "what
did DI play that I haven't heard before, and do I own it?" Playlist
*generation* against Spotify or YouTube Music is deliberately out of scope for
now — I want several weeks of real data before deciding which destination
gets the best match rate. Do not add stream capture, downloaders, indexer
integrations, or anything that acquires audio files. If a feature seems to
need that, stop and ask.

## Current state

```
tracker/
  normalize.py   # ParsedTrack; mix/label/feat extraction; dedupe + search keys
  db.py          # schema (channels, tracks, plays, meta), connect(), record_play()
  client.py      # AudioAddict HTTP client, defensive response parsing
  poller.py      # polling loop w/ exponential backoff, hourly channel refresh
  app.py         # FastAPI: /api/tracks, /api/channels, /api/stats, exports
  static/
    index.html   # single-file frontend, no build step
Dockerfile, docker-compose.yml, requirements.txt
```

The normalizer and the storage round-trip are tested and working. The
AudioAddict client has **not** been verified against the live API — the
endpoints are reverse-engineered and undocumented.

## Task 1 — Verify the client against the real API

Before anything else, confirm the response shapes:

```
curl -s -H 'Authorization: Basic <redacted — see .env.example>' \
  https://api.audioaddict.com/v1/di/track_history | jq '. | to_entries | .[0:2]'
curl -s https://api.audioaddict.com/v1/di/channels | jq '.[0]'
```

Then fix `client.py` to match what actually comes back. Specifically nail down:
the exact key for the track's start timestamp (the poller relies on it for
idempotency), whether `artist` and `title` arrive pre-split or as one string,
and whether the channel id in `track_history` matches the id in `channels`.
Write `tests/test_client.py` with recorded fixtures so this never silently
breaks again.

## Task 2 — Test coverage

Add pytest coverage for `normalize.py`. Table-driven, using real messy strings:
`(Extended Mix)`, `[Label Name]`, `feat.`/`ft.`/`w/`, en-dash separators,
hyphenated artist names, diacritics, station IDs and empty rotation slots.
Assert that mix descriptors stay in the dedupe key but drop out of the search
query, and that labels appear in neither.

## Task 3 — Redesign the frontend

**Use the `frontend-design` skill for this.** Work through its full process:
brainstorm a token system, critique it against the generic defaults it warns
about, then build.

The current design is a starting point, not a spec. Its one idea worth keeping
is the **channel spectrum** — each row carries small vertical bars coloured by
which DI channels played that track, so scanning the list shows the texture of
where your discoveries come from. That encodes real information. Keep the idea;
improve the execution or replace it with something better.

What the page has to do, in priority order:

1. **Scan.** Hundreds of rows. Density and fast visual triage matter more than
   whitespace. I should be able to skim 200 tracks and spot the interesting
   ones without reading every line.
2. **Filter.** By text, channel, starred, not-yet-owned. Filters must survive
   a page reload — put them in the URL query string.
3. **Mark.** Star, mark owned, hide. One click, optimistic UI, no page jump.
4. **Understand the shape of the data.** How fast is the discovery rate
   decaying? Which channels produce tracks I actually star? This is the part
   I most want a real design answer to — it directly informs the
   playlist-destination decision later. A rate-over-time view and a
   per-channel signal-to-noise view, both driven by real queries.

Constraints: vanilla JS, no build step, single file, runs from a container
with no internet (so bundle or system-stack the fonts — don't rely on a CDN).
Responsive to mobile. Visible keyboard focus. Respect `prefers-reduced-motion`.

## Task 4 — Backend support for the above

Add the endpoints Task 3 needs. At minimum:

- `GET /api/timeline?days=N` — new-tracks-per-day, for the decay curve
- `GET /api/channels/signal` — per channel: distinct tracks, how many starred,
  star rate. This is the metric that tells me which channels to weight later.
- Cursor pagination on `/api/tracks` (offset pagination will drift as the
  poller inserts underneath me)

## Task 5 — Operational hardening

- A `data/` volume that survives `docker compose down`
- Structured logging, and a `/healthz` that reports poller liveness by
  checking the `last_poll` meta key against a staleness threshold
- Retention: `plays` grows unboundedly. Add a configurable rollup that keeps
  per-track aggregates but thins raw play rows older than N days.
- A `make backup` that snapshots the SQLite file safely (use the online
  backup API, not a file copy — WAL mode makes `cp` unsafe)

## Working style

Run the tests after each change. Keep commits small with real messages. If you
hit an ambiguity in the AudioAddict response shape, show me the actual JSON and
ask rather than guessing. Don't refactor `normalize.py`'s parsing rules without
showing me before/after on the test table — those rules encode a lot of
specific ugliness about how EDM metadata is written.
