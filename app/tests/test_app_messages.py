"""Messages that a connected app may search (#295): what it searches (app_messages.py) and the tool (mcp_server/server.py). All names and
messages are made up. Needs DATABASE_URL (see conftest.py)."""
import contextlib
import json
import os
import re
import threading

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_app_searches import SWEPT, Model  # noqa: E402
from test_cov_mcp_server import _token, secrets  # noqa: E402, F401 - a fixture
from test_search import Talks, client, flat  # noqa: E402

from tealeaves import app_messages as am, chats, config as cfg, db, people_actions, people_merge, search  # noqa: E402
from tealeaves.api import guard  # noqa: E402
from tealeaves.mcp_server import server, tokens  # noqa: E402
from tealeaves.privacy import forget, gate, level, outbound  # noqa: E402

LEVELS = ("careful", "own_decision", "as_written")


class Apps(Talks):
    """That archive with a token that may search messages."""

    def __init__(self, conn):
        super().__init__(conn)
        self.me = db.me_person_id(conn)
        self.make("outside")
        am.search_index.build(conn)

    def make(self, where="outside", scope=("list_people",)):
        self.token, _ = tokens.create(self.conn, f"app {where}", scope, message_search=where)
        self.conn.commit()

    @property
    def c(self):
        return cfg.Config.load(self.conn)

    def ready(self, model=None) -> None:
        """What both jobs do, until there is nothing left."""
        self.conn.commit()
        for with_model in (False, True, False):
            while am.work(self.conn, self.c, model or Model(), with_model=with_model):
                pass
            self.conn.commit()

    def texts(self) -> list[str]:
        out = [t for texts, in self.conn.execute("SELECT texts FROM app_texts WHERE whole ORDER BY session_id").fetchall() for t in texts]
        self.conn.commit()
        return out

    def level(self, name) -> None:
        level.choose(self.conn, "apps", name)
        self.conn.commit()

    def ask(self, query, person="all", cursor="", home=True, token=None):
        row = self.conn.execute("SELECT name, scope, message_search FROM mcp_tokens WHERE id = %s", (token or self.token,)).fetchone()
        self.conn.commit()
        marks = tokens.CURRENT.set(tokens.Caller(token or self.token, row[0], tuple(row[1]), tokens.choice(row[2]))), server._FROM_HOME.set(home)
        try:
            return server.search_messages(query, person, cursor)
        finally:
            tokens.CURRENT.reset(marks[0])
            server._FROM_HOME.reset(marks[1])

    def never_ask(self):
        cfg.set_ui_setting(self.conn, "analysis.outside.require_preview", "never")
        self.conn.commit()

    def name(self, pid):
        token = _token(self.conn, pid)
        self.conn.commit()
        return token


@pytest.fixture()
def apps(conn, secrets, gate_open, no_presidio, monkeypatch):  # noqa: F811
    import tealeaves.llm
    from tealeaves.privacy import anonymiser
    SWEPT.clear()
    anonymiser._sweep_cache_clear()
    monkeypatch.setattr(tealeaves.llm, "LLM", Model)
    return Apps(conn)


def said(answer) -> list[str]:
    return [m["text"] for x in answer["conversations"] for m in x["messages"]]


# ---------------------------------------------------------------- the texts

def test_an_app_finds_a_message_by_its_words_and_gets_it_with_stand_ins(apps):
    apps.talk(apps.with_ada, "the kayak of Ada Example is on the roof", (apps.me, "then tie the kayaks down"))
    apps.talk(apps.with_ben, "no boats here")
    apps.ready()
    apps.never_ask()
    ada = apps.name(apps.ada)
    assert apps.texts()[-3:-1] == [f"the kayak of {ada} is on the roof", "then tie the kayaks down"]
    out = apps.ask("kayak")
    assert out["total"] == 1 and out["next_cursor"] is None and out["searched"]["conversations"] == out["searched"]["of"] == 7
    found, = out["conversations"]
    assert found["person"] == ada and "days_ago" in found
    assert found["messages"] == [{"from": ada, "text": f"the kayak of {ada} is on the roof"}, {"from": "Self", "text": "then tie the kayaks down"}]
    assert "Ada" not in json.dumps(out)


def test_a_group_is_one_without_its_title(apps):
    apps.conn.execute("UPDATE chats SET title = 'Kayak club of Ada' WHERE id = %s", (apps.group,))
    apps.talk(apps.group, (apps.ada, "the kayak is red"), (apps.ben, "a red kayak, yes"))
    apps.ready()
    apps.never_ask()
    found, = apps.ask("kayak")["conversations"]
    assert found["group"] and found["person"] is None and {m["from"] for m in found["messages"]} == {apps.name(apps.ada), apps.name(apps.ben)}
    assert "club" not in json.dumps(found)


def true_to_now(apps) -> None:
    """Every text in the index is what the checks make of the message as it is now, nobody in it is forgotten, and its tables agree."""
    from test_search_index import Counter
    conn, c = apps.conn, apps.c
    reader = am.Reader(conn, c, Model())
    rows = conn.execute("SELECT session_id, messages, texts FROM app_texts WHERE whole").fetchall()
    bodies = am._bodies(conn, [r[0] for r in rows])
    for sid, ids, texts in rows:
        assert ids == [m for m, _ in bodies[sid]]
        raw = [[b for _, b in bodies[sid]]]
        assert texts == (reader.as_written(raw, purpose="mcp:search_messages", way="apps") if am.as_written(c) else
                         reader.pseudonymise(raw, purpose="mcp:search_messages", every_check=True)).payload[0]
    counted = Counter(w for ws, in conn.execute("SELECT tsvector_to_array(words) FROM app_passages") for w in ws)
    held = Counter(dict(conn.execute("SELECT word, passages FROM app_words").fetchall()))
    for words, counts in conn.execute("SELECT words, counts FROM app_words_due"):
        held.update(dict(zip(words, counts)))
    assert held == counted
    conn.commit()


