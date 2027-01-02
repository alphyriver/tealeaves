"""Another reading or search model behind the same name (#393, #411): the pages name both, say what is made again and how
much is left, and the summaries are made again only when the owner asks. The gateway and the model server are replaced by
what they say; needs DATABASE_URL (see conftest.py).
"""
import html
import os
import re

import pytest

from test_cov_llm_jobs import FakeLLM, _cfg, _ctx, _seed
from test_embedding_models import NEW, Embedder

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
OLD, OTHER = "ollama_chat/reader:14b", "openai/another-reader"


class Gateway:
    """Which model is behind local-reader, and the revision its server gives; the worker's look records it."""

    def __init__(self, conn, monkeypatch):
        from tealeaves import runs
        self.conn, self.model, self.revision = conn, OLD, None
        monkeypatch.setattr(runs, "litellm_routes", lambda c: self.model and [{"alias": "local-reader", "model": self.model}])
        monkeypatch.setattr(runs, "model_server_models", lambda c: self.revision and {
            "kind": "ollama", "models": {self.model.split("/")[1]: self.revision}})
        self.put(OLD)

    def put(self, model, revision=None):
        from tealeaves.privacy import gate
        self.model, self.revision = model, revision
        gate.record_reader(self.conn, _cfg())
        self.conn.commit()

    def work(self, scope, llm=None, c=None):
        """The summary job as the worker runs it, with a run that records the model."""
        from tealeaves import worker
        from tealeaves.analysis import llm_jobs
        run = worker.start_run(self.conn, c or _cfg(), None, "session_summary")
        res = llm_jobs.job_session_summary(_ctx(self.conn, llm=llm, c=c, run_id=run), scope)
        self.conn.commit()
        return res.get("summarised", 0)


@pytest.fixture
def gateway(conn, monkeypatch):
    return Gateway(conn, monkeypatch)


@pytest.fixture
def chat(conn, gateway):
    chat_id, _pid = _seed(conn, sessions=4)
    assert gateway.work({"chat_id": chat_id}) == 4
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return chat_id


def _by(conn):
    """How many current summaries each model wrote."""
    return dict(conn.execute("""SELECT r.reader_model, count(*) FROM findings f JOIN analysis_runs r ON r.id = f.run_id
                                WHERE f.kind = 'summary' AND f.superseded_by IS NULL GROUP BY 1""").fetchall())


def _asked(conn):
    return [s for (s,) in conn.execute("SELECT scope FROM jobs WHERE type = 'session_summary' AND scope ? 'again' ORDER BY id")]


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _words(text):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", text)).split())


def _page(path):
    return _words(_client().get(path).text)


def _switch(conn, c=None):
    from tealeaves import model_switch
    return model_switch.reading(conn, c or _cfg())


def test_a_switch_of_the_reader_is_said_and_nothing_is_made_again_by_itself(conn, gateway, chat):
    assert "model changed" not in _page("/status") + _page("/settings/models")
    gateway.put(OTHER)
    for path in ("/status", "/settings/models"):
        page = _page(path)
        assert "The reading model changed from reader:14b to another-reader." in page
        assert "4 conversations show a summary by the earlier model. None of them is made again unless you choose it, which would take a few minutes." in page
    assert "Search index: stays." in page and "Moods, counts and saved answers: stay." in page
    assert gateway.work({"chat_id": chat}) == 0 and _by(conn) == {OLD: 4}  # the next import's job leaves them
    assert not _asked(conn)


