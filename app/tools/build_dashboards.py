"""Writes the six Grafana dashboards to grafana/dashboards/*.json. Run it after changing a panel here:
    python3 tools/build_dashboards.py
Datasource uids: tealeaves-vm (VictoriaMetrics, Prometheus type) and tealeaves-pg (Postgres, read-only role).
Radar and calendar panels use the Business Charts plugin (volkovlabs-echarts-panel).
"""
from __future__ import annotations

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "grafana" / "dashboards"
VM = {"type": "prometheus", "uid": "tealeaves-vm"}
PG = {"type": "grafana-postgresql-datasource", "uid": "tealeaves-pg"}
PID = "substring('$person' from 2)::bigint"   # p017 -> 17

_id = 0


def _next():
    global _id
    _id += 1
    return _id


def prom(title, exprs, x, y, w=12, h=8, unit=None, interval="1d", legend="{{direction}}", kind="timeseries",
         desc=None, minv=None, maxv=None):
    targets = [{"datasource": VM, "expr": e if isinstance(e, str) else e[0], "refId": chr(65 + i),
                "legendFormat": legend if isinstance(e, str) else e[1], "interval": interval}
               for i, e in enumerate(exprs)]
    defaults = {"custom": {"drawStyle": "line", "lineWidth": 2, "fillOpacity": 8, "spanNulls": True,
                           "showPoints": "never"}}
    if unit:
        defaults["unit"] = unit
    if minv is not None:
        defaults["min"] = minv
    if maxv is not None:
        defaults["max"] = maxv
    p = {"id": _next(), "type": kind, "title": title, "datasource": VM, "targets": targets,
         "gridPos": {"x": x, "y": y, "w": w, "h": h}, "interval": interval,
         "fieldConfig": {"defaults": defaults, "overrides": []},
         "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}}}
    if desc:
        p["description"] = desc
    return p


def sql(title, query, x, y, w=12, h=8, kind="table", fmt="table", desc=None, options=None, unit=None):
    p = {"id": _next(), "type": kind, "title": title, "datasource": PG,
         "targets": [{"datasource": PG, "refId": "A", "rawQuery": True, "editorMode": "code", "format": fmt,
                      "rawSql": query.strip()}],
         "gridPos": {"x": x, "y": y, "w": w, "h": h},
         "fieldConfig": {"defaults": {"unit": unit} if unit else {}, "overrides": []},
         "options": options or ({"showHeader": True, "cellHeight": "sm"} if kind == "table" else {})}
    if desc:
        p["description"] = desc
    return p


def stat(title, query, x, y, w=4, h=4, unit=None):
    return sql(title, query, x, y, w, h, kind="stat", options={"reduceOptions": {"calcs": ["lastNotNull"]},
                                                               "colorMode": "none", "graphMode": "none"}, unit=unit)


RADAR_JS = r"""
const s = context.panel.data.series[0];
if (!s) { return {}; }
const f = (n) => s.fields.find((x) => x.name === n).values;
const who = f('who'), trait = f('trait'), score = f('score');
const traits = [...new Set(trait)];
const people = [...new Set(who)];
const data = people.map((p) => ({ name: p, value: traits.map((t) => {
  for (let i = 0; i < who.length; i++) { if (who[i] === p && trait[i] === t) { return score[i]; } }
  return null; }) }));
return { legend: { bottom: 0 }, tooltip: {},
  radar: { indicator: traits.map((t) => ({ name: t.replaceAll('_', ' '), min: 1, max: 5 })), radius: '62%' },
  series: [{ type: 'radar', data: data, areaStyle: { opacity: 0.12 } }] };
"""

CALENDAR_JS = r"""
const s = context.panel.data.series[0];
if (!s) { return {}; }
const d = s.fields.find((x) => x.name === 'day').values;
const n = s.fields.find((x) => x.name === 'messages').values;
const data = d.map((v, i) => [new Date(v).toISOString().slice(0, 10), n[i]]);
const years = [...new Set(data.map((x) => x[0].slice(0, 4)))].slice(-3);
const max = Math.max(1, ...n);
return { tooltip: { formatter: (p) => p.value[0] + ': ' + p.value[1] + ' messages' },
  visualMap: { min: 0, max: max, show: false, inRange: { color: ['#1f2d3d', '#3fa7d6', '#f6c85f'] } },
  calendar: years.map((y, i) => ({ range: y, top: 25 + i * 150, left: 40, right: 10, cellSize: ['auto', 15],
    yearLabel: { show: true }, itemStyle: { borderWidth: 1, borderColor: '#0000' } })),
  series: years.map((y, i) => ({ type: 'heatmap', coordinateSystem: 'calendar', calendarIndex: i,
    data: data.filter((x) => x[0].startsWith(y)) })) };
"""


def echarts(title, query, js, x, y, w=12, h=10, desc=None):
    p = sql(title, query, x, y, w, h, kind="volkovlabs-echarts-panel", desc=desc)
    p["options"] = {"getOption": js.strip(), "renderer": "canvas", "editorMode": "code", "editor": {"format": "auto"}}
    return p


def text(title, content, x, y, w=24, h=3):
    return {"id": _next(), "type": "text", "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
            "options": {"mode": "markdown", "content": content}}


PERSON_VAR = {"name": "person", "label": "Person", "type": "query", "datasource": PG,
              "query": "SELECT display_name AS __text, 'p' || lpad(id::text, 3, '0') AS __value FROM persons "
                       "WHERE tracked AND NOT excluded ORDER BY display_name",
              "definition": "tracked people", "refresh": 1, "includeAll": False, "multi": False}
PEOPLE_VAR = dict(PERSON_VAR, name="people", label="People", multi=True,
                  query="SELECT display_name AS __text, 'p' || lpad(id::text, 3, '0') AS __value FROM persons "
                        "WHERE tracked AND NOT excluded ORDER BY display_name")
ANNOTATIONS = {"list": [
    {"name": "Life events", "datasource": PG, "enable": True, "iconColor": "#f6c85f",
     "target": {"rawQuery": True, "format": "table", "refId": "Anno", "editorMode": "code",
                "rawSql": "SELECT at AS time, text, kind AS tags FROM annotations WHERE kind = 'life_event' "
                          "AND $__timeFilter(at)"}},
    {"name": "Imports", "datasource": PG, "enable": False, "iconColor": "#8ab8ff",
     "target": {"rawQuery": True, "format": "table", "refId": "Imp", "editorMode": "code",
                "rawSql": "SELECT at AS time, text FROM annotations WHERE kind = 'import' AND $__timeFilter(at)"}},
]}


def dashboard(uid, title, panels, variables=(), time_from="now-2y", desc=""):
    return {"uid": uid, "title": title, "description": desc, "tags": ["tealeaves"], "editable": True,
            "schemaVersion": 39, "time": {"from": time_from, "to": "now"}, "timezone": "browser",
            "templating": {"list": list(variables)}, "annotations": ANNOTATIONS, "panels": panels,
            "links": [{"title": "tealeaves", "type": "dashboards", "tags": ["tealeaves"], "asDropdown": True}]}


def overview():
    sel = 'scope="all",person="all"'
    p = [
        stat("Messages", "SELECT count(*) FROM messages", 0, 0),
        stat("Chats analysed", "SELECT count(*) FROM chats WHERE skipped_reason IS NULL", 4, 0),
        stat("Chats skipped", "SELECT count(*) FROM chats WHERE skipped_reason IS NOT NULL", 8, 0),
        stat("People tracked", "SELECT count(*) FROM persons WHERE tracked", 12, 0),
        stat("Last import", "SELECT max(finished_at) FROM imports WHERE status = 'done'", 16, 0, w=8, unit="dateTimeFromNow"),
        prom("Messages per day, all chats", [f'tealeaves_messages_total{{{sel},period="day"}}'], 0, 4, w=24,
             legend="{{direction}}"),
        prom("People you talked to, per week", [f'tealeaves_active_contacts{{{sel},period="week"}}'], 0, 12,
             legend="contacts"),
        prom("Mood across all chats (weekly mean, -1 to 1)", [f'tealeaves_sentiment_mean{{{sel},period="week"}}'], 12, 12,
             legend="{{direction}}", minv=-1, maxv=1),
        sql("Most talked to, last 90 days", """
SELECT p.display_name AS person,
       sum(r.value) FILTER (WHERE r.metric = 'messages.sent') AS sent,
       sum(r.value) FILTER (WHERE r.metric = 'messages.received') AS received,
       max(r.period_start) FILTER (WHERE r.metric LIKE 'messages.%') AS last_active
FROM metric_rollups r JOIN persons p ON p.id = r.person_id
WHERE r.scope = 'person' AND r.period = 'day' AND r.period_start >= current_date - 90 AND NOT p.excluded
GROUP BY p.display_name ORDER BY coalesce(sum(r.value) FILTER (WHERE r.metric LIKE 'messages.%'), 0) DESC
LIMIT 20""", 0, 20, w=12, h=10),
        sql("Gone quiet: tracked people with no messages for 30+ days", """
SELECT p.display_name AS person, max(m.sent_at)::date AS last_message,
       current_date - max(m.sent_at)::date AS days_quiet
FROM persons p JOIN chats ch ON ch.counterpart_person_id = p.id JOIN messages m ON m.chat_id = ch.id
WHERE p.tracked AND NOT p.excluded GROUP BY p.display_name
HAVING max(m.sent_at) < now() - interval '30 days' ORDER BY days_quiet""", 12, 20, w=12, h=10),
    ]
    return dashboard("tealeaves-overview", "tealeaves: Overview", p,
                     desc="Volume, mood and who you talk to, across every analysed chat.")


def person():
    s = 'scope="person",person="$person"'
    p = [
        prom("Messages per day", [f'tealeaves_messages_total{{{s},period="day"}}'], 0, 0, w=24, h=7),
        prom("Who starts conversations (share started by you)", [f'tealeaves_initiation_ratio{{{s},period="week"}}'],
             0, 7, w=8, legend="you", minv=0, maxv=1, unit="percentunit"),
        prom("Share of words written by you", [f'tealeaves_word_share{{{s},period="week"}}'], 8, 7, w=8, legend="you",
             minv=0, maxv=1, unit="percentunit"),
        prom("Reply time (weekly median)", [f'tealeaves_reply_latency_median_seconds{{{s},period="week"}}'], 16, 7, w=8,
             unit="s", legend="{{direction}}",
             desc="sent = how fast you reply to them; received = how fast they reply to you"),
        prom("Mood (weekly mean, -1 to 1)", [f'tealeaves_sentiment_mean{{{s},period="week"}}'], 0, 15, w=12,
             minv=-1, maxv=1),
        prom("Style matching (how alike your function words are, 0 to 1)",
             [f'tealeaves_style_matching{{{s},period="week"}}'], 12, 15, w=12, legend="match", minv=0, maxv=1),
        echarts("Calendar of messages", f"""
SELECT m.sent_at::date AS day, count(*) AS messages FROM messages m JOIN chats ch ON ch.id = m.chat_id
WHERE ch.counterpart_person_id = {PID} GROUP BY 1 ORDER BY 1""", CALENDAR_JS, 0, 23, w=24, h=14),
        echarts("How they write (Big Five style ratings, 1 to 5)", f"""
SELECT '$person' AS who, t.key AS trait, (t.value->>'score')::float AS score
FROM findings f, jsonb_each(f.payload->'big_five') t
WHERE f.kind = 'label' AND f.superseded_by IS NULL AND f.person_id = {PID} AND jsonb_typeof(t.value) = 'object'
ORDER BY f.created_at DESC""", RADAR_JS, 0, 37, w=10, h=12,
                desc="Ratings of how this person writes to you, each with evidence. Not a personality test."),
        sql("Ratings with evidence", f"""
SELECT t.key AS rating, round((t.value->>'score')::numeric, 1) AS score,
       round((t.value->>'confidence')::numeric, 2) AS confidence, t.value->>'quote' AS example
FROM findings f, LATERAL (
  SELECT key, value FROM jsonb_each(f.payload->'big_five')
  UNION ALL SELECT key, value FROM jsonb_each(coalesce(f.payload->'communication_style', '{{}}'::jsonb))
  UNION ALL SELECT k, f.payload->k FROM unnest(ARRAY['responsiveness','politeness','self_disclosure']) k
) t
WHERE f.kind = 'label' AND f.superseded_by IS NULL AND f.person_id = {PID} AND jsonb_typeof(t.value) = 'object'
ORDER BY 1""", 10, 37, w=14, h=12),
        sql("Open loops", f"""
SELECT f.payload->>'text' AS item, f.payload->>'owner' AS owed_by, f.payload->>'status' AS status,
       f.window_end::date AS from_chat_on
FROM findings f WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.person_id = {PID}
ORDER BY f.window_end DESC NULLS LAST""", 0, 49, w=12, h=10),
        sql("Topics", f"""
SELECT f.payload->>'name' AS topic, (f.payload->>'count')::int AS sessions, f.payload->>'last_seen' AS last_seen
FROM findings f WHERE f.kind = 'topic' AND f.superseded_by IS NULL AND f.person_id = {PID}
ORDER BY 2 DESC""", 12, 49, w=12, h=10),
    ]
    return dashboard("tealeaves-person", "tealeaves: Person", p, [PERSON_VAR],
                     desc="One person: volume, balance, reply times, mood, style and what is still open.")


def compare():
    s = 'scope="person",person=~"$people"'
    p = [
        prom("Messages per week", [f'sum by (person) (tealeaves_messages_total{{{s},period="day"}})'], 0, 0, w=24,
             interval="7d", legend="{{person}}"),
        prom("Mood (weekly mean)", [f'avg by (person) (tealeaves_sentiment_mean{{{s},period="week"}})'], 0, 8,
             legend="{{person}}", minv=-1, maxv=1),
        prom("Their reply time to you", [f'tealeaves_reply_latency_median_seconds{{{s},period="week",direction="received"}}'],
             12, 8, unit="s", legend="{{person}}"),
        prom("Share of conversations you start", [f'tealeaves_initiation_ratio{{{s},period="week"}}'], 0, 16,
             legend="{{person}}", unit="percentunit", minv=0, maxv=1),
        prom("Style matching", [f'tealeaves_style_matching{{{s},period="week"}}'], 12, 16, legend="{{person}}",
             minv=0, maxv=1),
        echarts("Big Five style ratings side by side", f"""
SELECT p.display_name AS who, t.key AS trait, (t.value->>'score')::float AS score
FROM findings f JOIN persons p ON p.id = f.person_id, jsonb_each(f.payload->'big_five') t
WHERE f.kind = 'label' AND f.superseded_by IS NULL AND jsonb_typeof(t.value) = 'object'
  AND 'p' || lpad(p.id::text, 3, '0') IN ($people)""", RADAR_JS, 0, 24, w=24, h=13),
    ]
    people = dict(PEOPLE_VAR)
    return dashboard("tealeaves-compare", "tealeaves: Compare people", p, [people],
                     desc="Pick a few people and compare them on the same charts. Legend labels are pNNN ids.")


def self_dash():
    s = 'scope="self",person="self"'
    p = [
        text("About this page", "How **you** write, across everyone you talk to, and how that changes with each "
             "person. Ratings describe your writing in these chats, not who you are.", 0, 0, h=2),
        prom("Your mood when writing (weekly mean)", [f'tealeaves_sentiment_mean{{{s},period="week"}}'], 0, 2,
             legend="you", minv=-1, maxv=1),
        prom("How fast you reply (weekly median)", [f'tealeaves_reply_latency_median_seconds{{{s},period="week"}}'],
             12, 2, unit="s", legend="you"),
        prom("People you talked to", [f'tealeaves_active_contacts{{scope="all",person="all",period="month"}}'], 0, 10,
             interval="30d", legend="per month"),
        prom("Emoji per message", [f'tealeaves_emoji_rate{{{s},period="week"}}'], 12, 10, legend="you"),
        echarts("Your style ratings (1 to 5)", """
SELECT 'you' AS who, t.key AS trait, (t.value->>'score')::float AS score
FROM findings f, jsonb_each(f.payload->'big_five') t
WHERE f.kind = 'self_profile' AND f.superseded_by IS NULL AND jsonb_typeof(t.value) = 'object'""",
                RADAR_JS, 0, 18, w=10, h=12),
        sql("How you write to each person, compared with your average", """
SELECT p.display_name AS person,
       round(max(r.value) FILTER (WHERE r.metric = 'messages_sent')::numeric) AS messages_you_sent,
       round(max(r.value) FILTER (WHERE r.metric = 'msg_length_diff')::numeric, 1) AS words_per_msg_vs_avg,
       round(max(r.value) FILTER (WHERE r.metric = 'emoji_rate_diff')::numeric, 2) AS emoji_vs_avg,
       round(max(r.value) FILTER (WHERE r.metric = 'formality_diff')::numeric, 2) AS formality_vs_avg,
       round(max(r.value) FILTER (WHERE r.metric = 'style_matching_diff')::numeric, 2) AS style_match_vs_avg
FROM metric_rollups r JOIN persons p ON p.id = r.person_id
WHERE r.scope = 'self_by_person' AND r.period = 'all' AND p.tracked
GROUP BY p.display_name ORDER BY 2 DESC NULLS LAST""", 10, 18, w=14, h=12,
            desc="Positive numbers mean you do more of it with this person than you do on average."),
        sql("What you owe people", """
SELECT p.display_name AS person, f.payload->>'text' AS item, f.window_end::date AS from_chat_on
FROM findings f JOIN persons p ON p.id = f.person_id
WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL AND f.payload->>'owner' = 'me'
  AND coalesce(f.payload->>'status', 'open') = 'open'
ORDER BY f.window_end DESC NULLS LAST""", 0, 30, w=24, h=9),
    ]
    return dashboard("tealeaves-self", "tealeaves: Self", p, desc="Your own side of every conversation.")


def topics():
    p = [
        sql("Topics by person", """
SELECT p.display_name AS person, f.payload->>'name' AS topic, (f.payload->>'count')::int AS sessions
FROM findings f JOIN persons p ON p.id = f.person_id
WHERE f.kind = 'topic' AND f.superseded_by IS NULL ORDER BY 3 DESC LIMIT 200""", 0, 0, w=12, h=12),
        sql("Open loops, everyone", """
SELECT p.display_name AS person, f.payload->>'text' AS item,
       CASE f.payload->>'owner' WHEN 'me' THEN 'you' ELSE 'them' END AS owed_by,
       coalesce(f.payload->>'status', 'open') AS status, f.window_end::date AS from_chat_on
FROM findings f JOIN persons p ON p.id = f.person_id
WHERE f.kind = 'open_loop' AND f.superseded_by IS NULL ORDER BY f.window_end DESC NULLS LAST""", 12, 0, w=12, h=12),
        sql("Recent conversation summaries", """
SELECT f.window_start::date AS day, p.display_name AS person, f.payload->>'summary' AS summary,
       f.payload->>'mood' AS mood
FROM findings f LEFT JOIN persons p ON p.id = f.person_id
WHERE f.kind = 'summary' AND f.superseded_by IS NULL AND $__timeFilter(f.window_start)
ORDER BY f.window_start DESC LIMIT 100""", 0, 12, w=24, h=14,
            desc="Summaries are written by the local model from your messages and stay on this server."),
        sql("Life events", "SELECT at::date AS day, text FROM annotations WHERE kind = 'life_event' ORDER BY at DESC",
            0, 26, w=24, h=6),
    ]
    return dashboard("tealeaves-topics", "tealeaves: Topics and memory", p, time_from="now-90d",
                     desc="What you talk about, what is still open, and what each conversation was about.")


def pipeline():
    p = [
        stat("Hours since last import",
             "SELECT extract(epoch FROM now() - max(finished_at)) / 3600 FROM imports WHERE status = 'done'", 0, 0,
             w=6, unit="h"),
        stat("Jobs waiting", "SELECT count(*) FROM jobs WHERE status IN ('pending', 'running')", 6, 0, w=6),
        stat("Jobs failed", "SELECT count(*) FROM jobs WHERE status = 'failed'", 12, 0, w=6),
        stat("Waiting for your approval", "SELECT count(*) FROM jobs WHERE status = 'awaiting_approval'", 18, 0, w=6),
        prom("New messages per import", ['last_over_time(tealeaves_import_messages_new{job="tealeaves_pipeline"}[1h])'], 0, 4,
             legend="{{platform}}", interval="1h", kind="timeseries"),
        prom("Jobs pending by queue", ['last_over_time(tealeaves_jobs_pending{job="tealeaves_pipeline"}[1d])'], 12, 4,
             legend="{{queue}}", interval="1h"),
        prom("LLM tokens per day by route", ['last_over_time(tealeaves_llm_tokens_total{job="tealeaves_pipeline"}[1d])'], 0, 12,
             legend="{{route}}", interval="1h"),
        prom("Payloads sent out per day", ['last_over_time(tealeaves_outbound_payloads_total{job="tealeaves_pipeline"}[1d])'],
             12, 12, legend="{{destination}}", interval="1h"),
        prom("Anonymiser recall on the test set", ['last_over_time(tealeaves_anonymiser_recall{job="tealeaves_pipeline"}[30d])'],
             0, 20, w=8, legend="recall", unit="percentunit", minv=0, maxv=1, kind="stat", interval="1h"),
        sql("Imports", """
SELECT id, started_at, file_name, status, messages_new, messages_updated, chats_skipped, error
FROM imports ORDER BY id DESC LIMIT 20""", 8, 20, w=16, h=8),
        sql("Failed jobs", """
SELECT id, type, attempts, left(last_error, 200) AS error, finished_at FROM jobs
WHERE status = 'failed' ORDER BY id DESC LIMIT 50""", 0, 28, w=24, h=8),
    ]
    return dashboard("tealeaves-pipeline", "tealeaves: Pipeline", p, time_from="now-30d",
                     desc="Is the import and analysis pipeline healthy, and what has left the server.")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for d in (overview(), person(), compare(), self_dash(), topics(), pipeline()):
        (OUT / f"{d['uid']}.json").write_text(json.dumps(d, indent=1, ensure_ascii=False) + "\n")
        print("wrote", d["uid"])


if __name__ == "__main__":
    main()
