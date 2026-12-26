"""The dashboards' role reads views, not tables (#210): grafana_ro can read nothing in public, every text column it
can read is on a short named list, the views carry no chat text, and every dashboard query runs as the role. The
committed dashboards are what tools/build_dashboards.py writes. The database tests need DATABASE_URL (see
conftest.py) and skip without it.
"""
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest
from psycopg.types.json import Jsonb

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

APP = Path(__file__).resolve().parents[1]
DASHBOARDS = APP / "grafana" / "dashboards"
MARKER = "Marker 7731"

# Text the role may read, each for a reason: labels from fixed lists, system text, or what a chart must show.
ALLOWED_TEXT = {
    "grafana.persons.display_name",        # every per-person chart names the person
    "grafana.annotations.kind", "grafana.annotations.text",   # import status and counts, or 'Life event'
    "grafana.imports.status", "grafana.jobs.type", "grafana.jobs.status",
    "grafana.metric_rollups.metric", "grafana.metric_rollups.period", "grafana.metric_rollups.scope",
    "grafana.metric_status.metric", "grafana.metric_status.status",
    "grafana.metric_status.figure",        # field names and statistics (#9)
    "grafana.regression_reports.baseline", "grafana.regression_reports.candidate",   # run ids
    "grafana.regression_reports.traits", "grafana.regression_reports.topics",       # statistics (#86)
    "grafana.open_loops.owed_by", "grafana.open_loops.status", "grafana.summaries.mood",
    "grafana.traits.family", "grafana.traits.kind", "grafana.traits.trait",
}
NOT_TEXT = {"bigint", "integer", "smallint", "boolean", "double precision", "real", "numeric", "date",
            "timestamp with time zone"}