def test_the_owner_is_told_how_many_and_how_long_before_they_are_made_again(conn, gateway, chat):
    gateway.put(OTHER)
    client = _client()
    page = _words(client.post("/settings/models/again").text)
    assert "Summaries by reader:14b, made again with another-reader" in page
    assert "4 conversations get a new summary, a few minutes on your own model." in page
    assert "another-reader may be faster or slower" in page and "Nothing starts until you confirm." in page
    assert not _asked(conn)
    res = client.post("/settings/models/again", data={"confirmed": "1"}, follow_redirects=False)
    assert "1+chat+are+being+made+again" in res.headers["location"]
    scope, = _asked(conn)
    assert scope == {"chat_id": chat, "again": [OTHER, None]}
    assert "4 conversations still show a summary by the earlier model. They are being made again" in _page("/status")
    assert "Make the summaries again" not in _page("/settings/models")
    assert "already" in client.post("/settings/models/again", data={"confirmed": "1"}, follow_redirects=False).headers["location"]
    assert len(_asked(conn)) == 1

    assert gateway.work(scope) == 4 and _by(conn) == {OTHER: 4}
    assert conn.execute("SELECT min(priority) FROM jobs WHERE type = 'embed_sessions'").fetchone()[0] == 95
    assert {"open_loops", "topics", "person_labels"} <= {t for (t,) in conn.execute("SELECT type FROM jobs")}
    assert _switch(conn) is None and "model changed" not in _page("/status")
    assert "No+summary+is+left" in client.post("/settings/models/again", follow_redirects=False).headers["location"]


def test_an_old_summary_stays_with_its_models_name_until_the_new_one_is_there(conn, gateway, chat):
    gateway.put(OTHER)
    sids = [s for (s,) in conn.execute("SELECT id FROM sessions ORDER BY started_at")]

    class FailsOnce(FakeLLM):
        def complete_json(self, job_type, messages, schema, route="local", **kw):
            from tealeaves.llm import LLMError
            if job_type == "session_summary" and not self.calls:
                self.calls.append(None)
                raise LLMError("no valid answer")
            return super().complete_json(job_type, messages, schema, route)
    assert gateway.work({"chat_id": chat, "again": [OTHER, None]}, llm=FailsOnce()) == 3
    assert _switch(conn)["left"] == 1  # still counted, and still there
    assert "written by your own model (reader:14b)." in _page(f"/conversations/{sids[0]}")
    assert "written by your own model (another-reader)." in _page(f"/conversations/{sids[1]}")


def test_the_rest_after_slow_answers_is_still_what_was_asked_for(conn, gateway, chat):
    from tealeaves.llm import ModelTooSlow
    gateway.put(OTHER)

    class Slow(FakeLLM):
        def complete_json(self, job_type, messages, schema, route="local", **kw):
            if job_type == "session_summary" and len(self.calls) in (1, 2):
                self.calls.append(None)
                raise ModelTooSlow("too slow", server_up=True)
            return super().complete_json(job_type, messages, schema, route)
    asked = {"chat_id": chat, "again": [OTHER, None]}
    assert gateway.work(asked, llm=Slow()) == 1
    assert conn.execute("SELECT scope, priority FROM jobs WHERE scope ? 'rest'").fetchall() == [({**asked, "rest": True}, 96)]
    assert gateway.work({**asked, "rest": True}) == 1 and _by(conn) == {OLD: 2, OTHER: 2}


def test_with_the_old_model_back_the_jobs_that_are_left_change_nothing(conn, gateway, chat):
    from tealeaves import model_switch
    gateway.put(OTHER)
    model_switch.make_again(conn, _cfg())
    scope, = _asked(conn)
    gateway.put(OLD)
    assert _switch(conn) is None
    assert gateway.work(scope) == 0 and _by(conn) == {OLD: 4}
    gateway.put(OTHER)
    conn.execute("UPDATE sessions SET content_hash = 'changed' WHERE id = (SELECT min(id) FROM sessions)")
    assert gateway.work({"chat_id": chat}) == 1  # a changed conversation, by the other model
    gateway.put(OLD)
    now = _switch(conn)
    assert (now["old"], now["new"], now["left"], now["running"]) == (["another-reader"], "reader:14b", 1, False)


