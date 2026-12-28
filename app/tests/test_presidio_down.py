"""Presidio switched on but not working (#454): text that would leave the server isn't made, the Requests page says which
check is down, what waits goes on once it works again, and your own model goes on without it. Made-up names only.
Needs DATABASE_URL (see conftest.py)."""
import json
import os
import time

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from conftest import FindsNothing, QuietPresidio, checks_that_run  # noqa: E402
from test_cov_llm_jobs import FakeLLM, _seed  # noqa: E402
from test_cov_mcp_server import archive, secrets  # noqa: E402, F401 - fixtures
from test_cov_worker import _job, _run_once, _set, fake_llm  # noqa: E402, F401 - fake_llm: a stand-in model

from tealeaves import config as cfg, db, jobs  # noqa: E402
from tealeaves.privacy import anonymiser as an  # noqa: E402
from tealeaves.privacy import gate  # noqa: E402


@pytest.fixture(autouse=True)
def _one_process(monkeypatch):
    monkeypatch.setattr(gate, "PROCESS", "other")


class Broken(QuietPresidio):
    def analyze(self, text, language, entities):
        raise MemoryError(text)


KEY = gate.PRESIDIO_KEY + "other"


def _engine(monkeypatch, engine):
    monkeypatch.setattr(an, "_build_presidio", lambda: engine)
    monkeypatch.setattr(an, "_PRESIDIO", {})


def _check(conn):
    conn.commit()
    return next(ch for ch in gate.status(conn, cfg.Config.load(conn))["checks"] if ch["key"] == "presidio")


@pytest.mark.parametrize("engine", [Broken(), None], ids=["an error while reading", "an engine that can't be built"])
def test_nothing_that_would_leave_is_made_and_local_use_goes_on(conn, archive, monkeypatch, caplog, engine):
    _engine(monkeypatch, engine)
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    for purpose in ("mcp:summaries", "outside:topics"):
        for every_check in (True, False):
            with pytest.raises(an.PresidioUnavailable, match=r"the name finder \(Presidio\) isn't working"):
                a.pseudonymise({"text": "Zorbina came by", "more": "Ana Example too"}, purpose, every_check=every_check)
    assert "Zorbina" not in caplog.text
    for purpose in ("local:topics", "preview"):
        assert a.pseudonymise("Ana Example came by", purpose, sweep=False).payload == "Person_001 came by"
    assert _check(conn) == {"key": "presidio", "ok": False, "state": "down", "where": ["other"]}
    assert "Zorbina" not in json.dumps(cfg.get_state(conn, KEY))
    # Switched off it is no failure, and once it works again the next text says so.
    _set(conn, anonymiser__presidio=False)
    assert _check(conn) == {"key": "presidio", "ok": True, "state": "off"}
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    assert a.pseudonymise("hi", "mcp:summaries", every_check=True).payload == "hi"
    _set(conn, anonymiser__presidio=True)
    _engine(monkeypatch, QuietPresidio())
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    assert a.pseudonymise("hi", "mcp:summaries", every_check=True).payload == "hi"
    assert _check(conn) == {"key": "presidio", "ok": True, "state": "ok", "where": []}


