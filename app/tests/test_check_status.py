"""How far each metric has been checked (#36): every metric has a status, worked out from stored results (Claude's
trait ratings and conversation labels against the local model), stored only when it changes, shown in one line per
section of a person's page, listed on the checks page and compared by the regression check. Demo data only."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tealeaves import check_status as cs
from test_run_pins import seeded  # noqa: F401 - the demo seed, as a fixture

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _run(conn, kind="person_labels", status="done") -> int:
    return conn.execute(
        """INSERT INTO analysis_runs (kind, status, code_version, config_hash, config, finished_at)
           VALUES (%s, %s, 'test', 'test', '{}', now()) RETURNING id""", (kind, status)).fetchone()[0]


# ---------------------------------------------------------------- the registry

def test_every_trait_outside_rates_is_a_metric_and_keys_are_unique():
    assert len(cs.BY_KEY) == len(cs.REGISTRY)
    assert all(k in cs.BY_KEY and cs.BY_KEY[k].compare == (f"traits:{k}",) for k in cs.TRAIT_KEYS)
    assert all(m.made in cs.MAKERS for m in cs.REGISTRY)
    assert all(k in cs.BY_KEY for keys in cs.PERSON_SECTIONS.values() for k in keys)
    assert cs.metric_for("follow_up_rate.sent").key == "follow_up_questions"
    assert cs.metric_for("politeness_points.received").key == "politeness_words"
    assert cs.metric_for("emotion_joy_count.sent").key == "emotions"
    assert cs.metric_for("no_such_metric") is None


def test_the_reference_lists_every_metric_as_the_registry_does():
    doc = (Path(__file__).resolve().parents[2] / "docs" / "reference" / "metrics-reference.md").read_text()
    assert cs.reference_table() in doc, "regenerate the table with tealeaves.check_status.reference_table()"


@needs_db
def test_every_metric_the_demo_rollups_make_has_a_status(seeded):  # noqa: F811
    from tealeaves import db
    with db.connect() as conn:
        names = [r[0] for r in conn.execute("SELECT DISTINCT metric FROM metric_rollups")]
        assert names and [n for n in names if cs.metric_for(n) is None] == []
        stored = {r[0] for r in conn.execute("SELECT DISTINCT metric FROM metric_status")}
        assert stored == set(cs.BY_KEY)  # Claude's finished trait batch in the seed refreshed them all


# ---------------------------------------------------------------- working them out

@needs_db
def test_with_nothing_compared_a_model_metric_is_not_checked(conn):
    got = cs.compute(conn)
    assert {k: v["status"] for k, v in got.items()} == \
        {m.key: "descriptive" if m.descriptive else "unchecked" for m in cs.REGISTRY}
    assert all(v["figure"] is None for v in got.values())
    run = _run(conn)
    assert cs.refresh(conn, run) == len(cs.REGISTRY)
    assert cs.refresh(conn, run) == 0  # nothing changed, nothing written
    assert cs.as_of(conn, run)["openness"] == "unchecked"


@needs_db
def test_reviewers_finished_trait_batch_sets_each_traits_status(seeded):  # noqa: F811
    from tealeaves import db
    with db.connect() as conn:
        s = cs.latest(conn)
        assert [s[k]["status"] for k in cs.BIG_FIVE] == ["agree"] * 4 + ["disagree"]
        assert s["closeness"]["status"] == "agree" and s["messages"]["status"] == "descriptive"
        assert s["directness"]["status"] == "unchecked"  # 3 people rated by both: too few for a figure
        (fig,) = s["directness"]["figure"]["checks"]
        assert (fig["n"], fig["rho"], fig["agree"], fig["unit"]) == (3, None, None, "people")
        (fig,) = s["emotional_stability"]["figure"]["checks"]
        assert fig["n"] == 7 and fig["rho"] < 0 and fig["models"] == ["example-reviewer-1"]
        assert s["emotions"]["status"] == "unchecked" and s["emotions"]["figure"] is None
        assert s["openness"]["batch_id"] == seeded["checks"]["traits"]
        assert cs.refresh(conn) == 0
        names = [r[0] for r in conn.execute("SELECT display_name FROM persons")]
        stored = json.dumps([r[0] for r in conn.execute("SELECT figure FROM metric_status")])
        assert names and not any(n in stored for n in names)  # numbers only


@needs_db
def test_reviewers_conversation_labels_check_the_counts_in_the_summaries(seeded):  # noqa: F811
    from tealeaves import agreement, checks, db
    with db.connect() as conn:
        bid = checks.create_session_batch(conn, n=6, seed=5)
        for n in range(6):
            iid = conn.execute(
                "SELECT id FROM check_items WHERE batch_id = %s AND answered_at IS NULL ORDER BY position LIMIT 1",
                (bid,)).fetchone()[0]
            checks.record_reviewer(conn, bid, iid, {
                "follow_up_questions_me": n, "follow_up_questions_them": 5 - n, "self_disclosure_me": n % 3,
                "self_disclosure_them": (n + 1) % 3, "disagreement": n % 2 == 0}, "example-reviewer-1", "check_labels.v2",
                None)
        assert checks.get_batch(conn, bid)["finished"]
        # the local model's summaries count the same as Claude did, conversation by conversation
        for sid, answer in agreement.session_labels(conn).items():
            payload = json.dumps({"counts": {k: answer.get(k, 0) for k, _ in checks.SESSION_FIELDS},
                                  "disagreement": bool(answer.get("disagreement"))})
            if not conn.execute("""UPDATE findings SET payload = payload || %s WHERE kind = 'summary'
                                     AND superseded_by IS NULL AND session_id = %s RETURNING id""",
                                (payload, sid)).fetchone():
                conn.execute("""INSERT INTO findings (kind, job_key, session_id, route, model, prompt_version, payload)
                                VALUES ('summary', %s, %s, 'local', 'local-reader', 'v1', %s)""",
                             (f"summary|test|{sid}", sid, payload))
        cs.refresh(conn)
        s = cs.latest(conn)
        assert [s[k]["status"] for k in ("follow_up_questions", "sharing_counts", "disagreement")] == ["agree"] * 3
        assert {c["unit"] for c in s["follow_up_questions"]["figure"]["checks"]} == {"conversations"}
        # then the summaries count the follow-up questions you asked the other way round
        for sid, answer in agreement.session_labels(conn).items():
            conn.execute("""UPDATE findings SET payload = jsonb_set(payload, '{counts,follow_up_questions_me}',
                                                                    to_jsonb(10 - %s::int))
                            WHERE kind = 'summary' AND superseded_by IS NULL AND session_id = %s""",
                         (int(answer.get("follow_up_questions_me", 0)), sid))
        assert cs.refresh(conn) == 1
        assert cs.latest(conn)["follow_up_questions"]["status"] == "disagree"


@needs_db
def test_a_summary_or_label_run_refreshes_and_other_runs_dont(conn):
    from tealeaves import worker
    topics = _run(conn, "topics", "running")
    worker.finish_run(conn, topics, "done")
    assert conn.execute("SELECT count(*) FROM metric_status").fetchone()[0] == 0
    labels = _run(conn, "person_labels", "running")
    worker.finish_run(conn, labels, "done")
    assert {r[0] for r in conn.execute("SELECT DISTINCT run_id FROM metric_status")} == {labels}
    failed = _run(conn, "session_summary", "running")
    worker.finish_run(conn, failed, "failed")
    assert conn.execute("SELECT count(*) FROM metric_status WHERE run_id = %s", (failed,)).fetchone()[0] == 0


@needs_db
def test_a_refresh_that_fails_is_logged_and_the_job_goes_on(conn, monkeypatch, caplog):
    def broken(_conn):
        raise RuntimeError("boom")
    monkeypatch.setattr(cs, "compute", broken)
    run = _run(conn)
    cs.refresh_quietly(conn, run)
    assert "could not refresh the check statuses" in caplog.text
    assert conn.execute("SELECT count(*) FROM analysis_runs").fetchone()[0] == 1  # the transaction still works


# ---------------------------------------------------------------- words

def _st(**statuses):
    out = {}
    for key, (status, n) in statuses.items():
        out[key] = {"status": status, "figure": {"rater": cs.REVIEWER, "checks": [
            {"n": n, "rho": 0.7, "agree": status == "agree", "models": ["example-reviewer-1"], "unit": "people"}]}}
    return out


def test_a_sections_line_stands_on_its_own():
    assert cs.line({}, ["messages", "rhythm"]) == {
        "status": "descriptive", "text": "Counted exactly from the messages, with no model involved."}
    assert cs.line({}, ["politeness_words"])["text"] == \
        "Counted with published word lists, with no model involved."
    assert cs.line({}, ["emotions"]) == {"status": "unchecked", "text": "Model, not checked: made by a classifier model, "
                                                                        "with no second model's answers to compare yet."}
    five = cs.line(_st(openness=("agree", 7), conscientiousness=("agree", 7), extraversion=("agree", 7),
                       agreeableness=("agree", 7), emotional_stability=("disagree", 7)), cs.BIG_FIVE)
    assert five == {"status": "disagree", "text": (
        "Models agreed on sampled examples for 4 of 5; disagreed on emotional stability. The local model against the "
        "reviewing model, via MCP "
        "(example-reviewer-1, as the client reported it), over 7 people. Agreeing shows the two are consistent, "
        "not that they are right.")}
    assert cs.line(_st(closeness=("agree", 1)), ["closeness"])["text"].startswith("Models agreed on sampled examples. ")
    assert "over 1 person." in cs.line(_st(closeness=("agree", 1)), ["closeness"])["text"]
    mixed = cs.line(_st(directness=("agree", 6)), ["directness", "warmth"])["text"]
    assert mixed.startswith("Models agreed on sampled examples for 1 of 2; not compared yet: warmth. ")
    assert cs.line({}, ["no_such_metric"]) is None


def test_the_sample_and_the_day_of_the_last_check_stand_beside_models_agreed():
    """#290: the status is over a sample, so how many it rests on and when are said with it."""
    from datetime import date
    st = _st(directness=("agree", 5), warmth=("agree", 7), openness=("unchecked", 2))
    st["openness"]["figure"]["checks"][0]["agree"] = None
    for key, day in (("directness", 17), ("warmth", 18)):
        st[key]["checked"] = date(2026, 12, day)
    assert cs.tag(st, ["directness", "warmth"]) == (
        "Models agreed on sampled examples", "agree", "over 5 to 7 people, last checked on 18 Dec 2026")
    assert cs.basis(st, ["directness", "openness"]) == "over 5 people, last checked on 17 Dec 2026"  # one has no verdict yet
    assert cs.tag(st, ["directness", "openness"]) == ("Model, not checked", "model", "")
    assert cs.tag({**st, **_st(warmth=("disagree", 7))}, ["directness", "warmth"])[0] == "Models disagreed on sampled examples"
    assert cs.tag({}, ["open_loops"]) == ("Model, not checked", "model", "") and cs.basis({}, ["open_loops"]) == ""
    assert "via MCP (example-reviewer-1, as the client reported it), over 5 to 7 people, last checked on 18 Dec 2026. " \
        in cs.line(st, ["directness", "warmth"])["text"]
    assert {r["key"]: r for r in cs.table(st)}["warmth"]["figure"] == \
        "rank agreement 0.70 over 7 people; last checked on 18 Dec 2026"