def test_other_weights_are_another_model_and_what_isnt_known_is_not(conn, gateway):
    chat_id, _pid = _seed(conn, sessions=2)
    gateway.put(OLD, "aaaa")
    gateway.work({"chat_id": chat_id})
    gateway.put(OLD, "bbbb")
    now = _switch(conn)
    assert now["left"] == 2 and now["old"] == ["an earlier version of reader:14b"] and now["new"] == "reader:14b"
    assert gateway.work({"chat_id": chat_id, "again": [OLD, "aaaa"]}) == 0  # asked for with weights that are gone
    conn.execute("UPDATE analysis_runs SET reader_revision = NULL")
    assert _switch(conn) is None
    conn.execute("UPDATE analysis_runs SET reader_model = NULL")
    gateway.put(OTHER)
    assert _switch(conn) is None


def test_a_job_goes_by_the_workers_record_while_the_gateway_doesnt_say(conn, gateway, chat):
    gateway.put(OTHER)
    gateway.model = None  # the run can't tell, and its call would find the gateway down
    assert gateway.work({"chat_id": chat, "again": [OTHER, None]}) == 4


def test_only_summaries_your_own_model_would_write_now_are_offered(conn, gateway, chat):
    from tealeaves import config as cfg, model_switch
    from tealeaves.privacy import gate
    gateway.put(OTHER)
    assert _switch(conn, _cfg(analysis__routes={"session_summary": "outside"}, analysis__outside={"enabled": True})) is None
    assert _switch(conn, _cfg(analysis__models={"local": "a-reader-of-mine"})) is None  # nothing read about that name yet
    conn.execute("UPDATE persons SET tracked = false")
    assert _switch(conn) is None and model_switch.make_again(conn, _cfg()) == 0
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{gate.READER_KEY}",))
    assert model_switch.make_again(conn, _cfg()) == 0
    model_switch.keep(conn, _cfg())
    assert cfg.get_state(conn, model_switch.KEPT) is None


def test_keeping_them_quiets_status_until_there_is_another_model(conn, gateway, chat):
    gateway.put(OTHER)
    res = _client().post("/settings/models/keep", follow_redirects=False)
    assert res.headers["location"].startswith("/status?msg=")
    assert "reading model changed" not in _page("/status") and "reading model changed" in _page("/settings/models")
    gateway.put("openai/a-third")
    assert "The reading model changed from reader:14b to a-third." in _page("/status")


def test_the_time_goes_by_the_new_models_own_pace_and_the_hours_set(conn, gateway, chat):
    from tealeaves import config as cfg
    gateway.put(OTHER)
    gateway.work({"chat_id": chat})
    run = conn.execute("SELECT max(id) FROM analysis_runs").fetchone()[0]
    for n in range(12):
        conn.execute("""INSERT INTO llm_usage (at, route, model, job_type, run_id)
                        VALUES (now() - make_interval(secs => %s), 'local', 'local-reader', 'session_summary', %s)""", (n * 300, run))
    cfg.set_ui_setting(conn, "analysis.llm_hours", "01:00-01:10")
    conn.commit()
    now = _switch(conn)
    assert now["own_pace"] and now["each"] == 300 and now["takes"] == "about 20 minutes"
    page = _words(_client().post("/settings/models/again").text)
    assert "faster or slower" not in page and "this takes about 2 days" in page


def test_a_reader_outside_your_network_reads_stand_ins_then_too(conn, gateway, chat, monkeypatch):
    from tealeaves.privacy import gate
    gateway.put(OTHER)
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    assert "reads stand-ins for the names the app finds, but a name can be missed" in _words(_client().post("/settings/models/again").text)


def test_a_user_who_only_reads_sees_the_switch_without_its_actions(conn, gateway, chat, monkeypatch):
    from conftest import SIGNED_IN
    from tealeaves.api import signin
    gateway.put(OTHER)
    monkeypatch.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
    page = _page("/status")
    assert "The reading model changed" in page and "Keep the summaries as they are" not in page and "See what changes" not in page


