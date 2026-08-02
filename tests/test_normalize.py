"""Table-driven coverage for the metadata parser.

These tests document what the parser *currently does*, using real DI-shaped
strings. Where behaviour looks like a bug it is marked xfail with a reason
rather than quietly asserted as correct — see the three notes below.

Nothing here changes a parsing rule.
"""

from __future__ import annotations

import pytest

from tracker.normalize import ParsedTrack, is_junk, parse


def _p(raw: str) -> ParsedTrack:
    parsed = parse(raw)
    assert parsed is not None, f"unexpectedly dropped as junk: {raw!r}"
    return parsed


# --------------------------------------------------------------------------
# Separators
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw, artist, title", [
    ("Gabriel & Dresden - Tracking Treasure Down",
     "Gabriel & Dresden", "Tracking Treasure Down"),
    # en dash
    ("Jean-Michel Jarre – Oxygene 4", "Jean-Michel Jarre", "Oxygene 4"),
    # em dash
    ("Above & Beyond — Group Therapy", "Above & Beyond", "Group Therapy"),
    # double hyphen
    ("Orbital -- Halcyon", "Orbital", "Halcyon"),
    # hyphenated artist, spaced separator present
    ("Jean-Michel Jarre - Equinoxe", "Jean-Michel Jarre", "Equinoxe"),
    ("A-Ha - Take On Me", "A-Ha", "Take On Me"),
    # hyphenated *title* as well as artist
    ("Jean-Michel Jarre - Oxygene Part-4",
     "Jean-Michel Jarre", "Oxygene Part-4"),
])
def test_separators(raw, artist, title):
    p = _p(raw)
    assert (p.artist, p.title) == (artist, title)


def test_bare_hyphen_splits_only_when_unambiguous():
    """No spaced separator and exactly one hyphen -> split on it."""
    p = _p("Orbital-Halcyon")
    assert (p.artist, p.title) == ("Orbital", "Halcyon")


def test_bare_hyphen_gives_up_when_there_are_several():
    """Two or more hyphens is too ambiguous to guess, so it is all title."""
    p = _p("Jean-Michel Jarre-Equinoxe")
    assert p.artist == "Unknown"
    assert p.title == "Jean-Michel Jarre-Equinoxe"


def test_a_lone_hyphenated_name_is_mis_split():
    """Known, accepted trade-off of the single-hyphen fallback.

    In production this path is nearly unreachable: DI's `track` field always
    carries a spaced " - ", which wins first. Recorded so a future change to
    _SEPARATORS shows up here.
    """
    p = _p("Jean-Michel Jarre")
    assert (p.artist, p.title) == ("Jean", "Michel Jarre")


# --------------------------------------------------------------------------
# Mix descriptors
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw, title, mix", [
    ("Aa - Bb (Extended Mix)", "Bb", "Extended Mix"),
    ("Aa - Bb (Original Mix)", "Bb", "Original Mix"),
    ("Aa - Bb (Club Mix)", "Bb", "Club Mix"),
    ("Aa - Bb (Radio Edit)", "Bb", "Radio Edit"),
    ("Aa - Bb (Silicone Soul Remix)", "Bb", "Silicone Soul Remix"),
    ("Aa - Bb (Daniel Kandi's Bangin' Remix)", "Bb", "Daniel Kandi's Bangin' Remix"),
    ("Aa - Bb (VIP)", "Bb", "VIP"),
    ("Aa - Bb (Dub)", "Bb", "Dub"),
    ("Aa - Bb (Instrumental)", "Bb", "Instrumental"),
    ("Aa - Bb (2011 Remaster)", "Bb", "2011 Remaster"),
    ("Aa - Bb [Extended Mix]", "Bb", "Extended Mix"),
    ("Aa - Bb (extended mix)", "Bb", "extended mix"),
])
def test_mix_is_extracted(raw, title, mix):
    p = _p(raw)
    assert (p.title, p.mix) == (title, mix)


@pytest.mark.parametrize("raw, title", [
    ("Deadmau5 - Strobe (Part 2)", "Strobe (Part 2)"),
    ("Someone - Song (Reprise)", "Song (Reprise)"),
    ("Someone - Song (Live)", "Song (Live)"),
    ("Someone - Song (1997)", "Song (1997)"),
])
def test_non_mix_brackets_stay_in_the_title(raw, title):
    """A bracket without mix vocabulary is part of the name."""
    p = _p(raw)
    assert p.title == title
    assert p.mix == ""


