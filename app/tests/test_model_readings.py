"""The models' readings first (#39): a person's page shows the local model's five traits and closeness, and
Claude's where it rated the person through the MCP work queue (#37), each naming its rater. No form asks for your
own rating (#232). Synthetic data; needs DATABASE_URL, skipped without it."""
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
            payload["closeness"] = {"score": closeness, "confidence": 0.6, "evidence": [7]}
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                        VALUES ('label', %s, %s, 'local', 'local-reader', 'v4', %s::jsonb)""",
                     (f"label|{pid}", pid, json.dumps(payload)))
    return pid


def _reviewer_rates(conn, pid, scores: dict):
    from tealeaves import checks
    bid = checks.create_traits_batch(conn)
    iid = conn.execute("SELECT id FROM check_items WHERE batch_id = %s AND %s = ANY(person_ids)", (bid, pid)).fetchone()[0]
    checks.record_reviewer(conn, bid, iid, {k: {"score": v, "confidence": 0.6} for k, v in scores.items()},
                         "provider/example-reviewer-1", "check_traits.v1", None)


@needs_db
def test_the_readings_name_each_rater_and_need_a_reading(conn):
    from tealeaves.api import figures
    nobody = _person(conn, "Ben Ong", five=None)
    assert figures.model_readings(conn, None, None) is None
    pid = _person(conn, closeness=6)
    labels, fid = conn.execute("SELECT payload, id FROM findings WHERE person_id = %s", (pid,)).fetchone()
    r = figures.model_readings(conn, labels, fid)
    assert [(t["name"], t["local"], t["reviewer"]) for t in r["five"]][:2] == [("Openness", 4.0, None),
                                                                            ("Conscientiousness", 3.0, None)]
    assert r["closeness"] == {"local": 6.0, "confidence": 0.6, "cites": 1, "reviewer": None} and r["reviewer"] is False
    _reviewer_rates(conn, pid, {**FIVE, "openness": 2, "closeness": 9})
    r = figures.model_readings(conn, labels, fid)
    assert r["five"][0]["reviewer"] == 2.0 and r["closeness"]["reviewer"] == 7.0  # kept on its 1 to 7 scale
    assert r["reviewer"] is True and r["reviewer_model"] == "example-reviewer-1"


@needs_db
def test_the_page_shows_the_models_reading_and_no_form_for_yours(conn):
    pid = _person(conn, closeness=5)
    conn.commit()
    c = _client()
    page = c.get(f"/people/{pid}").text
    assert 'id="readings"' in page and "How the models read them" in page
    assert "<b>5 of 7</b> by the local model, with 1 conversation as evidence." in page
    assert "<span>Openness</span><small>local model 4 of 5</small>" in page
    assert "How you see them" not in page and 'name="closeness"' not in page and 'name="tipi1"' not in page
    assert "Claude" not in page.split('id="readings"')[1].split("</section>")[0]  # The reviewing model hasn't rated Ana
    assert c.post(f"/people/{pid}/closeness", data={"closeness": "4"}).status_code in (404, 405)
    assert c.post(f"/people/{pid}/traits", data={"tipi1": "4"}).status_code in (404, 405)


@needs_db
def test_reviewers_ratings_show_beside_the_local_models(conn):
    pid = _person(conn, closeness=4)
    _reviewer_rates(conn, pid, {**FIVE, "openness": 2, "closeness": 6})
    conn.commit()
    page = _client().get(f"/people/{pid}").text
    assert '<span>Openness</span><span class="tag model">Models differ: 4 and 2</span>' in page
    assert '<span class="tag agree">Both models: ' in page
    assert '<i class="reviewer" style="left:25.0%"></i>' in page and "the diamond is the reviewing model" in page
    assert ('<span class="tag model">Models differ: 4 and 6</span> The local model gave 1 conversation as evidence.'
            in page)
    assert "(example-reviewer-1, as it reported itself)" in page
    assert 'data-status="two">The local model and the reviewing model' in page
    assert "See how the models were tested" not in page  # one person rated: no test over several people yet


def _reads_again(conn, pid, payload: dict):
    """A newer reading by the local model takes the place of the one before."""
    old = conn.execute("SELECT id FROM findings WHERE person_id = %s AND superseded_by IS NULL", (pid,)).fetchone()[0]
    new = conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                          VALUES ('label', %s, %s, 'local', 'local-reader', 'v4', %s::jsonb) RETURNING id""",
                       (f"label|{pid}|again", pid, json.dumps(payload))).fetchone()[0]
    conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (new, old))


@needs_db
def test_a_rating_of_an_older_reading_isnt_set_beside_a_newer_one(conn):
    pid = _person(conn, closeness=4)
    _reviewer_rates(conn, pid, {**FIVE, "closeness": 4, "warmth": 4})
    _reads_again(conn, pid, {"big_five": {"openness": {"score": 1}}, "closeness": {"score": 1},
                             "communication_style": {"warmth": {"score": 1}}})
    conn.commit()
    readings = _client().get(f"/people/{pid}").text.split('id="readings"')[1].split("</section>")[0]
    assert "Both models" not in readings and "Models differ" not in readings and "Read by two models" not in readings
    assert "<small>local model 1 of 5</small>" in readings and "<b>1 of 7</b> by the local model" in readings
    assert "reviewing model" not in readings


@needs_db
def test_how_they_come_across_compares_the_score_to_one_decimal(conn):
    pid = _person(conn, five=None, closeness=4)
    conn.execute("""UPDATE findings SET payload = payload || '{"communication_style": {"warmth": {"score": 3.5}}}'
                    WHERE person_id = %s""", (pid,))
    _reviewer_rates(conn, pid, {"warmth": 4})
    conn.commit()
    page = _client().get(f"/people/{pid}").text
    assert '<span>Warm</span><span class="tag model">Models differ: 3.5 and 4</span>' in page
    assert "Both models" not in page


@needs_db
def test_what_only_the_reviewing_model_scored_is_said_to_be_its_own(conn):
    pid = _person(conn, five={}, closeness=None)
    _reviewer_rates(conn, pid, {"openness": 2, "closeness": 3})
    conn.commit()
    readings = _client().get(f"/people/{pid}").text.split('id="readings"')[1].split("</section>")[0]
    said = "Model, not checked: made by the reviewing model, with no score from the local model to compare."
    assert readings.count(said) == 2  # closeness and the five traits
    assert "made by the local model" not in readings


@needs_db
def test_a_person_the_local_model_hasnt_read_says_so(conn):
    pid = _person(conn, five={"openness": 3})
    conn.commit()
    page = _client().get(f"/people/{pid}").text
    assert "The local model hasn't read how close you and Ana Lim are yet." in page
    assert "<span>Openness</span>" in page and "<span>Extraversion</span>" not in page