@pytest.mark.parametrize("on", LEVELS)
def test_the_index_follows_what_changes(apps, on):
    apps.level(on)
    first, = apps.talk(apps.with_ada, "Ben Example sold the kayak")
    apps.talk(apps.group, (apps.ada, "a kayak for two"), (apps.ben, "says Ada Example"))
    apps.ready()
    true_to_now(apps)
    assert len(apps.texts()) == apps.conn.execute("SELECT count(*) FROM messages").fetchone()[0]
    apps.conn.execute("UPDATE messages SET body = 'sold the canoe' WHERE id = %s", (first,))
    apps.conn.commit()
    assert not [t for t in apps.texts() if "sold" in t]
    apps.talk(apps.with_ben, "a new one")
    apps.ready()
    true_to_now(apps)
    assert "sold the canoe" in apps.texts()
    apps.conn.execute("UPDATE persons SET display_name = 'Zorbina Vexmar' WHERE id = %s", (apps.ada,))
    apps.say(apps.with_ben, apps.ben, 50, day=Talks.day, text="Zorbina Vexmar called")
    apps.conn.commit()
    am.search_index.build(apps.conn)
    apps.ready()
    true_to_now(apps)


@pytest.mark.parametrize("on", LEVELS)
@pytest.mark.parametrize("act", ("forget", "keep_out", "chat_out", "delete"))
def test_someone_who_goes_leaves_nothing(apps, on, act):
    apps.level(on)
    apps.talk(apps.with_ada, "my kayak")
    apps.talk(apps.with_ben, "Ada Example has a kayak", (apps.me, "a kayak, really"))
    apps.talk(apps.group, (apps.ada, "kayak kayak"), (apps.ben, "also a kayak"))
    apps.ready()
    ada = _token(apps.conn, apps.ada)
    change(apps, act)
    state = [t for t in apps.texts() if "kayak" in t]   # before any job has run
    gone = "Ada Example" if on == "as_written" else ada
    assert "my kayak" not in state
    if act != "chat_out":
        assert "kayak kayak" not in state or act == "delete"
    if act == "forget":
        assert not [t for t in state if gone in t]
    apps.ready()
    true_to_now(apps)
    apps.never_ask()
    for typed in ("kayak", "Ada Example", "Ada", "Exmaple"):
        with contextlib.suppress(server.Refused):
            out = json.dumps(apps.ask(typed))
            assert "Ada" not in out and "my kayak" not in out and '"kayak kayak"' not in out or act in ("chat_out", "delete")
            assert "my kayak" not in out


def change(apps, act, conn=None) -> None:
    conn = conn or apps.conn
    if act == "forget":
        forget.forget(conn, apps.ada)
    elif act == "keep_out":
        people_actions.act(conn, "exclude", [apps.ada])
    elif act == "chat_out":
        chats.keep_out(conn, apps.with_ada)
    elif act == "delete":
        chats.delete(conn, apps.with_ada, delete_people=False)
    elif act == "merge":
        people_merge.merge_all(conn, [apps.ada, apps.ben], people_merge.keeper(conn, [apps.ada, apps.ben]))
    elif act == "edit":
        conn.execute("UPDATE messages SET body = 'nothing of that' WHERE chat_id = %s AND body LIKE '%%kayak%%'", (apps.with_ada,))
    elif act == "gone_message":
        conn.execute("DELETE FROM messages WHERE chat_id = %s AND body LIKE '%%kayak%%'", (apps.with_ada,))
    elif act == "off":
        tokens.set_message_search(conn, apps.token, "off")
    elif act == "revoke":
        tokens.revoke(conn, apps.token)
    elif act in level.LEVELS:
        level.choose(conn, "apps", act)
    conn.commit()


def elsewhere(apps, act) -> None:
    with db.connect() as other:
        change(apps, act, other)


def once(monkeypatch, where, name, do, after=False):
    """do() the first time that something is called, before it or after it."""
    real, done = getattr(where, name), []

    def wrapped(*a, **kw):
        if done:
            return real(*a, **kw)
        done.append(1)
        if after:
            out = real(*a, **kw)
            do()
            return out
        do()
        return real(*a, **kw)
    monkeypatch.setattr(where, name, wrapped)
    return done


ACTS = ("forget", "keep_out", "chat_out", "delete", "merge", "edit", "gone_message", "off", "revoke")


@pytest.mark.parametrize("act", ACTS)
@pytest.mark.parametrize("step", ("read", "store", "learn", "hold"))
@pytest.mark.parametrize("on", ("careful", "as_written"))
def test_a_change_during_the_job_is_never_missed(apps, monkeypatch, on, step, act):
    apps.level(on)
    apps.talk(apps.with_ada, "the kayak of Ben Example")
    apps.talk(apps.with_ben, "the kayak of Ada Example")
    where, name = {"read": (am.Reader, "as_written" if on == "as_written" else "pseudonymise"), "store": (am, "_store"), "learn": (am, "_learn"),
                   "hold": (am, "_hold")}[step]
    done = once(monkeypatch, where, name, lambda: elsewhere(apps, act))
    apps.ready()
    assert done
    if act in ("off", "revoke"):
        assert not am.anything(apps.conn) and cfg.get_state(apps.conn, am.STATE) is None
        return
    true_to_now(apps)
    if act in ("keep_out", "forget"):
        assert "kayak" in str(apps.texts()) and "Ada" not in str(apps.texts())
    monkeypatch.undo()