def test_only_the_trailing_bracket_is_treated_as_the_mix():
    """Stacked brackets: the last one wins, the rest stay in the title."""
    p = _p("Faithless - Insomnia (Monster Mix) (Radio Edit)")
    assert p.title == "Insomnia (Monster Mix)"
    assert p.mix == "Radio Edit"


@pytest.mark.parametrize("a, b", [
    ("Aa - Bb (Original Mix)", "Aa - Bb (Club Mix)"),
    ("Aa - Bb (Original Mix)", "Aa - Bb"),
    ("Aa - Bb (Extended Mix)", "Aa - Bb (Radio Edit)"),
])
def test_the_mix_keeps_distinct_versions_apart(a, b):
    """The whole point of the dedupe key: a remix is not the original."""
    assert _p(a).key != _p(b).key


def test_the_mix_is_part_of_the_dedupe_key():
    assert _p("Aa - Bb (Club Mix)").key == "aa|bb|club mix"
    assert _p("Aa - Bb").key == "aa|bb|"


# --------------------------------------------------------------------------
# Labels
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw, title, label", [
    ("Solarstone - Seven Cities [Armada Music]", "Seven Cities", "Armada Music"),
    ("Ferry Corsten - Punk [Flashover]", "Punk", "Flashover"),
    ("Aa - Bb [Anjunabeats]", "Bb", "Anjunabeats"),
])
def test_label_is_stripped(raw, title, label):
    p = _p(raw)
    assert (p.title, p.label) == (title, label)


def test_label_and_mix_together():
    """Label comes off first so it cannot be mistaken for the mix."""
    p = _p("Paul Oakenfold - Southern Sun (DJ Tiesto Remix) [Perfecto]")
    assert p.title == "Southern Sun"
    assert p.mix == "DJ Tiesto Remix"
    assert p.label == "Perfecto"


@pytest.mark.parametrize("raw", [
    "Solarstone - Seven Cities [Armada Music]",
    "Paul Oakenfold - Southern Sun (DJ Tiesto Remix) [Perfecto]",
])
def test_label_appears_in_neither_key_nor_search(raw):
    p = _p(raw)
    assert "armada" not in p.key.lower()
    assert "perfecto" not in p.key.lower()
    assert p.label.lower() not in p.search_query.lower()


# --------------------------------------------------------------------------
# Featured artists
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw, artist, featuring", [
    ("Armin van Buuren feat. Sharon den Adel - In And Out Of Love",
     "Armin van Buuren", "Sharon den Adel"),
    ("Cosmic Gate ft. Emma Hewitt - Be Your Sound",
     "Cosmic Gate", "Emma Hewitt"),
    ("Cosmic Gate ft Emma Hewitt - Be Your Sound",
     "Cosmic Gate", "Emma Hewitt"),
    ("Tiesto featuring BT - Love Comes Again", "Tiesto", "BT"),
    ("Above & Beyond feat. Zoë Johnston - Good For Me",
     "Above & Beyond", "Zoë Johnston"),
])
def test_featuring_is_lifted_out_of_the_artist(raw, artist, featuring):
    p = _p(raw)
    assert (p.artist, p.featuring) == (artist, featuring)


@pytest.mark.parametrize("raw, title, featuring", [
    ("SugarBeats - Down To Science (feat. Em Harriss)",
     "Down To Science", "Em Harriss"),
    ("Aa - Bb feat. Cc", "Bb", "Cc"),
])
def test_featuring_is_lifted_out_of_the_title(raw, title, featuring):
    p = _p(raw)
    assert (p.title, p.featuring) == (title, featuring)


@pytest.mark.xfail(
    reason="BUG: _FEAT spells the token as r'\\bw/\\b'. '/' is a non-word "
           "character, so the trailing \\b cannot match before a space and "
           "the 'w/' alternative is dead. One-line fix available — see the "
           "note in the handoff reply; not applied without sign-off.",
    strict=True,
)
def test_w_slash_is_recognised_as_a_credit():
    p = _p("Tiesto w/ BT - Love Comes Again")
    assert (p.artist, p.featuring) == ("Tiesto", "BT")


def test_w_slash_currently_stays_glued_to_the_artist():
    """Current behaviour, recorded so the xfail above has a counterpart."""
    p = _p("Tiesto w/ BT - Love Comes Again")
    assert p.artist == "Tiesto w/ BT"
    assert p.featuring == ""


