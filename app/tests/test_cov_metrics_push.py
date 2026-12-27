"""Pushing rollups and pipeline metrics to VictoriaMetrics (metrics/push.py), with the HTTP client faked.

Checks which series are sent (tracked people with enough messages only, never a name in a label), the
timestamps (noon of the day described, never in the future), the delete-then-write order, the pipeline gauges,
and that forgetting a person deletes only their tealeaves series. Needs DATABASE_URL (see conftest.py).
"""
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

URL = "http://vm.test:8428"
SGT = ZoneInfo("Asia/Singapore")


class FakeHTTP:
    """Stands in for httpx.Client: records every POST; status and failures can be set per path."""

    def __init__(self, status=None, raise_on=()):
        self.posts = []
        self.status = status or {}
        self.raise_on = raise_on

    def __call__(self, timeout=None):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, params=None, content=None, data=None, timeout=None):
        path = url[len(URL):]
        self.posts.append((path, params or data, content.decode() if content else None))
        if path in self.raise_on:
            raise httpx.ConnectError("down", request=httpx.Request("POST", url))
        return httpx.Response(self.status.get(path, 204), request=httpx.Request("POST", url))

    def paths(self):
        return [p for p, _params, _c in self.posts]


@pytest.fixture
def http(monkeypatch):
    from tealeaves.metrics import push
    fake = FakeHTTP()
    monkeypatch.setattr(push.httpx, "Client", fake)
    return fake


def _config(**metrics):
    from tealeaves import config as cfg
    return cfg.Config({"timezone": "Asia/Singapore",
                       "metrics": {"victoriametrics_url": URL + "/", "min_messages_for_series": 3, **metrics}})


def _person(conn, name, tracked=True, excluded=False):
    return conn.execute("INSERT INTO persons (display_name, tracked, excluded) VALUES (%s, %s, %s) RETURNING id",
                        (name, tracked, excluded)).fetchone()[0]