def test_the_requests_page_says_which_check_is_down(conn, archive, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = lambda: TestClient(app).get("/requests/checks").text  # noqa: E731
    assert "On: Presidio looks for names, places and organisations." in page()
    for process in ("worker", "mcp"):
        monkeypatch.setattr(gate, "PROCESS", process)
        gate.note_presidio(conn, cfg.Config.load(conn), "it couldn't be started")
    assert "The log of the worker and of the MCP server says why." in page()
    assert "On, but Presidio isn&#39;t working, so no text leaves." in page()
    assert gate.reasons({"checks": [_check(conn)]}) == ["the name finder (Presidio) isn't working"]
    _set(conn, anonymiser__presidio=False)
    assert "Off in Settings, under Privacy checks." in page()


def test_a_job_for_the_outside_model_waits_and_goes_on_by_itself(conn, fake_llm, secrets, monkeypatch):
    """It isn't a failed try, however long it takes."""
    checks_that_run(monkeypatch)
    others = [{"key": k, "ok": True, "state": "ok"} for k in ("recall", "name_model", "extra_check", "reader")]
    monkeypatch.setattr(gate, "status", lambda conn, c: (lambda ch: {"open": ch["ok"], "checks": [ch, *others]})(
        gate._presidio_check(conn, c)))
    chat_id, _pid = _seed(conn, sessions=1)
    _set(conn, analysis__routes__session_summary="outside", analysis__outside__enabled=True,
         analysis__outside__require_preview="never")
    _engine(monkeypatch, Broken())
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()
    sent = lambda: sum(call["route"] == "outside" for llm in fake_llm for call in llm.calls)  # noqa: E731
    _run_once(conn, "gpu")
    status, attempts, why = conn.execute("SELECT status, attempts, last_error FROM jobs WHERE id = %s", (job,)).fetchone()
    assert (status, attempts, sent()) == ("waiting_gate", 0, 0) and "the name finder (Presidio) isn't working" in why
    conn.commit()
    c = cfg.Config.load(conn)
    rec = cfg.get_state(conn, KEY)

    def later(seconds):
        cfg.set_state(conn, KEY, {**rec, "at": time.time() - seconds})
        conn.commit()
        gate.try_presidio(conn, c)
        return _check(conn)["state"]
    assert later(10) == "down" and later(400) == "down"            # tried again, and it still doesn't work
    assert cfg.get_state(conn, KEY)["at"] > time.time() - 60
    _engine(monkeypatch, QuietPresidio())
    assert later(10) == "down" and later(400) == "ok"
    conn.commit()
    _run_once(conn, "cpu")
    _run_once(conn, "gpu")
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "done" and sent() == 1


@pytest.mark.parametrize("this_text", [False, True], ids=["Presidio is down", "one text it can't read"])
def test_your_own_model_outside_your_network_waits_too(conn, fake_llm, secrets, monkeypatch, this_text):
    """Its text leaves the network as well (#467), so without Presidio nothing is sent. The job waits and uses up no try;
    a text that Presidio alone can't read fails, and holds nothing else back."""
    monkeypatch.setattr(gate, "reader_place", lambda c: "outside")
    monkeypatch.setattr(an.name_model, "for_anonymiser", lambda c: FindsNothing())
    monkeypatch.setattr(gate, "_name_model_check", lambda conn, c: ({"state": "ok"}, None))
    monkeypatch.setattr(FindsNothing, "reads", lambda self: True, raising=False)
    chat_id, _pid = _seed(conn, sessions=1)
    _engine(monkeypatch, Broken())
    if this_text:
        monkeypatch.setattr(an, "presidio_works", lambda: True)
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()
    _run_once(conn, "gpu")
    assert not [call for llm in fake_llm for call in llm.calls]
    status, attempts = conn.execute("SELECT status, attempts FROM jobs WHERE id = %s", (job,)).fetchone()
    assert gate.unchecked(conn) is not this_text
    if this_text:
        return
    assert (status, attempts) == ("pending", 0)
    c = cfg.Config.load(conn)
    gate.clear_unchecked(conn, c)
    assert gate.unchecked(conn)      # the names service answers, but Presidio still doesn't work
    _engine(monkeypatch, QuietPresidio())
    gate.note_presidio(conn, c, None)
    conn.commit()
    gate.clear_unchecked(conn, c)
    assert not gate.unchecked(conn)  # so the job goes on


def test_only_the_process_it_fails_in_can_say_it_works(conn, archive, monkeypatch):
    c = cfg.Config.load(conn)
    monkeypatch.setattr(gate, "PROCESS", "worker")
    gate.note_presidio(conn, c, "it failed (MemoryError)")
    monkeypatch.setattr(gate, "PROCESS", "mcp")
    gate.note_presidio(conn, c, "it failed (OSError)")
    assert _check(conn)["where"] == ["worker", "mcp"]
    gate.note_presidio(conn, c, None)
    assert _check(conn)["where"] == ["worker"]
    key = gate.PRESIDIO_KEY + "worker"
    rec = cfg.get_state(conn, key)
    cfg.set_state(conn, key, {**rec, "at": time.time() - 400})
    conn.commit()
    gate.try_presidio(conn, c)
    assert _check(conn)["where"] == ["worker"]
    cfg.set_state(conn, key, {**rec, "at": time.time() - 1000})   # that one has stopped: no word since
    assert _check(conn)["state"] == "ok"


def test_a_restarted_process_tries_it_at_once(conn, archive, monkeypatch):
    c = cfg.Config.load(conn)
    gate.note_presidio(conn, c, "it failed (MemoryError)")
    gate.try_presidio(conn, c)
    assert _check(conn)["state"] == "down"       # this run tried it a moment ago
    monkeypatch.setattr(gate, "RUN", "the next one")
    gate.try_presidio(conn, c)
    assert _check(conn)["state"] == "ok"


def test_the_mcp_server_says_so_at_its_start_and_tries_again(conn, archive, monkeypatch):
    from tealeaves.mcp_server import server
    monkeypatch.setattr(gate, "PROCESS", "mcp")
    _engine(monkeypatch, None)
    server._load_presidio()
    assert _check(conn)["where"] == ["mcp"]
    key = gate.PRESIDIO_KEY + "mcp"
    cfg.set_state(conn, key, {**cfg.get_state(conn, key), "at": time.time() - 400})
    conn.commit()
    _engine(monkeypatch, QuietPresidio())
    server._try_presidio()
    assert _check(conn)["state"] == "ok"


def test_an_engine_that_couldnt_be_built_is_tried_again_after_a_while(monkeypatch):
    built = []
    monkeypatch.setattr(an, "_build_presidio", lambda: built.append(1) or (QuietPresidio() if len(built) > 1 else None))
    monkeypatch.setattr(an, "_PRESIDIO", {})
    assert not an.presidio_works() and not an.presidio_works() and len(built) == 1
    an._PRESIDIO["at"] -= an.PRESIDIO_RETRY_SECONDS
    assert an.presidio_works() and an.presidio_works() and len(built) == 2


class Picky(QuietPresidio):
    """Fails on one text only."""
    def analyze(self, text, language, entities):
        if "zorb" in text:
            raise ValueError(text)
        return []


def test_a_text_it_cant_read_doesnt_hold_back_the_others(conn, archive, monkeypatch):
    _engine(monkeypatch, Picky())
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    with pytest.raises(an.PresidioFailed, match=r"can't read this text: it failed \(ValueError\)$"):
        a.pseudonymise(["zorb", "hi"], "mcp:summaries", every_check=True)
    assert _check(conn)["state"] == "ok"
    assert a.pseudonymise(["ho", "hi"], "mcp:summaries", every_check=True).payload == ["ho", "hi"]


def test_a_conversation_it_cant_read_doesnt_end_the_job_for_the_others(conn, fake_llm, secrets, monkeypatch):
    """On the outside route too: the others are summarised, and that one is marked as failed."""
    checks_that_run(monkeypatch)
    monkeypatch.setattr(gate, "status", lambda conn, c: {"open": True, "checks": []})
    chat_id, _pid = _seed(conn, sessions=3)
    _set(conn, analysis__routes__session_summary="outside", analysis__outside__enabled=True,
         analysis__outside__require_preview="never")
    conn.execute("""UPDATE messages SET body = 'zorb ' || body WHERE id =
                    (SELECT first_message_id FROM sessions ORDER BY id LIMIT 1)""")
    _engine(monkeypatch, Picky())
    job = jobs.enqueue(conn, "session_summary", {"chat_id": chat_id})
    conn.commit()
    _run_once(conn, "gpu")
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "done"
    assert conn.execute("SELECT count(*) FROM sessions WHERE summary_failed_at IS NOT NULL").fetchone()[0] == 1
    assert sum(call["route"] == "outside" for llm in fake_llm for call in llm.calls) == 2


def test_an_english_text_doesnt_say_that_chinese_works_again(conn, archive, monkeypatch):
    class NoChinese(QuietPresidio):
        supported_languages = ["en", "zh"]

        def analyze(self, text, language, entities):
            if language == "zh":
                raise MemoryError(text)
            return []
    _engine(monkeypatch, NoChinese())
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    with pytest.raises(an.PresidioUnavailable):
        a.pseudonymise("你好", "mcp:summaries", every_check=True)
    a.pseudonymise("hello", "mcp:summaries", every_check=True)
    assert _check(conn)["state"] == "down"


def test_figures_alone_dont_say_that_it_works_again(conn, archive):
    c = cfg.Config.load(conn)
    gate.note_presidio(conn, c, "it failed (MemoryError)")
    a = an.Anonymiser(conn, c)
    assert a.pseudonymise({"n": 3, "note": " "}, "mcp:people").payload == {"n": 3, "note": " "}
    assert _check(conn)["state"] == "down"
    a.pseudonymise({"n": 3, "note": "three"}, "mcp:people")
    assert _check(conn)["state"] == "ok"


def test_a_long_transaction_doesnt_keep_the_record_locked(conn, archive, monkeypatch):
    """One answer can hold several texts, and a job's transaction is open while the outside model answers."""
    c = cfg.Config.load(conn)
    gate.note_presidio(conn, c, "it failed (MemoryError)")
    a = an.Anonymiser(conn, c)
    a.pseudonymise("three", "mcp:people")          # works again; conn hasn't committed
    _engine(monkeypatch, Broken())
    with db.tx() as other:
        other.execute("SET lock_timeout = '2s'")
        cfg.set_state(other, KEY, {"at": 0, "run": "x"})
    with pytest.raises(an.PresidioUnavailable):
        a.pseudonymise("four", "mcp:people")
    assert _check(conn)["state"] == "down"


class NoChinese(QuietPresidio):
    supported_languages = ["en", "zh"]

    def analyze(self, text, language, entities):
        if language == "zh":
            raise OSError(text)
        return []


def test_the_chinese_model_alone_can_be_down(conn, archive, monkeypatch):
    _engine(monkeypatch, NoChinese())
    with pytest.raises(an.PresidioUnavailable):
        an.Anonymiser(conn, cfg.Config.load(conn)).pseudonymise("你好", "mcp:people")
    assert _check(conn)["state"] == "down"


def test_a_text_isnt_blamed_when_the_engine_starts_after_all(conn, archive, monkeypatch):
    built = []
    monkeypatch.setattr(an, "_build_presidio", lambda: built.append(1) or (QuietPresidio() if len(built) > 1 else None))
    monkeypatch.setattr(an, "_PRESIDIO", {})
    monkeypatch.setattr(an, "PRESIDIO_RETRY_SECONDS", 0)
    a = an.Anonymiser(conn, cfg.Config.load(conn))
    with pytest.raises(an.PresidioUnavailable):
        a.pseudonymise("hi", "mcp:people")
    assert _check(conn)["state"] == "ok" and a.pseudonymise("hi", "mcp:people").payload == "hi"


def test_the_extra_check_isnt_asked_for_text_that_wont_leave(conn, archive, monkeypatch):
    _engine(monkeypatch, Broken())
    llm = FakeLLM()
    with pytest.raises(an.PresidioUnavailable):
        an.Anonymiser(conn, cfg.Config.load(conn), llm=llm, name_detector=FindsNothing()).pseudonymise(
            "hi there", "mcp:summaries", every_check=True)
    assert llm.calls == []


def test_a_measurement_stops_rather_than_count_what_presidio_never_read(conn, archive, monkeypatch):
    """A message that it alone can't read still counts, as one that it found nothing in."""
    from tealeaves.__main__ import _archive_recall
    from tealeaves.privacy import names_train
    c = cfg.Config.load(conn)
    monkeypatch.setattr(names_train, "measured_messages", lambda *a: ["zorb and Ana", "Ana came"])
    _engine(monkeypatch, Picky())
    assert _archive_recall(conn, c, None, 10)["messages"] == 2
    _engine(monkeypatch, Broken())
    for detector in (None, FindsNothing()):
        with pytest.raises(an.PresidioUnavailable):
            _archive_recall(conn, c, None, 10, detector=detector)
    group = names_train.Group(names={"ana": {1}}, messages=["Ana came"])
    monkeypatch.setattr(an.Anonymiser, "_ask_name_model", lambda self, texts: None)
    with pytest.raises(an.PresidioUnavailable):
        names_train.measure_groups(conn, c, [group], None, None)


def test_a_message_presidio_cant_read_teaches_no_ordinary_words(monkeypatch):
    from tealeaves.privacy import names_train
    _engine(monkeypatch, Picky())
    read = names_train.Flagger().spans_many(["ask zorb about lunch", "ask about lunch"])
    assert (4, 8) in read[0] and read[1] == []