def test_a_switch_of_the_search_model_says_what_is_left_until_the_index_is_whole(conn, gateway, chat, monkeypatch):
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import gate
    ctx = _ctx(conn, llm=Embedder())
    llm_jobs.job_embed_sessions(ctx, {})
    assert "search model changed" not in _page("/status")
    ctx.llm.model = NEW
    from tealeaves import embedding
    embedding.resolve(conn, ctx.llm)
    for path in ("/status", "/settings/models"):
        page = _page(path)
        assert "The search model changed from bge-m3 to another-embedder." in page
        assert "4 conversations still have to be indexed again. That happens by itself, in the background." in page
    assert "Summaries, topics, ratings and saved answers: stay." in page
    with monkeypatch.context() as m:
        m.setattr(gate, "embedding_refused", lambda conn, c: "outside")
        assert "That waits until text may be sent to the new model." in _page("/settings/models")
    monkeypatch.setattr(llm_jobs, "INDEX_AT_ONCE", 3)
    llm_jobs.job_embed_sessions(ctx, {})
    assert "1 conversation still has to be indexed again." in _page("/status")
    llm_jobs.job_embed_sessions(ctx, {})
    assert "search model changed" not in _page("/status")


def test_models_are_named_so_that_they_can_be_told_apart():
    from tealeaves.model_switch import names
    assert names(["ollama/a:1", "openai/b"], "openai/c") == (["a:1", "b"], "c")
    assert names(["ollama/a"], "ollama_chat/a") == (["ollama/a"], "ollama_chat/a")
    assert names(["ollama/a", "openai/b"], "ollama/a") == (["an earlier version of a", "b"], "a")
    assert names(["openai/a and openai/b"], "openai/c") == (["a and b"], "c")


def test_the_upgrade_reads_the_model_of_earlier_runs_from_their_own_record(conn):
    from importlib import resources

    from psycopg.types.json import Jsonb
    lists = [([{"alias": "local-reader", "model": OLD}, {"alias": "local-embed", "model": "ollama/x"}], {}, OLD),
             ([{"alias": "mine", "model": "openai/b"}, {"alias": "mine", "model": "openai/a"}],
              {"analysis": {"models": {"local": "mine"}}}, "openai/a and openai/b"),
             ([{"alias": "local-embed", "model": "ollama/x"}], {}, None), (None, {}, None)]
    for routes, conf, _model in lists:
        conn.execute("""INSERT INTO analysis_runs (kind, code_version, config_hash, config, models)
                        VALUES ('session_summary', 'c', 'h', %s, %s)""", (Jsonb(conf), Jsonb({"litellm": routes})))
    sql = resources.files("tealeaves.migrations").joinpath("058_run_reader.sql").read_text()
    conn.execute(sql[sql.index("UPDATE analysis_runs"):])
    assert [m for (m,) in conn.execute("SELECT reader_model FROM analysis_runs ORDER BY id")] == [m for *_x, m in lists]


# ---------------------------------------------------------------- from the review of #546

def _set(conn, **settings):
    from tealeaves import config as cfg
    for key, value in settings.items():
        cfg.set_ui_setting(conn, key.replace("__", "."), value)
    conn.commit()


def test_what_goes_to_the_outside_model_with_them_is_said_with_its_cost(conn, gateway, chat, monkeypatch):
    from tealeaves.privacy import gate
    gateway.put(OTHER)
    assert "cost money" not in _page("/settings/models") + _words(_client().post("/settings/models/again").text)
    _set(conn, analysis__outside__enabled=True, analysis__routes__topics="outside", analysis__routes__person_labels="outside",
         analysis__routes__self_profile="outside")
    said = "Topics and ratings of 1 person, and your own profile, go to the outside model, as you chose under Sharing. That can cost money."
    for page in (_page("/settings/models"), _words(_client().post("/settings/models/again").text)):
        assert said in page
    _set(conn, analysis__routes__topics="local", analysis__routes__person_labels="local")
    assert "Your own profile goes to the outside model, as you chose" in _page("/settings/models")
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    assert "Each request can cost money" in _words(_client().post("/settings/models/again").text)


