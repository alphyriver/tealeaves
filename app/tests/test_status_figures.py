"""What Status says of a new install (#430): moods counted over the messages that can have one, the time left at the
pace of now, figures sent only where there is an address for them, and the time zone nobody set. Needs DATABASE_URL
(see conftest.py); skipped without it.
"""
import html
import os
import time

import httpx
import pytest

from test_cov_llm_jobs import _cfg, _seed, _summarise

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

def _status():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get("/status").text


def _moods(conn):
    from tealeaves.api import figures
    return next(s for s in figures.pipeline(conn)["steps"] if s["name"] == "Moods scored")


def test_moods_are_done_once_every_message_with_text_has_one(conn):
    from tealeaves.analysis import classifier
    chat_id, _pid = _seed(conn, sessions=2)  # eight messages with text
    for n, (body, media) in enumerate(((None, "photo"), (None, "voice_message"), ("joined", "service"))):
        conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body, media_type)
                        VALUES (%s, %s, false, now(), %s, %s)""", (chat_id, f"m{n}", body, media))
    assert _moods(conn)["pct"] == 0 and _moods(conn)["note"].startswith("0 of 8 messages with text")
    c = _cfg(analysis__classifier={"backend": "lexicon"})
    classifier.classify_pending(conn, c, limit=3)
    assert _moods(conn)["pct"] == 38 and _moods(conn)["note"].startswith("3 of 8 messages with text")
    classifier.classify_pending(conn, c)
    assert _moods(conn)["pct"] == 100 and _moods(conn)["note"] == "Every message with text"
    # one that is never scored, as its chat is kept out, doesn't hold the step back either
    other = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, excluded) VALUES
                            ('telegram', 'out', 'direct', true) RETURNING id""").fetchone()[0]
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, is_me, sent_at, body)
                    VALUES (%s, '1', false, now(), 'hello')""", (other,))
    assert _moods(conn)["pct"] == 100


def _summaries(conn, *ages, took=0, status=None, model="m"):
    """A job that saved a summary each of these many seconds ago, and took this long for the first of them. With a
    status, the job itself is there too."""
    began = max(ages, default=0) + took
    job = conn.execute("""INSERT INTO jobs (queue, type, dedupe_key, status, started_at)
                          VALUES ('gpu', 'session_summary', gen_random_uuid()::text, %s, now() - make_interval(secs => %s))
                          RETURNING id""", (status, began)).fetchone()[0] if status else None
    run = conn.execute("""INSERT INTO analysis_runs (kind, job_id, code_version, config_hash, config, started_at)
                          VALUES ('session_summary', %s, 'v', 'h', '{}', now() - make_interval(secs => %s)) RETURNING id""",
                       (job, began)).fetchone()[0]
    for age in ages:
        conn.execute("""INSERT INTO findings (kind, job_key, route, model, prompt_version, payload, run_id, created_at)
                        VALUES ('summary', gen_random_uuid()::text, 'local', %s, 'v', '{}', %s,
                                now() - make_interval(secs => %s))""", (model, run, age))


def _nothing_written(conn):
    conn.execute("DELETE FROM findings")
    conn.execute("DELETE FROM analysis_runs")
    conn.execute("DELETE FROM jobs")


def test_the_time_left_goes_by_the_pace_now_not_an_hours_average(conn):
    from tealeaves.api import figures
    assert figures._pace(conn, ["m"]) == 0
    _summaries(conn, 10, took=1200)
    assert figures._pace(conn, ["m"]) == 0  # one says little: it may be a very short conversation
    _summaries(conn, 1220, took=1200)
    assert 2.9 <= figures._pace(conn, ["m"]) <= 3.1
    _nothing_written(conn)
    # ten in the slow first part of the hour, then one every four seconds
    _summaries(conn, *range(3500, 500, -300), *range(4, 164, 4), took=300)
    assert 890 <= figures._pace(conn, ["m"]) <= 910  # the hour's average would be 50 an hour, and 18 times as long
    _nothing_written(conn)
    _summaries(conn, *range(700, 4200, 700), *range(3504, 3604, 4), took=4)
    assert figures._pace(conn, ["m"]) < 40  # a model that just got much slower: 900 an hour before


def test_the_time_left_leaves_a_pause_out(conn):
    from tealeaves.api import figures
    now, before = range(4, 44, 4), range(2700, 2800, 10)  # one every four seconds, after a pause of over 40 minutes
    _summaries(conn, *before, took=10)
    assert 350 <= figures._pace(conn, ["m"]) <= 370  # nothing for 45 minutes: paused now
    _summaries(conn, *now, took=4)
    assert 510 <= figures._pace(conn, ["m"]) <= 520  # 20 in 140 seconds of work
    _nothing_written(conn)
    for age in range(100, 7000, 400):  # other work for five minutes after each: that belongs to the pace
        _summaries(conn, age, took=100)
    assert 9 <= figures._pace(conn, ["m"]) <= 9.4


def test_the_time_left_right_after_an_outage(conn):
    """One summary before it and one after: the outage isn't the time that one summary takes (#430)."""
    from tealeaves.api import figures
    _summaries(conn, 5, took=30)
    _summaries(conn, 7000, took=30)
    assert 119 <= figures._pace(conn, ["m"]) <= 121
    _nothing_written(conn)
    for back in (4, 5008, 7012):  # two outages close together, three summaries after each
        _summaries(conn, back, back + 4, back + 8, took=4)
    assert 890 <= figures._pace(conn, ["m"]) <= 910