def _built_dashboards() -> dict[str, dict]:
    spec = importlib.util.spec_from_file_location("build_dashboards_fresh", APP / "tools" / "build_dashboards.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    built = (mod.overview(), mod.person(), mod.compare(), mod.self_dash(), mod.topics(), mod.pipeline())
    return {d["uid"]: json.loads(json.dumps(d)) for d in built}


def _queries(dash: dict) -> list[tuple[str, str]]:
    out = [(f"variable {v['name']}", v["query"]) for v in dash["templating"]["list"] if v.get("datasource", {})
           .get("uid") == "tealeaves-pg"]
    out += [(f"annotation {a['name']}", a["target"]["rawSql"]) for a in dash["annotations"]["list"]]
    out += [(p["title"], t["rawSql"]) for p in dash["panels"] for t in p.get("targets", []) if "rawSql" in t]
    return out


def _render(query: str) -> str:
    """Grafana's macros and variables, as Grafana fills them in for a person p001 and the last ten years."""
    query = re.sub(r"\$__timeFilter\((\w+(?:\.\w+)?)\)", r"(\1 BETWEEN now() - interval '10 years' AND now())", query)
    return query.replace("$people", "'p001'").replace("$person", "p001")


def test_the_committed_dashboards_are_what_the_builder_writes():
    built = _built_dashboards()
    for path in sorted(DASHBOARDS.glob("*.json")):
        assert json.loads(path.read_text()) == built.pop(path.stem), f"run tools/build_dashboards.py ({path.name})"
    assert not built


def test_every_dashboard_query_reads_the_views():
    for uid, dash in _built_dashboards().items():
        for where, query in _queries(dash):
            tables = re.findall(r"\b(?:FROM|JOIN)\s+([a-z_][\w.]*)\b(?!\s*\()", query)
            assert tables, (uid, where)
            assert all(t.startswith("grafana.") for t in tables), (uid, where, tables)


@needs_db
def test_the_role_reads_nothing_in_public(conn):
    readable = conn.execute(
        """SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind IN ('r', 'v', 'm', 'p', 'S', 'f')
             AND (has_table_privilege('grafana_ro', c.oid, 'SELECT')
                  OR EXISTS (SELECT 1 FROM pg_attribute a WHERE a.attrelid = c.oid AND a.attnum > 0
                             AND NOT a.attisdropped
                             AND has_column_privilege('grafana_ro', c.oid, a.attnum, 'SELECT')))""").fetchall()
    assert readable == []


@needs_db
def test_every_text_column_the_role_reads_is_on_the_list(conn):
    cols = conn.execute(
        """SELECT table_schema || '.' || table_name || '.' || column_name, data_type
           FROM information_schema.columns
           WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
             AND has_column_privilege('grafana_ro', format('%I.%I', table_schema, table_name), column_name,
                                      'SELECT')""").fetchall()
    assert cols, "the role should read the views"
    text = {name for name, kind in cols if kind not in NOT_TEXT}
    assert text - ALLOWED_TEXT == set()
    assert {name.split(".")[0] for name, _ in cols} == {"grafana"}


def _seed(conn) -> dict:
    """A tracked person, an excluded one and the owner, with the marker in every free-text place there is."""
    def person(name, **kw):
        cols = ["display_name", "notes", "nicknames", *kw]
        return conn.execute(f"INSERT INTO persons ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
                            "RETURNING id", (name, MARKER, [MARKER], *kw.values())).fetchone()[0]
    pid = person("Example Person", tracked=True)
    hidden = person("Excluded Person", tracked=True, excluded=True)
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id)
                           VALUES ('telegram', 'c1', 'direct', %s, %s) RETURNING id""",
                        (MARKER, pid)).fetchone()[0]
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, sent_at, body, word_count)
                    VALUES (%s, 'm1', %s, now() - interval '40 days', %s, 2)""", (chat, pid, MARKER))
    finding = """INSERT INTO findings (kind, job_key, person_id, window_start, window_end, route, model,
                                       prompt_version, payload)
                 VALUES (%s, %s, %s, now() - interval '3 days', now() - interval '2 days', 'local', 'test', 'v1', %s)"""
    for who in (pid, hidden):
        conn.execute(finding, ("label", f"label-{who}", who, Jsonb({
            "big_five": {"openness": {"score": 4.2, "confidence": 0.7, "quote": MARKER},
                         MARKER: {"score": 1, "confidence": 1}},
            "communication_style": {"warmth": {"score": 3.5, "confidence": 0.6, "quote": MARKER}},
            "politeness": {"score": 4, "confidence": 0.5, "quote": MARKER}})))
        conn.execute(finding, ("open_loop", f"loop-{who}", who,
                               Jsonb({"text": MARKER, "owner": "me", "status": MARKER, "kind": "promise"})))
        conn.execute(finding, ("topic", f"topic-{who}", who, Jsonb({"name": MARKER, "count": 3, "last_seen": MARKER})))
        conn.execute(finding, ("summary", f"summary-{who}", who, Jsonb({"summary": MARKER, "mood": "positive"})))
    conn.execute(finding, ("self_profile", "self", None, Jsonb({"big_five": {"openness": {"score": 3.0,
                                                                                        "quote": MARKER}}})))
    conn.execute(finding, ("summary", "summary-odd", pid, Jsonb({"summary": MARKER, "mood": MARKER})))
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (now(), %s, 'life_event', %s)",
                 (pid, MARKER))
    conn.execute("INSERT INTO annotations (at, kind, text) VALUES (now(), 'import', 'done: 1 new, 0 edited')")
    conn.execute("INSERT INTO annotations (at, kind, text) VALUES (now(), 'other', %s)", (MARKER,))
    conn.execute("""INSERT INTO imports (platform, source, file_name, status, error, current_chat, finished_at)
                    VALUES ('telegram', 'desktop_json', %s, 'done', %s, %s, now())""", (MARKER, MARKER, MARKER))
    conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, last_error, scope)
                    VALUES ('cpu', 'rollups', 'k1', 'failed', %s, %s)""", (MARKER, Jsonb({"note": MARKER})))
    conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                    VALUES (%s, 'person', 'day', current_date - 1, 'messages.sent', 5)""", (pid,))
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('me.names', %s, 'ui')", (Jsonb([MARKER]),))
    return {"pid": pid, "hidden": hidden}