# --------------------------------------------------------------------------
# Search query vs dedupe key
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw", [
    "Aa - Bb (Original Mix)",
    "Aa - Bb (Extended Mix)",
])
def test_generic_mix_tags_drop_out_of_the_search(raw):
    """'Original Mix' says nothing a catalogue search can use."""
    p = _p(raw)
    assert p.mix != ""
    assert p.mix.lower() not in p.search_query.lower()
    assert p.search_query == "Aa Bb"


@pytest.mark.parametrize("raw, expected", [
    ("Aa - Bb (Club Mix)", "Aa Bb Club Mix"),
    ("Aa - Bb (Radio Edit)", "Aa Bb Radio Edit"),
    ("Aa - Bb (Silicone Soul Remix)", "Aa Bb Silicone Soul Remix"),
])
def test_specific_mix_tags_are_kept_in_the_search(raw, expected):
    """Deliberate, per the comment in normalize.py: a remixer name is a
    useful search term even though a generic tag is not.

    NOTE: the handoff asked to assert that mix descriptors "drop out of the
    search query" unconditionally. That is not what the code does, and the
    code's behaviour looks like the more useful one. Flagged for a decision;
    the current behaviour is what is asserted here.
    """
    assert _p(raw).search_query == expected


def test_search_keeps_original_casing_and_diacritics():
    p = _p("Björk - Jóga")
    assert p.search_query == "Björk Jóga"


def test_key_folds_diacritics_case_and_ampersands():
    assert _p("Björk - Jóga").key == "bjork|joga|"
    assert _p("Above & Beyond - Sun & Moon").key == "above and beyond|sun and moon|"


@pytest.mark.parametrize("a, b", [
    ("Björk - Jóga", "Bjork - Joga"),
    ("Above & Beyond - Sun & Moon", "Above and Beyond - Sun and Moon"),
    ("ABOVE & BEYOND - SUN & MOON", "above & beyond - sun & moon"),
    ("Aa - Bb!!!", "Aa - Bb"),
])
def test_cosmetic_differences_collapse_to_one_key(a, b):
    assert _p(a).key == _p(b).key


# --------------------------------------------------------------------------
# Junk
# --------------------------------------------------------------------------

@pytest.mark.parametrize("raw", [
    "", "   ", "-", "DI.FM", "di.fm", "Digitally Imported",
    "Station ID", "station id", "Unknown", "Unknown Artist",
    "Advertisement", "Commercial", "Unknown Artist - Unknown",
])
def test_junk_and_empty_rotation_slots_are_dropped(raw):
    assert parse(raw) is None


@pytest.mark.parametrize("raw", [
    "Gabriel & Dresden - Tracking Treasure Down",
    "Björk - Jóga",
])
def test_real_tracks_are_not_junk(raw):
    assert parse(raw) is not None


def test_is_junk_is_diacritic_and_case_insensitive():
    assert is_junk("DI.FM")
    assert is_junk("  station id  ")
    assert not is_junk("Solarstone")


@pytest.mark.xfail(
    reason="BUG: is_junk drops anything folding to under 2 characters, so "
           "legitimately short titles are lost ('Prince - 7', 'M83 - Go'). "
           "Rare, but silent. Not changed without sign-off.",
    strict=True,
)
@pytest.mark.parametrize("raw", ["Prince - 7", "Gabriel & Dresden - X"])
def test_single_character_titles_survive(raw):
    assert parse(raw) is not None


# --------------------------------------------------------------------------
# Pre-split input (the path the poller actually uses)
# --------------------------------------------------------------------------

def test_pre_split_fields_take_precedence_over_raw():
    p = parse("ignored - entirely", artist="Real Artist", title="Real Title")
    assert (p.artist, p.title) == ("Real Artist", "Real Title")


def test_pre_split_title_still_gets_mix_and_label_treatment():
    p = parse("", artist="Etasonic Vs. Laucco", title="Susanne (Emotion Mix)")
    assert p.title == "Susanne"
    assert p.mix == "Emotion Mix"
    assert p.key == "etasonic vs laucco|susanne|emotion mix"


def test_missing_artist_becomes_unknown_but_keeps_the_track():
    p = _p("Just A Title With No Separator Here")
    assert p.artist == "Unknown"
    assert p.title == "Just A Title With No Separator Here"


def test_display_round_trips_the_mix():
    assert _p("Aa - Bb (Club Mix)").display == "Aa - Bb (Club Mix)"
    assert _p("Aa - Bb").display == "Aa - Bb"
