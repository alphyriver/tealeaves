"""The number a model gives its own reading (#402): said in the details as the model's own, never as a percentage, which
reads as a measured chance of being right."""
from __future__ import annotations

import re
from pathlib import Path

from test_model_readings import _client, _person, needs_db

APP = Path(__file__).resolve().parents[1]
PLACES = [*(APP / "tealeaves").rglob("*.html"), *(APP / "tealeaves").rglob("*.py"),
          *(p for p in (APP.parent / "docs").rglob("*.md") if "history" not in p.parts)]
# "80% confident", "confidence 80%", and a template or f-string that works either out
AS_A_CHANCE = re.compile(r"%[^\w\n]{0,12}confiden|confiden(?:ce|t)\b[^\w\n]{1,4}(?:\d+ ?%|\{\{[^}\n]*\* ?100)"
                         r"|confiden\w*\)? ?\* ?100|confiden\w*:\.?\d*%", re.I)


def test_the_pattern_finds_each_way_of_saying_it():
    for said in ("80% confident", "confidence 80%", "{{ (cl.confidence * 100)|round|int }}% confident",
                 "overall confidence {{ (confidence * 100)|round|int }}%", 'f"{confidence:.0%}"'):
        assert AS_A_CHANCE.search(said), said
    assert not AS_A_CHANCE.search("The model's own confidence: 0.8, on a scale from 0 to 1.")


def test_no_page_answer_or_reference_gives_a_confidence_as_a_percentage():
    assert len(PLACES) > 100
    found = [f"{p.relative_to(APP.parent)}: {m.group(0)}" for p in PLACES for m in AS_A_CHANCE.finditer(p.read_text())]
    assert found == []


@needs_db
def test_the_line_says_what_it_rests_on_and_the_details_whose_number_it_is(conn):
    pid = _person(conn, closeness=4)
    conn.execute("""UPDATE findings SET confidence = 0.72, input_ref = '{"session_ids": [1, 2, 3]}',
                        payload = payload || '{"communication_style": {"warmth": {"score": 4}}, "words_in_window": 4200}'""")
    conn.commit()
    page = _client().get(f"/people/{pid}").text
    readings = page.split('id="readings"')[1].split("</section>")[0]
    assert "<b>4 of 7</b> by the local model, based on 1 conversation." in readings
    assert "Read from 4,200 words they wrote and the summaries of 3 conversations" in readings
    own = re.findall(r'<details class="folded howmade">(?:(?!</details>).)*data-own-confidence>([^<]+)</p></details>', readings, re.S)
    said = "The model's own confidence: {}, on a scale from 0 to 1. This isn't a measured chance of being right."
    assert own == [said.format("0.6"), said.format("0.72")] and readings.count("own confidence") == 2


def test_connected_clients_are_told_whose_number_it_is():
    from tealeaves.mcp_server import server
    assert "a confidence is the number the model gave itself, not a measured chance of being right" in server.INSTRUCTIONS.replace("\n", " ")