@needs_db
def test_the_last_check_is_the_day_the_reviewing_model_answered_not_the_day_the_status_changed(conn):
    from datetime import date
    from zoneinfo import ZoneInfo
    from psycopg.types.json import Jsonb
    batch = conn.execute("""INSERT INTO check_batches (kind, purpose, title, finished_at)
                            VALUES ('traits', 'labels', 't', '2026-12-24 20:00+00') RETURNING id""").fetchone()[0]
    # the batch finished days after its last answer, when a person left unanswered was taken out of it
    conn.execute("""INSERT INTO check_items (batch_id, position, answer, answered_at)
                    VALUES (%s, 1, '{}', '2026-12-17 09:00+00'), (%s, 2, '{}', '2026-12-18 20:00+00')""", (batch, batch))

    def store(metric, status, **check):
        conn.execute("INSERT INTO metric_status (metric, status, figure, at) VALUES (%s, %s, %s, '2026-12-10 12:00+00')",
                     (metric, status, Jsonb({"rater": cs.REVIEWER, "checks": [
                         {"n": 7, "rho": 0.7, "agree": status == "agree", "unit": "people", **check}]})))
    store("openness", "agree", batch=batch)
    store("warmth", "agree", batch=batch + 1)  # its batch is gone: the day the status was stored
    store("disagreement", "disagree", unit="conversations")
    conn.execute("INSERT INTO metric_status (metric, status) VALUES ('messages', 'descriptive')")
    got = cs.latest(conn, ZoneInfo("Asia/Tokyo"))
    assert got["openness"]["checked"] == date(2026, 12, 19)  # 05:00 the next day there
    assert got["warmth"]["checked"] == got["disagreement"]["checked"] == date(2026, 12, 10)
    assert got["messages"]["checked"] is None
    # a conversation label dates the conversation figures, though the figure (and its row) stayed the same
    from test_checks import _archive
    _archive(conn)
    sid = conn.execute("SELECT min(id) FROM sessions").fetchone()[0]
    labels = conn.execute("""INSERT INTO check_batches (kind, purpose, title) VALUES ('session_labels', 'labels', 's')
                             RETURNING id""").fetchone()[0]
    conn.execute("""INSERT INTO check_items (batch_id, position, session_id, answer, answered_at)
                    VALUES (%s, 1, %s, '{}', '2026-12-20 09:00+00')""", (labels, sid))
    day = lambda: cs.latest(conn, ZoneInfo("UTC"))["disagreement"]["checked"]  # noqa: E731
    assert day() == date(2026, 12, 10)  # the batch is still under way, so its answers aren't in the figure yet
    conn.execute("UPDATE check_batches SET finished_at = '2026-12-22 09:00+00' WHERE id = %s", (labels,))
    assert day() == date(2026, 12, 20)


