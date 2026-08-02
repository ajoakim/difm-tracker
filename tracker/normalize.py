"""Turn messy DI.FM metadata strings into stable, comparable keys.

DI exposes free-text `Artist - Title` strings. Titles carry mix descriptors
in wildly inconsistent shapes. We want two things that pull in opposite
directions:

  * a SEARCH form  - stripped down, for matching against a catalogue
  * a DEDUPE key   - keeps the mix, because an Original Mix and a remix
                     are genuinely different tracks

So we return both.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

# Trailing bracketed segment that actually describes a mix, not part of the
# title. "(Extended Mix)" yes; "(Reprise)" no; "Song (Part 2)" no.
_MIX_WORDS = (
    r"mix|remix|rmx|edit|bootleg|dub|version|vip|rework|remaster(?:ed)?|"
    r"instrumental|radio|extended|club|original|remode|refix|flip"
)
_MIX_SEGMENT = re.compile(
    rf"[\(\[]\s*([^()\[\]]*(?:{_MIX_WORDS})[^()\[\]]*)\s*[\)\]]\s*$",
    re.IGNORECASE,
)

# Featured-artist credits, normalised to one spelling before keying.
_FEAT = re.compile(
    r"\s*[\(\[]?\s*\b(?:feat|ft|featuring|w/)\b\.?\s+([^()\[\]]+?)\s*[\)\]]?\s*$",
    re.IGNORECASE,
)

# A trailing [Bracketed] segment with no mix vocabulary is almost always a
# record label. It belongs in neither the dedupe key nor the search query.
_LABEL_SEGMENT = re.compile(r"\s*\[([^\[\]]{2,40})\]\s*$")

_SEPARATORS = (" - ", " – ", " — ", " -- ")
_PUNCT = re.compile(r"[^\w\s]+")
_SPACE = re.compile(r"\s+")

# Strings DI emits between tracks or during shows. Never worth recording.
_JUNK = {
    "",
    "-",
    "di.fm",
    "digitally imported",
    "unknown",
    "unknown artist",
    "advertisement",
    "commercial",
    "station id",
}


@dataclass(frozen=True)
class ParsedTrack:
    artist: str          # display form, original casing
    title: str           # display form, mix removed
    mix: str             # display form, "" when absent
    featuring: str       # display form, "" when absent
    label: str           # record label, "" when absent
    key: str             # dedupe key - includes mix
    search_query: str    # what to send to a catalogue search

    @property
    def display(self) -> str:
        out = f"{self.artist} - {self.title}"
        if self.mix:
            out += f" ({self.mix})"
        return out


def _fold(text: str) -> str:
    """Casefold, strip diacritics and punctuation, collapse whitespace."""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.casefold()
    text = text.replace("&", " and ")
    text = _PUNCT.sub(" ", text)
    return _SPACE.sub(" ", text).strip()


def _split_artist_title(raw: str) -> tuple[str, str]:
    for sep in _SEPARATORS:
        if sep in raw:
            artist, _, title = raw.partition(sep)
            return artist.strip(), title.strip()
    # Bare hyphen with no spaces is ambiguous (hyphenated names), so only
    # fall back to it when there is exactly one.
    if raw.count("-") == 1:
        artist, _, title = raw.partition("-")
        return artist.strip(), title.strip()
    return "", raw.strip()


def is_junk(raw: str) -> bool:
    folded = _fold(raw)
    return folded in {_fold(j) for j in _JUNK} or len(folded) < 2


def parse(raw: str = "", *, artist: str = "", title: str = "") -> ParsedTrack | None:
    """Parse a metadata string, or pre-split artist/title fields.

    Returns None for junk (station IDs, empty rotation slots).
    """
    if artist or title:
        artist_raw, title_raw = artist.strip(), title.strip()
    else:
        artist_raw, title_raw = _split_artist_title(raw.strip())

    if not title_raw or is_junk(title_raw):
        return None

    label = ""
    # Strip the label first so it can't be mistaken for a mix descriptor.
    if not _MIX_SEGMENT.search(title_raw):
        label_match = _LABEL_SEGMENT.search(title_raw)
        if label_match:
            label = label_match.group(1).strip()
            title_raw = title_raw[: label_match.start()].strip()

    mix = ""
    match = _MIX_SEGMENT.search(title_raw)
    if match:
        mix = match.group(1).strip()
        title_raw = title_raw[: match.start()].strip()

    featuring = ""
    feat_match = _FEAT.search(title_raw)
    if feat_match:
        featuring = feat_match.group(1).strip()
        title_raw = title_raw[: feat_match.start()].strip()
    elif artist_raw:
        feat_match = _FEAT.search(artist_raw)
        if feat_match:
            featuring = feat_match.group(1).strip()
            artist_raw = artist_raw[: feat_match.start()].strip()

    if not title_raw:
        return None

    key = "|".join((_fold(artist_raw), _fold(title_raw), _fold(mix)))

    query_parts = [artist_raw, title_raw]
    # An "original mix" tag adds nothing to a search; a remixer name does.
    if mix and _fold(mix) not in {"original mix", "original", "extended mix"}:
        query_parts.append(mix)
    search_query = " ".join(p for p in query_parts if p)

    return ParsedTrack(
        artist=artist_raw or "Unknown",
        title=title_raw,
        mix=mix,
        featuring=featuring,
        label=label,
        key=key,
        search_query=search_query,
    )