def test_the_time_left_knows_summaries_written_side_by_side(conn):
    """Two at once that take 15 minutes each finish together: 5 seconds, 15 minutes, 5 seconds (#430)."""
    from tealeaves.api import figures
    _summaries(conn, *range(3, 5400, 905), took=905)
    _summaries(conn, *range(8, 5400, 905), took=905)
    assert 7.9 <= figures._pace(conn, ["m"]) <= 8
    _nothing_written(conn)
    _summaries(conn, *(n for back in range(3, 9000, 900) for n in range(back, back + 5)), took=896)  # four, and a short one
    assert 19 <= figures._pace(conn, ["m"]) <= 21
    _nothing_written(conn)
    _summaries(conn, *range(0, 9000, 10))  # one every ten seconds, and a long one beside them
    _summaries(conn, 5, took=4000)
    assert 360 <= figures._pace(conn, ["m"]) <= 380


def test_the_time_left_goes_by_the_model_in_use(conn):
    from tealeaves.api import figures
    _summaries(conn, *range(10, 6000, 300), took=300, model="slow")  # a job from before the change goes on beside it
    assert figures._pace(conn, ["fast"]) == 0
    _summaries(conn, *range(0, 40, 4), took=4, model="fast")
    assert 890 <= figures._pace(conn, ["fast"]) <= 910


def test_a_summary_that_is_late_slows_the_pace_until_it_is_stuck(conn):
    from tealeaves.api import figures

    def pace(*since):
        _nothing_written(conn)
        _summaries(conn, *range(since[0], since[0] + 1200, 300), took=300, status="running")  # five minutes each
        for age in since[1:]:
            _summaries(conn, age, took=300, status="running")
        return round(figures._pace(conn, ["m"]), 1)
    assert pace(10) == pace(290) == 12
    assert pace(600) == 9.6  # four in 25 minutes
    assert pace(1700) < 6
    assert pace(1900) == 12  # not at work any more
    assert pace(600, 100) == 10.6  # five in 1,700 seconds: the one beside it isn't late
    _nothing_written(conn)
    _summaries(conn, 900, 1200, took=300)
    _summaries(conn, took=400, status="running")  # a job's first one
    assert round(figures._pace(conn, ["m"]), 1) == 10.3  # two in 700 seconds
    _nothing_written(conn)
    _summaries(conn, *range(0, 300, 10), took=10)
    _summaries(conn, took=540, status="running")  # a long one, while the others go on
    assert figures._pace(conn, ["m"]) >= 350
    conn.execute("UPDATE jobs SET started_at = now()")  # taken up again just now: its earlier run says nothing
    conn.execute("DELETE FROM findings WHERE created_at > now() - interval '200 seconds'")
    assert figures._pace(conn, ["m"]) >= 350


def test_the_pace_counts_the_time_the_model_takes(conn):
    """Through the real job: a summary is dated when it was saved, not when its transaction began, which is before the
    model is asked."""
    from test_cov_llm_jobs import FakeLLM
    from tealeaves import worker
    from tealeaves.analysis.llm_jobs import current_models
    from tealeaves.api import figures
    chat_id, _pid = _seed(conn, sessions=4)
    conn.commit()

    class Slow(FakeLLM):
        def complete_json(self, *a, **kw):
            time.sleep(0.5)
            return super().complete_json(*a, **kw)

    c = _cfg(analysis__embeddings=False)
    assert worker.run_job(conn, c, Slow(), None, "session_summary", {"chat_id": chat_id},
                          run_id=worker.start_run(conn, c, None, "session_summary"))["summarised"] == 4
    conn.commit()
    first, last = conn.execute(
        "SELECT min(created_at), max(created_at) FROM findings WHERE kind = 'summary'").fetchone()
    assert 1.5 <= (last - first).total_seconds() < 3
    assert 4 * 3600 / 4 < figures._pace(conn, current_models(c, "session_summary")) <= 4 * 3600 / 2


