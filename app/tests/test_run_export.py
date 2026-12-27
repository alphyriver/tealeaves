"""Run export (#9): a pinned run's rollups and findings written to Parquet files with a manifest, read back with
the same numbers, and no text a model wrote in its own words.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import hashlib
import json
import os
import re
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("psycopg")
pq = pytest.importorskip("pyarrow.parquet")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TZ = ZoneInfo("Asia/Singapore")
TEXT = "they talked about the weekend plans at length"  # stands for text a model wrote

LABEL = {  # a person_labels payload, as the prompt asks for it
    "big_five": {"openness": {"score": 4, "confidence": 0.6, "evidence": ["S3"], "quote": TEXT}},
    "communication_style": {"warmth": {"score": 5, "confidence": 0.7, "evidence": ["S1", "S2"], "quote": TEXT}},
    "closeness": {"score": 6, "confidence": 0.5, "evidence": ["S4"], "quote": TEXT},
    "values": [{"value": "benevolence", "confidence": 0.4, "evidence": ["S2"]}, {"value": TEXT, "confidence": 0.1}],
    "humour_styles": {"affiliative": 0.5, "teasing": 0.25, "evidence": ["S5"]},
    "conflict_handling": {"style": "compromising", "confidence": 0.3, "evidence": ["S9"]},
    "interests": ["hiking", "board games"],
    "Mei Ling": {"score": 3},  # a key no prompt asks for, such as a name a model made one of
}
SUMMARY = {"summary": TEXT, "topics": ["weekend plans"], "mood": "mixed", "disagreement": True,
           "counts": {"self_disclosure_me": 2, "follow_up_questions_them": 1}}


# ---------------------------------------------------------------- payload values, no database

def test_payload_values_keep_numbers_flags_and_fixed_labels_only():
    from tealeaves import run_export
    keys = run_export.known_keys()
    kept, dropped = run_export.payload_values(LABEL, keys)
    values = {path: (n, f, lab) for path, n, f, lab in kept}
    assert values["big_five.openness.score"] == (4.0, None, None)
    assert values["communication_style.warmth.confidence"] == (0.7, None, None)
    assert values["closeness.score"] == (6.0, None, None)
    assert values["values.0.value"] == (None, None, "benevolence") and "values.1.value" not in values
    assert values["values.1.confidence"] == (0.1, None, None)
    assert values["humour_styles.teasing"] == (0.25, None, None)
    assert values["conflict_handling.style"] == (None, None, "compromising")
    # quotes, evidence references, interests, a label not on the list and the name key's score stay out
    assert not any(p.endswith(("quote", "evidence")) or ".evidence." in p or p.startswith(("interests", "Mei"))
                   for p in values)
    assert dropped == 3 + 7 + 1 + 2 + 1  # quotes, evidence refs, the label not on the list, interests, the name key
    kept, dropped = run_export.payload_values(SUMMARY, keys)
    assert sorted(kept) == [("counts.follow_up_questions_them", 1.0, None, None),
                            ("counts.self_disclosure_me", 2.0, None, None),
                            ("disagreement", None, True, None), ("mood", None, None, "mixed")]
    assert dropped == 2  # the summary and the topic name
    assert run_export.payload_values(None, keys) == ([], 0)
    assert run_export.payload_values({"owner": "me", "messages": [8123, 8124]}, keys)[0] == \
        run_export.payload_values({"owner": "me"}, keys)[0]  # the messages behind a follow-up are evidence (#289)
    assert run_export.payload_values({"pick": "second", "conflict_handling": "unclear", "mood": "elated"}, keys) == \
        ([("pick", None, None, "second"), ("conflict_handling", None, None, "unclear")], 1)


def test_known_keys_cover_every_job_schema():
    from tealeaves import check_jobs, checks, run_export
    from tealeaves.analysis import llm_jobs
    keys = run_export.known_keys()
    for schema in (*llm_jobs.SCHEMAS.values(), *check_jobs.SCHEMAS.values()):
        assert set(schema.get("properties", {})) <= keys
    assert {k for k, _n, _t in checks.TRAIT_FIELDS} <= keys and "politeness_me" in keys


def test_folder_names_use_the_day_the_run_started():
    from datetime import datetime, timezone
    from tealeaves import run_export
    assert run_export.folder_name(41, datetime(2026, 12, 23, 20, tzinfo=timezone.utc), TZ) == "2026-12-24-run-41"
    assert re.fullmatch(r"\d{4}-\d\d-\d\d-run-7", run_export.folder_name(7, None, TZ))


# ---------------------------------------------------------------- the export, with a database

def _run(conn, kind, pinned=True, status="done"):
    from tealeaves import config as cfg, runs
    rid = runs.start(conn, kind, cfg.Config(cfg.DEFAULTS))
    runs.finish(conn, rid, status, {"n": 1})
    if pinned:
        runs.set_pin(conn, rid, True, "before the model switch")
    return rid


def _rollup(conn, table, pid, metric, value, run, replaced_by=None, start="2026-12-01"):
    extra = ", created_at, replaced_by" if table == "metric_rollups_history" else ""
    more = ", now(), %(rb)s" if table == "metric_rollups_history" else ""
    conn.execute(f"""INSERT INTO {table} (scope, person_id, period, period_start, metric, value, run_id{extra})
                     VALUES ('person', %(p)s, 'month', %(s)s, %(m)s, %(v)s, %(r)s{more})""",
                 {"p": pid, "s": start, "m": metric, "v": value, "r": run, "rb": replaced_by})


def _seed(conn):
    from psycopg.types.json import Jsonb
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Mei') RETURNING id").fetchone()[0]
    count = _run(conn, "rollups")
    later = _run(conn, "rollups", pinned=False)
    _rollup(conn, "metric_rollups", pid, "messages.sent", 12, count)            # still current
    _rollup(conn, "metric_rollups", pid, "mood.mean", 0.4, later)               # the later run's figure
    _rollup(conn, "metric_rollups_history", pid, "mood.mean", 0.25, count, later)  # what the pinned run had
    _rollup(conn, "metric_rollups", pid, "words.sent", None, count, start="2026-11-01")
    labels = _run(conn, "person_labels")
    for kind, payload, superseded in (("label", LABEL, False), ("summary", SUMMARY, True)):
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload,
                                              confidence, run_id, superseded_by)
                        VALUES (%s, 'k', %s, 'local', 'local-reader', 'v4', %s, 0.5, %s, NULL)""",
                     (kind, pid, Jsonb(payload), labels))
        if superseded:
            conn.execute("UPDATE findings SET superseded_by = (SELECT min(id) FROM findings) "
                         "WHERE id = (SELECT max(id) FROM findings)")
    conn.commit()
    return pid, count, later, labels


