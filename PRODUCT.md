# DI Log

A private listening journal for DI.FM. It polls the public now-playing
metadata for every channel once a minute, normalises the free-text
`Artist - Title` strings into stable keys, and records what it hears.

## Users and Jobs

One user: a longtime electronic-music listener who leaves DI.FM playing and
wants to know what went past. Not a team, not a customer — the log is for
its owner and nobody else.

The job, in priority order:

1. **Scan.** Skim hundreds of rows and spot the interesting ones without
   reading every line. Density beats whitespace.
2. **Filter.** By text, channel, starred, not-yet-owned. Filters survive a
   reload, so they live in the query string.
3. **Mark.** Star, mark owned, hide. One click, optimistic, no scroll jump.
4. **Understand the shape.** How fast is the discovery rate decaying, and
   which channels produce tracks worth starring. This directly informs a
   later decision about which playlist destination to target.

## Positioning

A discovery journal, not a player and not an analytics product. It answers
"what did DI play that I haven't heard before, and do I own it?" The
meaningfully different mechanism is that it listens to *every* channel
continuously and remembers, so the user does not have to be at the radio
when something good plays.

## Operating Context

Desk and phone, both first-class. Long triage sessions at a computer plus
frequent short passes on a handset. Lighting varies across both, so light
and dark are both real scenes rather than one default with a fallback.

Runs from a container with **no internet access**. Self-hosted, single user,
no auth, reached at `localhost:8080`.

## Constraints

- **Metadata only.** No audio is fetched, stored, or transcoded, ever. No
  stream capture, downloaders, or indexer integrations. A feature that seems
  to need audio is out of scope until the user says otherwise.
- **Frontend:** vanilla JS, no build step, one file, no CDN. Fonts must be a
  system stack or embedded — a remote font request fails closed in the
  container.
- Responsive to mobile, visible keyboard focus, `prefers-reduced-motion`
  respected.
- Playlist generation against Spotify or YouTube Music is deliberately out of
  scope until several weeks of real data exist.

## Evidence on Hand

- Live API verified 2026-08-02: 119 channels, ~101 airing at any moment.
- Every channel carries a stable hue derived from its key (`db.channel_hue`).
- Backend endpoints already built and tested: `/api/tracks` (cursor
  paginated, returns `channels` per track with hues), `/api/timeline`,
  `/api/channels/signal`, `/api/stats`, `/healthz`.
- Real metadata is messy in specific ways: mix descriptors in brackets,
  label names in square brackets, `feat.`/`ft.`, en-dash separators,
  diacritics, and empty rotation slots.

## Product Principles

- The log is a record of listening, not a leaderboard. No streaks, scores,
  or gamification.
- A rate shown without its sample size is a lie; small-N channels show raw
  counts instead of a percentage.
- Marking is cheap and reversible. Nothing asks for confirmation.

## Brand Commitments

None. No logo, wordmark, or palette is fixed.

**Anti-goals, stated by the user:** it must not look like a **dashboard**
(cards, KPI tiles, chart widgets, admin furniture) and must not feel like a
**terminal** (monospace everywhere, hairline rules, developer-tool
aesthetic). The previous build was a mixing-console/terminal world and is
explicitly the anti-reference for this redesign.

Per-row channel provenance is *not* a fixed commitment. The goal — see at a
glance where a track came from — stays; the mechanism is open.

## Platform

web

## Stack

Plain static HTML/CSS/JS served by the existing FastAPI app from
`tracker/static/index.html`. No framework, no bundler. Inherited from the
existing project, not a new decision.