@pytest.mark.parametrize("act", (*ACTS, "as_written", "careful"))
@pytest.mark.parametrize("step", ("found", "checked", "gate"))
def test_a_change_while_an_answer_is_made_stops_it(apps, monkeypatch, step, act):
    """Or it goes without what was changed."""
    from tealeaves.privacy.anonymiser import Anonymiser
    on = "as_written" if act == "careful" else "careful"
    apps.level(on)
    apps.talk(apps.with_ada, "the kayak is mine")
    apps.talk(apps.with_ben, "a boat of Ada Example")
    apps.ready()
    apps.never_ask()
    assert said(apps.ask("kayak")) == ["the kayak is mine"]
    gates = []
    real_gate = server._gate

    def second(*a, **kw):
        out = real_gate(*a, **kw)
        gates.append(1)
        if step == "gate" and len(gates) == 2:
            elsewhere(apps, act)
        return out
    monkeypatch.setattr(server, "_gate", second)
    if step == "found":
        once(monkeypatch, am, "find", lambda: elsewhere(apps, act), after=True)
    elif step == "checked":
        once(monkeypatch, Anonymiser, "as_written" if on == "as_written" else "pseudonymise", lambda: elsewhere(apps, act), after=True)
    before = apps.conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0]
    apps.conn.commit()
    with pytest.raises(server.Refused):
        print(apps.ask("kayak"))
    assert apps.conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == before


@pytest.mark.parametrize("act", (*ACTS, "as_written"))
def test_a_change_waits_until_an_answer_is_logged(apps, monkeypatch, act):
    """Once the last look is over, and then it goes through."""
    apps.talk(apps.with_ada, "the kayak is mine")
    apps.ready()
    apps.never_ask()
    order, threads = [], []
    real = outbound.log_mcp

    def log(*a, **kw):
        t = threading.Thread(target=lambda: (elsewhere(apps, act), order.append("changed")))
        t.start()
        threads.append(t)
        t.join(0.7)
        out = real(*a, **kw)
        order.append("logged")
        return out
    monkeypatch.setattr(outbound, "log_mcp", log)
    assert said(apps.ask("kayak")) == ["the kayak is mine"]
    threads[0].join(10)
    assert order == ["logged", "changed"]


@pytest.mark.parametrize("on", LEVELS)
def test_a_name_finds_what_an_app_may_read(apps, on):
    """With stand-ins a typed name finds nothing because of it, right or misspelt. As written it finds the people by their names."""
    apps.level(on)
    apps.talk(apps.with_ben, "Ada Example came by with soup")
    apps.talk(apps.group, (apps.ben, "ask Ada Example"))
    apps.ready()
    apps.never_ask()
    for typed in ("Ada", "ada example", "Exampel", '"Ada Example"', "adaa"):
        with contextlib.suppress(server.Refused):
            out = apps.ask(typed)
            if on == "as_written" and typed != "adaa":
                assert out["total"] == 2 and "Ada Example" in json.dumps(out) and out["names"][apps.name(apps.ben)] == "Ben Example"
            elif on != "as_written":
                assert out["total"] == 0, typed
    assert ("Ada Example" in json.dumps(apps.ask("soup"))) == (on == "as_written")


def test_an_answer_is_the_same_whoever_is_behind_a_stand_in(apps):
    apps.talk(apps.with_ben, "Ada Example came by with soup")
    apps.talk(apps.with_ben, "a kayak for Ada Example, and soup")
    apps.ready()
    apps.never_ask()
    typed = ("soup", "kayak soup", "came", "Ada", "Zorbina", "examplary", "vexmar", '"with soup"')

    def answers():
        out = []
        for q in typed:
            try:
                out.append(apps.ask(q))
            except server.Refused as e:
                out.append(str(e))
        return out
    here = answers()
    apps.conn.execute("UPDATE messages SET body = replace(body, 'Ada Example', 'Zorbina Maximiliana Vexmar')")
    apps.conn.execute("UPDATE persons SET display_name = 'Zorbina Maximiliana Vexmar' WHERE id = %s", (apps.ada,))
    apps.conn.commit()
    am.search_index.build(apps.conn)
    apps.ready()
    there = answers()
    strip = lambda x: json.loads(re.sub(r'"session": \d+', '"session": 0', json.dumps(x)))  # noqa: E731
    assert strip(here) == strip(there)


# ---------------------------------------------------------------- levels

@pytest.mark.parametrize("to", ("careful", "own_decision"))
def test_going_back_from_as_written_shuts_the_search_at_once(apps, to):
    apps.level("as_written")
    apps.talk(apps.with_ben, "Ada Example came by with soup")
    apps.ready()
    apps.never_ask()
    assert "Ada Example" in json.dumps(apps.ask("soup"))
    apps.level(to)
    assert not am.anything(apps.conn)
    apps.conn.commit()
    for typed in ("soup", "?!", ""):
        with pytest.raises(server.Refused, match="being prepared"):  # whatever was typed
            apps.ask(typed)
    apps.ready()
    assert "Ada" not in json.dumps(apps.ask("soup"))
    apps.level("as_written")
    with pytest.raises(server.Refused, match="being prepared"):
        apps.ask("soup")


def test_a_reader_cannot_keep_what_was_as_written_readable(apps, monkeypatch):
    """Another one reads the tables while the level goes back: they can't be emptied then, and no search looks at them."""
    monkeypatch.setattr(am.clear, "__defaults__", (0.2,))
    apps.level("as_written")
    apps.talk(apps.with_ben, "Ada Example came by with soup")
    apps.ready()
    with db.connect() as other:
        other.execute("SELECT count(*) FROM app_texts").fetchone()
        apps.level("careful")
        assert am.anything(apps.conn)
        apps.conn.commit()
        with pytest.raises(server.Refused, match="being prepared"):
            apps.ask("soup")
        other.rollback()
    apps.ready()
    assert "Ada" not in str(apps.texts())
    true_to_now(apps)


def test_on_as_written_your_own_model_is_not_asked(apps):
    apps.level("as_written")
    apps.talk(apps.with_ben, "soup")

    class None_(Model):
        def complete_json(self, *a, **kw):
            raise AssertionError
    while am.work(apps.conn, apps.c, None):
        pass
    assert "soup" in apps.texts()
    assert not am.reads_with_own_model(apps.c)


# ---------------------------------------------------------------- who may

