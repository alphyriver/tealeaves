"""The look every page shares (#173): one height for buttons and fields, plain names in tables, filled good-news tags,
folds in green, and boxes big enough to press. Read from the stylesheet and the templates; the Screenshots workflow
draws the pages."""
import re

import pytest

from test_danger_style import CSS, _contrast, _palettes
from test_consistent_styles import TEMPLATES
from test_phone_tables import _phone_css


def _rule(selector: str, css: str = CSS) -> str:
    found = re.search(rf"^ *{re.escape(selector)} \{{(.*?)\}}", css, re.S | re.M)
    assert found, selector
    return found[1]


def test_buttons_and_fields_share_one_height():
    for selector in ("button", "a.button-link", ".revoke > summary"):
        assert "min-height: 2.5rem;" in _rule(selector), selector
    assert "min-height: 2.5rem;" in _rule("input:not([type=checkbox]):not([type=radio]), select, textarea")
    assert "min-height: 40px;" in _rule(".pg a, .pg .gap")


def test_on_a_phone_they_are_44px():
    phone = _phone_css()
    for selector in ("button, button.link, a.button-link", "input:not([type=checkbox]):not([type=radio]), select", ".revoke > summary"):
        assert "min-height: 44px;" in _rule(selector, phone), selector


def test_a_box_and_its_words_are_big_enough_to_press():
    """24 px at least (WCAG 2.2, 2.5.8): a 22.5 px line and 0.15rem above and below; on a phone 0.7rem, so 44 px."""
    label = _rule(":where(label:has(> input:is([type=checkbox], [type=radio])))")
    assert 15 * 1.5 + 2 * 16 * float(re.search(r"padding-block: ([\d.]+)rem", label)[1]) >= 24
    phone = _rule("label:has(> input:is([type=checkbox], [type=radio])):not(.box, .panas *)", _phone_css())
    assert 15 * 1.5 + 2 * 16 * float(re.search(r"padding-block: ([\d.]+)rem", phone)[1]) >= 44


def _over(top: str, share: float, under: str) -> str:
    """color-mix(in srgb, top share, under), as the browser works it out."""
    return "#" + "".join(f"{round(int(top[i:i + 2], 16) * share + int(under[i:i + 2], 16) * (1 - share)):02x}" for i in (1, 3, 5))


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_a_pointed_at_primary_button_and_a_green_tag_are_readable(scheme):
    """WCAG 2.2 AA (1.4.3): 4.5:1 for the words."""
    colours = _palettes()[scheme]
    hover, tag = _rule("button.primary:hover"), _rule(".tag.agree")
    assert "background: var(--sencha-deep);" in hover and "color: var(--paper);" in hover and "filter" not in hover
    assert _contrast(colours["paper"], colours["sencha-deep"]) >= 4.5
    share = int(re.search(r"background: color-mix\(in srgb, var\(--sencha\) (\d+)%, var\(--paper\)\);", tag)[1]) / 100
    assert " color: var(--sencha-deep);" in tag
    assert _contrast(colours["sencha-deep"], _over(colours["sencha"], share, colours["paper"])) >= 4.5


def test_a_name_in_a_table_is_plain_until_pointed_at_or_reached_by_keyboard():
    assert "text-decoration: none;" in _rule("td.name a")
    assert "text-decoration: underline;" in _rule("td.name a:hover, td.name a:focus-visible")


def test_choosing_a_file_uses_the_browsers_own_input():
    upload = re.search(r'<input[^>]*type="file"[^>]*>', (TEMPLATES / "add_chats.html").read_text())[0]
    assert "hidden" not in upload and "accept" in upload
    assert "border: 1px solid var(--ink-soft);" in _rule("input[type=file]::file-selector-button")


def test_a_short_filter_is_the_same_flat_row_and_a_long_one_a_list():
    """Analysis runs has 15 choices: as a row they took 12 lines on a phone, above the first run."""
    for name in ("chats.html", "imports.html"):
        assert re.search(r'<nav class="picker[^"]*" aria-label="Show">', (TEMPLATES / name).read_text()), name
    assert '<select id="runs-show" name="show">' in (TEMPLATES / "runs.html").read_text()
    assert "filters" not in CSS


def test_folds_are_green_everywhere():
    assert "color: var(--sencha);" in _rule("summary, summary.muted")