@needs_db
def test_the_views_hold_no_chat_text_and_no_excluded_person(conn):
    ids = _seed(conn)
    views = [r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.views WHERE table_schema = 'grafana' ORDER BY 1")]
    assert {"persons", "traits", "open_loops", "topics", "summaries", "annotations", "jobs"} <= set(views)
    conn.execute("SET ROLE grafana_ro")
    try:
        seen = {v: conn.execute(f"SELECT to_jsonb(v) FROM grafana.{v} v").fetchall() for v in views}
    finally:
        conn.execute("RESET ROLE")
    dump = json.dumps(seen)
    assert MARKER not in dump and "Excluded Person" not in dump
    assert f'"person_id": {ids["hidden"]}' not in dump
    assert "Example Person" in dump and '"trait": "openness"' in dump and '"trait": "warmth"' in dump
    assert {r[0]["status"] for r in seen["open_loops"]} == {"open"}
    assert sorted(str(r[0]["mood"]) for r in seen["summaries"]) == ["None", "positive"]
    assert sorted(r[0]["text"] for r in seen["annotations"]) == ["Life event", "done: 1 new, 0 edited"]


@needs_db
def test_every_dashboard_query_runs_as_the_role(conn):
    ids = _seed(conn)
    pid = f"p{ids['pid']:03d}"
    rows = {}
    conn.execute("SET ROLE grafana_ro")
    try:
        for uid, dash in _built_dashboards().items():
            for where, query in _queries(dash):
                with conn.transaction():
                    rows[(uid, where)] = conn.execute(_render(query).replace("p001", pid)).fetchall()
    finally:
        conn.execute("RESET ROLE")
    assert rows[("tealeaves-person", "Ratings")] and rows[("tealeaves-person", "Open loops")]
    [loops] = rows[("tealeaves-topics", "Open loops by person")]
    assert loops[:4] == ("Example Person", 1, 0, 0)
    assert MARKER not in json.dumps({str(k): v for k, v in rows.items()}, default=str)


@needs_db
@pytest.mark.parametrize("change", [
    "UPDATE chats SET excluded = true, skipped_reason = 'excluded'",
    "UPDATE chats SET skipped_reason = 'group_size>30'",
    "UPDATE chats SET deleted_at = now()",
    "UPDATE persons SET excluded = true WHERE id IN (SELECT counterpart_person_id FROM chats)",
    "UPDATE persons SET forgotten_at = now() WHERE id IN (SELECT counterpart_person_id FROM chats)"])
def test_a_chat_that_does_not_count_leaves_the_charts_at_once(conn, change):
    """#312: the same chats as eligible.py, before any job has run."""
    ids = _seed(conn)
    chat = conn.execute("SELECT id FROM chats").fetchone()[0]
    session = conn.execute("""INSERT INTO sessions (chat_id, started_at, ended_at, message_count, first_message_id,
                                                    last_message_id, gap_hours, content_hash)
                              SELECT %s, now() - interval '3 days', now() - interval '2 days', 1, id, id, 6, 'x' FROM messages
                              RETURNING id""", (chat,)).fetchone()[0]
    conn.execute("UPDATE findings SET session_id = %s WHERE person_id = %s AND kind IN ('open_loop', 'summary')",
                 (session, ids["pid"]))

    def counts():
        conn.execute("SET ROLE grafana_ro")
        try:
            return {"analysed": conn.execute("SELECT count(*) FROM grafana.chats WHERE NOT skipped").fetchone()[0],
                    **{v: conn.execute(f"SELECT count(*) FROM grafana.{v}").fetchone()[0]
                       for v in ("messages", "open_loops", "summaries")}}
        finally:
            conn.execute("RESET ROLE")
    assert counts() == {"analysed": 1, "messages": 1, "open_loops": 1, "summaries": 2}
    conn.execute(change)
    assert counts() == {"analysed": 0, "messages": 0, "open_loops": 0, "summaries": 0}


@needs_db
def test_the_views_use_the_rule_of_eligible(conn):
    """A view can't read eligible.py, so a rule that changes there needs a migration here."""
    from tealeaves import eligible
    conn.execute(f"""CREATE TEMP VIEW rule AS SELECT m.id FROM public.messages m JOIN public.chats ch ON ch.id = m.chat_id
                     LEFT JOIN public.persons p ON p.id = ch.counterpart_person_id WHERE {eligible.CONVERSATION}""")
    ours = conn.execute("SELECT pg_get_viewdef('rule'::regclass)").fetchone()[0].split("WHERE")[1]
    view = conn.execute("SELECT pg_get_viewdef('grafana.messages'::regclass)").fetchone()[0].split("WHERE")[1]
    assert view == ours