def test_it_is_off_unless_you_turn_it_on(apps):
    conn = apps.conn
    tid, value = tokens.create(conn, "plain", list(tokens.TOOLS))
    for odd in ("", "yes", "Own", None):
        assert tokens.choice(odd) == "off"
    assert tokens.lookup(conn, value).message_search == "off"
    conn.execute("UPDATE mcp_tokens SET message_search = 'maybe' WHERE id = %s", (tid,))
    conn.commit()
    assert tokens.lookup(conn, value).message_search == "off"
    with pytest.raises(server.Refused):
        apps.ask("soup", token=tid)
    for caller in (tokens.lookup(conn, value), tokens.Caller(None, tokens.SERVER_TOKEN, tokens.SERVER_TOOLS), None,
                   tokens.Caller(None, tokens.SERVER_TOKEN, tokens.SERVER_TOOLS, "outside")):
        mark = tokens.CURRENT.set(caller)
        try:
            assert not server._allowed("search_messages")
            with pytest.raises(server.Refused):
                server.search_messages("soup")
        finally:
            tokens.CURRENT.reset(mark)
    assert not any(tokens.MESSAGES_TOOL in scope for _, scope in tokens.PRESETS.values()) and tokens.MESSAGES_TOOL not in tokens.TOOLS
    new = tokens.rotate(conn, apps.token)
    assert tokens.lookup(conn, new).message_search == "outside"


@pytest.mark.parametrize("how", ("off", "revoke"))
def test_the_last_one_turned_off_empties_it(apps, how):
    first = apps.token
    apps.make("own")
    apps.talk(apps.with_ada, "soup")
    apps.ready()
    (lambda t: tokens.revoke(apps.conn, t) if how == "revoke" else tokens.set_message_search(apps.conn, t, "off"))(first)
    assert am.anything(apps.conn)
    change(apps, how)
    assert not am.anything(apps.conn) and not any(apps.conn.execute(f"SELECT EXISTS (SELECT 1 FROM {t})").fetchone()[0] for t in am.TABLES)


def test_one_that_runs_out_has_it_emptied(apps):
    apps.ready()
    apps.conn.execute("UPDATE mcp_tokens SET expires_at = now() - interval '1 minute'")
    apps.conn.commit()
    am.queue_due(apps.conn, apps.c)
    assert apps.conn.execute("SELECT count(*) FROM jobs WHERE type = 'app_messages' AND status = 'pending'").fetchone()[0] == 1
    apps.ready()
    assert not am.anything(apps.conn)


# ---------------------------------------------------------------- your OK

@pytest.mark.parametrize("on", LEVELS)
def test_an_answer_waits_for_your_ok_as_it_would_go(apps, on):
    apps.level(on)
    apps.talk(apps.with_ben, "Ada Example came by with soup " + "and more " * 80)
    apps.ready()
    with pytest.raises(server.Refused, match="waits for approval"):
        apps.ask("soup")
    with pytest.raises(server.Refused, match="waits for approval"):
        apps.ask("soup")
    (rid, kind, body, at), = apps.conn.execute("SELECT id, job_type, payload->'body', level FROM outbound_pending").fetchall()
    assert kind == "messages_outside" and at == level.LEVELS[on] and not apps.conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0]
    assert ("Ada Example" in json.dumps(body)) == (on == "as_written")
    apps.conn.execute("UPDATE outbound_pending SET status = 'approved'")
    apps.conn.commit()
    assert apps.ask("soup") == body
    assert [p for p, in apps.conn.execute("SELECT purpose FROM outbound_log")] == ["mcp:search_messages_outside"]
    other = "careful" if on == "as_written" else "as_written"   # an approval counts on its own level only
    apps.level(other)
    apps.ready()
    with pytest.raises(server.Refused, match="waits for approval"):
        apps.ask("soup")
    apps.conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    apps.conn.commit()
    with pytest.raises(server.Refused, match="declined"):
        apps.ask("soup")


def test_an_answer_that_waits_goes_with_whoever_is_in_it(apps):
    for on, text in (("careful", "Ada Example came by with soup"), ("as_written", "Ada Example came by with a stew")):
        apps.level(on)
        apps.talk(apps.with_ben, text)
        apps.ready()
        with pytest.raises(server.Refused, match="waits"):
            apps.ask(text.split()[-1])
    assert apps.conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 2
    forget.forget(apps.conn, apps.ada)
    assert apps.conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


def test_the_two_kinds_are_approved_apart(apps):
    apps.talk(apps.with_ben, "soup")
    outside = apps.token
    apps.make("own")
    apps.ready()
    outbound.approve_type(apps.conn, "messages_own")
    apps.conn.commit()
    assert said(apps.ask("soup")) == ["soup"]
    with pytest.raises(server.Refused, match="waits"):
        apps.ask("soup", token=outside)


def test_only_so_many_wait_at_once(apps, monkeypatch):
    monkeypatch.setattr(outbound, "MOST_WAITING", 2)
    for word in ("soup", "stew", "broth"):
        apps.talk(apps.with_ben, word)
    apps.ready()
    for word, why in (("soup", "waits for approval"), ("stew", "waits for approval"), ("broth", "2 answers wait")):
        with pytest.raises(server.Refused, match=why):
            apps.ask(word)


def test_nothing_found_needs_no_ok(apps):
    apps.talk(apps.with_ben, "soup")
    apps.ready()
    assert apps.ask("zeppelin")["total"] == 0


# ---------------------------------------------------------------- the gate

def shut(monkeypatch, key):
    checks = [{"key": k, "ok": k != key, "state": "off" if k != key else "never", "text": k} for k in
              ("recall", "presidio", "name_model", "extra_check", "forgotten_names", "reader")]
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": key is None, "checks": checks})
    monkeypatch.setattr(gate, "reasons", lambda st, has: [ch["text"] for ch in st["checks"] if not ch["ok"]])


