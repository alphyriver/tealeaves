"""Run records (tealeaves.runs): which code version a run names, which settings it copies, how a run is started
and finished in analysis_runs, the LiteLLM routes it records, and the models and prompts read back from the
findings a run wrote.

git and LiteLLM are replaced with stand-ins. The database tests need DATABASE_URL (see conftest.py) and are
skipped without it.
"""
import os
import subprocess
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _cfg(**over):
    from tealeaves import config as cfg
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, over))


def _git(monkeypatch, head="", status="", error=None):
    """subprocess.run answering git rev-parse with head and git status with status; or raising error."""
    from tealeaves import runs
    calls = []

    def run(args, **kw):
        calls.append(args)
        if error:
            raise error
        out = head if "rev-parse" in args else status
        return SimpleNamespace(stdout=out + "\n", returncode=0)
    monkeypatch.delenv("TEALEAVES_COMMIT", raising=False)
    monkeypatch.setattr(runs.subprocess, "run", run)
    return calls


def test_code_version_reads_git_and_marks_local_changes(monkeypatch):
    from tealeaves import runs
    calls = _git(monkeypatch, head="0123abcd")
    assert runs.code_version() == "0123abcd"
    assert calls[0][-2:] == ["rev-parse", "HEAD"] and calls[1][-3:] == ["--porcelain", "--", "."]
    _git(monkeypatch, head="0123abcd", status=" M tealeaves/runs.py")
    assert runs.code_version() == "0123abcd-dirty"


def test_code_version_ignores_an_unknown_build_variable(monkeypatch):
    from tealeaves import runs
    _git(monkeypatch, head="feedbeef")
    monkeypatch.setenv("TEALEAVES_COMMIT", " unknown ")
    assert runs.code_version() == "feedbeef"


@pytest.mark.parametrize("error", [OSError("no git"), subprocess.CalledProcessError(128, "git"),
                                   subprocess.TimeoutExpired("git", 5), None])
def test_code_version_without_git_falls_back_to_the_package_version(monkeypatch, error):
    from tealeaves import __version__, runs
    _git(monkeypatch, head="", error=error)  # None: git answers but has no commit to name
    assert runs.code_version() == f"tealeaves {__version__} (commit unknown)"


def test_run_config_copies_only_the_settings_that_shape_results():
    from tealeaves import runs
    c = _cfg(analysis={"label_min_words": 10}, llm={"base_url": "http://secret-host/v1"})
    conf = runs.run_config(c)
    assert set(conf) == {"timezone", "filters", "analysis", "anonymiser"}
    assert conf["analysis"]["label_min_words"] == 10 and "llm" not in conf
    conf["analysis"]["label_min_words"] = 99  # a copy: the live config is untouched
    assert c.get("analysis.label_min_words") == 10
    assert runs.config_hash(runs.run_config(c)) != runs.config_hash(conf)


def test_litellm_routes_strip_v1_and_need_a_base_url(monkeypatch, tmp_path):
    import httpx
    from tealeaves import runs
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    assert runs.litellm_routes(_cfg(llm={"base_url": ""})) is None
    seen = []

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"data": [{"model_name": "b", "litellm_params": {"model": "m2", "api_base": "http://gpu:8080",
                                                                    "api_key": "sk-never"}},
                             {"model_name": "a", "litellm_params": None}]}

    monkeypatch.setattr(httpx, "get", lambda url, headers, timeout: seen.append((url, headers)) or Resp())
    monkeypatch.setenv("LLM_BASE_URL", "http://gateway:4000/")
    out = runs.litellm_routes(_cfg())
    assert seen == [("http://gateway:4000/model/info", {"Authorization": "Bearer sk-local"})]
    assert out == [{"alias": "a", "model": None}, {"alias": "b", "model": "m2", "api_base": "http://gpu:8080"}]
    assert "sk-never" not in str(out)


@needs_db
def test_a_run_is_started_with_its_settings_and_finished_with_merged_models(conn, monkeypatch):
    from tealeaves import runs
    monkeypatch.setenv("TEALEAVES_COMMIT", "cafe01")
    c = _cfg(analysis={"label_min_words": 10})
    rid = runs.start(conn, "topics", c, None, models={"model_server": {"kind": "none"}}, versions={"a": "1"})
    conn.rollback()  # start commits, so the run survives the job's own rollback
    kind, status, code, chash, conf = conn.execute(
        "SELECT kind, status, code_version, config_hash, config FROM analysis_runs WHERE id = %s", (rid,)).fetchone()
    assert (kind, status, code) == ("topics", "running", "cafe01")
    assert chash == runs.config_hash(runs.run_config(c)) and conf["analysis"]["label_min_words"] == 10
    when = datetime(2026, 12, 20, 9, tzinfo=timezone.utc)
    runs.finish(conn, rid, "done", result={"at": when, "n": 2}, models={"topic": ["local:m"]},
                versions={"prompt.topic": ["topics.v1"]})
    status, finished, result, models, versions = conn.execute(
        "SELECT status, finished_at, result, models, versions FROM analysis_runs WHERE id = %s", (rid,)).fetchone()
    assert status == "done" and finished is not None
    assert result == {"at": str(when), "n": 2}  # dates are stored as text, never failing the job
    assert models == {"model_server": {"kind": "none"}, "topic": ["local:m"]}
    assert versions == {"a": "1", "prompt.topic": ["topics.v1"]}
    runs.finish(conn, rid, "failed")
    assert conn.execute("SELECT result, status FROM analysis_runs WHERE id = %s", (rid,)).fetchone() == (None, "failed")


@needs_db
def test_finding_provenance_lists_each_kinds_models_and_prompt_versions(conn):
    from tealeaves import runs
    rid = runs.start(conn, "session_summary", _cfg())
    other = runs.start(conn, "topics", _cfg())
    for kind, route, model, version, run in [("summary", "local", "m1", "session_summary.v1", rid),
                                             ("summary", "outside", "c1", "session_summary.v2", rid),
                                             ("summary", "local", "m1", "session_summary.v1", rid),
                                             ("topic", "local", "m9", "topics.v1", other)]:
        conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, payload, run_id)
                        VALUES (%s, 'k', %s, %s, %s, '{}', %s)""", (kind, route, model, version, run))
    models, versions = runs.finding_provenance(conn, rid)
    assert models == {"summary": ["local:m1", "outside:c1"]}
    assert versions == {"prompt.summary": ["session_summary.v1", "session_summary.v2"]}
    assert runs.finding_provenance(conn, 999999) == ({}, {})