def test_the_checks_page_table_gives_each_figure():
    rows = {r["key"]: r for r in cs.table(_st(openness=("agree", 7)))}
    assert rows["openness"]["status_name"] == "Models agreed on sampled examples" and rows["openness"]["figure"] == "rank agreement 0.70 over 7 people"
    assert rows["warmth"]["status_name"] == "Model, not checked" and rows["warmth"]["figure"] is None
    few = {"status": "unchecked", "figure": {"rater": cs.REVIEWER, "checks": [
        {"n": 0, "rho": None, "agree": None, "unit": "conversations"},
        {"n": 0, "rho": None, "agree": None, "unit": "conversations"}]}}
    assert {r["key"]: r for r in cs.table({"follow_up_questions": few})}["follow_up_questions"]["figure"] == \
        "0 conversations so far"
    low = _st(emotional_stability=("disagree", 7))
    low["emotional_stability"]["figure"]["checks"][0]["rho"] = -1.0
    assert {r["key"]: r for r in cs.table(low)}["emotional_stability"]["figure"] == "rank agreement −1.00 over 7 people"
    assert rows["messages"]["made"] == "Counted exactly from the messages"


# ---------------------------------------------------------------- pages and the regression check

@needs_db
def test_pages_show_the_status_of_what_they_show(seeded):  # noqa: F811
    from fastapi.testclient import TestClient
    from tealeaves import db
    from tealeaves.api.app import app
    with db.connect() as conn:
        mei = conn.execute("SELECT id FROM persons WHERE display_name = 'Mei Ling Tan'").fetchone()[0]
    c = TestClient(app)
    page = c.get(f"/people/{mei}").text
    assert '<p class="muted checked" data-status="disagree">Models agreed on sampled examples for 4 of 5; disagreed on emotional stability.' in page
    # the demo's politeness batch (#38): Claude follows the word list on your messages, less on theirs
    assert ('<p class="muted checked" data-status="disagree">Models disagreed on sampled examples for politeness in English messages. '
            'The word list against the reviewing model, via MCP') in page
    assert ('<p class="muted checked" data-status="unchecked">Model, not checked: made by a classifier model' in page)
    assert "haven't been checked" not in page
    checks_page = c.get(f"/checks/{seeded['checks']['traits']}").text
    assert 'data-key="status"' in checks_page and "How far each metric is checked" in checks_page
    assert ('<tr data-status="disagree"><td>Emotional stability</td><td>The local model</td><td class="status">'
            '<span class="tag model">Models disagreed on sampled examples</span></td>') in checks_page
    assert "values words, what the words are about." in checks_page  # the descriptive ones, first letter lowered
    # politeness is checked by Claude in the demo (#38), so it has a row of its own, not a place in that list
    assert ('<tr data-status="disagree"><td>Politeness in English messages</td><td>Counted with published word lists'
            '</td><td class="status"><span class="tag model">Models disagreed on sampled examples</span></td>') in checks_page


