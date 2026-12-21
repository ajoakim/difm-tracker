# difm-tracker

A self-hosted listening journal for [DI.FM](https://di.fm) and the rest of the
AudioAddict network. It polls every channel's public now-playing metadata once
a minute, normalises the messy `Artist - Title` strings into stable keys, and
keeps a searchable log of everything it hears.

It answers one question: **what did the radio play that I haven't heard before,
and do I own it?**

**Metadata only.** No audio is fetched, recorded, or transcoded — not by the
poller, not by the web app, not anywhere. The optional YouTube Music lookup
stores an id and a URL; the optional player embeds YouTube's own iframe, which
streams. There is no downloader here and there isn't meant to be.

---

## What it does

- **Polls all ~119 channels in one request per minute**, using each track's own
  start timestamp so a song spanning several polls is recorded once, not once
  per poll.
- **Parses EDM metadata properly.** Mix descriptors, remixer credits, `feat.`,
  labels and en-dash separators all survive into a dedupe key, so an Original
  Mix and its remix stay distinct — while the search form drops the noise.
- **Shows provenance as a barcode.** Every channel owns a fixed bar position
  and a stable hue, so hundreds of stacked rows reveal which channels your
  discoveries actually come from.
- **Answers the shape of the data**: a discovery-rate curve, and a per-channel
  star rate that refuses to quote a percentage until the sample is big enough
  to mean anything.
- **Optionally matches tracks to YouTube Music**, scoring each candidate on
  title, artist, duration and cover-art similarity, and exports the links with
  their confidence as CSV.

## Re-checking weak matches

`tracker.resolve` writes a YouTube Music match once and never looks again, but
the catalogue moves: a track that was missing in August can be there by
December. `tracker.rematch` is a one-shot sweep that gives `none`, `weak` and
`likely` matches another go. It never changes a match you pinned, never
replaces an answer with a lower-scoring one, and stops if YouTube Music is
unreachable.

```bash
python -m tracker.rematch --dry-run --limit 20   # look, write nothing
python -m tracker.rematch                         # one real sweep
```

To run it on a cadence, install the units in `deploy/` (daily at ~04:30):

```bash
sudo cp deploy/difm-rematch.service deploy/difm-rematch.timer /etc/systemd/system/
sudo systemctl daemon-reload && sudo systemctl enable --now difm-rematch.timer
systemctl list-timers difm-rematch.timer   # next run
journalctl -u difm-rematch.service         # what the last sweep did
```

Each sweep re-checks the 1,000 oldest-checked tracks (starred first) that are at
least 14 days past their last look; a re-check that finds nothing better just
resets that clock, so successive sweeps work through the whole backlog.
Tune with `DIFM_REMATCH_BATCH`, `DIFM_REMATCH_MIN_AGE_DAYS` and
`DIFM_REMATCH_VERDICTS`.

## Run it

```bash
cp .env.example .env      # then set DIFM_AUTH — see the note below
docker compose up -d --build
```

Then open <http://localhost:8080>. The log starts empty and fills as the radio
plays.

Without Docker:

```bash
make venv
cp .env.example .env
make poll      # collector
make serve     # web app on :8080
```

### DIFM_AUTH

The AudioAddict batch endpoint expects a Basic auth header. It is **not an
account credential** — one fixed value is compiled into every public
AudioAddict client, so it identifies the client rather than you. It is
deliberately not committed. Take the current value from any maintained
open-source AudioAddict client, or read the `Authorization` header off
`api.audioaddict.com` in your browser's network tab.

## Commands

| | |
|---|---|
| `make poll` | Run the collector |
| `make serve` | Web app on :8080 |
| `make resolve` | Match tracks to YouTube Music in bulk (`LIMIT=200 STARRED=1`) |
| `make backfill` | Recover tracks the poller missed, from per-channel history |
| `make backup` | Consistent snapshot via SQLite's online backup API |
| `make rollup` | Fold old play rows into daily buckets |
| `make test` | Run the suite |

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `DIFM_AUTH` | *(unset)* | Basic header for the batch endpoint |
| `DIFM_DB` | `data/tracker.db` | SQLite path |
| `DIFM_NETWORK` | `di` | Network slug — `radiotunes`, `jazzradio`, `rockradio`… |
| `DIFM_INTERVAL` | `60` | Seconds between polls |
| `DIFM_RETAIN_DAYS` | `90` | Days of raw play rows to keep |
| `DIFM_STALE_AFTER` | `300` | Seconds before `/healthz` calls the poller stale |
| `DIFM_LOG_FORMAT` | `json` | `json` or `text` |

Don't lower `DIFM_INTERVAL`. One request a minute covers every channel; going
faster gains nothing and is rude to someone else's API.

## API

| Endpoint | |
|---|---|
| `GET /api/tracks` | The log. Cursor-paginated — pass `next_cursor` back as `cursor` |
| `GET /api/timeline?days=N` | New tracks per day, gaps filled |
| `GET /api/channels/signal` | Per channel: tracks, starred, star rate |
| `GET /api/export.csv` | Sheet export. `?matched=true`, `?unowned=true`, `?starred=true` |
| `GET /healthz` | Poller liveness. 503 once `last_poll` goes stale |
| `POST /api/tracks/{key}/match` | Resolve one track to YouTube Music |

## Notes and caveats

**The AudioAddict endpoints are undocumented and reverse-engineered.** They
have changed shape before. `tests/fixtures/` holds verbatim captures of both
endpoints so the suite fails loudly rather than the collector degrading in
silence. Two traps worth knowing:

- A record carries `artist`/`title` *and* `display_artist`/`display_title`.
  The first pair is AudioAddict's own normalisation and is lossy — it drops
  the mix descriptor, the `feat.`, and all but one collaborator. Always parse
  the `display_*` pair.
- Every channel reports `"public": false`. Filtering on it returns nothing.

The API also occasionally serves a stale snapshot, so a channel's `started`
can jump by minutes between consecutive polls. Play rows are keyed on
`(track, channel, started)`, so a repeated stale snapshot is ignored rather
than double-counted.

**YouTube Music matching is optional and unofficial.** It uses
[`ytmusicapi`](https://github.com/sigma67/ytmusicapi), which talks to YouTube
Music's internal endpoint. It needs no key but can break without notice; every
failure path degrades to a plain search link. Measured match rate on real
logged tracks: **~87% usable** (strong or likely), with cover-art comparison
contributing about four points of that.

**Playback** embeds YouTube's IFrame Player API. YouTube Music itself cannot be
embedded — it sends `X-Frame-Options: SAMEORIGIN` — so the player is YouTube's,
driven by this app's controls. Nothing is downloaded.

Respect the terms of the services involved. This is a personal tool for
personal use.

## Design

`PRODUCT.md` records what the thing is for; `DESIGN.md` records the visual
system, written from the built page rather than as a rulebook in front of it.
The frontend is one file, vanilla JS, no build step, and fetches nothing
external to render.

## Licence

MIT — see `LICENSE`.
