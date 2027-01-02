"""Everything that the privacy gate lets out gets every check that the figure behind the gate counts (#453): jobs for an
outside model, the answers to connected apps that have text in them, and the reviewing model's tasks.

Three made-up names that nobody told the app about, each caught by one check alone: Zorbina by the capitalised-word
pass, quellmark by the extra check, toviq by the name model. Needs DATABASE_URL (see conftest.py).
"""
import html
import json
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_check_jobs import _archive, _as, _caller, keys  # noqa: E402, F401 - fixtures
from test_check_jobs import _cfg as _checks_cfg  # noqa: E402
from test_cov_mcp_server import _call, _finding, _prepared, _token, archive, secrets  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg, embedding  # noqa: E402
from tealeaves.privacy import anonymiser as an  # noqa: E402
from tealeaves.privacy import gate, names, outbound  # noqa: E402

TEXT = "Zorbina and quellmark had tea with toviq"
HIDDEN = ("zorbina", "quellmark", "toviq")


class Names:
    """The names service, which finds toviq."""
    kind, name = "trained", "test"

    def find(self, texts):
        return [[(t.index("toviq"), t.index("toviq") + 5, 0.9)] if "toviq" in t else [] for t in texts]


class Model:
    """The gateway: your own model finds quellmark in the extra check, and the outside one answers with what it got."""
    local_alias, outside_alias, embed_alias = "local-reader", "outside-reader", "bge-m3"
    base = "http://test"

    def __init__(self, c=None, conn=None):
        self.http = self

    def close(self):
        pass

    def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
        said = messages[-1]["content"]
        if job_type == "anonymiser_sweep":
            SWEPT.append(said)
            return {"items": [{"text": "quellmark", "kind": "person"}] if "quellmark" in said else []}
        SENT.append((route, messages))
        return {"summary": said.lower() if "[NAME_1]" in said else said}   # as topics are asked for

    def embed_identity(self):
        return "ollama/bge-m3", "aaaa"

    def embed_on_your_network(self):
        pass

    def embed(self, texts):
        return [[1.0] + [0.0] * 1023 for _ in texts]


SWEPT: list[str] = []
SENT: list[tuple] = []


@pytest.fixture(autouse=True)
def every_check(monkeypatch, gate_open, no_presidio):
    import tealeaves.llm
    SWEPT.clear()
    SENT.clear()
    an._sweep_cache_clear()
    monkeypatch.setattr(names, "for_anonymiser", lambda c: Names())
    monkeypatch.setattr(tealeaves.llm, "LLM", Model)


def _nothing_left(out) -> None:
    said = json.dumps(out).lower()
    assert not [w for w in HIDDEN if w in said], said


def _outside(conn, system="Mark what is said by Self."):
    from conftest import goes_outside
    from tealeaves.analysis import llm_jobs
    goes_outside(conn, "session_summary")
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {
        "routes": {"session_summary": "outside"}, "outside": {"enabled": True, "require_preview": "never"}}}))
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'session_summary', 's') RETURNING id"
                       ).fetchone()[0]
    ctx = llm_jobs.Ctx(conn, c, Model(), job_id=job)
    ctx.budget = lambda *a, **k: type("Any", (), {"check": lambda self, user, **k: None})()
    return ctx, lambda text: ctx.run("session_summary", system, text, [])


def test_a_job_for_the_outside_model(conn, archive):
    _ctx, run = _outside(conn)
    res, route, _model = run(TEXT + ". Zorbina's note: a visit by zorbina")
    ((sent_to, messages),) = SENT
    assert route == sent_to == "outside"
    _nothing_left(messages)
    assert messages[0]["content"] == "Mark what is said by Self."   # the app's own words, though Mark is a name too
    said = messages[1]["content"]
    assert said.startswith("[NAME_1] and ") and said.endswith(". [NAME_1]'s note: a visit by [NAME_1]")
    assert res["summary"].startswith("Zorbina and ")   # and here the word is back, however the model wrote its stand-in
    assert res["summary"].endswith("Zorbina's note: a visit by Zorbina")
    _nothing_left(conn.execute("SELECT array_agg(what) FROM outbound_log").fetchone())
    run("topics: zorbina visit")   # the next request of the job, made from what came back
    _nothing_left(SENT[1][1])