def test_a_job_left_over_when_the_old_model_is_back_queues_nothing(conn, gateway, chat):
    gateway.put(OTHER)
    gateway.put(OLD)
    from tealeaves import worker
    from tealeaves.analysis import llm_jobs
    scope = {"chat_id": chat, "again": [OTHER, None]}
    run = worker.start_run(conn, _cfg(), None, "session_summary")
    assert "skipped" in llm_jobs.job_session_summary(_ctx(conn, run_id=run), scope)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    llm_jobs.job_session_summary(_ctx(conn, run_id=run), {**scope, "rest": True})  # what was made waits for its steps
    assert conn.execute("SELECT priority FROM jobs WHERE type = 'topics'").fetchone()[0] == 60


def test_summaries_a_reader_outside_makes_again_by_itself_are_not_said_to_stay(conn, gateway, chat, monkeypatch):
    from tealeaves import config as cfg, model_switch
    from tealeaves.privacy import gate
    gateway.put(OTHER)
    client = _client()
    client.post("/settings/models/keep")
    assert "reading model changed" not in _page("/status")
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    page = _page("/status")
    assert "They are made again without asking, the next time messages are imported for their chat, because the new model counts as outside your network and reads stand-ins." in page
    assert "unless you choose it" not in page and "Keep the summaries as they are" not in page
    assert "made again at the next import, or when you choose it" in _page("/settings/models")
    conn.execute("DELETE FROM settings WHERE key = %s", (f"state.{model_switch.KEPT}",))
    conn.commit()
    assert "can%27t+all+be+kept" in client.post("/settings/models/keep", follow_redirects=False).headers["location"]
    assert cfg.get_state(conn, model_switch.KEPT) is None
    conn.execute("UPDATE findings SET model = 'local-reader+stand-ins' WHERE id > (SELECT min(id) FROM findings)")
    conn.commit()
    assert "1 of them is made again without asking" in _page("/status")


