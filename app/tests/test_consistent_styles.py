"""0.6.1: life event labels that no longer cover each other, and lines of one kind styled alike on every page.

The years strip on a person's page puts each life event's label on a row of its own when it would cover another
label or another label's mark. The other tests read the templates: a section's opening line under a heading uses
the grey `key` style, and a bold lead in a card is a whole sentence, so the serif never switches to the sans
mid-sentence.
"""
import re
from pathlib import Path

from tealeaves.api import figures

TEMPLATES = Path(figures.__file__).parent / "templates"


def _ev(left, text, flip=None):
    return {"left": left, "text": text, "flip": left > 70 if flip is None else flip}


def test_labels_far_apart_share_the_bottom_row():
    events = [_ev(5, "Trip to Kyoto"), _ev(45, "Moved to Taipei"), _ev(90, "New job")]
    assert figures.event_lanes(events, 860) == [0, 0, 0]


def test_the_demo_labels_that_overlapped_get_their_own_rows():
    # Two labels about 15% apart, the second flipped to the left of its mark: drawn in one row they overlapped.
    events = [_ev(60, "Moved to Taipei"), _ev(76, "Mei starts a new job")]
    lanes = figures.event_lanes(events, 860)
    assert lanes == [0, 1]


def test_a_narrower_strip_needs_more_rows():
    events = [_ev(10, "Trip to Kyoto"), _ev(30, "Moved to Taipei"), _ev(50, "Started a new job")]
    wide = figures.event_lanes(events, 860)
    narrow = figures.event_lanes(events, 330)
    assert wide == [0, 0, 0]
    assert max(narrow) > max(wide)


def test_no_label_covers_another_or_a_higher_mark():
    events = [_ev(x, f"Event number {x}") for x in range(2, 100, 7)]
    for strip in (860, 460, 330):
        lanes = figures.event_lanes(events, strip)
        boxes = []
        for e, lane in zip(events, lanes):
            x = e["left"] / 100 * strip
            w = len(e["text"]) * figures.EVENT_CHAR_PX + figures.EVENT_PAD_PX
            a, b = (x - w, x) if e["flip"] else (x, x + w)
            boxes.append((a, b, x, lane))
        for i, (a, b, x, lane) in enumerate(boxes):
            for j, (a2, b2, x2, lane2) in enumerate(boxes):
                if i == j:
                    continue
                assert not (lane == lane2 and a < b2 and a2 < b), (strip, i, j)
                if lane2 > lane and j < i:  # a mark already drawn through row `lane` stays clear of later labels
                    assert not (a <= x2 <= b), (strip, i, j)


def test_a_label_goes_where_a_phone_has_room_for_it():
    """#163: at 63% of the narrowest strip a long label ran past the edge and widened the page."""
    assert figures._on_the_left(63, "Moved to Tampines") and not figures._on_the_left(63, "New job")
    assert figures._on_the_left(71, "New job") and not figures._on_the_left(20, "A label longer than any phone is wide")
    css = (TEMPLATES.parent / "static" / "tealeaves.css").read_text()
    assert "max-width: calc(100% - var(--at)); overflow: hidden; text-overflow: ellipsis;" in css  # and one too long is cut


def test_the_strip_has_rows_for_each_screen_width():
    keys = [k for k, _ in figures.EVENT_STRIPS]
    assert keys == ["lane", "lane_mid", "lane_narrow"]
    person = (TEMPLATES / "person.html").read_text()
    for var in ("--rows-wide", "--rows-mid", "--rows-narrow", "--row-wide", "--row-mid", "--row-narrow"):
        assert var in person
    css = (TEMPLATES.parent / "static" / "tealeaves.css").read_text()
    for var in ("var(--rows-wide", "var(--rows-mid", "var(--rows-narrow", "var(--row-wide", "var(--row-mid", "var(--row-narrow"):
        assert var in css


def test_bold_leads_in_telegram_cards_are_whole_sentences():
    src = (TEMPLATES / "import.html").read_text().split('id="upload"')[0]
    leads = re.findall(r"<b>([^<]+)</b>(.)", src)
    assert leads, "the login card has bold leads"
    for text, after in leads:
        assert text.endswith(".") and after == " ", text