@pytest.fixture()
def everywhere(conn, archive):
    """The text in everything that an app can ask for."""
    ana, me, sess = archive["ana"], archive["me"], archive["session"]
    conn.execute("DELETE FROM findings")
    summary = _finding(conn, "summary", {"summary": TEXT}, ana, sess)
    _finding(conn, "label", {"warmth": {"value": 0.8, "evidence": [sess], "quote": TEXT}}, ana, confidence=0.7)
    _finding(conn, "self_profile", {"curiosity": {"value": 0.6, "evidence": [sess], "why": TEXT}}, me, confidence=0.5)
    _finding(conn, "topic", {"name": TEXT, "count": 3, "last_seen": "2026-12-01T00:00:00+00:00"}, ana)
    _finding(conn, "open_loop", {"text": TEXT, "owner": "me", "status": "open", "kind": "plan"}, ana, sess)
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (now(), %s, 'life_event', %s)", (ana, TEXT))
    model = embedding.resolve(conn, Model())
    conn.execute("""INSERT INTO embeddings (scope, ref_id, model, vector, finding_id, embedding_model_id)
                    VALUES ('session', %s, 'bge-m3', %s::vector, %s, %s)""",
                 (sess, json.dumps([1.0] + [0.0] * 1023), summary, model))
    conn.commit()
    return _token(conn, ana)


@pytest.mark.parametrize("also_figures", [False, True])
def test_the_answers_to_connected_apps(conn, everywhere, also_figures):
    from tealeaves.mcp_server import server
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.llm_sweep_mcp', %s, 'ui')",
                 (json.dumps(also_figures),))
    _prepared(conn)
    for tool, args in ((server.person_profile, (everywhere,)), (server.self_profile, ()), (server.open_loops, ()),
                       (server.summaries, ()), (server.topics, ()), (server.life_events, ()), (server.search, ("tea",))):
        out = tool(*args)
        assert "had tea with" in json.dumps(out), tool.__name__
        _nothing_left(out)


def test_figures_go_out_as_before_while_the_gate_is_shut(conn, everywhere, monkeypatch):
    from tealeaves.mcp_server import server
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": False, "checks": [
        {"key": "extra_check", "ok": False, "state": "down"}]})
    for out in (server.person_profile(everywhere), server.self_profile(), server.open_loops(), server.list_people(),
                server.get_metrics(["messages"]), server.import_status(), server.person_profile("Person_404")):
        assert "had tea with" not in json.dumps(out)
    assert SWEPT == []


def test_the_reviewing_models_tasks(conn, keys):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    _archive(conn)
    conn.execute("UPDATE messages SET body = body || '. ' || %s", (TEXT,))
    check_jobs.start(conn, _checks_cfg())
    conn.commit()
    tasks = _as(_caller(conn), server.check_next, limit=5)["tasks"]
    assert tasks and all("had tea with" in t["conversation"] for t in tasks)
    _nothing_left(tasks)


def test_the_measurements_use_the_same_checks(conn, keys, monkeypatch):
    """Take a check out of the one list, and the measurements and what leaves both go without it."""
    from tealeaves import __main__
    from tealeaves.privacy import names_train
    ran = []
    real = an.Anonymiser._clean_all
    monkeypatch.setattr(an.Anonymiser, "_clean_all", lambda self, texts, sweep, caps, *a: (
        ran.append((sweep, caps)) or real(self, texts, sweep, caps, *a)))
    _archive(conn)
    c = cfg.Config(cfg.DEFAULTS)
    group = names_train.Group(names={"tea": {1}}, messages=[TEXT], found={TEXT: []})
    for every in ({"sweep": True, "caps": True}, {"sweep": True, "caps": False}, {"sweep": False, "caps": True}):
        monkeypatch.setattr(gate, "EVERY_CHECK", every)
        ran.clear()
        __main__._archive_recall(conn, c, Model(), 10, detector=Names())
        assert set(ran) == {tuple(every.values())}
        ran.clear()
        names_train.measure_groups(conn, c, [group], Model(), an.Keyring.load())
        assert set(ran) == {tuple(every.values())}
        ran.clear()
        an.Anonymiser(conn, c, llm=Model()).pseudonymise(TEXT, "mcp:summaries", every_check=True)
        assert set(ran) == {tuple(every.values())}


def test_nothing_goes_out_when_one_of_them_cant_run(conn, keys, monkeypatch):
    _archive(conn)
    c = cfg.Config(cfg.DEFAULTS)
    with pytest.raises(names.NameModelUnavailable):
        an.Anonymiser(conn, c, llm=Model(), name_detector=None).pseudonymise(TEXT, "mcp:summaries", every_check=True)
    with pytest.raises(an.ExtraCheckUnavailable):
        an.Anonymiser(conn, c).pseudonymise(TEXT, "mcp:summaries", every_check=True)
    anon = an.Anonymiser(conn, c, llm=Model())
    for places in ([False], [True, False]):   # the second: it moved while the name model read the text
        monkeypatch.setattr(gate, "reader_on_network", lambda c: places.pop(0))
        with pytest.raises(an.ExtraCheckUnavailable):
            anon.pseudonymise(TEXT, "mcp:summaries", every_check=True)