@needs_db
def test_the_regression_check_reports_statuses_that_changed(conn):
    from tealeaves import regression
    before, after = _run(conn), _run(conn)
    cs.refresh(conn, before)
    conn.execute("""INSERT INTO metric_status (metric, status, run_id) VALUES ('openness', 'agree', %s),
                                                                              ('warmth', 'disagree', %s)""",
                 (after, after))
    st = regression.compare_status(conn, [before], [after])
    assert st["metrics"] == len(cs.REGISTRY) and st["baseline"] == st["candidate"] == len(cs.REGISTRY)
    assert st["changed"] == [
        {"metric": "openness", "name": "Openness", "before": "Model, not checked", "after": "Models agreed on sampled examples"},
        {"metric": "warmth", "name": "Warmth", "before": "Model, not checked", "after": "Models disagreed on sampled examples"}]
    assert regression.compare_status(conn, [after], [after + 1])["changed"] == []
    report = regression.check(conn, str(before), str(after))
    text = regression.format_text(report)
    assert f"Check status: 2 of {len(cs.REGISTRY)} metrics changed:\n  Openness: Model, not checked to Models agreed on sampled examples" in text


# ---------------------------------------------------------------- stability across halves (#38)

def _halves(conn, rho, people=12):
    for metric, value in (("style_matching_turn_halves", rho), ("style_matching_turn_halves_people", people)):
        conn.execute("""INSERT INTO metric_rollups (scope, period, period_start, metric, value)
                        VALUES ('self', 'all', '1970-01-01', %s, %s)
                        ON CONFLICT (scope, coalesce(person_id, 0), coalesce(chat_id, 0), period, period_start, metric)
                        DO UPDATE SET value = EXCLUDED.value""", (metric, value))