def test_the_notice_can_be_hidden_where_the_summaries_cant_be_kept(conn, gateway, chat, monkeypatch):
    """#511: a chat that gets no more messages kept it on Status for good."""
    from conftest import SIGNED_IN
    from tealeaves.api import signin
    from tealeaves.privacy import gate
    gateway.put(OTHER)
    assert "Hide this" not in _page("/status")  # there they can be kept as they are
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    assert "Hide this" in _page("/status")
    with monkeypatch.context() as m:
        m.setattr(signin, "lookup", lambda token: ({**SIGNED_IN, "access": "user"}, False))
        assert "reading model changed" in _page("/status") and "Hide this" not in _page("/status")
    res = _client().post("/settings/models/hide", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith("/status?msg=Hidden")
    assert "reading model changed" not in _page("/status") and "4 conversations show a summary by the earlier model" in _page("/settings/models")
    assert _by(conn) == {OLD: 4} and _switch(conn)["by_itself"] == 4  # nothing else changed
    with monkeypatch.context() as m:  # on your network again: none is made again by itself, and they can be kept
        m.setattr(gate, "reader_place", lambda c: "lan")
        assert "None of them is made again unless you choose it" in _page("/status") and "Keep the summaries as they are" in _page("/status")
        assert "Nothing+was+hidden" in _client().post("/settings/models/hide", follow_redirects=False).headers["location"]
    _client().post("/settings/models/again", data={"confirmed": "1"})
    assert "They are being made again" in _page("/status")  # asked for, so it says how far that is
    conn.execute("DELETE FROM jobs")
    gateway.put("openai/a-third")
    assert "The reading model changed from reader:14b to a-third." in _page("/status")


def test_a_place_that_isnt_known_makes_none_again_by_itself(conn, gateway, chat, monkeypatch):
    """For a moment, or for good where the gateway gives no list (#464): the pages don't say that all are made again."""
    from tealeaves.privacy import gate
    gateway.put(OTHER)
    for place, sure, by_itself in (("lan", False, 0), ("unknown", False, 0), ("outside", False, 0), ("outside", True, 4)):
        monkeypatch.setattr(gate, "reader_place", lambda c, place=place: place)
        monkeypatch.setattr(gate, "reader_surely_outside", lambda c, sure=sure: sure)
        assert _switch(conn)["by_itself"] == by_itself, place
        for path in ("/status", "/settings/models"):
            assert ("None of them is made again unless you choose it" in _page(path)) == (not by_itself), place
        if not by_itself:
            assert gateway.work({"chat_id": chat}) == 0 and _by(conn) == {OLD: 4}
    monkeypatch.setattr(gate, "reader_place", lambda c: "unknown")
    monkeypatch.setattr(gate, "reader_surely_outside", lambda c: False)
    said = _words(_client().post("/settings/models/again").text)
    assert "The app can't tell where your own model runs, so it reads stand-ins for the names the app finds, but " \
           "a name can be missed. If that is outside your network, each request can cost money." in said
    assert "Keep the summaries as they are" in _page("/status")
    conn.execute("UPDATE findings SET model = 'local-reader+stand-ins' WHERE id > (SELECT min(id) FROM findings)")
    conn.commit()
    assert _switch(conn)["by_itself"] == 0
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    assert _switch(conn)["by_itself"] == 3  # home again: those written from stand-ins


def test_a_silent_model_server_doesnt_undo_keep(conn, gateway, chat):
    from tealeaves import model_switch
    gateway.put(OTHER, "bbbb")
    model_switch.keep(conn, _cfg())
    assert _switch(conn)["kept"]
    conn.execute("DELETE FROM settings WHERE key = 'state.reader_model'")  # its revision is too old to go by
    gateway.put(OTHER)
    assert _switch(conn)["kept"]
    gateway.put(OTHER, "cccc")
    assert not _switch(conn)["kept"]


@pytest.mark.parametrize("known", ["the record", "the job"])
def test_new_weights_are_used_when_the_server_doesnt_say_at_the_start(conn, gateway, known):
    chat_id, _pid = _seed(conn, sessions=2)
    gateway.put(OLD, "aaaa")
    gateway.work({"chat_id": chat_id})
    gateway.put(OLD, "bbbb")
    if known == "the job":
        conn.execute("DELETE FROM settings WHERE key = 'state.reader_model'")
    gateway.revision = None
    asked = "bbbb" if known == "the job" else None
    assert gateway.work({"chat_id": chat_id, "again": [OLD, asked]}) == 2


def test_new_conversations_go_first_and_your_profile_once_at_the_end(conn, gateway, chat):
    from tealeaves import model_switch
    gateway.put(OTHER)
    model_switch.make_again(conn, _cfg())
    scope, = _asked(conn)
    assert conn.execute("SELECT priority FROM jobs WHERE scope ? 'again'").fetchone()[0] > 90  # worker._queue_llm's last
    conn.execute("DELETE FROM jobs")
    assert gateway.work(scope) == 4
    by = dict(conn.execute("SELECT type, priority FROM jobs").fetchall())
    assert {by[t] for t in ("topics", "open_loops", "person_labels", "embed_sessions")} == {95} and by["self_profile"] == 97


def test_only_jobs_for_these_weights_count_as_running(conn, gateway):
    from tealeaves import model_switch
    chat_id, _pid = _seed(conn, sessions=2)
    gateway.put(OLD, "aaaa")
    gateway.work({"chat_id": chat_id})
    gateway.put(OLD, "bbbb")
    model_switch.make_again(conn, _cfg())
    assert _switch(conn)["running"]
    gateway.put(OLD, "cccc")
    assert not _switch(conn)["running"]


def test_an_old_record_or_another_gateways_says_nothing(conn, gateway, chat):
    gateway.put(OTHER)
    assert _switch(conn) and _switch(conn, _cfg(llm__base_url="http://another/v1")) is None
    conn.execute("UPDATE settings SET value = jsonb_set(value, '{at}', '1') WHERE key = 'state.reader_model'")
    assert _switch(conn) is None


def test_one_word_for_one_thing_and_no_zero_seconds(conn, gateway, chat):
    from tealeaves.api.pages.settings import _each
    gateway.put(OTHER)
    page = _words(_client().post("/settings/models/again").text)
    assert "Make the summaries again?" in page and "ewrite" not in page and "about 13 seconds each" in page
    assert [_each(s) for s in (0.2, 1.2, 13)] == ["less than a second", "about 1 second", "about 13 seconds"]
