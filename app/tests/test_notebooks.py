"""Report notebooks (#9): they read only as grafana_ro, which can now read the check status (numbers only), and
print a Markdown report naming its run.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import ast
import os
from pathlib import Path

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
NOTEBOOKS = Path(__file__).resolve().parents[1] / "tealeaves" / "notebooks"


def test_each_notebook_has_cells_a_report_and_reads_through_the_read_only_role():
    found = sorted(p.stem for p in NOTEBOOKS.glob("*.py") if not p.stem.startswith("_"))
    assert found == ["agreement", "stability"]
    for name in found:
        text = (NOTEBOOKS / f"{name}.py").read_text()
        assert text.startswith("# %% [markdown]\n") and text.count("\n# %%") >= 2  # opens as a notebook
        tree = ast.parse(text)
        assert any(isinstance(n, ast.FunctionDef) and n.name == "report" for n in tree.body)
        assert "_ro.connect()" in text and "import psycopg" not in text and "db.connect" not in text


def test_the_read_only_address(monkeypatch, tmp_path):
    from tealeaves.notebooks import _ro
    monkeypatch.setenv("TEALEAVES_RO_URL", "postgresql://grafana_ro:x@h:1/d")
    assert _ro.dsn() == "postgresql://grafana_ro:x@h:1/d"
    monkeypatch.delenv("TEALEAVES_RO_URL")
    (tmp_path / "grafana_db_password").write_text("pw\n")
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("POSTGRES_HOST", "pg")
    monkeypatch.delenv("POSTGRES_PORT", raising=False)
    monkeypatch.delenv("POSTGRES_DB", raising=False)
    assert _ro.dsn() == "postgresql://grafana_ro:pw@pg:5432/tealeaves"


def _run(conn):
    from tealeaves import config as cfg, runs
    rid = runs.start(conn, "rollups", cfg.Config(cfg.DEFAULTS))
    runs.finish(conn, rid, "done", {"n": 1})
    return rid


def _status(conn, metric, status, checks, run):
    from psycopg.types.json import Jsonb
    conn.execute("INSERT INTO metric_status (metric, status, figure, run_id) VALUES (%s, %s, %s, %s)",
                 (metric, status, Jsonb({"rater": "the reviewing model, via MCP", "checks": checks}) if checks else None, run))


@needs_db
def test_reports_refuse_any_other_role(conn):
    from tealeaves.notebooks import _ro, agreement, stability
    for notebook in (agreement, stability):
        with pytest.raises(_ro.NotReadOnly, match="Reports read only as grafana_ro"):
            notebook.report(conn)


@needs_db
def test_the_read_only_role_reads_the_check_status_but_not_reviewers_answers(conn):
    def can(table):
        return conn.execute("SELECT has_table_privilege('grafana_ro', %s, 'SELECT')", (table,)).fetchone()[0]
    assert can("grafana.metric_status") and can("grafana.regression_reports")
    assert not can("metric_status") and not can("regression_reports")
    assert not can("check_items") and not can("check_batches") and not can("analysis_log")


@needs_db
def test_agreement_report(conn):
    from tealeaves.notebooks import agreement
    first, run = _run(conn), _run(conn)
    _status(conn, "openness", "unchecked", None, first)  # only each metric's newest status counts
    _status(conn, "openness", "agree", [{"field": "openness", "rho": 0.61, "n": 9, "unit": "people"}], run)
    _status(conn, "extraversion", "agree", [{"field": "extraversion", "rho": 0.55, "n": 9, "unit": "people"}], run)
    _status(conn, "conflict_handling", "disagree", [{"field": "style", "kappa": 0.21, "n": 7, "unit": "people"}], run)
    _status(conn, "closeness", "unchecked", None, run)
    _status(conn, "messages", "descriptive", None, run)  # counts aren't compared, so they stay out
    conn.execute("SET ROLE grafana_ro")
    text = agreement.report(conn)
    assert f"Check status as of run {run}," in text and ": 2 agree, 1 disagree, 1 not checked yet." in text
    assert "| openness | rho 0.61 | 9 people |" in text and "| extraversion | rho 0.55 | 9 people |" in text
    assert "| Tested: different answers | style | kappa 0.21 | 7 people |" in text
    assert "| Model, not checked |  |  |  |" in text and "Messages, words" not in text
    assert text.count("| Tested: similar ranking |") == 2
    assert text.index("| Openness |") < text.index("| Extraversion |") < text.index("| Closeness |")
    conn.execute("RESET ROLE")
    conn.execute("DELETE FROM metric_status")
    conn.execute("SET ROLE grafana_ro")
    assert "No metric a model makes has a check status yet." in agreement.report(conn)


@needs_db
def test_the_agreement_reports_day_is_in_the_apps_zone(conn, singapore):
    """#618: late in the evening in UTC it is the next day in Singapore."""
    from tealeaves import db
    from tealeaves.notebooks import agreement
    _status(conn, "openness", "agree", [{"field": "openness", "rho": 0.61, "n": 9, "unit": "people"}], _run(conn))
    conn.execute("UPDATE metric_status SET at = '2026-12-06 22:30+00'")
    db.note_timezone(conn)
    conn.execute("SET LOCAL TIME ZONE 'UTC'")
    conn.execute("SET ROLE grafana_ro")
    assert ", 7 Dec 2026: 1 agree" in agreement.report(conn)


@needs_db
def test_stability_report(conn):
    from psycopg.types.json import Jsonb
    from tealeaves.notebooks import stability
    conn.execute("SET ROLE grafana_ro")
    text = stability.report(conn)
    assert "No metric has a halves check yet" in text and "No regression check yet" in text
    conn.execute("RESET ROLE")
    a, b = _run(conn), _run(conn)
    conn.execute("INSERT INTO metric_status (metric, status, figure, run_id) VALUES ('style_matching', 'stable', %s, %s)",
                 (Jsonb({"rater": None, "checks": [{"field": "style_matching_turn_halves", "rho": 0.72, "n": 8}]}), b))
    report = {"findings": {"traits": {"compared": 30, "people": 6, "spearman": 0.812, "mean_gap": 0.41},
                           "topics": {"people": 6, "overlap": 0.375}, "quotes": {"ratings": 3}}}
    conn.execute("""INSERT INTO regression_reports (baseline, candidate, baseline_runs, candidate_runs, candidate_run,
                                                    passed, report)
                    VALUES (%s, %s, %s, %s, %s, true, %s)""", (str(a), str(b), [a], [b], b, Jsonb(report)))
    conn.execute("SET ROLE grafana_ro")
    text = stability.report(conn)
    assert f"| style_matching_turn_halves | 0.72 | 8 | {b} |" in text
    assert f"| {a} | {b} | yes | 0.81 | 0.41 | 6 | 0.38 |" in text
