"""Run pins and which run made what (#55): pinning and unpinning a run, what a pin keeps (findings a later run
replaces, rollups history past the limit), the runs list on Status and /runs, a run's own page, the lines on a
person page naming the run behind each section, and `tealeaves pin`.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

pytest.importorskip("psycopg")

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
TZ = ZoneInfo("Asia/Singapore")
ROUTES = {"litellm": [{"alias": "local-reader", "model": "openai/qwen2.5-14b-instruct"}]}


def _cfg(**over):
    from tealeaves import config as cfg
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, over))


# ---------------------------------------------------------------- wording, no database

def test_short_model_drops_the_provider_and_revision():
    from tealeaves import runs
    assert runs.short_model("cardiffnlp/twitter-xlm-roberta-base-sentiment@abc") == "twitter-xlm-roberta-base-sentiment"
    assert runs.short_model("openai/qwen2.5:14b") == "qwen2.5:14b"
    assert runs.short_model(None) == ""


def test_model_label_names_the_weights_behind_an_alias():
    from tealeaves import runs
    assert runs.model_label("local", "local-reader", ROUTES) == "local-reader (qwen2.5-14b-instruct)"
    assert runs.model_label("local", "local-reader+stand-ins", ROUTES) == \
        "local-reader (qwen2.5-14b-instruct), reading stand-ins"
    assert runs.model_label("local", "other", ROUTES) == "other"  # no route recorded for it
    assert runs.model_label("local", "local-reader", None) == "local-reader"
    assert runs.model_label("outside", "reader", {}) == "Outside model: reader"
    assert runs.model_label("outside", "outside-reader", {"litellm": [{"alias": "outside-reader",
                                                                      "model": "anthropic/claude-x"}]}) == \
        "Outside model: outside-reader (claude-x)"
    # an alias that points at a model of the same name isn't repeated
    assert runs.model_label("local", "m", {"litellm": [{"alias": "m", "model": "ollama/m"}, "junk"]}) == "m"


def test_made_with_for_counts_and_for_model_runs():
    from tealeaves import runs
    assert runs.made_with("rollups", {"sentiment": "org/mood@1"}, {"stats": "2"}) == \
        "mood model mood, metric definitions version 2"
    assert runs.made_with("rollups", {}, {}) == ""
    models = {**ROUTES, "model_server": {"kind": "none"}, "summary": ["local:local-reader", "outside:outside-reader"],
              "topic": ["local:local-reader"], "odd": "not a list"}
    assert runs.made_with("session_summary", models, {"prompt.summary": ["s.v2", "s.v1"], "x": ["y"]}) == \
        "local-reader (qwen2.5-14b-instruct), Outside model: outside-reader, prompts s.v1, s.v2"
    assert runs.made_with("topics", {}, {"prompt.topic": ["t.v1"]}) == "prompt t.v1"
    assert runs.made_with("topics", None, None) == ""


def test_took_in_seconds_minutes_and_hours():
    from tealeaves import runs
    t = datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert runs.took(t, t + timedelta(milliseconds=200)) == "1 s"
    assert runs.took(t, t + timedelta(seconds=42)) == "42 s"
    assert runs.took(t, t + timedelta(minutes=7, seconds=20)) == "7 min"
    assert runs.took(t, t + timedelta(hours=2)) == "2 h"
    assert runs.took(t, t + timedelta(hours=2, minutes=30)) == "2.5 h"
    assert runs.took(t, None) == "" and runs.took(None, t) == ""


def test_back_paths_stay_on_this_site():
    from tealeaves.api.pages.runs import _run_back

    def back(value):
        return _run_back(value, 7, "Pinned.").headers["location"]
    assert back("/findings?page=2#runs") == "/findings?page=2&msg=Pinned.#runs"
    for bad in ("//evil.example/", "https://evil.example/", "/\\evil.example", "/\t/evil.example", None):
        assert back(bad) == "/runs/7?msg=Pinned."


# ---------------------------------------------------------------- pins

def _run(conn, kind="topics", **kw):
    from tealeaves import runs
    rid = runs.start(conn, kind, _cfg(), kw.pop("job", None), models=kw.pop("models", ROUTES))
    runs.finish(conn, rid, kw.pop("status", "done"), {"n": 1})
    return rid


@needs_db
def test_pin_keeps_a_note_and_unpin_clears_it(conn):
    from tealeaves import runs
    rid = _run(conn)
    assert runs.set_pin(conn, rid, True, "  before the model switch  ")
    assert conn.execute("SELECT pinned, notes FROM analysis_runs WHERE id = %s", (rid,)).fetchone() == \
        (True, "before the model switch")
    assert runs.set_pin(conn, rid, True, "x" * 500)
    assert len(conn.execute("SELECT notes FROM analysis_runs WHERE id = %s", (rid,)).fetchone()[0]) == runs.NOTE_MAX
    assert runs.set_pin(conn, rid, False, "")
    assert conn.execute("SELECT pinned, notes FROM analysis_runs WHERE id = %s", (rid,)).fetchone() == (False, None)
    assert not runs.set_pin(conn, 999999, True)


def _store(conn, run_id, job_key, n=1, payload="new"):
    from tealeaves.analysis import llm_jobs
    ctx = SimpleNamespace(conn=conn, run_id=run_id)
    rows = [{"route": "local", "model": "local-reader", "prompt_version": "topics.v1", "payload": {"p": payload}}] * n
    return llm_jobs._store(ctx, kind="topic", job_key=job_key, supersede_prefix=job_key.rsplit("|", 2)[0] + "|",
                           rows=rows)


def _current(conn, key):
    return conn.execute("SELECT id, run_id, superseded_by FROM findings WHERE job_key = %s ORDER BY id",
                        (key,)).fetchall()


@needs_db
def test_a_rerun_replaces_an_unpinned_runs_findings(conn):
    key = "topics|person:1|all|local-reader|topics.v1"
    first = _run(conn)
    _store(conn, first, key, 2)
    second = _run(conn)
    ids = _store(conn, second, key)
    assert _current(conn, key) == [(ids[0], second, None)]


@needs_db
def test_a_pinned_runs_findings_stay_as_a_baseline_until_unpinned(conn):
    from tealeaves import runs
    key = "topics|person:1|all|local-reader|topics.v1"
    old_key = "topics|person:1|all|local-reader|topics.v0"
    oldest = _run(conn)
    old_ids = _store(conn, oldest, old_key, payload="older prompt")
    base = _run(conn)
    base_ids = _store(conn, base, key, 2, "baseline")
    assert conn.execute("SELECT superseded_by FROM findings WHERE id = %s", (old_ids[0],)).fetchone()[0] == base_ids[0]
    runs.set_pin(conn, base, True, "baseline")
    later = _run(conn)
    new_ids = _store(conn, later, key, payload="later")
    rows = _current(conn, key)
    assert [(r[1], r[2]) for r in rows] == [(base, new_ids[0]), (base, new_ids[0]), (later, None)]
    # a second rerun keeps the baseline and replaces the later run's rows
    again = _run(conn)
    again_ids = _store(conn, again, key, payload="again")
    assert [(r[1], r[2]) for r in _current(conn, key)] == [(base, again_ids[0]), (base, again_ids[0]), (again, None)]
    assert runs.get_run(conn, base, TZ)["made"] == {"findings_current": 0, "findings_replaced": 2,
                                                    "rollups_current": 0, "rollups_history": 0}
    # the older prompt's row was superseded by a baseline row; unpinning repoints it, so it stays superseded
    assert runs.set_pin(conn, base, False)
    assert _current(conn, key) == [(again_ids[0], again, None)]
    assert conn.execute("SELECT superseded_by FROM findings WHERE id = %s", (old_ids[0],)).fetchone()[0] == again_ids[0]


@needs_db
def test_unpinning_a_run_nothing_replaced_keeps_its_findings(conn):
    from tealeaves import runs
    key = "topics|person:2|all|local-reader|topics.v1"
    rid = _run(conn)
    ids = _store(conn, rid, key)
    runs.set_pin(conn, rid, True)
    assert runs.drop_kept(conn, rid, "topics") == {"findings": 0, "history_rows": 0}
    assert runs.set_pin(conn, rid, False)
    assert _current(conn, key) == [(ids[0], rid, None)]


@needs_db
def test_rollups_history_keeps_pinned_runs_even_with_history_off(conn):
    from tealeaves import db, runs
    from tealeaves.analysis import stats
    from test_cov_stats import _seed
    _seed(conn)
    me = db.me_person_id(conn)
    off = _cfg(analysis={"rollup_history_runs": 0})
    base = runs.start(conn, "rollups", off)
    stats.rebuild_rollups(conn, off, me, run_id=base)
    runs.finish(conn, base, "done")
    runs.set_pin(conn, base, True, "baseline")
    from test_cov_stats import _nudge
    _nudge(conn)
    later = runs.start(conn, "rollups", off)
    rows = stats.rebuild_rollups(conn, off, me, run_id=later)["updated"]
    assert rows and stats.kept_runs(conn, off) == [base]
    runs.finish(conn, later, "done")
    _nudge(conn)
    third = runs.start(conn, "rollups", off)
    assert stats.rebuild_rollups(conn, off, me, run_id=third)["archived"] == 0  # what changed was later's, not pinned
    hist = lambda rid: conn.execute(  # noqa: E731
        "SELECT count(*) FROM metric_rollups_history WHERE run_id = %s", (rid,)).fetchone()[0]
    assert (hist(base), hist(later)) == (rows, 0)
    assert runs.get_run(conn, base, TZ)["made"]["rollups_history"] == rows
    # unpinned, it goes: with history off nothing is kept
    conn.execute("UPDATE analysis_runs SET pinned = false WHERE id = %s", (base,))
    assert runs.drop_kept(conn, base, "rollups", off) == {"findings": 0, "history_rows": rows}
    assert hist(base) == 0


@needs_db
def test_unpinning_keeps_history_inside_the_limit(conn):
    from tealeaves import db, runs
    from tealeaves.analysis import stats
    from test_cov_stats import _seed
    _seed(conn)
    me = db.me_person_id(conn)
    c = _cfg(analysis={"rollup_history_runs": 5})
    from test_cov_stats import _nudge
    ids = []
    for _ in range(2):
        rid = runs.start(conn, "rollups", c)
        stats.rebuild_rollups(conn, c, me, run_id=rid)
        runs.finish(conn, rid, "done")
        ids.append(rid)
        _nudge(conn)   # so the second run changes some of the first one's figures
    runs.set_pin(conn, ids[0], True)
    assert runs.set_pin(conn, ids[0], False)  # reads the history limit from the stored settings: 10
    assert conn.execute("SELECT count(*) FROM metric_rollups_history WHERE run_id = %s", (ids[0],)).fetchone()[0] > 0


# ---------------------------------------------------------------- lists and provenance

@needs_db
def test_status_shows_the_latest_of_each_kind_and_pinned_runs(conn):
    from tealeaves import runs
    a1, a2 = _run(conn, "rollups", models={"sentiment": "org/m@1"}), _run(conn, "rollups")
    t1, t2 = _run(conn, "topics"), _run(conn, "topics", status="failed")
    runs.set_pin(conn, a1, True, "old count")
    got = runs.status_runs(conn, TZ)
    assert [r["id"] for r in got] == [t2, a2, a1]
    first = got[0]
    assert (first["what"], first["status_word"], first["pinned"]) == ("Finding topics", "Failed", False)
    assert got[-1]["note"] == "old count" and got[-1]["made_with"] == "mood model m"
    assert [r["id"] for r in runs.status_runs(conn, TZ, limit=2)] == [t2, a2]
    assert t1 not in [r["id"] for r in got]


@needs_db
def test_runs_list_filters_and_pages(conn):
    from tealeaves import runs
    ids = [_run(conn, k) for k in ("rollups", "topics", "topics", "self_profile")]
    runs.set_pin(conn, ids[1], True)
    rows, total = runs.list_runs(conn, TZ)
    assert total == 4 and [r["id"] for r in rows] == ids[::-1]
    assert [r["id"] for r in runs.list_runs(conn, TZ, "topics")[0]] == [ids[2], ids[1]]
    assert [r["id"] for r in runs.list_runs(conn, TZ, "pinned")[0]] == [ids[1]]
    assert runs.list_runs(conn, TZ, "nonsense")[1] == 4
    assert [r["id"] for r in runs.list_runs(conn, TZ, limit=2, offset=2)[0]] == [ids[1], ids[0]]
    assert runs.count_runs(conn, "self_profile") == 1
    assert runs.get_run(conn, 999999, TZ) is None


@needs_db
def test_a_run_names_the_person_or_chat_its_job_was_about(conn):
    from tealeaves import jobs, runs
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Mei') RETURNING id").fetchone()[0]
    gone = conn.execute("INSERT INTO persons (display_name, forgotten_at) VALUES ('X', now()) RETURNING id").fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id)
                           VALUES ('telegram', '1', 'direct', 'Mei chat', %s) RETURNING id""", (pid,)).fetchone()[0]
    group = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title)
                            VALUES ('telegram', '2', 'group', 'Badminton') RETURNING id""").fetchone()[0]
    who = {}
    for name, scope in [("person", {"person_id": pid}), ("chat", {"chat_id": chat}), ("group", {"chat_id": group}),
                        ("forgotten", {"person_id": gone}), ("none", {})]:
        job = jobs.enqueue(conn, "topics", scope)
        who[name] = runs.get_run(conn, _run(conn, job=job), TZ)["who"]
    assert who == {"person": "Mei", "chat": "Mei", "group": "Badminton", "forgotten": None, "none": None}


@needs_db
def test_person_provenance_names_the_runs_behind_each_section(conn):
    from tealeaves import runs
    pid = conn.execute("INSERT INTO persons (display_name) VALUES ('Mei') RETURNING id").fetchone()[0]
    count = _run(conn, "rollups")
    conn.execute("""INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value, run_id)
                    VALUES ('person', %s, 'month', '2026-12-01', 'messages.sent', 3, %s)""", (pid, count))
    label_run, topic_runs = _run(conn, "person_labels"), [_run(conn, "topics") for _ in range(3)]

    def finding(kind, run, model="local-reader", version="v1", session=None):
        conn.execute("""INSERT INTO findings (kind, job_key, person_id, session_id, route, model, prompt_version,
                                              payload, run_id)
                        VALUES (%s, 'k', %s, %s, 'local', %s, %s, '{}', %s)""", (kind, pid, session, model, version, run))
    finding("label", label_run)
    for r in topic_runs:
        finding("topic", r, version=f"v{r}")
    finding("topic", None, model="old")
    made = runs.person_provenance(conn, pid, [], TZ)
    assert made["counts"]["runs"] == [count] and made["counts"]["latest"].tzinfo is not None
    assert made["label"]["runs"] == [label_run] and made["label"]["models"] == ["local-reader (qwen2.5-14b-instruct)"]
    assert made["topics"]["runs"] == topic_runs and made["topics"]["unrecorded"] and made["topics"]["count"] == 4
    assert made["topics"]["models"] == ["local-reader (qwen2.5-14b-instruct)", "old"]
    assert made["loops"] is None and made["summaries"] is None
    empty = conn.execute("INSERT INTO persons (display_name) VALUES ('New') RETURNING id").fetchone()[0]
    assert runs.person_provenance(conn, empty, [1], TZ) == \
        {"counts": None, "label": None, "topics": None, "loops": None, "summaries": None}


# ---------------------------------------------------------------- pages and the command line, on the demo seed

@pytest.fixture()
def seeded(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    from tealeaves.demo import seed
    return seed()


@needs_db
def test_pages_show_runs_and_pin_them(seeded):
    from fastapi.testclient import TestClient
    from tealeaves import db
    from tealeaves.api.app import app
    c = TestClient(app)
    base = seeded["pinned_run"]
    status = c.get("/findings").text
    assert 'id="runs"' in status and "Before the model switch" in status and "See all 21 runs" in status
    assert f'<td class="acts"><form class="inline" method="post" action="/runs/{base}/pin">' in status
    assert status.count('data-run="') == 8  # latest of seven kinds (asking a question is one), and the pinned count
    assert '<a href="/you">Your own profile</a>' in status  # the run that made your profile links to it (#162)
    assert "Unpin" in status and "local-reader (qwen2.5-14b-instruct), prompt v1" in status

    runs_page = c.get("/runs?show=pinned").text
    assert runs_page.count('data-run="') == 1 and '<option value="pinned" selected>Pinned</option>' in runs_page
    assert c.get("/runs?show=embed_sessions").text.count("No runs of this kind yet.") == 1
    assert "No pinned runs" not in c.get("/runs?show=bogus&page=9").text
    page = c.get(f"/runs/{base}").text
    assert "Counting messages." in page and "Pinned, so what it made is kept" in page and "Save note" in page
    assert "that a later run replaced on the pages are kept here as a baseline" in page
    assert c.get("/runs/999999", follow_redirects=False).headers["location"] == "/runs?error=No+such+run."

    latest = max(seeded_ids(c))
    r = c.post(f"/runs/{latest}/pin", data={"note": "check", "back": "/findings#runs"}, follow_redirects=False)
    assert r.headers["location"] == f"/findings?msg=Pinned+run+{latest}.#runs"
    r = c.post(f"/runs/{latest}/pin", data={"pinned": "no", "back": "/runs?show=pinned"}, follow_redirects=False)
    assert r.headers["location"] == f"/runs?show=pinned&msg=Unpinned+run+{latest}."
    r = c.post(f"/runs/{base}/pin", data={"back": "https://evil.example/"}, follow_redirects=False)
    assert r.headers["location"] == f"/runs/{base}?msg=Pinned+run+{base}."
    with db.tx() as conn:  # a pin without a note keeps the one it had
        assert conn.execute("SELECT notes FROM analysis_runs WHERE id = %s", (base,)).fetchone()[0] == \
            "Before the model switch"
        assert conn.execute("SELECT pinned, notes FROM analysis_runs WHERE id = %s", (latest,)).fetchone() == \
            (False, "check")
    assert c.post("/runs/999999/pin", data={}, follow_redirects=False).headers["location"] == \
        "/runs?error=No+such+run."

    person = c.get(f"/people/{seeded['people']['Mei Ling Tan']}").text
    assert person.count("data-made-by") == 7  # topics, follow-ups, summaries, the three groups of ratings, interests and values
    assert "Made by local-reader (qwen2.5-14b-instruct) with prompt v1 in" in person
    assert "Counts from <a href=\"/runs/" in person


def seeded_ids(client):
    import re
    return [int(x) for x in re.findall(r'data-run="(\d+)"', client.get("/runs").text)]


@needs_db
def test_pin_command(seeded, capsys):
    from tealeaves import db
    from tealeaves.__main__ import main
    base = seeded["pinned_run"]
    main(["pin", str(base)])
    main(["pin", "3", "--note", "new"])
    main(["pin", str(base), "--off"])
    assert capsys.readouterr().out.splitlines() == [f"pinned run {base}", "pinned run 3", f"unpinned run {base}"]
    with db.tx() as conn:
        rows = dict((r[0], r[1:]) for r in conn.execute("SELECT id, pinned, notes FROM analysis_runs WHERE id IN (%s, 3)",
                                                         (base,)).fetchall())
    assert rows == {base: (False, None), 3: (True, "new")}
    with pytest.raises(SystemExit, match="no run 999999"):
        main(["pin", "999999"])


@needs_db
def test_an_empty_rerun_retires_the_older_rows_instead_of_leaving_them_current(conn):
    """#238: a rerun that finds nothing leaves no older row showing. A newer prompt's empty run retires the older
    prompt's rows (superseded_by is their own id); the same job's empty rerun deletes its own rows, and rows they
    had superseded retire themselves rather than become current again through ON DELETE SET NULL."""
    v0, v1, v2 = (f"topics|person:3|all|local-reader|topics.v{n}" for n in range(3))
    pointers = lambda key: [(r[0], r[2]) for r in _current(conn, key)]  # noqa: E731
    old = _store(conn, _run(conn), v0, 2)
    assert _store(conn, _run(conn), v1, 0) == []
    assert pointers(v0) == [(i, i) for i in old]
    # a later prompt finds topics: it supersedes v1's rows; the same job rerun empty deletes its own rows
    older = _store(conn, _run(conn), v1, 1)
    newer = _store(conn, _run(conn), v2, 2)
    assert pointers(v1) == [(older[0], newer[0])]
    assert _store(conn, _run(conn), v2, 0) == []
    assert pointers(v2) == []
    assert pointers(v1) == [(older[0], older[0])]  # retired, not current again
    assert pointers(v0) == [(i, i) for i in old]
    assert conn.execute("SELECT count(*) FROM findings WHERE job_key LIKE 'topics|person:3|%%' "
                        "AND superseded_by IS NULL").fetchone()[0] == 0


@needs_db
def test_unpinning_drops_a_baseline_an_empty_rerun_retired(conn):
    from tealeaves import runs
    key = "topics|person:4|all|local-reader|topics.v1"
    base = _run(conn)
    base_ids = _store(conn, base, key, 2, "baseline")
    runs.set_pin(conn, base, True, "baseline")
    assert _store(conn, _run(conn), key, 0) == []
    assert _current(conn, key) == [(i, base, i) for i in base_ids]  # kept as a baseline, but not current
    assert runs.get_run(conn, base, TZ)["made"]["findings_current"] == 0
    assert runs.drop_kept(conn, base, "topics") == {"findings": 2, "history_rows": 0}
    assert _current(conn, key) == []