@pytest.mark.parametrize("place, sure, done", [("lan", True, 3), ("unknown", True, 4), ("outside", False, 4), ("outside", True, 1)])
def test_status_counts_both_kinds_while_the_place_isnt_known(conn, monkeypatch, place, sure, done):
    """Otherwise a gateway that doesn't say for a moment has every summary shown as an earlier model's (#464)."""
    from tealeaves.api import figures
    from tealeaves.privacy import gate
    chat_id, _pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id, c=_cfg(analysis__embeddings=False))
    conn.execute("UPDATE findings SET model = 'local-reader+stand-ins' WHERE id = (SELECT max(id) FROM findings WHERE kind = 'summary')")
    conn.commit()
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    monkeypatch.setattr(gate, "reader_surely_outside", lambda c: place == "outside" and sure)
    note = next(s for s in figures.pipeline(conn)["steps"] if s["name"] == "Summarised")["note"]
    assert note.startswith(f"{done} of 4") and (f"{4 - done} by an earlier model" in note) == (done < 4)


def test_the_lede_says_the_time_left(conn, monkeypatch):
    from tealeaves import jobs
    monkeypatch.setattr(jobs, "worker_runs", lambda conn: True)
    chat_id, _pid = _seed(conn, sessions=4)
    conn.execute("INSERT INTO jobs (queue, type, scope, dedupe_key) VALUES ('gpu', 'session_summary', '{}', 'k')")
    _summaries(conn, 30, 60, took=30, model="local-reader")
    conn.commit()
    assert "under an hour to go at this pace" in _status()


def test_figures_are_sent_only_where_there_is_an_address(conn, monkeypatch):
    from tealeaves import config as cfg, jobs, worker
    from tealeaves.metrics import push
    _seed(conn, sessions=2)
    c = cfg.Config.load(conn)
    assert push.address(conn, c) == "" and push.push(conn, c) == {"skipped": "no victoriametrics_url"}
    worker.h_rollups(conn, c, None, {})
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'metrics_push'").fetchone()[0] == 0
    jobs.finish(conn, jobs.enqueue(conn, "metrics_push", {}), "failed", "no such host")  # from before the upgrade
    jobs.enqueue(conn, "metrics_push", {})
    conn.commit()
    assert "Sending figures to Grafana</b> failed" in _status()
    worker._drop_pushes(conn, c)
    conn.commit()
    page = _status()
    assert "Sending figures to Grafana is off, because no address is set for them." in page and "failed" not in page

    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://127.0.0.1:9/")
    c = cfg.Config.load(conn)
    assert push.address(conn, c) == "http://127.0.0.1:9"
    worker.h_rollups(conn, c, None, {})
    worker._drop_pushes(conn, c)
    conn.commit()
    assert conn.execute("SELECT status FROM jobs WHERE type = 'metrics_push'").fetchall() == [("pending",)]
    assert "Sending figures to Grafana is off" not in _status()


