"""A page that says which model wrote or read something goes by the route stored with it (#545): your own model also
when it read stand-ins, the outside model when the job was routed there. Synthetic data."""
from __future__ import annotations

import json
import os

import pytest

pytest.importorskip("psycopg")

from test_ask import _answered, chat  # noqa: E402, F401
from test_cov_llm_jobs import _seed, _summarise  # noqa: E402
from test_model_readings import _client, _person  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _page(path):
    return " ".join(_client().get(path).text.split())


@pytest.mark.parametrize(("route", "model", "said"), [
    ("local", "local-reader", "written by your own model."),
    ("local", "local-reader+stand-ins", "written by your own model."),
    ("outside", "outside-reader", "written by an outside model."),
])
def test_a_conversation_names_the_model_that_wrote_its_summary(conn, route, model, said):
    chat_id = _seed(conn, sessions=1)[0]
    _summarise(conn, chat_id)
    conn.execute("UPDATE findings SET route = %s, model = %s WHERE kind = 'summary'", (route, model))
    sid = conn.execute("SELECT session_id FROM findings WHERE kind = 'summary'").fetchone()[0]
    conn.commit()
    assert said in _page(f"/conversations/{sid}")


def test_a_persons_page_names_the_outside_model_where_it_read_them(conn):
    pid = _person(conn, closeness=4)
    conn.execute("""UPDATE findings SET route = 'outside', model = 'outside-reader', payload = payload || %s::jsonb""",
                 (json.dumps({"values": [{"value": "family"}], "interests": ["food"],
                              "communication_style": {"warmth": {"score": 4}}}),))
    conn.commit()
    page = _page(f"/people/{pid}")
    assert "The outside model reads every person you track" in page
    assert "<b>4 of 7</b> by the outside model" in page and "<small>outside model 4 of 5</small>" in page
    assert "The ring is the outside model" in page and "as the outside model read it: family" in page
    assert "made by the outside model, with no second model" in page
    assert "the local model" not in page.lower()


def test_before_the_first_reading_a_person_and_your_page_name_the_model_that_will_read(conn, monkeypatch):
    from tealeaves import config as cfg, db
    db.ensure_me(conn, cfg.Config.load(conn))
    pid = _person(conn, five=None)
    conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
                    VALUES ('person', %s, 'all', '2026-01-01', 'tie_strength', 1)""", (pid,))
    conn.commit()
    monkeypatch.setattr(cfg, "route", lambda c, job: "outside")
    assert "The outside model hasn't written your profile yet." in _page("/you").replace("&#39;", "'")
    assert "The outside model hasn't described Ana Lim yet." in _page(f"/people/{pid}").replace("&#39;", "'")


@pytest.mark.parametrize(("then", "now", "said"), [
    ("outside", "local", "the outside model"), ("claude", "local", "the outside model"), ("local", "outside", "the local model"),
    (None, "outside", "the outside model"),  # a run that says nothing of its route: the one the job takes now
])
def test_a_search_that_found_no_follow_ups_names_the_model_that_searched(conn, monkeypatch, then, now, said):
    """#560: nothing is stored that could say, so it goes by the settings recorded with the run."""
    from tealeaves import config as cfg
    pid = _person(conn, closeness=4)
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    conn.execute("""INSERT INTO analysis_runs (kind, status, code_version, config_hash, config, result, finished_at)
                    VALUES ('open_loops', 'done', 'test', 'test', %s::jsonb, %s::jsonb, now())""",
                 (json.dumps({"analysis": {"routes": {"open_loops": then} if then else {}}}),
                  json.dumps({"person_id": pid, "read": {"conversations": 8, "in_part": 1}})))
    conn.commit()
    real = cfg.route
    # the settings of now, and not those of the run, are the ones with a timezone
    monkeypatch.setattr(cfg, "route", lambda c, job: now if c.get("timezone") else real(c, job))
    section = _page(f"/people/{pid}").split('id="follow-ups"')[1].split("</section>")[0]
    assert "No follow-ups were found." in section and f"made by {said}, with no second model" in section


def test_your_page_names_the_model_that_read_your_profile(conn):
    from tealeaves import config as cfg, db
    me = db.ensure_me(conn, cfg.Config.load(conn)) or db.me_person_id(conn)
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('self_profile', 'self_profile|self|180d', %s, 'outside', 'outside-reader', 'v3', %s::jsonb)""",
                 (me, json.dumps({"values": [{"value": "family"}]})))
    conn.commit()
    page = _page("/you")
    assert "as the outside model read it from your own messages" in page
    assert "as the outside model read it: family" in page and "the local model" not in page


def test_an_answer_does_not_say_your_model_wrote_the_summaries_it_read(conn, chat):  # noqa: F811
    qid = _answered(conn)
    conn.execute("UPDATE findings SET route = 'outside', model = 'outside-reader' WHERE kind = 'summary'")
    conn.commit()
    page = _page(f"/ask/{qid}")
    assert "The answer comes from summaries, not from the messages themselves" in page and "your model wrote" not in page