def test_a_name_found_in_one_text_is_replaced_in_all(conn, keys, monkeypatch):
    """The name model can miss in one summary what it finds in another."""
    class Once(Names):
        def find(self, texts):
            return [[(4, 9, 0.9)] if t == "met toviq" else [] for t in texts]
    _archive(conn)
    texts = ["Toviq again", "met toviq"]
    for sweep in (True, False):
        conn.execute("DELETE FROM pseudonyms")
        out = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model(), name_detector=Once()).pseudonymise(
            texts, "mcp:summaries", sweep=sweep)
        _nothing_left(out.payload)
    assert "Mark" in an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS)).pseudonymise(
        "Mark it", "preview", sweep=False).payload


def test_an_everyday_word_that_is_a_name_too_stays_in_lower_case(conn, keys):
    _archive(conn)
    out = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model()).pseudonymise(
        ["Grace and Esperanza came", "say grace, esperanza"], "mcp:summaries", every_check=True)
    assert out.payload == ["[NAME] and [NAME] came", "say grace, [NAME]"]


def test_new_stand_ins_are_saved_before_your_own_model_reads(conn, everywhere, monkeypatch):
    """Other work that needs a new stand-in would wait for them, and your model can take minutes."""
    from tealeaves import db
    from tealeaves.mcp_server import server
    seen = []

    def reads(self, job_type, messages, schema=None, route="local", gate=None):
        with db.tx() as other:
            seen.append(other.execute("SELECT count(*) FROM pseudonyms WHERE source = 'name_model'").fetchone()[0])
        return {"items": []}
    monkeypatch.setattr(Model, "complete_json", reads)
    server.summaries()
    assert seen == [1]


def test_the_doors_refuse_text_that_missed_a_check(conn, keys):
    _archive(conn)
    c = cfg.Config(cfg.DEFAULTS)
    clean = an.Anonymiser(conn, c, llm=Model()).pseudonymise({"text": TEXT}, "outside:topics", sweep=True)
    with pytest.raises(PermissionError, match="every check"):
        outbound.send_to_outside(conn, c, Model(), None, "topics", clean, [], {}, [])
    with pytest.raises(PermissionError, match="every check"):
        outbound.hold_for_mcp(conn, c, "check_labels", clean)
    with pytest.raises(PermissionError, match="every check"):
        outbound.log_mcp(conn, clean, "summaries")
    assert SENT == []


def test_the_extra_check_reads_short_texts_together_and_a_find_counts_in_all(conn, keys):
    _archive(conn)
    texts = [f"note {n}" for n in range(200)] + ["quellmark is late", "ask Quellmark's brother", "x" * an.SWEEP_CHARS]
    out = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model()).pseudonymise({"notes": texts}, "mcp:summaries",
                                                                                  every_check=True)
    assert len(SWEPT) == 2 and all(len(s) <= an.SWEEP_CHARS for s in SWEPT)
    token = out.payload["notes"][200].split()[0]
    assert token.startswith("Name_") or token.startswith("Person_")
    assert out.payload["notes"][201].startswith(f"ask {token}")   # written another way there
    assert out.payload["notes"][:200] == texts[:200]


def test_the_instructions_keep_their_words_when_the_text_has_them_with_a_capital(conn, archive):
    """The answer is read by these keys, and a key that went out as [NAME_1] would not come back as one."""
    from tealeaves.analysis import llm_jobs
    system = llm_jobs.load_prompt("person_labels")[1]
    _ctx, run = _outside(conn, system)
    run("Warmth was shown. Humour too. More warmth by zorbina and Zorbina")
    ((_route, messages),) = SENT
    assert '"warmth": R' in messages[0]["content"] and '"humour_styles"' in messages[0]["content"]
    assert "[NAME" not in messages[0]["content"]
    assert messages[1]["content"] == "[NAME_1] was shown. [NAME_2] too. More [NAME_1] by [NAME_3] and [NAME_3]"


def test_an_everyday_word_at_the_start_of_a_sentence_stays_in_lower_case(conn, keys):
    _archive(conn)
    texts = {"a": "Little was said. Good. Best of all, Esperanza",
             "conversation": "[Day 3 Sun 18:00] Self: Short on time\nS3 (with Self): Glass",
             "b": "a little good, the best short glass, esperanza"}
    out = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model()).pseudonymise(
        texts, "mcp:summaries", every_check=True, transcripts=frozenset({"conversation"}))
    assert out.payload == {"a": "[NAME] was said. [NAME]. [NAME] of all, [NAME]",
                           "conversation": "[Day 3 Sun 18:00] Self: [NAME] on time\nS3 (with Self): [NAME]",
                           "b": "a little good, the best short glass, [NAME]"}