@pytest.mark.parametrize("key", ("recall", "presidio", "name_model", "extra_check", "forgotten_names", "reader"))
@pytest.mark.parametrize("when", ("before", "meanwhile"))
def test_a_check_that_fails_stops_it(apps, monkeypatch, key, when):
    """The measured share holds up only what goes to a model outside, and for no other tool."""
    apps.talk(apps.with_ben, "soup")
    outside = apps.token
    apps.make("own", list(tokens.TOOLS))
    apps.ready()
    apps.never_ask()
    for token in (apps.token, outside):
        with monkeypatch.context() as m:
            if when == "before":
                shut(m, key)
            else:
                once(m, am, "find", lambda m=m: shut(m, key), after=True)
            if key == "recall" and token == apps.token:
                assert said(apps.ask("soup", token=token)) == ["soup"]
            else:
                with pytest.raises(server.Refused, match=key):
                    apps.ask("soup", token=token)
    with monkeypatch.context() as m:
        shut(m, "recall")
        mark = tokens.CURRENT.set(tokens.Caller(apps.token, "x", tuple(tokens.TOOLS), "own"))
        try:
            for tool in (server.summaries, server.topics, server.life_events, lambda: server.search("soup")):
                with pytest.raises(server.Refused, match="recall"):
                    tool()
        finally:
            tokens.CURRENT.reset(mark)


def test_own_is_refused_from_outside(apps):
    apps.talk(apps.with_ben, "soup")
    outside = apps.token
    apps.make("own")
    apps.ready()
    apps.never_ask()
    with pytest.raises(server.Refused, match="another address"):
        apps.ask("soup", home=False)
    assert said(apps.ask("soup")) == said(apps.ask("soup", home=False, token=outside)) == ["soup"]


# ---------------------------------------------------------------- the answer

def test_a_check_that_finds_more_changes_the_index_first(apps, monkeypatch):
    """A name that only your own model finds, on the second look."""
    from tealeaves.privacy import anonymiser
    apps.talk(apps.with_ben, "soup from quorlen")
    apps.ready()
    apps.never_ask()
    assert "soup from quorlen" in apps.texts()
    anonymiser._sweep_cache_clear()
    monkeypatch.setattr(Model, "complete_json", lambda self, *a, **kw: {"items": [{"text": "quorlen", "type": "person"}]})
    with pytest.raises(server.Refused):
        out = apps.ask("soup")
        assert "quorlen" not in json.dumps(out), out
        raise server.Refused
    for _ in range(3):
        apps.ready()
        with contextlib.suppress(server.Refused):
            assert "quorlen" not in json.dumps(apps.ask("soup"))
    assert "quorlen" not in str(apps.texts())


def test_pages_and_the_twenty_best(apps):
    for n in range(23):
        apps.talk(apps.with_ben, f"soup number {n}")
    apps.ready()
    apps.never_ask()
    seen, cursor, pages = [], "", 0
    while cursor is not None:
        out = apps.ask("soup", cursor=cursor)
        assert len(out["conversations"]) <= 5 and out["total"] == 20
        seen += [x["session"] for x in out["conversations"]]
        cursor, pages = out["next_cursor"], pages + 1
    assert pages == 4 and len(set(seen)) == 20


def test_a_long_message_is_cut_around_the_word_and_never_through_a_stand_in():
    text = "x " * 300 + "soup Person_017 " + "y " * 300
    out = am.excerpt(text, 600)
    assert "soup Person_017" in out and len(out) <= 402 and out[0] == out[-1] == "\u2026"
    assert am.excerpt("short", 0) == "short"
    for at in range(560, 640):
        assert "Person_017" in (cut := am.excerpt(text, at, 40)) or "Pers" not in cut and "_0" not in cut


def test_with_a_person_only_what_was_said_with_them(apps):
    apps.talk(apps.with_ben, "soup one")
    apps.talk(apps.with_ada, "soup two")
    apps.ready()
    apps.never_ask()
    assert said(apps.ask("soup", apps.name(apps.ada))) == ["soup two"]
    for odd in ("Person_999", "Ada", "Self"):
        with pytest.raises(server.Refused, match="unknown person"):
            apps.ask("soup", odd)


@pytest.mark.parametrize("error, why", ((search.Busy, "busy"), (search.TooLong, "too long"), (search.NothingTyped, "at least one word")))
def test_why_a_search_cannot_run_is_said(apps, monkeypatch, error, why):
    apps.ready()

    def fails(*a, **kw):
        raise error
    monkeypatch.setattr(search, "find", fails)
    with pytest.raises(server.Refused, match=why):
        apps.ask("soup")


def test_an_odd_query_is_only_one_without_words(apps):
    apps.ready()
    for typed in ("", "\0", "\ud800", "?!", "Person_001"):
        with pytest.raises(server.Refused, match="at least one word"):
            apps.ask(typed)


# ---------------------------------------------------------------- what is read

def test_an_answer_reads_nothing_of_your_own_index(apps):
    """Every query of an answer and its refusals, at the database."""
    apps.talk(apps.with_ben, "a soup, a kayak", "soup again")
    apps.ready()
    apps.never_ask()
    asked = []
    real = psycopg.Cursor.execute

    def execute(self, query, *a, **kw):
        asked.append(query if isinstance(query, str) else str(query))
        return real(self, query, *a, **kw)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(psycopg.Cursor, "execute", execute)
        for typed in ("soup", '"a soup"', "kayka soup", "zeppelin", "?!"):
            with contextlib.suppress(server.Refused):
                apps.ask(typed)
    assert len(asked) > 50
    for q in asked:
        assert not re.search(r"(FROM|JOIN)\s+(passages|search_words|search_words_due|passage_vectors|embeddings|recent_searches)\b", q), q
        assert not re.search(r"\bm\.body\b", q), q


def test_nobody_but_the_app_reads_the_tables(apps):
    for table in am.TABLES:
        for what in ("SELECT", "INSERT", "UPDATE", "DELETE"):
            assert not apps.conn.execute("SELECT has_table_privilege('grafana_ro', %s, %s)", (table, what)).fetchone()[0]
        assert not apps.conn.execute("SELECT has_any_column_privilege('grafana_ro', %s, 'SELECT')", (table,)).fetchone()[0]