def test_taking_out_an_address_of_your_own_sends_nothing(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://127.0.0.1:9")
    cfg.set_state(conn, push.ROLLUPS_SENT, "a fingerprint")
    push.settle_address(conn, cfg.Config.load(conn))
    monkeypatch.delenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL")
    push.settle_address(conn, cfg.Config.load(conn))
    assert push.address(conn, cfg.Config.load(conn)) == ""


class Servers:
    """VictoriaMetrics servers by address, in place of httpx: those in up take what is sent, the others don't answer."""

    def __init__(self, monkeypatch, *up):
        from tealeaves.metrics import push
        self.up, self.sent = set(up), []
        monkeypatch.setattr(push.httpx, "get", lambda url, timeout: self.answer("GET", url))
        monkeypatch.setattr(push.httpx, "Client", lambda timeout: self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def post(self, url, params=None, content=None, data=None, timeout=None):
        return self.answer("POST", url, params or data)

    def answer(self, method, url, params=None):
        at, path = url.split("/", 3)[2], url.split("/", 3)[3]
        request = httpx.Request(method, url)
        if at not in self.up:
            raise httpx.ConnectError("no such server", request=request)
        self.sent.append((at, path, (params or {}).get("match[]", "")))
        return httpx.Response(200, request=request)

    def forgotten(self):
        return [(at, match) for at, path, match in self.sent if path.endswith("delete_series") and "person=" in match]


STACK = "victoriametrics:8428"


@pytest.mark.parametrize("sent", ["a fingerprint", "a finished push"])
def test_an_install_that_used_the_stacks_own_address_keeps_it_until_told_otherwise(conn, monkeypatch, tmp_path, sent):
    from tealeaves import config as cfg, jobs
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)

    def start():  # as the worker does; and what Status and the jobs go by then
        push.settle_address(conn, cfg.Config.load(conn))
        return push.address(conn, cfg.Config.load(conn))

    if sent == "a fingerprint":
        cfg.set_state(conn, push.ROLLUPS_SENT, sent)
    else:  # up to 0.8.0
        jobs.finish(conn, jobs.enqueue(conn, "metrics_push", {}), "done")
    # Neither says where the figures went, and a push with nowhere to go finished too: a server has to be there.
    assert start() == "" and cfg.get_state(conn, push.USES_BUNDLED) is None
    servers.up.add(STACK)
    assert start() == push.BUNDLED
    servers.up.clear()
    assert start() == push.BUNDLED  # settled: it may be down now and then
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "")
    assert start() == ""
    monkeypatch.delenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL")
    servers.up.add(STACK)
    assert start() == ""  # told once
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{push.USES_BUNDLED}",))
    (tmp_path / "c.yaml").write_text('metrics:\n  victoriametrics_url: ""\n')
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "c.yaml"))
    assert push.address(conn, cfg.Config.load(conn)) == ""
    assert 'TEALEAVES__METRICS__VICTORIAMETRICS_URL=""' in cfg.env_lines(cfg.Config.load(conn))  # kept on a move


def test_an_install_that_never_sent_figures_doesnt_look_for_a_server(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch, STACK)
    push.settle_address(conn, cfg.Config.load(conn))
    assert push.address(conn, cfg.Config.load(conn)) == "" and servers.sent == []
    assert cfg.get_state(conn, push.USES_BUNDLED) is False


def test_a_new_address_gets_the_figures_without_an_import(conn, monkeypatch):
    from tealeaves import config as cfg, worker
    from tealeaves.metrics import push
    _seed(conn, sessions=2)
    worker.h_rollups(conn, cfg.Config.load(conn), None, {})
    assert not push.due(conn, cfg.Config.load(conn))  # no address
    servers = Servers(monkeypatch, "first:8428", "second:8428")
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://user:pw@first:8428/")
    c = cfg.Config.load(conn)
    servers.up.add("user:pw@first:8428")
    assert push.due(conn, c)
    assert push.push(conn, c)["rollups"] == "sent" and not push.due(conn, c)
    assert push.push(conn, c)["rollups"] == "unchanged"
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://second:8428")
    c = cfg.Config.load(conn)
    assert push.due(conn, c)
    assert push.push(conn, c)["rollups"] == "sent" and not push.due(conn, c)  # the same figures, at another server
    assert list(cfg.get_state(conn, push.SENT_TO)) == ["http://first:8428", "http://second:8428"]  # no password kept


def test_an_address_keeps_whose_figures_it_got(conn, monkeypatch):
    from tealeaves import config as cfg, worker
    from tealeaves.metrics import push
    _chat, pid = _seed(conn, sessions=3)
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    monkeypatch.setenv("TEALEAVES__METRICS__MIN_MESSAGES_FOR_SERIES", "1")
    servers = Servers(monkeypatch, "first:8428")
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://first:8428")
    c = cfg.Config.load(conn)
    worker.h_rollups(conn, c, None, {})
    push.push(conn, c)
    assert cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": [pid]}
    conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (pid,))
    delete = servers.post
    monkeypatch.setattr(servers, "post", lambda url, *a, **kw: httpx.Response(403, request=httpx.Request("POST", url))
                        if "delete" in url else delete(url, *a, **kw), raising=False)
    push.push(conn, c, force=True)  # the old ones couldn't be deleted first, so theirs are still there
    assert cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": [pid]}
    monkeypatch.setattr(servers, "post", delete)
    push.push(conn, c, force=True)
    assert cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": []}


def _sent(conn, **people):
    """Note that these addresses were sent these people's figures: ids, or None where nobody noted whose."""
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    cfg.set_state(conn, push.SENT_TO, {f"http://{at}:8428": ids for at, ids in people.items()})
    conn.commit()


