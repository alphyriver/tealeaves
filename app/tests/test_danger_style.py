"""One look for buttons that delete or cut something off, and a tag for how far each metric is checked (#228).

The first tests read the templates and the stylesheet: a destructive button wears the danger style, stands last in a
form of its own or after the form's safe button, and says what goes and what stays; and the colours stay readable in
light and dark. The others need DATABASE_URL and look at the pages. Demo data only."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tealeaves import check_status as cs
from tealeaves.api import overview
from test_run_pins import seeded  # noqa: F401 - the demo seed, as a fixture

API = Path(overview.__file__).parent
CSS = (API / "static" / "tealeaves.css").read_text()
TEMPLATES = {t.name: t.read_text() for t in sorted((API / "templates").glob("*.html"))}
FORMS = [(name, form) for name, html in TEMPLATES.items() for form in re.findall(r"<form\b.*?</form>", html, re.S)]
BUTTON = re.compile(r"<button\b([^>]*)>(.*?)</button>", re.S)
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


# ---------------------------------------------------------------- buttons that delete or cut off

def test_every_button_that_destroys_something_wears_the_danger_style():
    plain = [(name, text) for name, html in TEMPLATES.items() for attrs, text in BUTTON.findall(html)
             if re.match(r"\s*(Delete|Forget|Disconnect|Revoke|Merge)\b", text) and 'class="danger"' not in attrs]
    assert plain == []


def test_enter_in_a_form_never_presses_a_destructive_button_ahead_of_a_safe_one():
    """The first button of a form is the one Enter presses, so the destructive one comes last."""
    for name, form in FORMS:
        danger = ['class="danger"' in attrs for attrs, _ in BUTTON.findall(form) if 'type="button"' not in attrs]
        if any(danger) and len(danger) > 1:
            assert danger[-1] and sum(danger) == 1, (name, form[:80])


@pytest.mark.parametrize("name", ["ask.html", "ask_question.html", "events.html", "findings.html"])
def test_a_delete_asks_first_and_says_what_goes_and_what_stays(name):
    (form,) = [f for n, f in FORMS if n == name and 'class="danger"' in f]
    assert "data-confirm=" in form and "be undone" in form
    says = re.search(r'<p class="key">(Deleting [^<]+)</p>\s*<button class="danger">[^<]+</button>\s*</form>', form)
    assert says and "removes" in says[1] and " stay" in says[1]


@needs_db
def test_an_event_is_deleted_from_a_form_of_its_own(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    eid = conn.execute("""INSERT INTO annotations (at, kind, text) VALUES (now(), 'life_event', 'Started pottery')
                          RETURNING id""").fetchone()[0]
    conn.commit()
    c = TestClient(app)
    assert "/delete" not in c.get("/events").text  # only while an event is being edited
    page = c.get(f"/events?edit={eid}").text
    edit, delete = [f for f in re.findall(r"<form\b.*?</form>", page, re.S) if f"/events/{eid}" in f]
    assert ">Save</button>" in edit and "Delete" not in edit
    assert f'action="/events/{eid}/delete"' in delete and '<button class="danger">Delete this event</button>' in delete


# ---------------------------------------------------------------- tags on Checks

def test_every_status_has_a_tag_and_the_overview_uses_the_same_ones():
    assert set(cs.TAG_CLASS) == set(cs.STATUSES)
    assert cs.person_tag(["openness"]) == (cs.STATUSES["unchecked"], cs.TAG_CLASS["unchecked"])
    assert overview.COUNTED == cs.person_tag(["messages"]) == ("Counted", cs.TAG_CLASS["descriptive"])
    assert cs.TAG_CLASS["agree"] != cs.TAG_CLASS["disagree"] and cs.TAG_CLASS["stable"] != cs.TAG_CLASS["unstable"]


@needs_db
def test_the_metric_table_shows_each_status_as_a_tag_with_its_word(seeded):  # noqa: F811
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = TestClient(app).get("/checks").text
    table = page.split('<table class="checks metrics"')[1].split("</table>")[0]
    rows = re.findall(r'<tr data-status="(\w+)">(.*?)</tr>', table, re.S)
    assert {s for s, _ in rows} >= {"unchecked", "agree", "disagree", "stable"}
    for status, row in rows:
        said = cs.STATUSES[status]
        if status in ("agree", "disagree"):  # with how many it was tested on (#431)
            said = said.replace("Tested:", r"Tested on [^<:]+:").replace("ranking", "(ranking|answers)")
        assert re.search(f'<td class="status"><span class="tag {cs.TAG_CLASS[status]}">{said}</span></td>', row)


def test_on_a_phone_the_metric_table_stacks_with_the_status_beside_the_name_or_under_it_where_it_doesnt_fit():
    phone = re.search(r"@media \(max-width: 640px\) \{(.*?)\n\}", CSS, re.S)[1]
    assert "table.metrics tr { display: flex; flex-wrap: wrap; justify-content: space-between;" in phone
    assert "table.metrics td.status { order: 1; flex: 0 0 auto; }" in phone


# ---------------------------------------------------------------- colours

def _palettes() -> dict[str, dict[str, str]]:
    light, dark = [dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", block))
                   for block in re.findall(r":root \{(.*?)\}", CSS, re.S)[:2]]
    return {"light": light, "dark": {**light, **dark}}


def _contrast(a: str, b: str) -> float:
    def luminance(colour):
        parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b_ = [p / 12.92 if p <= 0.04045 else ((p + 0.055) / 1.055) ** 2.4 for p in parts]
        return 0.2126 * r + 0.7152 * g + 0.0722 * b_
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _uses(selector: str) -> dict[str, str]:
    """The palette colours a rule sets, by property."""
    rule = re.search(rf"^{re.escape(selector)} \{{(.*?)\}}", CSS, re.S | re.M)[1]
    return dict(re.findall(r"([\w-]+): (?:1px solid )?var\(--([\w-]+)\)", rule))


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_danger_buttons_and_tags_are_readable(scheme):
    """WCAG 2.2 AA: 4.5:1 for the words (1.4.3), 3:1 for the outline that marks the button (1.4.11)."""
    colours = _palettes()[scheme]
    rest, hover = _uses("button.danger"), _uses("button.danger:hover")
    assert rest["color"] == rest["border-color"] == hover["background"] == "ume"  # outlined, then filled
    assert _contrast(colours[rest["color"]], colours["paper"]) >= 4.5
    assert _contrast(colours[hover["color"]], colours[hover["background"]]) >= 4.5
    for tag in (".tag", ".tag.model", ".tag.agree"):
        assert _contrast(colours[_uses(tag)["color"]], colours["paper"]) >= 4.5, tag