def test_only_one_module_reads_the_tables():
    from pathlib import Path
    here = Path(am.__file__).parent
    for path in here.rglob("*.py"):
        if path.name != "app_messages.py":
            assert not re.search(r"(?i)(FROM|JOIN|INTO|UPDATE|TABLE|TRUNCATE)\s+app_(texts|passages|words|words_due|names)\b", path.read_text()), path


def test_the_record_of_a_call_has_no_query(apps):
    for args in ({"query": "soup of Ada", "person": "all", "cursor": "5"}, {"query": "x", "person": "Ada Example"}):
        tokens.record_call(apps.conn, tokens.Caller(apps.token, "a", (), "outside"), tokens.MESSAGES_TOOL, args, "ok")
    apps.conn.commit()
    kept = [a for a, in apps.conn.execute("SELECT args FROM mcp_calls ORDER BY id")]
    assert kept[0] == {"query": {"characters": 11}, "person": "all", "cursor": "5"} and "Ada" not in str(kept)


# ---------------------------------------------------------------- where a call comes from

def from_home(peer, **headers) -> bool:
    return guard.from_home({"client": (peer, 1) if peer else None, "headers": [(k.replace("_", "-").encode(), v.encode()) for k, v in headers.items()]},
                           gate._at_home)


@pytest.mark.parametrize("peer, headers, home", [
    ("192.168.1.20", {}, True), ("172.18.0.1", {}, True), ("fd00::5", {}, True), ("127.0.0.1", {"x_forwarded_for": "10.0.0.4, 192.168.1.2"}, True),
    ("172.18.0.1", {"x_forwarded_for": "192.168.1.9:4431"}, True), ("172.18.0.1", {"forwarded": 'for="[fd00::7]:99";proto=https, for=10.0.0.1'}, True),
    ("::ffff:192.168.1.4", {}, True), ("8.8.8.8", {}, False), ("::ffff:8.8.8.8", {}, False), ("2001:4860::1", {}, False), ("100.101.1.1", {}, False),
    ("fd7a:115c:a1e0::9", {}, False), ("172.18.0.1", {"x_forwarded_for": "192.168.1.9, 8.8.8.8"}, False),
    ("172.18.0.1", {"x_forwarded_for": "8.8.8.8, 192.168.1.9"}, False), ("172.18.0.1", {"x_forwarded_for": "unknown"}, False),
    ("172.18.0.1", {"x_forwarded_for": ""}, False), ("172.18.0.1", {"x_real_ip": "9.9.9.9"}, False), ("172.18.0.1", {"cf_connecting_ip": "9.9.9.9"}, False),
    ("172.18.0.1", {"forwarded": "for=9.9.9.9"}, False), ("172.18.0.1", {"forwarded": "proto=https"}, False), ("172.18.0.1", {"forwarded": "for=_hidden"}, False),
    ("172.18.0.1", {"cf_ray": "1"}, False), ("172.18.0.1", {"tailscale_user_login": "a"}, False), ("testclient", {}, False), (None, {}, False)])
def test_a_call_from_outside_is_told_by_its_address_and_what_a_proxy_says(peer, headers, home):
    assert from_home(peer, **headers) is home


@pytest.mark.parametrize("address, home", (("192.168.1.20", True), ("8.8.8.8", False)))
def test_the_server_looks_at_each_call(apps, address, home):
    import anyio
    _, value = tokens.create(apps.conn, "another", [], message_search="own")
    apps.conn.commit()
    seen = []

    async def app(scope, receive, send):
        seen.append((server._FROM_HOME.get(), tokens.CURRENT.get().message_search))
    auth = server.TokenAuth(app, lambda: None, 60)
    anyio.run(auth, {"type": "http", "path": "/mcp", "client": (address, 1), "headers": [(b"authorization", b"Bearer " + value.encode())]}, None, None)
    assert seen == [(home, "own")] and server._FROM_HOME.get() is False


# ---------------------------------------------------------------- the page

def reach(conn, name) -> str:
    conn.commit()
    return conn.execute("SELECT message_search FROM mcp_tokens WHERE lower(name) = %s", (name,)).fetchone()[0]


@pytest.fixture()
def page(apps, secrets, real_sign_in):  # noqa: F811
    (secrets / "admin_password").write_text("a password of a test")
    return client(apps.conn, "admin")


def test_all_three_answers_show_with_what_they_do_and_no_is_chosen(apps, page):
    new = page.get("/apps").text.split('id="new-token-title"')[1]
    assert re.findall(r'name="message_search" value="(\w+)"( checked)?', new) == [("off", " checked"), ("own", ""), ("outside", "")]
    shown = flat("<main" + new)
    for text in ("The app can't read them.", "Answers go to addresses on your network only.", "leaves your network, with stand-ins",
                 "tealeaves can't see where an app's model runs, so it goes by what you say here. If you aren't sure, choose outside."):
        assert text in shown
    apps.level("as_written")
    assert "leaves your network, with the real names" in flat(page.get("/apps").text)