def _left(conn):
    """Whose series are left, by address."""
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    return {at: was["ids"] for at, was in (cfg.get_state(conn, push.LEFT) or {}).items()}


def _forget(conn, name, *sent_to):
    from urllib.parse import parse_qs, urlsplit
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
    if sent_to:
        from tealeaves import config as cfg
        from tealeaves.metrics import push
        cfg.set_state(conn, push.SENT_TO, cfg.get_state(conn, push.SENT_TO) | {f"http://{at}:8428": [pid] for at in sent_to})
    conn.commit()
    res = TestClient(app).post(f"/people/{pid}/forget", data={"confirm": "forget"}, follow_redirects=False)
    assert conn.execute("SELECT forgotten_at IS NOT NULL FROM persons WHERE id = %s", (pid,)).fetchone()[0]
    return pid, parse_qs(urlsplit(res.headers["location"]).query)["msg"][0]


def test_forgetting_someone_deletes_their_figures_where_they_were_sent_before(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch, "first:8428", "second:8428")
    for at in ("first", "second"):
        monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", f"http://{at}:8428")
        push.push(conn, cfg.Config.load(conn))
    conn.commit()
    monkeypatch.delenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL")
    assert _forget(conn, "Nobody Example")[1].endswith("leave this person out.") and servers.forgotten() == []
    pid, said = _forget(conn, "Ana Example", "first", "second")
    assert [at for at, _ in servers.forgotten()] == ["first:8428", "second:8428"]
    assert f'person="p{pid:03d}"' in servers.forgotten()[0][1] and said.endswith("leave this person out.")
    servers.up.remove("first:8428")
    pid, said = _forget(conn, "Ben Example", "first", "second")
    assert servers.forgotten()[-1][0] == "second:8428"
    assert "Still there: their figures" in said and "http://first:8428 didn't answer" in said and "second" not in said
    assert f'{{job=~"tealeaves_.*",person="p{pid:03d}"}}' in said and "Ben" not in said


@pytest.mark.parametrize("selected", [True, False])
def test_figures_left_after_a_merge_are_said_once_and_asked_for_again(conn, monkeypatch, selected):
    """Someone merged away has no page any more, so nobody could ask for their figures later."""
    from fastapi.testclient import TestClient
    from tealeaves import config as cfg, worker
    from tealeaves.api.app import app
    from tealeaves.metrics import push
    servers = Servers(monkeypatch, "first:8428")
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://first:8428")
    push.push(conn, cfg.Config.load(conn))
    monkeypatch.delenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL")
    keep, gone, third = (conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (n,)).fetchone()[0]
                         for n in ("Ann Example", "Ann E", "Ann Ex"))
    _sent(conn, first=[keep, gone])
    servers.up.clear()
    client = TestClient(app)
    if selected:
        page = client.post("/people/merge", data={"id": [keep, gone], "keep": keep, "back": ""}).text
    else:
        page = client.post(f"/people/{keep}/merge/{gone}").text
    page = html.unescape(page)
    assert "Merged into" in page and "Still there: " in page and "http://first:8428 didn't answer or refused" in page
    assert f'person="p{gone:03d}"' in page
    if selected:  # in the note that the browser goes to, and not above it as well
        assert page.count("Still there: ") == 1 and "Still there: " in page.split('id="done"', 1)[1].split("</div>", 1)[0]
    assert _left(conn) == {"http://first:8428": [gone]}
    conn.rollback()
    # the third one never had figures there: nothing is asked or said again
    page = html.unescape(client.post("/people/merge", data={"id": [keep, third], "keep": keep, "back": ""}).text)
    assert "Merged into" in page and "Still there" not in page
    ben, said = _forget(conn, "Ben Example", "first")
    assert f'person="p{ben:03d}"' in said and f"p{gone:03d}" not in said  # hers were said once
    servers.up.add("first:8428")
    conn.commit()
    worker.h_rollups(conn, cfg.Config.load(conn), None, {})  # figures are counted again after each of these
    assert f'person=~"p{gone:03d}|p{ben:03d}"' in servers.forgotten()[-1][1]
    assert _left(conn) == {}


