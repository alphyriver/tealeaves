"""tealeaves holds only what the models make (#39, #150, #232): no page asks for your own rating, mood or label, the
routes that took them are gone, and so is the storage for answers given before. Synthetic data; needs DATABASE_URL
(see conftest.py), skipped without it."""
import json
import os
import re

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

# form fields the mood check-in, the closeness and trait forms and the labelling forms used
ASKING = re.compile(r'name="(closeness|tipi\d*|ios|valence|mood|pick|follow_up_questions_\w+|self_disclosure_\w+|'
                    r'disagreement|politeness_\w+)"')
POSTING = re.compile(r'action="[^"]*(/mood|/closeness|/traits|/own-ratings|/answer|/label)[^"]*"')


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _person(conn):
    pid = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Ana Lim', true) RETURNING id").fetchone()[0]
    payload = {"big_five": {"openness": {"score": 4, "confidence": 0.7}}, "closeness": {"score": 5, "confidence": 0.6}}
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('label', %s, %s, 'local', 'local-reader', 'v4', %s::jsonb)""",
                 (f"label|{pid}", pid, json.dumps(payload)))
    conn.commit()
    return pid


def test_no_page_has_a_form_asking_for_your_own_rating_mood_or_label(conn):
    pid = _person(conn)
    c = _client()
    for path in ("/", "/people", f"/people/{pid}", "/you", "/checks", "/privacy", "/settings", "/chats", "/add-chats", "/runs"):
        r = c.get(path)
        assert r.status_code == 200, path
        assert not ASKING.search(r.text), (path, ASKING.search(r.text).group(0))
        assert not POSTING.search(r.text), (path, POSTING.search(r.text).group(0))
    assert c.get("/mood").status_code == 404
    for path, data in (("/mood", {"valence": "50"}), (f"/people/{pid}/closeness", {"closeness": "4"}),
                       (f"/people/{pid}/traits", {"tipi1": "4"}), ("/privacy/own-ratings/delete", {})):
        assert c.post(path, data=data).status_code in (404, 405), path


def test_the_storage_for_your_own_answers_is_gone(conn):
    tables = {r[0] for r in conn.execute("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")}
    assert not {"mood_entries", "ratings"} & tables
    columns = {r[0] for r in conn.execute(
        """SELECT column_name FROM information_schema.columns
           WHERE table_name IN ('check_batches', 'check_items') AND table_schema = 'public'""")}
    assert not {"labeller", "labelled_by"} & columns
