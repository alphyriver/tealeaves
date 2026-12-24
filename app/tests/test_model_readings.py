"""The models' readings first (#39): a person's page shows the local model's five traits and closeness, and
Claude's where it rated the person through the MCP work queue (#37), each naming its rater. No form asks for your
own rating, and ratings saved before stay unshown. Synthetic data; needs DATABASE_URL, skipped without it."""
from __future__ import annotations

import json
import os

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

FIVE = {"openness": 4, "conscientiousness": 3, "extraversion": 2, "agreeableness": 5, "emotional_stability": 3}


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _person(conn, name="Ana Lim", five=FIVE, closeness=None):
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES (%s, true) RETURNING id",
                       (name,)).fetchone()[0]
    if five is not None or closeness is not None:
        payload = {"big_five": {k: {"score": v, "confidence": 0.7} for k, v in (five or {}).items()}}
        if closeness is not None:
            payload["closeness"] = {"score": closeness, "confidence": 0.6}
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                        VALUES ('label', %s, %s, 'local', 'local-reader', 'v4', %s::jsonb)""",
                     (f"label|{pid}", pid, json.dumps(payload)))
    return pid


def _reviewer_rates(conn, pid, scores: dict):
    from tealeaves import checks
    bid = checks.create_traits_batch(conn, labeller="reviewer")
    iid = conn.execute("SELECT id FROM check_items WHERE batch_id = %s AND %s = ANY(person_ids)", (bid, pid)).fetchone()[0]
    checks.record_reviewer(conn, bid, iid, {k: {"score": v, "confidence": 0.6} for k, v in scores.items()},
                         "provider/example-reviewer-1", "check_traits.v1", None)


@needs_db
def test_the_readings_name_each_rater_and_need_a_reading(conn):
    from tealeaves.api import figures
    nobody = _person(conn, "Ben Ong", five=None)
    assert figures.model_readings(conn, nobody, None) is None
    pid = _person(conn, closeness=6)
    labels = conn.execute("SELECT payload FROM findings WHERE person_id = %s", (pid,)).fetchone()[0]
    r = figures.model_readings(conn, pid, labels)
    assert [(t["name"], t["local"], t["reviewer"]) for t in r["five"]][:2] == [("Openness", 4.0, None),
                                                                            ("Conscientiousness", 3.0, None)]
    assert r["closeness"] == {"local": 6.0, "confidence": 0.6, "reviewer": None} and r["reviewer"] is False
    _reviewer_rates(conn, pid, {**FIVE, "openness": 2, "closeness": 9})
    r = figures.model_readings(conn, pid, labels)
    assert r["five"][0]["reviewer"] == 2.0 and r["closeness"]["reviewer"] == 7.0  # kept on its 1 to 7 scale
    assert r["reviewer"] is True and r["reviewer_model"] == "example-reviewer-1"


@needs_db
def test_the_page_shows_the_models_reading_with_or_without_your_saved_ratings(conn):
    pid = _person(conn, closeness=5)
    conn.commit()
    c = _client()
    page = c.get(f"/people/{pid}").text
    assert 'id="readings"' in page and "How the models read them" in page
    assert "<b>5 of 7</b> by the local model, 60% confident." in page
    assert "<span>Openness</span><small>local model 4 of 5</small>" in page
    assert "How you see them" not in page and 'name="closeness"' not in page and 'name="tipi1"' not in page
    assert "Claude" not in page.split('id="readings"')[1].split("</section>")[0]  # The reviewing model hasn't rated Ana
    # ratings you gave before #39 stay unshown and change nothing on the page
    conn.execute("INSERT INTO ratings (person_id, instrument, items) VALUES (%s, 'ios', '{2}'), (%s, 'tipi', %s)",
                 (pid, pid, [7] * 10))
    conn.commit()
    again = c.get(f"/people/{pid}").text
    section = lambda html: html.split('id="readings"')[1].split("</section>")[0]  # noqa: E731
    assert section(again) == section(page)
    assert c.post(f"/people/{pid}/closeness", data={"closeness": "4"}).status_code in (404, 405)
    assert c.post(f"/people/{pid}/traits", data={"tipi1": "4"}).status_code in (404, 405)


@needs_db
def test_reviewers_ratings_show_beside_the_local_models(conn):
    pid = _person(conn, closeness=4)
    _reviewer_rates(conn, pid, {**FIVE, "openness": 2, "closeness": 6})
    conn.commit()
    page = _client().get(f"/people/{pid}").text
    assert "<span>Openness</span><small>local model 4, reviewing model 2 of 5</small>" in page
    assert '<i class="reviewer" style="left:25.0%"></i>' in page and "the diamond is the reviewing model" in page
    assert "<b>4 of 7</b> by the local model, 60% confident. The reviewing model: 6 of 7." in page
    assert "(example-reviewer-1, as it reported itself)" in page
    assert 'data-status="unchecked">AI, not checked' in page  # one person rated: nothing compared yet


@needs_db
def test_a_person_the_local_model_hasnt_read_says_so(conn):
    pid = _person(conn, five={"openness": 3})
    conn.commit()
    page = _client().get(f"/people/{pid}").text
    assert "The local model hasn't read how close you and Ana Lim are yet." in page
    assert "<span>Openness</span>" in page and "<span>Extraversion</span>" not in page
