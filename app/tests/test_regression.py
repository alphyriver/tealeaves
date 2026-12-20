"""Regression check (#86) on a synthetic pair of runs: which runs a spec names, tolerances, the rollups, findings,
JSON validity, quotes, time and tokens compared, what breaks, the stored report, the command's exit codes and
the report page.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import json
import os
from datetime import timedelta

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _cfg(**over):
    from tealeaves import config as cfg
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, over))


# ---------------------------------------------------------------- input, no database

def test_limits_parse_and_the_longest_pattern_wins():
    from tealeaves import regression as rg
    limits = rg.parse_limits(["sentiment.*=0.05", "sentiment.mean=0.01", " messages.sent = 0 "], "--tolerance")
    assert limits == {"sentiment.*": 0.05, "sentiment.mean": 0.01, "messages.sent": 0.0}
    assert rg.limit_for("sentiment.mean", limits, 0) == 0.01
    assert rg.limit_for("sentiment.share_neg", limits, 0) == 0.05
    assert rg.limit_for("words.sent", limits, 0) == 0 and rg.limit_for("x", {}, None) is None
    assert rg.parse_limits(None, "x") == {}
    for bad in ("nothing", "=1", "m=", "m=abc", "m=-1", "m=nan"):
        with pytest.raises(rg.CheckError, match="NAME=NUMBER"):
            rg.parse_limits([bad], "--tolerance")


def test_ratings_and_quotes_are_counted_anywhere_in_a_payload():
    from tealeaves import regression as rg
    payload = {"big_five": {"openness": {"score": 4, "quote": "happy to help anytime"}, "agreeableness": {"score": 3}},
               "list": [{"score": 2, "quote": ""}, {"score": 5, "quote": "see you soon then"}, "x"],
               "score_like": {"score": {"nested": 1}}, "n": 3}
    assert rg._ratings(payload) == (4, 2)
    assert rg._quotes({}) == {"ratings": 0, "with_quote": 0, "share": None}


# ---------------------------------------------------------------- a synthetic pair of runs

def _run(conn, kind, c=None, done=True, seconds=10, pin=False):
    from tealeaves import runs
    rid = runs.start(conn, kind, c or _cfg())
    if done:
        runs.finish(conn, rid, "done", {})
        conn.execute("UPDATE analysis_runs SET finished_at = started_at + %s WHERE id = %s",
                     (timedelta(seconds=seconds), rid))
    if pin:
        conn.execute("UPDATE analysis_runs SET pinned = true WHERE id = %s", (rid,))
    return rid


def _rollups(conn, rid, rows):
    for metric, pid, value in rows:
        conn.execute("""INSERT INTO metric_rollups_history (run_id, person_id, scope, period, period_start, metric,
                                                            value, created_at)
                        VALUES (%s, %s, 'person', 'month', '2026-11-01', %s, %s, now())""", (rid, pid, metric, value))


def _finding(conn, rid, kind, payload, session=None, person=None):
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version, payload,
                                          run_id)
                    VALUES (%s, 'k', %s, %s, 'local', 'local-reader', 'v1', %s, %s)""",
                 (kind, person, session, json.dumps(payload), rid))


def _usage(conn, rid, valid, prompt=100, completion=10, seconds=2.0):
    conn.execute("""INSERT INTO llm_usage (route, model, job_type, prompt_tokens, completion_tokens, run_id, valid,
                                           seconds)
                    VALUES ('local', 'local-reader', 'session_summary', %s, %s, %s, %s, %s)""",
                 (prompt, completion, rid, valid, seconds))


