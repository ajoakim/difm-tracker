"""Structural guards for the single-file frontend.

There is no build step and no bundler, so nothing else notices when an edit
to index.html deletes a rule or duplicates a function. Twice in development
an anchor-based replacement destroyed a region of CSS or inserted a block
into <style> instead of <script>; these tests make that loud.

They assert presence and uniqueness, never appearance.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "tracker" / "static" / "index.html"
HTML = PAGE.read_text(encoding="utf-8")

STYLE = HTML[HTML.index("<style>"):HTML.index("</style>")]
SCRIPT = HTML[HTML.index("<script>"):HTML.rindex("</script>")]


@pytest.mark.parametrize("selector", [
    ".row {", ".art {", ".code {", ".meat {", ".marks {", ".mark {",
    ".sub {", ".menu summary {", ".ring {", ".alt {", ".sources {",
    ".dock {", ".stage {", ".transport {", "#t-seek {",
    "[data-tip]::after", ".pill {", ".notice {", ".foot {", ".more {",
    ".sr {", ".sig-toggle {", ".legend {", ".signal {", ".lattice {",
    ".matrix {", ".chip {", ".wordmark {", ".readout {",
])
def test_required_rule_is_present(selector):
    assert selector in STYLE, f"CSS rule vanished: {selector}"


@pytest.mark.parametrize("name", [
    "function rowHtml", "function foundHtml", "function meterIcon",
    "async function find(", "async function pin(", "async function load(",
    "async function loadSignal(", "async function loadDecay(",
    "function barcode(", "function buildSlots(", "function wire(",
    "function storeLinks(", "function meterIcon(",
    "function start(", "function skip(", "function buildQueue(",
    "function ytApi(", "function closeDock(",
])
def test_function_is_defined_exactly_once(name):
    """A duplicated definition silently wins over the first and is invisible
    without running the page."""
    assert SCRIPT.count(name) == 1, f"{name} defined {SCRIPT.count(name)} times"


def test_no_javascript_leaked_into_the_stylesheet():
    for tell in ("function ", "=>", "await ", "const ", "document."):
        assert tell not in STYLE, f"JS leaked into <style>: {tell!r}"


def test_no_css_leaked_into_the_script():
    for tell in ("var(--ink)", "px solid var(", "@media (max-width"):
        assert tell not in SCRIPT, f"CSS leaked into <script>: {tell!r}"


def test_no_screenshot_probes_left_behind():
    for tell in ("TEMPORARY", "screenshot probe", "details.menu\")[1]"):
        assert tell not in HTML, f"debug probe left in the page: {tell!r}"


def test_every_media_query_and_block_is_balanced():
    assert STYLE.count("{") == STYLE.count("}"), "unbalanced braces in <style>"


def test_the_page_loads_no_external_assets():
    """No CDN for anything the page needs to render.

    Runtime fetches are a different matter and are deliberate: album art
    comes from AudioAddict's CDN, and pressing play loads a YouTube frame.
    Both happen in the reader's browser, on demand, and the page renders
    completely without either. What must never appear is a stylesheet,
    font or script the first paint depends on.
    """
    markup = HTML.replace(SCRIPT, "")            # attributes outside the script
    for m in re.findall(r'(?:href|src)=["\']([^"\']+)', markup):
        assert not m.startswith(("http://", "https://", "//")), \
            f"external asset reference: {m}"
    assert "@import" not in STYLE
    assert "fonts.googleapis" not in HTML


def test_reduced_motion_is_respected():
    assert "prefers-reduced-motion: reduce" in STYLE


def test_the_contract_comment_survives():
    for block in ("THESIS:", "OWN-WORLD:", "STORY:", "FIRST VIEWPORT:", "FORM:"):
        assert block in HTML, f"direction contract lost its {block} block"


@pytest.mark.parametrize("host", ["beatport.com", "bandcamp.com"])
def test_store_links_are_built_in_the_page(host):
    """Beatport and Bandcamp are plain deep links assembled client-side, so
    they need no key, no lookup, and cannot fail. (The YouTube Music URL is
    different: the backend builds it, so it arrives in the JSON.)"""
    assert host in SCRIPT
    assert f"https://{host}" not in HTML.replace(SCRIPT, ""), \
        "a store URL leaked outside the script as a fetched asset"


def test_store_links_are_encoded():
    assert "encodeURIComponent" in SCRIPT


# --------------------------------------------------------------------------
# Client-side query building
#
# storeLinks() encodes real rules — drop Beatport's default mix, do not echo
# the title back at Bandcamp — so it is exercised rather than eyeballed. Node
# runs the function straight out of the page; no build step, no duplication.
# --------------------------------------------------------------------------

import json
import shutil
import subprocess

node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _store_links(track: dict) -> dict:
    body = SCRIPT[SCRIPT.index("function storeLinks"):SCRIPT.index("function meterIcon")]
    out = subprocess.run(
        ["node", "-e", body + "\nprocess.stdout.write(JSON.stringify(storeLinks("
         + json.dumps(track) + ")));"],
        capture_output=True, text=True, check=True)
    from urllib.parse import unquote
    d = json.loads(out.stdout)
    return {k: unquote(v.split("q=", 1)[1]) for k, v in d.items()}


@node
def test_beatport_keeps_extended_mix_but_drops_original():
    """Extended Mix is a distinct product on Beatport; Original Mix is its
    default and only dilutes the query."""
    ext = _store_links({"artist": "Tinlicker", "title": "Lost",
                        "mix": "Extended Mix", "release": ""})
    orig = _store_links({"artist": "Duke Dumont", "title": "I Got U",
                         "mix": "Original Mix", "release": ""})
    assert ext["bp"] == "Tinlicker Lost Extended Mix"
    assert orig["bp"] == "Duke Dumont I Got U"


@node
def test_beatport_keeps_a_named_remix():
    out = _store_links({"artist": "Röyksopp", "title": "Poor Leno",
                        "mix": "Silicone Soul Remix", "release": ""})
    assert out["bp"] == "Röyksopp Poor Leno Silicone Soul Remix"


@node
@pytest.mark.parametrize("release", [
    "I Got U", "I Got U - Single", "I Got U (feat. Jax Jones) - Single",
])
def test_bandcamp_does_not_echo_the_title_back(release):
    """Most DI releases are singles named after the track."""
    out = _store_links({"artist": "Duke Dumont", "title": "I Got U",
                        "mix": "", "release": release})
    assert out["bc"] == "Duke Dumont I Got U"


@node
def test_bandcamp_keeps_a_genuine_album():
    out = _store_links({"artist": "LD DUB", "title": "Duba Babylon",
                        "mix": "", "release": "Mystic Roots"})
    assert out["bc"] == "LD DUB Duba Babylon Mystic Roots"


@node
def test_links_survive_punctuation_and_diacritics():
    out = _store_links({"artist": "Björk & Friends", "title": "Jóga / Remix?",
                        "mix": "", "release": ""})
    assert "Björk & Friends" in out["bp"] and "Jóga" in out["bp"]


@node
def test_missing_fields_do_not_produce_a_ragged_query():
    out = _store_links({"artist": "", "title": "Untitled", "mix": "", "release": ""})
    assert out["bp"] == "Untitled" and out["bc"] == "Untitled"


# --------------------------------------------------------------------------
# Inline playback
# --------------------------------------------------------------------------

def test_playback_is_streamed_not_stored():
    """The project acquires no audio; the UI has to say so where it plays."""
    assert "Nothing is downloaded" in SCRIPT
    for banned in ("yt-dlp", "ytmdl", "download=", "blob:"):
        assert banned not in HTML


# --------------------------------------------------------------------------
# Docked player
# --------------------------------------------------------------------------

def test_the_dock_survives_a_list_rerender():
    """It lives outside .list, so filtering and infinite scroll cannot
    destroy it mid-track."""
    listing = HTML[HTML.index('<ul class="list"'):HTML.index("</main>")]
    assert 'id="dock"' not in listing
    assert 'id="dock"' in HTML


def test_the_youtube_api_is_fetched_only_on_first_play():
    """Nothing external is requested until you press play."""
    markup = HTML.replace(SCRIPT, "")
    # A comment mentioning YouTube is not a request; a host reference is.
    assert "youtube.com" not in markup.lower()
    assert "<iframe" not in markup.lower()
    assert "iframe_api" in SCRIPT
    body = SCRIPT[SCRIPT.index("function ytApi"):SCRIPT.index("function fmt")]
    assert "createElement" in body, "the API script must be injected, not linked"


def test_the_api_script_is_loaded_once():
    body = SCRIPT[SCRIPT.index("function ytApi"):SCRIPT.index("function fmt")]
    assert "ytApi._p" in body, "repeat plays must reuse the same load promise"


def test_the_player_frame_is_not_hidden():
    """YouTube renders and plays; we only drive it. Shrinking the frame to
    nothing is a grey area in YouTube's branding terms, so it stays on
    screen — small, but visible."""
    stage = STYLE[STYLE.index(".stage {"):STYLE.index(".np {")]
    assert "display: none" not in stage
    for bad in ("width: 0", "height: 0", "width: 1px", "height: 1px",
                "visibility: hidden", "opacity: 0"):
        assert bad not in stage


def test_an_unplayable_track_advances_rather_than_stalling():
    assert "onError" in SCRIPT
    err = SCRIPT[SCRIPT.index("onError"):SCRIPT.index("onError") + 60]
    assert "skip(1)" in err


def test_a_finished_track_advances_the_queue():
    assert "PlayerState.ENDED" in SCRIPT


def test_the_queue_is_built_from_matched_rows_only():
    body = SCRIPT[SCRIPT.index("function buildQueue"):SCRIPT.index("function mark")]
    assert "[data-play]" in body and "filter(Boolean)" in body


def test_playback_is_streamed_not_stored():
    """The project acquires no audio; the UI and the code have to say so."""
    assert "nothing is\n   stored" in SCRIPT or "nothing is stored" in SCRIPT
    for banned in ("yt-dlp", "ytmdl", "googlevideo", "download="):
        assert banned not in HTML


def test_javascript_section_headers_cannot_collide_with_css():
    """Four separate times a block was inserted into <style> because an
    anchored replace matched a comment that existed in both. The script's
    headers now use a line-comment form CSS blocks never contain."""
    import re
    assert not re.search(r"/\* -{2,} [a-zA-Z ]+ \*/", SCRIPT), (
        "a script section header still uses the CSS comment form")


def test_resolving_a_track_creates_its_play_control():
    """rowHtml only runs on a list render, so a track resolved live gained
    no play button until the page was reloaded — which read as the control
    appearing for some rows and not others."""
    for fn in ("async function find(", "async function pin("):
        body = SCRIPT[SCRIPT.index(fn):]
        body = body[:body.index("\n}\n")]
        assert "syncPlay(" in body, f"{fn} does not update the play control"


def test_pinning_repoints_the_play_control():
    body = SCRIPT[SCRIPT.index("function syncPlay"):]
    body = body[:body.index("\n}\n")]
    assert "btn.dataset.play = id" in body
    assert "btn.remove()" in body, "a match with no video must drop the control"


def test_the_progress_ticker_is_armed_wherever_playback_starts():
    """onReady fires once per player. Every later track reuses that player
    through loadVideoById, and closeDock clears the interval outright — so
    arming the ticker only at construction left the bar frozen for every
    track after the first."""
    assert SCRIPT.count("tick();") >= 3, "tick() is armed in too few places"
    state = SCRIPT[SCRIPT.index("onStateChange"):SCRIPT.index("onError")]
    assert "PlayerState.PLAYING) tick()" in state.replace("\n", " ").replace("  ", " ")

    start = SCRIPT[SCRIPT.index("async function start("):SCRIPT.index("function skip(")]
    reuse = start[start.index("loadVideoById"):]
    assert "tick()" in reuse, "reusing the player must re-arm the ticker"


def test_the_scrubber_updates_while_dragging():
    assert 't-seek").addEventListener("input"' in SCRIPT