def test_nothing_is_kept_or_said_of_an_address_that_no_push_got_to(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    Servers(monkeypatch, "first:8428")
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://frist:8428")  # a typing mistake
    c = cfg.Config.load(conn)
    with pytest.raises(httpx.ConnectError):
        push.push(conn, c)
    conn.rollback()
    assert "Still there" not in _forget(conn, "Ana Example")[1]  # before any push got anywhere
    _sent(conn, first=[8])
    assert push.forget_people(c, [7, 8]) == ""
    assert _left(conn) == {} and cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": []}


def test_figures_left_are_asked_for_again_wherever_they_are(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://user:pw@second:8428")
    c = cfg.Config.load(conn)
    _sent(conn, first=[7, 8, 9, *range(100, 121)], second=[9])
    said = push.forget_people(c, list(range(100, 121)))
    assert "the series that the api container's log names" in said and "p100" not in said
    said = push.forget_people(c, [7])  # only its own series, as the others were said before
    assert "Still there: their figures for" in said and 'delete the series {job=~"tealeaves_.*",person="p007"} in it' in said
    said = push.forget_people(c, [9])  # by difference: another one at the same time doesn't take 7 away
    assert "http://second:8428 and http://first:8428 didn't answer" in said and "pw" not in said
    assert _left(conn) == {"http://first:8428": [7, 9, *range(100, 121)], "http://second:8428": [9]}
    assert cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": [8], "http://second:8428": []}
    conn.rollback()
    push.ask_again(conn, c)
    assert len(_left(conn)) == 2
    servers.up |= {"first:8428", "user:pw@second:8428"}  # the password of the address in the settings is used
    push.ask_again(conn, c)
    assert [at for at, _ in servers.forgotten()] == ["first:8428", "user:pw@second:8428"]
    assert "p007" in servers.forgotten()[0][1] and "p007" not in servers.forgotten()[1][1]
    assert _left(conn) == {}


@pytest.mark.parametrize("answers", [True, False])
def test_someone_forgotten_while_a_push_is_on_its_way(conn, monkeypatch, answers):
    """The figures are noted before they go out, and the next count deletes those of people gone since."""
    from tealeaves import config as cfg, worker
    from tealeaves.metrics import push
    _chat, pid = _seed(conn, sessions=3)
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (pid,))
    monkeypatch.setenv("TEALEAVES__METRICS__MIN_MESSAGES_FOR_SERIES", "1")
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://first:8428")
    c = cfg.Config.load(conn)
    worker.h_rollups(conn, c, None, {})
    servers = Servers(monkeypatch, "first:8428")
    noted = []

    def post(url, params=None, content=None, data=None, timeout=None):
        if "import" in url and not noted:
            noted.append(cfg.get_state(conn, push.SENT_TO))
            conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (pid,))
            push._keep_left(conn, "http://first:8428", {pid}, [])  # deleted, before the figures land
        if not answers and data and "person=" in data["match[]"]:
            return httpx.Response(500, request=httpx.Request("POST", url))
        return servers.answer("POST", url, params or data)
    monkeypatch.setattr(servers, "post", post, raising=False)
    push.push(conn, c)
    assert noted == [{"http://first:8428": [pid]}] == [cfg.get_state(conn, push.SENT_TO)]
    push.ask_again(conn, c)
    assert cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": []}
    if answers:
        assert [m for _at, m in servers.forgotten()] == [push.forget_selector([pid])]
    assert _left(conn) == ({} if answers else {"http://first:8428": [pid]})
    if not answers:  # a server that never comes back isn't asked for good
        was = cfg.get_state(conn, push.LEFT)["http://first:8428"]
        cfg.set_state(conn, push.LEFT, {"http://first:8428": {**was, "at": was["at"] - 31 * 86400}})
        servers.sent.clear()
        push.ask_again(conn, c)
        assert _left(conn) == {} and servers.sent == []