def test_an_everyday_word_with_a_capital_inside_a_sentence_goes_in_lower_case_too(conn, keys):
    _archive(conn)
    anon = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model())
    texts = ["Dinner with Drew on Sunday. Ask Dr. Wise", "drew's wedding, says wise"]
    assert anon.pseudonymise(texts, "mcp:summaries", every_check=True).payload == [
        "Dinner with [NAME] on Sunday. Ask Dr. [NAME]", "[NAME]'s wedding, says [NAME]"]


def test_an_everyday_word_that_a_model_found_to_be_a_name_goes_in_lower_case_too(conn, keys):
    class Surname(Names):
        def find(self, texts):
            return [[(4, 10, 0.9)] if t == "met little there" else [] for t in texts]
    _archive(conn)
    out = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model(), name_detector=Surname()).pseudonymise(
        ["met little there", "Little called", "ask little"], "mcp:summaries", every_check=True)
    assert "little" not in json.dumps(out.payload).lower()


def test_the_extra_check_stops_at_its_first_failure(conn, keys, monkeypatch):
    """Each piece could wait as long as the model's timeout."""
    asked = []

    def down(self, *a, **k):
        asked.append(1)
        raise RuntimeError("timed out")
    monkeypatch.setattr(Model, "complete_json", down)
    _archive(conn)
    anon = an.Anonymiser(conn, cfg.Config(cfg.DEFAULTS), llm=Model())
    for n in (1, 2):   # and the next payload tries again
        with pytest.raises(an.ExtraCheckUnavailable):
            anon.pseudonymise([c * an.SWEEP_CHARS for c in "xyz"], "mcp:summaries", every_check=True)
        assert len(asked) == n


def test_a_task_comes_out_the_same_whichever_came_before_it(conn, keys):
    """You approve a task by its hash."""
    from tealeaves import check_jobs
    from tealeaves.analysis import llm_jobs
    arch = _archive(conn, short=0)
    conn.execute("UPDATE messages SET body = body || '. Esperanza' WHERE sent_at < (SELECT ended_at FROM sessions WHERE id = %s)",
                 (arch["sessions"][1],))
    conn.execute("UPDATE messages SET body = body || ' with esperanza'")
    c = _checks_cfg()
    check_jobs.start(conn, c)
    outbound.approve_type(conn, "check_labels")

    def tasks():
        out = check_jobs.next_tasks(llm_jobs.Ctx(conn, c, Model(), job_id=None), limit=5)["tasks"]
        return {t["task"]: t for t in out}
    before = tasks()
    assert len(before) == 3 and any("with esperanza" in t["conversation"] for t in before.values())
    first = next(t for t in before if "with esperanza" not in before[t]["conversation"])
    conn.execute("DELETE FROM check_items WHERE id = %s", (int(first[1:]),))
    del before[first]
    assert tasks() == before


def _meanwhile(monkeypatch, change):
    """change(another connection) while your own model reads the text."""
    from tealeaves import db
    an._sweep_cache_clear()
    left = [change]

    def reads(self, job_type, messages, schema=None, route="local", gate=None):
        if left:
            with db.tx() as other:
                left.pop()(other)
        return {"items": []}
    monkeypatch.setattr(Model, "complete_json", reads)


def _logged(conn) -> int:
    n = conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0]
    conn.commit()
    return n




@pytest.mark.parametrize("tool,change", [
    (tool, change) for change in ("forgotten", "excluded", "gate", "chat")
    for tool in ("person_profile", "self_profile", "open_loops", "summaries", "topics", "life_events", "search")
    if (tool, change) != ("life_events", "chat")])   # a life event is about a person, not from a chat