@needs_db
def test_a_pinned_run_exports_and_reads_back_with_the_same_numbers(conn, tmp_path):
    from tealeaves import regression, run_export
    pid, count, _later, labels = _seed(conn)
    out = run_export.export_run(conn, count, tmp_path, TZ)
    folder = Path(out["folder"])
    assert folder.parent == tmp_path and folder.name.endswith(f"-run-{count}")
    assert sorted(p.name for p in folder.iterdir()) == ["finding_values.parquet", "findings.parquet",
                                                         "manifest.json", "rollups.parquet"]
    # the folder is named for the run as stored, not for the number as asked for
    again = run_export.export_run(conn, f"00{count}", tmp_path, TZ)
    assert again["folder"] == out["folder"]
    rollups = pq.read_table(folder / "rollups.parquet").to_pylist()
    back = {(r["scope"], r["person_id"], r["chat_id"], r["period"], r["period_start"], r["metric"]): r["value"]
            for r in rollups}
    assert back == regression._rollup_rows(conn, count)
    assert {r["metric"]: r["value"] for r in rollups} == {"messages.sent": 12.0, "mood.mean": 0.25, "words.sent": None}
    assert pq.read_table(folder / "findings.parquet").num_rows == 0  # a count of messages makes no findings

    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest == {k: v for k, v in again.items() if k != "folder"}   # the last export wrote it, with its own time
    assert manifest["run"]["id"] == count and manifest["run"]["kind"] == "rollups" and manifest["run"]["pinned"]
    assert manifest["run"]["note"] == "before the model switch" and manifest["payload_values_left_out"] == 0
    for name, f in manifest["files"].items():
        assert f["sha256"] == hashlib.sha256((folder / name).read_bytes()).hexdigest()
        assert f["rows"] == pq.read_table(folder / name).num_rows

    out = run_export.export_run(conn, labels, tmp_path, TZ)
    folder = Path(out["folder"])
    findings = pq.read_table(folder / "findings.parquet").to_pylist()
    assert [(f["kind"], f["person_id"], f["model"], f["prompt_version"], f["confidence"], f["superseded"])
            for f in findings] == [("label", pid, "local-reader", "v4", 0.5, False),
                                   ("summary", pid, "local-reader", "v4", 0.5, True)]
    assert findings[0]["created_at"].tzinfo is not None
    values = pq.read_table(folder / "finding_values.parquet").to_pylist()
    keys = run_export.known_keys()
    expected = [(f["finding_id"], *v) for f, payload in zip(findings, (LABEL, SUMMARY))
                for v in run_export.payload_values(payload, keys)[0]]
    assert sorted((v["finding_id"], v["key"], v["number"], v["flag"], v["label"]) for v in values) == \
        sorted(expected, key=lambda v: (v[0], v[1]))  # jsonb keeps keys in its own order
    assert out["payload_values_left_out"] == 14 + 2
    # no text a model wrote: not the summary, a quote, a topic or an interest, in any file
    for path in folder.iterdir():
        data = path.read_bytes()
        assert TEXT.encode() not in data and b"weekend plans" not in data and b"hiking" not in data, path.name
    assert run_export.exported(tmp_path, labels) == str(folder)
    assert run_export.exported(tmp_path, 999) is None and run_export.exported(tmp_path / "none", labels) is None

    # exporting again replaces the files
    first = (folder / "manifest.json").read_text()
    run_export.export_run(conn, labels, tmp_path, TZ)
    assert sorted(p.name for p in folder.iterdir()) == ["finding_values.parquet", "findings.parquet",
                                                         "manifest.json", "rollups.parquet"]
    assert json.loads(first)["files"] == json.loads((folder / "manifest.json").read_text())["files"]