def _direct(conn, pid, n):
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', %s, 'direct', %s) RETURNING id""", (f"d{pid}", pid)).fetchone()[0]
    now = datetime.now(timezone.utc)
    for i in range(n):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at)
                        VALUES (%s, %s, %s, false, %s)""", (chat, f"{pid}-{i}", pid, now - timedelta(hours=i)))


def _rollup(conn, scope, pid, period, start, metric, value):
    conn.execute("""INSERT INTO metric_rollups (person_id, scope, period, period_start, metric, value)
                    VALUES (%s, %s, %s, %s, %s, %s)""", (pid, scope, period, start, metric, value))


@pytest.fixture
def people(conn):
    from tealeaves import config as cfg
    me = _person(conn, "Owner Test")
    cfg.set_state(conn, "me_person_id", me)
    ana = _person(conn, "Ana Example")          # tracked, enough messages: gets her own series
    ben = _person(conn, "Ben Example", tracked=False)  # untracked: only in the totals
    cleo = _person(conn, "Cleo Example", excluded=True)
    dan = _person(conn, "Dan Example")          # tracked but too few messages
    _direct(conn, ana, 3)
    _direct(conn, ben, 5)
    _direct(conn, cleo, 5)
    _direct(conn, dan, 2)
    return {"me": me, "ana": ana, "ben": ben, "cleo": cleo, "dan": dan}


def test_person_label_never_holds_a_name():
    from tealeaves.metrics.push import person_label
    assert person_label(None, me=1) == "all"
    assert person_label(1, me=1) == "self"
    assert person_label(7, me=1) == "p007"
    assert person_label(1234, me=1) == "p1234"


def test_only_tracked_people_with_enough_messages_get_their_own_series(conn, people):
    from tealeaves.metrics import push
    day = date(2026, 3, 2)
    for key in ("ana", "ben", "cleo", "dan"):
        _rollup(conn, "person", people[key], "day", day, "messages.sent", 4)
    _rollup(conn, "all", None, "day", day, "messages.received", 9)
    _rollup(conn, "self", people["me"], "week", day, "sentiment_mean.sent", 0.25)
    lines = push.build_lines(conn, _config())
    ana = people["ana"]
    assert any(f'person="p{ana:03d}"' in ln for ln in lines)
    for key in ("ben", "cleo", "dan"):
        assert not any(f'person="p{people[key]:03d}"' in ln for ln in lines), key
    noon = int(datetime(2026, 3, 2, 12, tzinfo=SGT).timestamp() * 1000)
    assert ('tealeaves_messages_total{direction="received",job="tealeaves_rollup",period="day",person="all",'
            f'platform="telegram",scope="all"}} 9.0 {noon}') in lines
    assert any(ln.startswith("tealeaves_sentiment_mean{") and 'person="self"' in ln and 'period="week"' in ln
               for ln in lines)
    assert not any("Example" in ln or "Owner" in ln for ln in lines)


def test_unknown_metrics_and_periods_are_not_pushed(conn, people):
    from tealeaves.metrics import push
    d = date(2026, 3, 2)
    _rollup(conn, "all", None, "week", d, "messages.sent", 5)      # messages are pushed per day only
    _rollup(conn, "all", None, "day", d, "not_a_metric", 1)
    _rollup(conn, "all", None, "quarter", d, "sessions", 3)
    _rollup(conn, "all", None, "month", d, "active_contacts", 12)  # no direction
    lines = push.build_lines(conn, _config())
    assert len(lines) == 1
    assert lines[0].startswith('tealeaves_active_contacts{job="tealeaves_rollup",period="month",person="all",')
    assert "direction" not in lines[0]


def test_a_day_in_the_future_is_stamped_now_not_later():
    from tealeaves.metrics.push import _ts_ms
    import time
    before = int(time.time() * 1000)
    ts = _ts_ms(date.today() + timedelta(days=3), SGT)
    assert before <= ts <= int(time.time() * 1000)
    assert _ts_ms(date(2025, 1, 1), SGT) == int(datetime(2025, 1, 1, 12, tzinfo=SGT).timestamp() * 1000)


def test_pipeline_lines_cover_imports_jobs_tokens_payloads_and_recall(conn):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    done_at = datetime(2026, 5, 1, 3, 0, tzinfo=timezone.utc)
    conn.execute("""INSERT INTO imports (platform, source, status, finished_at, messages_new)
                    VALUES ('telegram', 'desktop_json', 'done', %s, 42),
                           ('telegram', 'desktop_json', 'duplicate', %s, 0),
                           ('telegram', 'api', 'failed', %s, 0),
                           ('telegram', 'api', 'running', NULL, 0)""", (done_at, done_at, done_at))
    conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'summary', 'a'), ('gpu', 'summary', 'b')")
    conn.execute("""INSERT INTO llm_usage (at, route, model, prompt_tokens, completion_tokens)
                    VALUES (%s, 'local', 'm', 100, 20), (%s, 'local', 'm', NULL, 5)""", (done_at, done_at))
    conn.execute("INSERT INTO outbound_log (at, destination, payload_hash) VALUES (%s, 'mcp', 'h')", (done_at,))
    cfg.set_state(conn, "anonymiser_recall", {"recall": 0.97})
    lines = push.pipeline_lines(conn)
    text = "\n".join(lines)
    assert f'tealeaves_import_last_success_timestamp{{job="tealeaves_pipeline",platform="telegram"}} {done_at.timestamp()}' in text
    new = [ln for ln in lines if ln.startswith("tealeaves_import_messages_new")]
    assert [ln.split()[1] for ln in new] == ["0", "42"]  # done and duplicate imports, newest first; not failed
    assert 'tealeaves_jobs_pending{job="tealeaves_pipeline",queue="gpu"} 2' in text
    assert 'tealeaves_jobs_pending{job="tealeaves_pipeline",queue="cpu"} 0' in text
    (tok,) = [ln for ln in lines if ln.startswith("tealeaves_llm_tokens_total")]
    assert ' 125 ' in tok and 'route="local"' in tok
    (out,) = [ln for ln in lines if ln.startswith("tealeaves_outbound_payloads_total")]
    assert 'destination="mcp"' in out and out.split()[1] == "1"
    (rec,) = [ln for ln in lines if ln.startswith("tealeaves_anonymiser_recall")]
    assert rec.split()[1] == "0.97"
    # a recall passed in wins over the stored one; none at all means no recall line
    assert any(ln.startswith("tealeaves_anonymiser_recall") and ln.split()[1] == "0.5"
               for ln in push.pipeline_lines(conn, anonymiser_recall=0.5))
    conn.execute("DELETE FROM settings WHERE key = 'state.anonymiser_recall'")
    assert not any("recall" in ln for ln in push.pipeline_lines(conn))


def test_push_deletes_then_writes_then_refreshes(conn, people, http):
    from tealeaves.metrics import push
    _rollup(conn, "person", people["ana"], "day", date(2026, 3, 2), "words.sent", 11)
    res = push.push(conn, _config())
    assert http.paths() == ["/api/v1/admin/tsdb/delete_series", "/api/v1/import/prometheus",
                            "/api/v1/admin/tsdb/delete_series", "/api/v1/import/prometheus",
                            "/internal/force_flush", "/internal/resetRollupResultCache"]
    assert http.posts[0][1] == {"match[]": '{job="tealeaves_rollup"}'}
    assert "tealeaves_words_total" in http.posts[1][2]
    assert 'job="tealeaves_pipeline"' in http.posts[2][1]["match[]"]
    assert "tealeaves_jobs_pending" in http.posts[3][2]
    assert res["samples"] == 1 + len(http.posts[3][2].splitlines())
    assert res["rollups"] == "sent"


def test_push_without_rollups_sends_only_pipeline_metrics(conn, http):
    from tealeaves.metrics import push
    push.push(conn, _config(), rollups=False)
    assert "/api/v1/admin/tsdb/delete_series" in http.paths()
    assert all("tealeaves_rollup" not in str(p) for p in http.posts)


def test_push_is_skipped_without_a_url(conn, http):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    assert push.push(conn, cfg.Config({"metrics": {"victoriametrics_url": ""}})) == {"skipped": "no victoriametrics_url"}
    assert http.posts == []


def test_a_refused_write_raises(conn, people, http):
    from tealeaves.metrics import push
    _rollup(conn, "all", None, "day", date(2026, 3, 2), "sessions", 2)
    http.status["/api/v1/import/prometheus"] = 400
    with pytest.raises(httpx.HTTPStatusError):
        push.push(conn, _config())


def test_refresh_failures_are_harmless(conn, people, http):
    from tealeaves.metrics import push
    _rollup(conn, "all", None, "day", date(2026, 3, 2), "sessions", 2)
    http.raise_on = ("/internal/force_flush", "/internal/resetRollupResultCache")
    assert push.push(conn, _config())["rollups"] == "sent"
    assert http.paths()[-2:] == ["/internal/force_flush", "/internal/resetRollupResultCache"]


def test_an_unchanged_push_sends_only_the_pipeline_metrics_and_no_flush(conn, people, http):
    """#124: rollups that didn't change since the last push aren't deleted and sent again."""
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    _rollup(conn, "person", people["ana"], "day", date(2026, 3, 2), "words.sent", 11)
    assert push.push(conn, _config())["rollups"] == "sent"
    assert cfg.get_state(conn, push.ROLLUPS_SENT)
    http.posts.clear()
    res = push.push(conn, _config())
    assert res["rollups"] == "unchanged"
    assert http.paths() == ["/api/v1/admin/tsdb/delete_series", "/api/v1/import/prometheus",
                            "/internal/resetRollupResultCache"]
    assert 'job="tealeaves_pipeline"' in http.posts[0][1]["match[]"]
    assert res["samples"] == len(http.posts[1][2].splitlines())