@pytest.fixture()
def pair(conn):
    """Baseline: a pinned count and a summary run. Candidate: the same, a little different."""
    people = [conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (n,)).fetchone()[0]
              for n in ("Mei", "Darren")]
    chat = conn.execute("INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', '1', 'direct') "
                        "RETURNING id").fetchone()[0]
    sessions = [conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id,
                                                      message_count, gap_hours, content_hash)
                                VALUES (%s, now(), now(), %s, %s, 3, 3, %s) RETURNING id""",
                             (chat, i, i, str(i))).fetchone()[0]
                for i in range(4)]
    base_count, base_llm = _run(conn, "rollups", pin=True), _run(conn, "session_summary", seconds=40, pin=True)
    cand_count, cand_llm = _run(conn, "rollups", seconds=5), _run(conn, "session_summary", seconds=20)
    a, b = people
    _rollups(conn, base_count, [("messages.sent", a, 10), ("messages.sent", b, 4), ("sentiment.mean", a, 0.30),
                                ("words.sent", a, 100)])
    _rollups(conn, cand_count, [("messages.sent", a, 10), ("messages.sent", b, 4), ("sentiment.mean", a, 0.32),
                                ("words.sent", a, 100), ("politeness", a, 0.9)])
    for i, s in enumerate(sessions[:3]):
        _finding(conn, base_llm, "summary", {"summary": f"s{i}"}, session=s)
    _finding(conn, cand_llm, "summary", {"summary": "s0"}, session=sessions[0])
    _finding(conn, cand_llm, "summary", {"summary": "different"}, session=sessions[1])
    _finding(conn, cand_llm, "summary", {"summary": "new"}, session=sessions[3])
    _finding(conn, base_llm, "label", {"warmth": {"score": 4, "quote": "see you soon then"}, "x": {"score": 2}},
             person=a)
    _finding(conn, cand_llm, "label", {"warmth": {"score": 4}, "x": {"score": 2}}, person=a)
    for v in (True, True, True, False):
        _usage(conn, base_llm, v, prompt=200, seconds=4.0)
    for v in (True, True):
        _usage(conn, cand_llm, v, prompt=100, seconds=1.0)
    _usage(conn, cand_llm, None)  # an embedding: no JSON to check
    return {"base": f"{base_count}-{base_llm}", "cand": f"{cand_count},{cand_llm}", "people": people,
            "ids": (base_count, base_llm, cand_count, cand_llm)}


@needs_db
def test_parse_runs_reads_numbers_ranges_and_lists(conn):
    from tealeaves import regression as rg
    ids = [_run(conn, "topics") for _ in range(4)]
    assert rg.parse_runs(conn, str(ids[0])) == [ids[0]]
    assert rg.parse_runs(conn, f"{ids[2]}-{ids[0]}") == ids[:3]
    assert rg.parse_runs(conn, f"{ids[0]}, {ids[3]},999999") == [ids[0], ids[3]]
    for bad, msg in [("x", "not a run number"), ("1-", "not a run number"), ("999999", "no analysis run"),
                     ("1-200000", "too many runs")]:
        with pytest.raises(rg.CheckError, match=msg):
            rg.parse_runs(conn, bad)


@needs_db
def test_a_tolerance_broken_and_one_that_holds(conn, pair):
    from tealeaves import regression as rg
    conn.execute("UPDATE metric_rollups_history SET value = value + 1e-12 WHERE run_id = %s AND metric = 'words.sent'",
                 (pair["ids"][2],))  # float noise is no change
    rep = rg.check(conn, pair["base"], pair["cand"])
    assert not rep["passed"]
    assert rep["broken"] == ["sentiment.mean: 1 of 1 values moved more than 0 (largest 0.02)"]
    r = rep["rollups"]
    assert (r["compared"], r["rows"], r["new_metrics"], r["lost_metrics"]) == (True, 4, ["politeness"], [])
    mean = next(m for m in r["metrics"] if m["metric"] == "sentiment.mean")
    assert mean["changed"] == 1 and mean["max_change"] == pytest.approx(0.02) and r["metrics"][0] is mean
    assert all(not m["broken"] and not m["max_change"] for m in r["metrics"] if m is not mean)
    top = r["largest_changes"][0]
    assert (top["metric"], top["person_id"], top["baseline"], top["candidate"], top["broken"]) == \
        ("sentiment.mean", pair["people"][0], 0.30, 0.32, True)
    ok = rg.check(conn, pair["base"], pair["cand"], {"sentiment.*": 0.05})
    assert ok["passed"] and ok["broken"] == []
    assert ok["rollups"]["largest_changes"][0]["broken"] is False


@needs_db
def test_model_output_validity_quotes_time_and_tokens(conn, pair):
    from tealeaves import regression as rg
    f = rg.check(conn, pair["base"], pair["cand"])["findings"]
    summary = next(k for k in f["kinds"] if k["kind"] == "summary")
    assert {k: summary[k] for k in ("baseline", "candidate", "matched", "changed", "share_changed", "only_baseline",
                                    "only_candidate", "broken")} == \
        {"baseline": 3, "candidate": 3, "matched": 2, "changed": 1, "share_changed": 0.5, "only_baseline": 1,
         "only_candidate": 1, "broken": False}
    label = next(k for k in f["kinds"] if k["kind"] == "label")
    assert (label["matched"], label["changed"]) == (1, 1)
    assert f["json_valid"] == {"baseline": {"calls": 4, "valid": 3, "share": 0.75},
                               "candidate": {"calls": 2, "valid": 2, "share": 1.0}}
    assert f["quotes"]["baseline"] == {"ratings": 2, "with_quote": 1, "share": 0.5}
    assert f["quotes"]["candidate"]["share"] == 0.0
    t = rg.check(conn, pair["base"], pair["cand"])["time"]
    assert t["baseline"]["by_kind"]["session_summary"] == {"runs": 1, "seconds": 40.0, "seconds_per_run": 40.0}
    assert t["candidate"]["by_kind"]["rollups"]["seconds"] == 5.0
    assert t["baseline"]["per_call"] == {"calls": 4, "prompt_tokens": 200.0, "completion_tokens": 10.0, "seconds": 4.0}
    assert t["candidate"]["per_call"]["calls"] == 3
    capped = rg.check(conn, pair["base"], pair["cand"], {"sentiment.*": 1}, {"summary": 0.25, "label": 1})
    assert capped["broken"] == ["summary: 50.0% of subjects changed, limit 25.0%"]


@needs_db
def test_lost_missing_and_added_values_break(conn, pair):
    from tealeaves import regression as rg
    base_count, _, cand_count, _ = pair["ids"]
    a, b = pair["people"]
    conn.execute("DELETE FROM metric_rollups_history WHERE run_id = %s AND metric = 'words.sent'", (cand_count,))
    conn.execute("DELETE FROM metric_rollups_history WHERE run_id = %s AND person_id = %s", (cand_count, b))
    z = conn.execute("INSERT INTO persons (display_name) VALUES ('Z') RETURNING id").fetchone()[0]
    _rollups(conn, cand_count, [("messages.sent", z, 1)])
    conn.execute("UPDATE metric_rollups_history SET value = NULL WHERE run_id = %s AND metric = 'sentiment.mean'",
                 (cand_count,))
    rep = rg.check(conn, pair["base"], pair["cand"])
    assert rep["rollups"]["lost_metrics"] == ["words.sent"]
    assert "messages.sent: 1 missing, 1 added" in rep["broken"]
    assert "words.sent: the candidate has none" in rep["broken"]
    assert any(x.startswith("sentiment.mean: 1 of 1 values moved more than 0") and "largest" not in x
               for x in rep["broken"])
    text = rg.format_text(rep)
    assert "Failed:" in text and "appeared or went" in text and "Missing from the candidate: words.sent" in text


@needs_db
def test_rollups_not_compared_and_notes(conn):
    from tealeaves import regression as rg
    base, cand = _run(conn, "topics"), _run(conn, "topics", c=_cfg(analysis={"label_min_words": 1}), done=False)
    rep = rg.check(conn, str(base), str(cand))
    assert rep["passed"] and rep["rollups"] == {
        "compared": False, "note": "No finished count of messages (rollups run) on the baseline side."}
    assert rep["notes"] == ["The baseline isn't pinned, so a later run may already have replaced some of its output.",
                            f"Some runs didn't finish: {cand}.", "The two sides ran with different settings."]
    assert rep["labels"]["available"] is False and "#50" in rep["labels"]["note"]
    base_count, cand_count = _run(conn, "rollups"), _run(conn, "rollups")
    assert rg.check(conn, str(base_count), str(cand_count))["rollups"]["note"].startswith(f"Run {base_count} has no")
    assert rg.check(conn, str(base_count), str(cand))["rollups"]["note"].endswith("on the candidate side.")
    with pytest.raises(rg.CheckError, match="share runs"):
        rg.check(conn, f"{base}-{cand}", str(cand))
    text = rg.format_text(rep)
    assert "Passed: every tolerance held." in text and "Model output: neither side wrote any." in text


@needs_db
def test_hand_labels_are_noted_when_their_table_exists(conn):
    from tealeaves import regression as rg
    conn.execute("CREATE TABLE hand_labels (id int)")
    assert rg.label_agreement(conn, [1], [2])["note"].startswith("Hand labels exist")


@needs_db
def test_report_is_kept_with_the_candidate_run_and_shown(conn, pair, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    from fastapi.testclient import TestClient
    from tealeaves import regression as rg
    from tealeaves.api.app import app
    _, _, cand_count, cand_llm = pair["ids"]
    rep = rg.check(conn, pair["base"], pair["cand"])
    rid = rg.save(conn, rep)
    conn.commit()
    assert rg.reports_for(conn, cand_count)[0]["id"] == rid
    got = rg.reports_for(conn, cand_llm)[0]
    assert (got["passed"], got["broken"], got["candidate"]) == (False, 1, pair["cand"])
    assert conn.execute("SELECT candidate_run FROM regression_reports WHERE id = %s", (rid,)).fetchone()[0] == cand_llm
    assert rg.get_report(conn, rid)["broken"] == rep["broken"] and rg.get_report(conn, 999999) is None
    stored = json.dumps(rg.get_report(conn, rid), default=str)
    assert '"s0"' not in stored and "different" not in stored  # counts and scores only, never output text

    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    page = TestClient(app).get(f"/regression/{rid}").text
    assert "Failed." in page and "sentiment.mean" in page and 'class="broken"' in page and "Mei" in page
    assert "New in the candidate, so not compared: politeness." in page
    assert "Replies that were valid JSON: 75.0% of 4 calls before" in page
    assert TestClient(app).get("/regression/999999", follow_redirects=False).headers["location"] == \
        "/?error=No+such+regression+check."
    run_page = TestClient(app).get(f"/runs/{cand_llm}").text
    assert f'<a href="/regression/{rid}">Check {rid}</a> against runs {pair["base"]}' in run_page
    assert "1 tolerance broken" in run_page
    assert "Not checked yet" in TestClient(app).get(f"/runs/{pair['ids'][0]}").text
    status = TestClient(app).get("/").text
    assert f'<a href="/regression/{rid}" class="bad">Differs from runs {pair["base"]}</a>' in status


@needs_db
def test_command_exit_codes(conn, pair, capsys):
    from tealeaves.__main__ import main
    conn.commit()
    with pytest.raises(SystemExit) as e:
        main(["regression", "--baseline", pair["base"], "--candidate", pair["cand"]])
    assert e.value.code == 1
    out = capsys.readouterr().out
    assert "Failed: 1 tolerance broken." in out and "Kept as report" in out
    main(["regression", "--baseline", pair["base"], "--candidate", pair["cand"], "--tolerance", "sentiment.mean=0.1",
          "--json", "--no-save"])
    assert json.loads(capsys.readouterr().out)["passed"] is True
    with pytest.raises(SystemExit) as e:
        main(["regression", "--baseline", "999999", "--candidate", pair["cand"]])
    assert e.value.code == 2 and "no analysis run 999999" in capsys.readouterr().err
    assert conn.execute("SELECT count(*) FROM regression_reports").fetchone()[0] == 1