def test_the_stacks_own_may_have_figures_from_before_when_it_is_set_later(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    Servers(monkeypatch)
    cfg.set_state(conn, push.SENT_TO, {"http://own:8428": [4]})
    cfg.set_state(conn, push.MAYBE_BUNDLED, True)
    push._note_sent(conn, push.BUNDLED, {5})
    assert cfg.get_state(conn, push.SENT_TO) == {"http://own:8428": [4], push.BUNDLED: None}
    push._note_sent(conn, push.BUNDLED, set(), cleared=True)
    push._note_sent(conn, push.BUNDLED, {5})
    assert cfg.get_state(conn, push.SENT_TO)[push.BUNDLED] == [5]


def test_a_push_that_is_refused_leaves_the_note_as_it_was(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)

    def refused(url, **kw):
        return httpx.Response(404, request=httpx.Request("POST", url))
    monkeypatch.setattr(servers, "post", refused, raising=False)
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://first:8428")
    c = cfg.Config.load(conn)
    for before in (None, {"http://second:8428": [4]}, {"http://first:8428": [4]}, {"http://first:8428": None}):
        cfg.set_state(conn, push.SENT_TO, before)
        conn.commit()
        with pytest.raises(httpx.HTTPStatusError):
            push._send(conn, servers, "http://first:8428", ["m 1"], {4, 5})
        assert cfg.get_state(conn, push.SENT_TO) == before
    with pytest.raises(httpx.HTTPStatusError):
        push.push(conn, c)


def test_a_push_that_replaces_the_figures_ends_what_was_left_there(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://first:8428")
    c = cfg.Config.load(conn)
    _sent(conn, first=[7, 8])
    push.forget_people(c, [7])
    assert _left(conn) == {"http://first:8428": [7]}
    servers.up.add("first:8428")
    push.push(conn, c)
    assert _left(conn) == {} and cfg.get_state(conn, push.SENT_TO) == {"http://first:8428": []}


@pytest.mark.parametrize("proof, said", [("a finished push", False), ("a fingerprint", True)])
def test_a_finished_push_is_no_proof_where_the_address_is_set_to_nothing(conn, monkeypatch, proof, said):
    """Up to 0.12.0 a push with nowhere to go finished too, so such an install may never have sent anything."""
    from tealeaves import config as cfg, jobs
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)
    jobs.finish(conn, jobs.enqueue(conn, "metrics_push", {}), "done")
    if proof == "a fingerprint":
        cfg.set_state(conn, push.ROLLUPS_SENT, proof)
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "")
    assert ("Still there" in _forget(conn, "Ana Example")[1]) is said
    servers.up.add(STACK)  # when it answers it is asked all the same
    _forget(conn, "Ben Example")
    assert [at for at, _ in servers.forgotten()] == [STACK]


def test_a_push_that_stops_on_the_way_is_remembered_too(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "http://first:8428")

    def stops(error):
        with pytest.raises(type(error)):
            push.push(conn, cfg.Config.load(conn))
        conn.rollback()
        return cfg.get_state(conn, push.SENT_TO)

    assert stops(httpx.ConnectError("")) is None  # a mistyped address: nothing ever got there
    servers.up.add("first:8428")

    def slow(url, params=None, content=None, data=None, timeout=None):
        if "import" in url:
            raise httpx.ReadTimeout("no answer yet")
        if "delete" in url:  # so what was there before stays too
            return httpx.Response(403, request=httpx.Request("POST", url))
        return servers.answer("POST", url, params or data)
    monkeypatch.setattr(servers, "post", slow, raising=False)
    assert stops(httpx.ReadTimeout("")) == {"http://first:8428": []}


@pytest.mark.parametrize("url", ["", "http://own:8428"])
def test_figures_from_before_addresses_were_noted_are_looked_for_at_the_stacks_own(conn, monkeypatch, url):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch, STACK, "own:8428")
    cfg.set_state(conn, push.ROLLUPS_SENT, "a fingerprint")
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", url)
    assert "Still there" not in _forget(conn, "Ana Example")[1]
    assert [at for at, _ in servers.forgotten()] == (["own:8428"] if url else []) + [STACK]
    servers.up.remove(STACK)
    # with an address of your own nothing says that the stack's was ever used, and without one it may have been
    assert ("Still there" in _forget(conn, "Ben Example")[1]) is (not url)
    if url:  # noted from now on, and the stack's own, down at the time, is still looked for
        push.push(conn, cfg.Config.load(conn))
        conn.commit()
        assert cfg.get_state(conn, push.SENT_TO) == {url: []}
        servers.up.add(STACK)
        servers.sent.clear()
        assert "Still there" not in _forget(conn, "Cat Example")[1]
        assert [at for at, _ in servers.forgotten()] == ["own:8428", STACK]


def test_many_people_at_once_are_asked_for_in_batches(conn, monkeypatch):
    """A big group's members in one address were refused before they were sent, and so was every later request."""
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)
    c = cfg.Config({"metrics": {"victoriametrics_url": "http://first:8428"}})
    _sent(conn, first=None)  # an earlier version didn't note whose
    assert push.forget_people(c, []) == ""
    assert '{job=~"tealeaves_.*",person=~"p003|p014"}' in push.forget_people(c, [3, 14])
    everyone = list(range(100, 9100))
    many = push.forget_people(c, everyone)
    assert len(many) < 300 and "the api container's log names" in many
    servers.up.add("first:8428")
    tries = []

    def post(url, params=None, content=None, data=None, timeout=None):
        if "delete" in url:
            assert params is None and len(data["match[]"]) < 8000
            tries.append(data["match[]"])
            if len(tries) == 2:
                return httpx.Response(400, request=httpx.Request("POST", url))
        return servers.answer("POST", url, params or data)
    monkeypatch.setattr(servers, "post", post, raising=False)
    conn.rollback()
    push.ask_again(conn, c)
    assert len(tries) == 19 and "p9099" in tries[-1]  # with the two from before
    assert _left(conn) == {"http://first:8428": everyone[498:998]}