@needs_db
def test_only_a_finished_pinned_run_exports(conn, tmp_path):
    from tealeaves import run_export
    _pid, _count, later, _labels = _seed(conn)
    running = _run(conn, "topics", status="running")
    with pytest.raises(run_export.ExportError, match=f"Run {later} isn't pinned"):
        run_export.export_run(conn, later, tmp_path, TZ)
    with pytest.raises(run_export.ExportError, match=f"Run {running} hasn't finished"):
        run_export.export_run(conn, running, tmp_path, TZ)
    with pytest.raises(run_export.ExportError, match="There is no run 999999"):
        run_export.export_run(conn, 999999, tmp_path, TZ)
    assert not any(tmp_path.iterdir())


@needs_db
def test_export_command_and_button(conn, tmp_path, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    from tealeaves import config as cfg
    from tealeaves.__main__ import main
    from tealeaves.api.app import app
    _pid, count, later, labels = _seed(conn)
    main(["export-run", str(labels), "--to", str(tmp_path / "cli")])
    said = capsys.readouterr().out
    assert said.startswith(f"exported run {labels} to {tmp_path / 'cli'}/") and "findings.parquet (2 rows)" in said
    assert "16 payload values left out" in said
    with pytest.raises(SystemExit, match=f"Run {later} isn't pinned"):
        main(["export-run", str(later)])

    monkeypatch.setitem(cfg.DEFAULTS["exports"], "runs_dir", str(tmp_path / "web"))
    c = TestClient(app)
    status = c.get("/findings").text
    assert f'action="/runs/{count}/export"' in status and f'action="/runs/{later}/export"' not in status
    page = c.get(f"/runs/{count}").text
    assert 'data-key="export"' in page and "Export this run" in page and "data-exported" not in page
    assert 'data-key="export"' not in c.get(f"/runs/{later}").text
    r = c.post(f"/runs/{count}/export", data={"back": "/findings#runs"}, follow_redirects=False)
    assert re.fullmatch(rf"/findings\?msg=Exported\+run\+{count}%3A\+3\+rows\+in\+\d{{4}}-\d\d-\d\d-run-{count}\.#runs",
                        r.headers["location"])
    page = c.get(f"/runs/{count}").text
    assert "data-exported" in page and "Export again" in page and str(tmp_path / "web") in page
    r = c.post(f"/runs/{later}/export", data={}, follow_redirects=False)
    assert r.headers["location"].startswith(f"/runs/{later}?error=Run+{later}+isn%27t+pinned")
    assert "isn&#39;t pinned" in c.get(r.headers["location"]).text