@needs_db
def test_style_matching_is_stable_or_not_by_its_halves_and_descriptive_without_them(conn):
    assert cs.BY_KEY["style_matching"].compare == ("halves:style_matching_turn_halves",)
    assert cs.compute(conn)["style_matching"] == {"status": "descriptive", "figure": None}
    _halves(conn, 0.78)
    got = cs.compute(conn)["style_matching"]
    assert got["status"] == "stable" and got["figure"]["rater"] is None
    assert got["figure"]["checks"] == [{"field": "style_matching_turn_halves", "n": 12, "rho": 0.78, "agree": True,
                                        "halves": True, "models": [], "unit": "people"}]
    assert cs.refresh(conn, _run(conn, "rollups")) >= 1  # the migration lets the new status be stored
    row = next(r for r in cs.table(cs.latest(conn)) if r["key"] == "style_matching")
    assert (row["status_name"], row["figure"]) == ("Stable across halves", "rank agreement between halves 0.78 over 12 people")
    assert cs.line(cs.latest(conn), ["style_matching"]) == {
        "status": "stable", "text": "Counted, with no model involved. How it ranks people holds between the "
                                    "earlier and later halves of each history (rank agreement 0.78 over 12 people)."}
    _halves(conn, 0.31)
    assert cs.compute(conn)["style_matching"]["status"] == "unstable"
    cs.refresh(conn, _run(conn, "rollups"))
    assert "doesn't hold" in cs.line(cs.latest(conn), ["style_matching"])["text"]
    assert cs.STATUSES["unstable"] == "Not stable across halves"
    assert "rollups" in cs.REFRESH_KINDS  # a new rollups run moves the halves figure
