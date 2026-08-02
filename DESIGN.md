# DI Log — design system

Recorded from the built page (`tracker/static/index.html`), not from intent.
Mode is **Operate**: the reader is completing a task, so expression never
outranks scanning, state, or a familiar affordance.

## The one idea

**A track's provenance is a barcode.** Every channel owns a fixed slot in the
row's left gutter and a stable hue, so a row encodes where it came from twice
— by position and by colour. Hundreds of rows stack their gutters into a
field, and the shape of that field is the answer to "where do my discoveries
come from?"

Two things keep it honest:

- A **legend** above the list carries the same slot order and the same hues,
  and each entry filters to its channel. Without it the gutter is a cipher.
- The **channel name is also in the row text**. Bars are undecodable on
  touch, a channel outside the coded slots has no bar at all, and early on
  every track has exactly one channel. Text is the provenance until the
  field fills in.

Below 620px the barcode is dropped entirely. It cost 54px and told a phone
reader nothing the words did not.

## Colour

Colour comes from the data. There is **no brand palette.**

Every channel carries a stable hue from `db.channel_hue()`. All of them
render at one lightness and chroma in OKLCH, varying only H, so 119 arbitrary
hues read as one family rather than a fruit salad:

```css
oklch(var(--chan-l) var(--chan-c) var(--h))
```

| token | dark | light |
|---|---|---|
| `--ground` | `#07080A` | `#FBFBFC` |
| `--panel` | `#0D0F13` | `#F1F2F5` |
| `--lift` | `#151821` | `#E5E7EC` |
| `--rule` | `#232733` | `#D3D7DF` |
| `--ink` | `#F2F4F8` | `#14161B` |
| `--ink-dim` | `#AAB0BE` | `#4A5160` |
| `--ink-faint` | `#7C8493` | `#6A7280` |
| `--chan-l` / `--chan-c` | `0.72` / `0.152` | `0.56` / `0.165` |

Album art is the only imagery, and the only colour the design did not choose.
When a sleeve is missing the fallback is built from the track's own channel
hues, so it still carries information instead of showing a grey box.

Both themes are real scenes — desk and phone, varying light — so neither is a
fallback for the other.

## Type

One monospace face at data density: `ui-monospace, "DejaVu Sans Mono",
"Liberation Mono", Menlo, Consolas, "Courier New"`. A system stack is forced
by the no-CDN constraint and suits an Operate surface; a tracklist is a
monospaced artifact anyway.

Scale — 10 / 12 / 13 / 17 / 26. Hierarchy is carried by size and tracking,
not by weight alone. `.micro` (10px, `0.2em`, uppercase) labels everything.

## Layout

Row: `[art] [barcode] [artist / title + meta] [marks]`, 6px vertical padding,
separated by a 1px `--rule`. No cards anywhere — a card grid is the lazy
container and this is a list.

The **Signal** band above the list holds the decay lattice and the channel
matrix. It collapses at every width and is not a dashboard of tiles: two
panels, one chart each, no KPI furniture.

## State without a second accent

| state | expression |
|---|---|
| starred | row lifts to `--lift`, mark fills |
| owned | mark fills (diamond) |
| hidden | text drops to `--ink-faint`, art dims — never `opacity` on the row |
| new arrival | row washes with its own channel hue, then settles |
| poller live | pulse breathes; stale is a hue shift, never colour alone |

Icons are authored SVG, never Unicode. Verified in headless Chromium that
`★ ◆ ✕` render as tofu boxes in a system-font build.

## Motion

One idea, applied consistently: **things arrive, they do not appear.** The
lattice grows from the baseline, the curve draws once, new rows land from
above and their bars lift. `--ease: cubic-bezier(0.22, 0.8, 0.28, 1)`.

Everything sits behind `prefers-reduced-motion`, and transforms are used
rather than layout properties.

Arrivals are prepended only while the reader is at the top of the list.
Otherwise they queue behind a pill, because the one thing motion must never
do here is move the row someone is reading.

## Honesty rules

These are design decisions, not backend details:

- A rate is never shown without its sample size. Under 15 tracks a channel
  shows `3/8`, not `38%`, and says why.
- The decay verdict refuses to compute until there are 6 active days. With
  one day of history the arithmetic reads "discovery accelerating" when the
  truth is "we just started."
- Empty and insufficient states are written as directions, not moods.

## Accessibility floor

Visible focus using `currentColor` (an `--ink` ring is invisible on an `--ink`
surface). `aria-pressed` on every toggle, `aria-label` on every icon control,
`role="img"` plus a text label on the barcode and meters, a live region for
counts, and a `<main>` landmark. Text meets 4.5:1 in both themes; measure with
the OKLCH→WCAG check rather than by eye.

## Known open

- The barcode field cannot form until tracks recur across channels. On real
  data at day one, 100% of tracks had exactly one channel. The design is
  correct for the data it will have in weeks, thin for the data it has now.
- The display voice rides a system mono fallback chain, so the page's
  lettering varies by machine. A base64 woff2 would fix it without a build
  step.
