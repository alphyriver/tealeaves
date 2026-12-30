"""Findings (#9): a question and its expectation saved before looking, the run it is about, a finding added
later, the page and its links from the runs pages.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TZ = ZoneInfo("Asia/Singapore")
ODD_NUMBERS = ("\u00b2", "9" * 19, "x")  # digits only to isdigit(), more than an id holds, and no number


def _run(conn, kind="rollups", pinned=False, status="done"):
    from tealeaves import config as cfg, runs
    rid = runs.start(conn, kind, cfg.Config(cfg.DEFAULTS))
    runs.finish(conn, rid, status, {"n": 1})
    if pinned:
        runs.set_pin(conn, rid, True, "baseline")
    return rid


@needs_db
def test_an_entry_keeps_its_question_and_expectation_and_takes_a_finding_later(conn):
    from tealeaves import analysis_log as log
    run = _run(conn)
    eid = log.add(conn, "  Does the new   model agree\nmore? ", "  A small gain.\r\nAbout 0.1.  ", run)
    [e] = log.entries(conn, TZ)
    assert (e["question"], e["expectation"], e["run_id"], e["finding"], e["found"]) == \
        ("Does the new model agree more?", "A small gain.\nAbout 0.1.", run, None, None)
    assert e["created"].tzinfo is not None
    assert log.counts(conn) == {"entries": 1, "open": 1}

    assert log.record_finding(conn, eid, "It did, by 0.12.", None)
    [e] = log.entries(conn, TZ)
    assert e["finding"] == "It did, by 0.12." and e["found"] is not None and e["run_id"] == run
    assert log.counts(conn) == {"entries": 1, "open": 0}
    assert log.record_finding(conn, eid, "   ")  # a blank finding clears it
    assert log.entries(conn, TZ)[0]["finding"] is None and log.entries(conn, TZ)[0]["found"] is None
    assert not log.record_finding(conn, 999999, "x")


@needs_db
def test_a_finding_names_its_run_only_when_the_entry_has_none(conn):
    from tealeaves import analysis_log as log
    first, second = _run(conn), _run(conn)
    loose = log.add(conn, "Q", "E")
    tied = log.add(conn, "Q2", "E2", first)
    log.record_finding(conn, loose, "F", second)
    log.record_finding(conn, tied, "F", second)
    assert {e["id"]: e["run_id"] for e in log.entries(conn, TZ)} == {loose: second, tied: first}
    assert [e["id"] for e in log.entries(conn, TZ, first)] == [tied]
    assert [e["id"] for e in log.entries(conn, TZ)] == [tied, loose]  # newest first


@needs_db
def test_entries_need_a_question_an_expectation_and_a_real_run(conn):
    from tealeaves import analysis_log as log
    with pytest.raises(log.LogError, match="the expectation comes before the finding"):
        log.add(conn, "Q", "  ")
    with pytest.raises(log.LogError, match="the expectation comes before the finding"):
        log.add(conn, "", "E")
    with pytest.raises(log.LogError, match="There is no run 999999"):
        log.add(conn, "Q", "E", 999999)
    with pytest.raises(log.LogError, match="Keep the question to 300"):
        log.add(conn, "q" * 301, "E")
    with pytest.raises(log.LogError, match="expectation to 2,000"):
        log.add(conn, "Q", "e" * 2001)
    eid = log.add(conn, "Q", "E")
    with pytest.raises(log.LogError, match="finding to 4,000"):
        log.record_finding(conn, eid, "f" * 4001)
    with pytest.raises(log.LogError, match="There is no run 999999"):
        log.record_finding(conn, eid, "f", 999999)
    assert log.delete(conn, eid) and not log.delete(conn, eid)
    assert log.counts(conn) == {"entries": 0, "open": 0}


@needs_db
def test_run_choices_list_finished_runs_pinned_first(conn):
    from tealeaves import analysis_log as log
    old_pinned = _run(conn, pinned=True)
    _run(conn, status="running")
    newest = _run(conn, "person_labels")
    choices = log.run_choices(conn, TZ)
    assert [c["id"] for c in choices] == [old_pinned, newest]
    assert choices[0]["label"].startswith(f"Run {old_pinned}: Counting messages, ")
    assert choices[0]["label"].endswith(" (pinned: baseline)")
    assert choices[1]["label"].startswith(f"Run {newest}: Describing how someone writes, ")


@needs_db
def test_the_dashboards_role_cant_read_the_log(conn):
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'analysis_log', 'SELECT')").fetchone()[0] is False


@needs_db
def test_findings_page_saves_entries_and_findings(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    run = _run(conn, pinned=True)
    conn.commit()
    c = TestClient(app)
    page = c.get(f"/findings?run={run}").text
    assert "No entries yet." in page and f'<option value="{run}" selected>' in page
    assert '<a class="entry" href="/findings" aria-current="page">' in page

    r = c.post("/findings", data={"question": "Q?", "expectation": ""}, follow_redirects=False)
    assert r.headers["location"].startswith("/findings?error=Write+the+question")
    r = c.post("/findings", data={"question": "Q?", "expectation": "E.", "run": str(run)}, follow_redirects=False)
    eid = conn.execute("SELECT max(id) FROM analysis_log").fetchone()[0]
    assert r.headers["location"] == f"/findings?msg=Saved.+Write+what+you+found+once+you+have+looked.&entry={eid}#entry-{eid}"
    page = c.get("/findings").text
    assert f'id="entry-{eid}"' in page and "data-open" in page and "Write what you found" in page
    assert f'about <a href="/runs/{run}">run {run}</a>' in page and "1 entry, 1 without a finding yet." in page

    r = c.post(f"/findings/{eid}/finding", data={"finding": "F."}, follow_redirects=False)
    assert r.headers["location"] == f"/findings?msg=Finding+saved.&entry={eid}#entry-{eid}"
    page = c.get("/findings").text
    assert "data-open" not in page and "Change the finding" in page and "<p class=\"prose\">F.</p>" in page
    assert c.post("/findings/999999/finding", data={"finding": "F"}, follow_redirects=False).headers["location"] == \
        "/findings?error=No+such+entry."
    r = c.post(f"/findings/{eid}/finding", data={"finding": "f" * 4001}, follow_redirects=False)
    assert r.headers["location"].startswith("/findings?error=Keep+the+finding")

    for odd in ODD_NUMBERS:  # read as no run
        assert c.get("/findings", params={"run": odd}).status_code == 200
        r = c.post(f"/findings/{eid}/finding", data={"finding": "F.", "run": odd}, follow_redirects=False)
        assert r.headers["location"] == f"/findings?msg=Finding+saved.&entry={eid}#entry-{eid}"

    run_page = c.get(f"/runs/{run}").text
    assert f'<a href="/findings?entry={eid}#entry-{eid}">Q?</a>' in run_page and f'href="/findings?run={run}#new"' in run_page
    assert 'href="/findings"' in c.get("/runs").text and 'href="/findings"' in c.get("/").text

    assert c.post(f"/findings/{eid}/delete", follow_redirects=False).headers["location"] == "/findings?msg=Entry+deleted."
    assert c.post(f"/findings/{eid}/delete", follow_redirects=False).headers["location"] == "/findings?error=No+such+entry."
    assert "No entries yet." in c.get("/findings").text