def test_what_changed_while_your_own_model_read_stops_the_answer(conn, archive, everywhere, monkeypatch, tool, change):
    from tealeaves.mcp_server import server
    from tealeaves.privacy import forget
    ana = archive["ana"]
    conn.execute("UPDATE findings SET payload = payload || %s::jsonb WHERE kind = 'topic'",
                 (json.dumps({"session_ids": [archive["session"]]}),))
    conn.commit()
    changes = {
        "forgotten": lambda c: forget.forget(c, ana),
        "excluded": lambda c: c.execute("UPDATE persons SET excluded = true WHERE id = %s", (ana,)),
        "chat": lambda c: c.execute("UPDATE chats SET excluded = true WHERE counterpart_person_id = %s", (ana,)),
        "gate": lambda c: monkeypatch.setattr(gate, "status", lambda conn, c: {"open": False, "checks": [
            {"key": "extra_check", "ok": False, "state": "down"}]})}
    args = {"person_profile": (everywhere,), "search": ("tea",)}.get(tool, ())
    if tool == "search":
        _prepared(conn)
    before = _logged(conn)
    getattr(server, tool)(*args)   # it does answer
    assert _logged(conn) == before + 1
    _meanwhile(monkeypatch, changes[change])
    with pytest.raises(server.Refused):
        getattr(server, tool)(*args)
    assert _logged(conn) == before + 1


@pytest.mark.parametrize("change", ["excluded", "gate"])
def test_a_task_is_stopped_by_it_too(conn, keys, monkeypatch, change):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn, short=0)
    check_jobs.start(conn, _checks_cfg())
    conn.commit()
    caller = _caller(conn)
    _meanwhile(monkeypatch, {
        "excluded": lambda c: c.execute("UPDATE persons SET excluded = true WHERE id = %s", (arch["pid"],)),
        "gate": lambda c: monkeypatch.setattr(gate, "status", lambda conn, c: {"open": False, "checks": [
            {"key": "extra_check", "ok": False, "state": "down"}]})}[change])
    with pytest.raises(server.Refused):
        _as(caller, server.check_next)
    assert _logged(conn) == 0


def test_an_answer_with_text_must_say_what_it_was_made_from(conn, archive):
    from tealeaves.mcp_server import server
    with pytest.raises(PermissionError, match="made from"):
        server._respond("summaries", {"summaries": [TEXT]})


@pytest.mark.parametrize("place, why", [("unknown", "as the app can't tell where your own model runs"),
                                        ("outside", "as your own model counts as outside your network")])
def test_figures_dont_go_out_without_an_extra_check_that_was_asked_for(conn, everywhere, monkeypatch, place, why):
    """#464: quellmark, which only the extra check finds, in an answer that counts as figures only."""
    from test_settings_behaviours import _client, _text
    from tealeaves.mcp_server import server, tokens
    monkeypatch.setattr(gate, "reader_place", lambda c: place)
    payload = {"count": 3, "label": "had tea with quellmark"}
    said = server._respond("get_metrics", payload, text=False)
    assert "quellmark" in json.dumps(said)   # what the other checks miss, and why the setting is there
    conn.execute("INSERT INTO settings (key, value, source) VALUES ('anonymiser.llm_sweep_mcp', 'true', 'ui')")
    conn.commit()
    before = _logged(conn)
    with pytest.raises(server.Refused) as e:
        server._respond("get_metrics", payload, text=False)
    assert why in str(e.value) and "List that model in the model gateway" in str(e.value)
    assert "switch off the extra check of figures under Settings, Sharing" in str(e.value)
    assert _logged(conn) == before and SWEPT == []
    tid, _value = tokens.create(conn, "laptop", list(tokens.TOOLS))
    conn.commit()
    with pytest.raises(Exception, match="List that model in the model gateway"):   # as an app calls it: it is recorded
        _call("get_metrics", {"metrics": ["messages"]}, tokens.Caller(tid, "laptop", tuple(tokens.TOOLS)))
    page = html.unescape(_text(_client().get("/apps/calls").text))
    assert f"Refused: The extra check is on but can't run, {why}." in page and "under Settings, Sharing." in page
    monkeypatch.setattr(gate, "reader_place", lambda c: "lan")
    assert "quellmark" not in json.dumps(server._respond("get_metrics", payload, text=False))


def test_any_text_that_leaves_waits_for_an_extra_check_that_was_asked_for(conn, keys, monkeypatch):
    _archive(conn)
    c = cfg.Config({**cfg.DEFAULTS, "anonymiser": {**cfg.DEFAULTS["anonymiser"], "llm_sweep": True}})
    for place in ("unknown", "outside"):
        monkeypatch.setattr(gate, "reader_place", lambda c: place)
        for purpose, leaves in (("outside:topics", False), ("local:topics", False), ("topics", True)):
            with pytest.raises(an.ExtraCheckNotRun):
                an.Anonymiser(conn, c, llm=Model()).pseudonymise("tea with quellmark", purpose, leaves=leaves)
        an.Anonymiser(conn, c, llm=Model()).pseudonymise("tea with quellmark", "preview")   # it stays here
    with pytest.raises(an.ExtraCheckNotRun, match="no model was given"):
        an.Anonymiser(conn, c).pseudonymise("tea with quellmark", "outside:topics")