@pytest.mark.parametrize("change", ["value", "new_row", "removed_row", "untracked", "timezone"])
def test_any_change_to_the_series_sends_them_again(conn, people, http, change):
    from tealeaves.metrics import push
    ana = people["ana"]
    _rollup(conn, "person", ana, "day", date(2026, 3, 2), "words.sent", 11)
    _rollup(conn, "all", None, "day", date(2026, 3, 2), "sessions", 2)
    push.push(conn, _config())
    c = _config()
    if change == "value":
        conn.execute("UPDATE metric_rollups SET value = 12 WHERE metric = 'words.sent'")
    elif change == "new_row":
        _rollup(conn, "all", None, "day", date(2026, 3, 3), "sessions", 1)
    elif change == "removed_row":
        conn.execute("DELETE FROM metric_rollups WHERE metric = 'sessions'")
    elif change == "untracked":
        conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (ana,))
    else:
        c.data["timezone"] = "Europe/London"
    http.posts.clear()
    assert push.push(conn, c)["rollups"] == "sent"
    assert http.posts[0][1] == {"match[]": '{job="tealeaves_rollup"}'}


def test_the_fingerprint_ignores_row_order_and_the_time_of_the_push(conn, people):
    from tealeaves.metrics import push
    _rollup(conn, "all", None, "day", date.today(), "sessions", 2)   # today's point is stamped with the push time
    _rollup(conn, "all", None, "day", date(2026, 3, 2), "sessions", 1)
    series = push.rollup_series(conn, _config())
    assert push.fingerprint(_config(), series) == push.fingerprint(_config(), list(reversed(series)))
    moved = [(n, lab, v, date(2026, 3, 3) if d == date(2026, 3, 2) else d) for n, lab, v, d in series]
    assert push.fingerprint(_config(), moved) != push.fingerprint(_config(), series)