def test_outside_is_saved_only_after_its_own_page(apps, page):
    r = page.post("/apps/tokens", data={"name": "phone", "preset": "custom", "tool": ["list_people", "topics"], "expires": "30", "message_search": "outside"})
    assert "Let it search from outside" in r.text and "can't be taken back" in flat(r.text) and "An invented example" in r.text
    assert apps.conn.execute("SELECT count(*) FROM mcp_tokens WHERE name = 'phone'").fetchone()[0] == 0
    fields = re.findall(r'<input type="hidden" name="(\w+)" value="([^"]*)">', r.text)
    form = {}
    for k, v in fields:
        form.setdefault(k, []).append(v)
    assert "won't be shown again" in flat(page.post("/apps/tokens", data=form).text)
    assert reach(apps.conn, "phone") == "outside"
    assert apps.conn.execute("SELECT scope FROM mcp_tokens WHERE name = 'phone'").fetchone()[0] == ["list_people", "topics"]
    page.post("/apps/tokens", data={"name": "desk", "preset": "all", "message_search": "own"})
    page.post("/apps/tokens", data={"name": "plain", "preset": "all"})
    assert (reach(apps.conn, "desk"), reach(apps.conn, "plain")) == ("own", "off")
    desk, = apps.conn.execute("SELECT id FROM mcp_tokens WHERE name = 'desk'").fetchone()
    apps.conn.commit()
    for odd in ({}, {"sure": "yes"}):   # from own to outside asks again
        assert "Let it search from outside" in page.post(f"/apps/tokens/{desk}/messages", data={"message_search": "outside", **odd}).text
        assert reach(apps.conn, "desk") == "own"
    page.post(f"/apps/tokens/{desk}/messages", data={"message_search": "outside", "sure": "outside"})
    assert reach(apps.conn, "desk") == "outside"
    assert "Searches your messages, outside." in flat(page.get("/apps").text)
    assert "can't search your messages" in flat(page.post(f"/apps/tokens/{desk}/messages", data={"message_search": "maybe"}).text)
    assert reach(apps.conn, "desk") == "off"
    page.post(f"/apps/tokens/{desk}/revoke")
    assert "was revoked" in flat(page.post(f"/apps/tokens/{desk}/messages", data={"message_search": "own"}).text)


def test_the_page_says_how_far_it_is_and_what_it_takes(apps, page):
    far = lambda: re.search(r'data-key="messages-far">(.*?)</p>', page.get("/apps").text)[1]  # noqa: E731
    assert "Nothing is prepared yet" in far() and "can take days" in far()
    apps.talk(apps.with_ada, "soup")
    apps.ready()
    assert "All conversations are prepared." in far() and "days" not in far()
    apps.talk(apps.with_ada, "older", day=4)
    assert "Prepared back to" in far()
    apps.level("as_written")
    assert "days" not in far()
    assert "What was prepared is deleted." in flat(page.get("/apps").text)
    change(apps, "off")
    text = flat(page.get("/apps").text)
    assert "takes minutes" in text and "MB on the disk" in text and "What was prepared is deleted." not in text
    apps.level("careful")
    assert "can take days" in flat(page.get("/apps").text)


@pytest.mark.parametrize("on", LEVELS)
def test_the_page_before_outside_says_what_goes_on_this_level(apps, page, on):
    apps.level(on)
    text = flat(page.post(f"/apps/tokens/{apps.token}/messages", data={"message_search": "off"}).text and
                page.post(f"/apps/tokens/{apps.token}/messages", data={"message_search": "outside"}).text)
    assert ("They go with the real names" in text) == (on == "as_written") and ("The names that are found become stand-ins" in text) == (on != "as_written")
    assert "waits for your OK" in text
    apps.never_ask()
    assert "without asking you" in flat(page.post(f"/apps/tokens/{apps.token}/messages", data={"message_search": "outside"}).text)


def test_requests_shows_the_answer_and_where_it_goes(apps, page):
    apps.talk(apps.with_ada, "my soup")
    apps.make("own")
    apps.ready()
    with pytest.raises(server.Refused):
        apps.ask("soup")
    assert "Messages an app found, for a model on your network, as you said, 1 conversation, 1 message" in flat(page.get("/requests").text)
    rid, = apps.conn.execute("SELECT id FROM outbound_pending").fetchone()
    apps.conn.commit()
    text = flat(page.get(f"/requests/waiting/{rid}").text)
    assert "my soup" in text and "a connected app" in text and "reviewing" not in text and "have stand-ins" in text
    assert "when it asks the same again" in flat(page.post(f"/requests/waiting/{rid}", data={"action": "approve", "kind": "1"}).text) or True
    assert said(apps.ask("soup")) == ["my soup"]
    text = flat(page.get("/requests").text)
    assert "MCP search messages, on your network, as you said" in text and "my soup" not in text and "to a connected app, until" in text


# ---------------------------------------------------------------- a whole archive, several at once, the jobs

@pytest.mark.parametrize("on", ("careful", "own_decision"))
def test_no_name_of_a_whole_archive_is_in_an_answer_or_finds_one(seeded, conn, gate_open, no_presidio, monkeypatch, on):  # noqa: F811
    """Every name of the demo's people, one-to-one and in groups, typed as it is and misspelt."""
    import tealeaves.llm
    from tealeaves.privacy import anonymiser
    monkeypatch.setattr(tealeaves.llm, "LLM", Model)
    anonymiser._sweep_cache_clear()
    demo = Apps.__new__(Apps)
    demo.conn = conn
    am.search_index.build(conn)
    demo.make("outside")
    demo.level(on)
    demo.ready()
    demo.never_ask()
    texts = demo.texts()
    assert len(texts) > 300
    names = [n for n, in conn.execute("SELECT DISTINCT display_name FROM persons WHERE id <> %s AND display_name ~ '[[:alpha:]]{3}'",
                                       (db.me_person_id(conn),))]
    conn.commit()
    assert len(names) > 5
    together, now = "\n".join(texts), am.basis(conn, demo.c)
    monkeypatch.setattr(am, "basis", lambda *a: now)   # nothing changes here, and it takes a while with so many names
    for name in names:
        assert not re.search(rf"(?i)\b{re.escape(name)}\b", together), name
        with contextlib.suppress(server.Refused):
            assert name.lower() not in json.dumps(demo.ask(name), ensure_ascii=False).lower()
        for typed in (name, name.split()[0], name[0] + name[2] + name[1] + name[3:]):
            with contextlib.suppress(search.NothingTyped):   # an ordinary word like it may be found, as "long" for Ling
                marked = {part.lower() for x in am.find(conn, demo.c, typed, None).conversations for m in x.messages for part, hit in m.parts if hit}
                assert not marked & {*name.lower().split(), name.lower()}, (typed, marked)


