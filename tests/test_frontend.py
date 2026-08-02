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
    ".sub {", ".menu summary {", ".ring {", ".alt {",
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


def test_the_page_has_no_external_requests():
    """No CDN: the container has no internet and fonts must not be fetched."""
    for m in re.findall(r'(?:href|src)=["\']([^"\']+)', HTML):
        assert not m.startswith(("http://", "https://", "//")), \
            f"external asset reference: {m}"
    assert "@import" not in STYLE


def test_reduced_motion_is_respected():
    assert "prefers-reduced-motion: reduce" in STYLE


def test_the_contract_comment_survives():
    for block in ("THESIS:", "OWN-WORLD:", "STORY:", "FIRST VIEWPORT:", "FORM:"):
        assert block in HTML, f"direction contract lost its {block} block"