def test_force_sends_unchanged_rollups(conn, people, http):
    from tealeaves.metrics import push
    _rollup(conn, "all", None, "day", date(2026, 3, 2), "sessions", 2)
    push.push(conn, _config())
    http.posts.clear()
    assert push.push(conn, _config(), force=True)["rollups"] == "sent"
    assert "/internal/force_flush" in http.paths()


def test_a_failed_push_is_sent_again_next_time(conn, people, http):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    _rollup(conn, "all", None, "day", date(2026, 3, 2), "sessions", 2)
    http.status["/api/v1/import/prometheus"] = 503
    with pytest.raises(httpx.HTTPStatusError):
        push.push(conn, _config())
    assert cfg.get_state(conn, push.ROLLUPS_SENT) is None
    http.status.clear()
    http.posts.clear()
    assert push.push(conn, _config())["rollups"] == "sent"


def test_pipeline_only_pushes_skip_the_flush(conn, http):
    from tealeaves.metrics import push
    res = push.push(conn, _config(), rollups=False)
    assert "rollups" not in res
    assert http.paths()[-1] == "/internal/resetRollupResultCache"
    assert "/internal/force_flush" not in http.paths()


def test_big_pushes_go_in_batches_of_fifty_thousand(conn, http, monkeypatch):
    from tealeaves.metrics import push
    monkeypatch.setattr(push, "build_lines", lambda conn, c, series=None: [f"m {i} 0" for i in range(50_001)])
    res = push.push(conn, _config())
    imports = [c for p, _params, c in http.posts if p == "/api/v1/import/prometheus"]
    assert [len(c.splitlines()) for c in imports[:2]] == [50_000, 1]
    assert res["samples"] >= 50_001


def test_forgetting_someone_deletes_only_their_tealeaves_series(conn, http):
    from tealeaves.metrics import push
    assert push.forget_people(_config(), [17]) == ""
    assert http.posts[0] == ("/api/v1/admin/tsdb/delete_series", {"match[]": '{job=~"tealeaves_.*",person="p017"}'},
                             None)
    assert http.paths()[1:] == ["/internal/force_flush", "/internal/resetRollupResultCache"]


def test_forgetting_someone_does_nothing_where_no_figures_were_sent(conn, http):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    assert push.forget_people(cfg.Config({"metrics": {}}), [17]) == ""
    assert http.posts == []