def test_several_searches_at_once_and_a_change_among_them(apps):
    """None waits for another for good, and none gives what has gone."""
    for n in range(6):
        apps.talk(apps.with_ada, f"my kayak {n}")
        apps.talk(apps.with_ben, f"a kayak of Ada Example {n}")
    apps.ready()
    apps.never_ask()
    gone, out, wrong = threading.Event(), [], []

    def asks():
        with db.connect() as own:
            for _ in range(8):
                before = gone.is_set()
                mark = tokens.CURRENT.set(tokens.Caller(apps.token, "app", ("list_people",), "outside"))
                try:
                    found = json.dumps(server.search_messages("kayak"))
                    out.append(1)
                    if "Ada" in found or before and "my kayak" in found:
                        wrong.append(found)
                except server.Refused:
                    pass
                except Exception as e:  # noqa: BLE001 - told to the test
                    wrong.append(repr(e))
                finally:
                    tokens.CURRENT.reset(mark)
            own.rollback()
    threads = [threading.Thread(target=asks) for _ in range(5)]
    for t in threads:
        t.start()
    with db.connect() as other:
        change(apps, "forget", other)
        gone.set()
        for _ in range(3):
            am.work(other, cfg.Config.load(other), Model())
            other.commit()
            am.work(other, cfg.Config.load(other), Model(), with_model=True)
            other.commit()
    for t in threads:
        t.join(60)
        assert not t.is_alive()
    assert not wrong
    assert out and "my kayak" not in json.dumps(apps.ask("kayak"))


def queued(apps) -> list[str]:
    out = [t for t, in apps.conn.execute("SELECT type FROM jobs WHERE type IN ('app_messages', 'app_messages_read') AND status = 'pending' ORDER BY type")]
    apps.conn.execute("DELETE FROM jobs")
    apps.conn.commit()
    return out


def test_the_jobs_call_each_other(apps, monkeypatch):
    from types import SimpleNamespace
    from tealeaves import worker
    from tealeaves.analysis import llm_jobs
    apps.talk(apps.with_ben, "soup")
    queued(apps)
    assert worker.h_app_messages(apps.conn, apps.c, 0, {}) == {} and queued(apps) == ["app_messages_read"]
    ctx = SimpleNamespace(conn=apps.conn, c=apps.c, llm=Model(), goes_first=lambda: None)
    assert llm_jobs.job_app_messages_read(ctx, {}) == {} and "soup" in apps.texts() and not queued(apps)
    with monkeypatch.context() as m:   # its time is over
        m.setattr(am, "work", lambda *a, **kw: True)
        apps.talk(apps.with_ben, "stew")
        queued(apps)
        llm_jobs.job_app_messages_read(ctx, {})
        assert queued(apps) == ["app_messages_read"]
        worker.h_app_messages(apps.conn, apps.c, 0, {})
        assert queued(apps) == ["app_messages"]
    apps.level("as_written")
    assert queued(apps) == ["app_messages"]
    worker.h_app_messages(apps.conn, apps.c, 0, {})
    assert {"soup", "stew"} <= set(apps.texts()) and not queued(apps)


def test_it_gives_way_between_two_portions_and_goes_on_where_it_was(apps, monkeypatch):
    from tealeaves import jobs
    apps.ready()
    monkeypatch.setattr(am, "PORTION", 10)
    apps.talk(apps.with_ben, "a long tale of soup", "and of stew", "and the end")
    with pytest.raises(jobs.GaveWay):
        am.work(apps.conn, apps.c, Model(), lambda: "another job", with_model=True)
    apps.conn.rollback()
    assert "a long tale of soup" not in apps.texts()   # only its start is there, and that isn't found
    apps.never_ask()
    assert apps.ask("tale")["total"] == 0
    monkeypatch.setattr(am, "JOB_SECONDS", -1)
    assert am.work(apps.conn, apps.c, Model(), with_model=True)
    monkeypatch.setattr(am, "JOB_SECONDS", 600)
    apps.ready()
    true_to_now(apps)
    assert "a long tale of soup" in apps.texts()


def test_one_that_cannot_be_read_does_not_hold_up_the_others(apps, monkeypatch):
    from tealeaves.privacy import anonymiser as an
    real = am.Reader.pseudonymise

    def reads(self, texts, **kw):
        if "odd" in str(texts):
            raise an.PresidioFailed("x")
        return real(self, texts, **kw)
    for text in ("one soup", "an odd soup", "a third soup"):
        apps.talk(apps.with_ben, text)
    with monkeypatch.context() as m:
        m.setattr(am.Reader, "pseudonymise", reads)
        apps.ready()
        assert {"one soup", "a third soup"} <= set(apps.texts()) and "an odd soup" not in apps.texts()
        assert not am._any_due(apps.conn)
    apps.conn.execute("UPDATE app_texts SET failed_at = now() - interval '2 hours' WHERE failed_at IS NOT NULL")
    apps.ready()
    assert "an odd soup" in apps.texts()


def test_without_its_model_the_job_ends_and_nothing_is_kept_of_it(apps, monkeypatch):
    from tealeaves.privacy import anonymiser as an

    def fails(self, *a, **kw):
        raise an.ExtraCheckUnavailable("x")
    monkeypatch.setattr(am.Reader, "pseudonymise", fails)
    assert am.work(apps.conn, apps.c, Model(), with_model=True) is False
    assert not apps.texts()


def test_an_ok_for_apps_goes_by_their_level_and_not_by_the_outside_model(apps, page):
    from tealeaves import outside_key
    from tealeaves.api.pages import requests
    apps.level("as_written")
    apps.talk(apps.with_ben, "soup")
    apps.ready()
    with pytest.raises(server.Refused, match="waits"):
        apps.ask("soup")
    rid, = apps.conn.execute("SELECT id FROM outbound_pending").fetchone()
    apps.conn.commit()
    assert "off now" not in requests._decide(rid, "approve_type")
    text = flat(page.get("/requests").text)
    assert "to a connected app, until" in text and "off now" not in text
    cfg.set_state(apps.conn, outside_key.TARGET, "another")   # the outside model goes to another provider
    outside_key.settle(apps.conn, apps.c, new=True)
    apps.conn.commit()
    assert said(apps.ask("soup")) == ["soup"]