def test_an_address_that_doesnt_answer_is_asked_once(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    servers, tries = Servers(monkeypatch), []
    monkeypatch.setattr(servers, "post", lambda url, **kw: tries.append(url) or servers.answer("POST", url), raising=False)
    _sent(conn, first=None)
    assert "Still there" in push.forget_people(cfg.Config({}), list(range(2, 2000))) and len(tries) == 1


def test_a_failed_look_at_the_database_still_says_what_is_left(conn, monkeypatch):
    from tealeaves import config as cfg
    from tealeaves.metrics import push

    def down():
        raise OSError("the database restarts")
    monkeypatch.setattr(push.db, "tx", down)
    assert "Still there" in push.forget_people(cfg.Config({}), [3])


def test_the_worker_waits_for_a_server_that_starts_after_it(conn, monkeypatch):
    from tealeaves import config as cfg, jobs, worker
    from tealeaves.metrics import push
    servers = Servers(monkeypatch)
    _seed(conn, sessions=2)
    cfg.set_state(conn, push.ROLLUPS_SENT, "a fingerprint")
    worker.h_rollups(conn, cfg.Config.load(conn), None, {})
    waiting = "SELECT count(*) FROM jobs WHERE type = 'metrics_push' AND status = 'pending'"
    jobs.enqueue(conn, "metrics_push", {})
    worker._settle_figures(conn, cfg.Config.load(conn))
    worker._drop_pushes(conn, cfg.Config.load(conn))
    assert conn.execute(waiting).fetchone()[0] == 1  # not decided yet, so it stays
    servers.up.add(STACK)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    monkeypatch.setattr(worker.time, "sleep", lambda s: None)
    monkeypatch.setattr(worker.gate, "record_place", lambda conn, c: None)
    long_ago = {"budget_checked": 0.0, "embedding_checked": time.time(), "started": time.time() - 3600}
    monkeypatch.setattr(worker.jobs, "claim", lambda *a: None)
    worker._pass("cpu", conn, True, False, dict(long_ago))
    assert push.address(conn, cfg.Config.load(conn)) == ""  # looked for long enough; the next import looks again
    worker._pass("cpu", conn, True, False, {**long_ago, "started": time.time()})
    assert push.address(conn, cfg.Config.load(conn)) == push.BUNDLED
    assert conn.execute(waiting).fetchone()[0] == 1


def test_status_says_that_times_are_in_utc_until_a_zone_is_set(conn, monkeypatch):
    said = "Every date and time is in UTC, because no time zone is set."
    assert said in _status()  # before the first import too
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "Europe/Berlin")
    assert said not in _status()
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "UTC")  # chosen
    assert said not in _status()
    from tealeaves import config as cfg
    assert "TEALEAVES__TIMEZONE=UTC" in cfg.env_lines(cfg.Config.load(conn))  # and kept on a move to .env
    monkeypatch.setenv("TEALEAVES__TIMEZONE", "")
    assert said in _status()


@pytest.mark.parametrize("address, kept", [
    ("http://user:pw@vm:8428", "http://vm:8428"), ("HTTPS://user:p@w@vm", "HTTPS://vm"),
    ("user:pw@vm:8428", "vm:8428"), ("user:p//w@vm:8428", "vm:8428"), ("htp://user:pw@vm", "vm"),
    ("vm:8428", "vm:8428"), ("http://vm:8428", "http://vm:8428")])
def test_an_address_is_kept_and_shown_without_its_password(address, kept):
    from tealeaves import logs
    assert logs.plain_address(address) == kept


def test_a_failed_delete_shows_no_password_of_an_address_without_http(conn, monkeypatch, caplog):
    from tealeaves import config as cfg
    from tealeaves.metrics import push
    monkeypatch.setenv("TEALEAVES__METRICS__VICTORIAMETRICS_URL", "user:hush@vm:8428")
    cfg.set_state(conn, push.SENT_TO, {"vm:8428": [7]})
    conn.commit()
    note = push.forget_people(cfg.Config.load(conn), [7])
    assert "vm:8428" in note and "vm:8428" in caplog.text and "hush" not in f"{note}{caplog.text}{cfg.get_state(conn, push.LEFT)}"
