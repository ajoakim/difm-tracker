# DI Log — design system

Recorded from the built page (`tracker/static/index.html`), not from intent.
Mode is **Operate**: the reader is completing a task, so expression never
outranks scanning, state, or a familiar affordance.

## The one idea

**The page is a tuner dial.** Every channel is one bar on a scale ordered by
hue, as the bands on a radio are ordered by frequency, and a bar is tall where
you have logged many of that channel's tracks. Clicking a bar tunes to that
channel: its bar lights, the rest dim, the list filters. The dial is the first
thing on the page and the only place the design spends boldness.

Each row carries the same scale shrunk to the twenty biggest channels (`.code`),
lit where the track played. "Where was this heard" therefore reads the same way
at both sizes. The channel name is also in the row text, because a bar is
undecodable by touch or screen reader.

The dial is a pointer affordance, not the only path: the channel menu does the
same job from the keyboard, so the bars are `tabindex="-1"` rather than a hundred
tab stops.

## Colour

Colour comes from the data, plus one lamp.

Every channel carries a stable hue from `db.channel_hue()`, rendered at one
lightness and chroma in OKLCH so 119 arbitrary hues read as one family. The only
colour the design chooses is the **lamp**, amber, and it means exactly one thing:
*lit* — a starred row, the tuned channel, a live poller, the newest day.

| token | dark | light |
|---|---|---|
| `--ground` | `#0F151B` | `#E7EBEF` |
| `--panel` | `#151D25` | `#F4F6F8` |
| `--lift` | `#1D2832` | `#DCE2E8` |
| `--rule` | `#2B3946` | `#C2CBD3` |
| `--ink` | `#E9EFF3` | `#0E1822` |
| `--ink-dim` | `#A3B2BE` | `#43525F` |
| `--ink-faint` | `#8798A6` | `#526370` |
| `--lamp` / `--lamp-ui` | `#FFC83D` / `#FFC83D` | `#F2B100` / `#7F5600` |
| `--chan-l` / `--chan-c` | `0.74` / `0.14` | `0.55` / `0.15` |

`--lamp` is for fills and bars; `--lamp-ui` is for icons and text, because amber
on a pale ground is 1.6:1, so icons and text use a darker amber, and the lit dial bar also carries an ink outline in the light theme. Album art is the only imagery.
A missing sleeve falls back to the track's own channel hues.

Both themes are real scenes — a desk at night and a window in the day.

## Type

Two voices. **Credits** (artist, title, the player's now-playing line, empty
states) are set in Lora, a serif, like the print on a sleeve. **Everything you
operate** is the system sans. No monospace, no all-caps labels, no letter-spaced
micro-type, and no middle-dot joins: the meta line is separate spans, spaced.

Lora Regular and Bold are self-hosted in `tracker/static/fonts/`, subset to
Latin with accents and served as woff2 (45 KB for both), under the SIL Open Font
License (`LORA-OFL.txt`). This closes the old "lettering varies by machine" gap
and still respects the no-CDN rule. The stack falls back to Georgia and then any
serif if the files fail.

Scale — 12 / 13 / 14 / 16 / 18 / 26. Credits are 18 (artist, bold) over 16
(title); everything else is 13–14.

## Layout

Row: `[sleeve 64] [artist / title / meta / small dial] [play, find, star, own,
hide]`, 11px vertical padding, one 1px `--rule` between rows. The match line
hangs under the credits with no divider. No cards anywhere.

Order down the page: masthead (wordmark, live readout, filters), **the dial**,
the Trends toggle, the list. Trends — new tracks per day, the channels you keep,
and the better matches the daily re-check found — starts closed at every width,
so the first viewport is dial and sleeves.

Below 620px the controls drop under the text, the dial scrolls sideways instead
of squeezing a hundred bars, and the masthead stops being sticky: pinned, it was
a quarter of the screen.

## State, said with the lamp

| state | expression |
|---|---|
| starred | amber edge on the row, row lifts to `--lift`, star fills amber |
| tuned channel | its dial bar goes amber with a marker above; the rest drop to 28% |
| owned | diamond fills |
| hidden | text drops to `--ink-faint`, art dims — never `opacity` on the row |
| new arrival | row washes with its own channel hue, then settles |
| playing | row lifts and takes an ink edge |
| poller live | amber lamp breathes; stale is a red hue shift, never colour alone |
| filter switches | the chip's lamp lights; the chip itself does not fill |

Play is the only filled control on a row, because it is the one verb the page
exists for.

Icons are authored SVG, never Unicode. Verified in headless Chromium that
`★ ◆ ✕` render as tofu boxes in a system-font build.

## Motion

One orchestrated moment: **the dial rises.** On first load its bars grow from
the baseline left to right in about 0.7s, once — not again when the data
refreshes. Arriving rows still land from above, because that answers an event
(the poller found something) rather than decorating a load.

Everything sits behind `prefers-reduced-motion`. The old decay-curve draw and
lattice grow were removed: motion that fires on every page load for its own sake
is the thing this page should not do.

Arrivals are prepended only while the reader is at the top of the list.
Otherwise they queue behind a pill, because the one thing motion must never do
here is move the row someone is reading.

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

- The dial colours by hue, so adjacent bars are similar by construction; two
  neighbouring channels are told apart by position and the readout, not colour.
- The mini dial in each row is thin until tracks recur across channels. On real
  data at day one every track had exactly one channel.
- Lora is subset under its reserved font name. Google Fonts does the same, but if
  that ever matters, rename the family inside the files.
