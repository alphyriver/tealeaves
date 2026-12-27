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


class Broken(QuietPresidio):
    def analyze(self, text, language, entities):
        raise MemoryError(text)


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
    assert _check(conn) == {"key": "presidio", "ok": False, "state": "down"}
    assert "Zorbina" not in json.dumps(cfg.get_state(conn, gate.PRESIDIO_KEY))
    # Switched off it is no failure, and once it works again the next text says so.
    _set(conn, anonymiser__presidio=False)
    assert _check(conn) == {"key": "presidio", "ok": True, "state": "off"}
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    assert a.pseudonymise("hi", "mcp:summaries", every_check=True).payload == "hi"
    _set(conn, anonymiser__presidio=True)
    _engine(monkeypatch, QuietPresidio())
    a = an.Anonymiser(conn, cfg.Config.load(conn), llm=FakeLLM(), name_detector=FindsNothing())
    assert a.pseudonymise("hi", "mcp:summaries", every_check=True).payload == "hi"
    assert _check(conn) == {"key": "presidio", "ok": True, "state": "ok"}


def test_the_requests_page_says_which_check_is_down(conn, archive, monkeypatch):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = lambda: TestClient(app).get("/requests/checks").text  # noqa: E731
    assert "On: Presidio looks for names, places and organisations." in page()
    gate.note_presidio(conn, cfg.Config.load(conn), "it couldn't be started")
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
    rec = cfg.get_state(conn, gate.PRESIDIO_KEY)

    def later(seconds):
        cfg.set_state(conn, gate.PRESIDIO_KEY, {**rec, "at": time.time() - seconds})
        conn.commit()
        gate.try_presidio(conn, c)
        return _check(conn)["state"]
    assert later(10) == "down" and later(400) == "down"            # tried again, and it still doesn't work
    assert cfg.get_state(conn, gate.PRESIDIO_KEY)["at"] > time.time() - 60
    _engine(monkeypatch, QuietPresidio())
    assert later(10) == "down" and later(400) == "ok"
    conn.commit()
    _run_once(conn, "cpu")
    _run_once(conn, "gpu")
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "done" and sent() == 1


def test_only_the_process_it_fails_in_can_say_it_works(conn, archive, monkeypatch):
    gate.note_presidio(conn, cfg.Config.load(conn), "it failed (MemoryError)")
    monkeypatch.setattr(gate.socket, "gethostname", lambda: "another")
    c = cfg.Config.load(conn)
    gate.note_presidio(conn, c, None)
    rec = cfg.get_state(conn, gate.PRESIDIO_KEY)
    cfg.set_state(conn, gate.PRESIDIO_KEY, {**rec, "at": time.time() - 400})
    conn.commit()
    gate.try_presidio(conn, c)
    assert _check(conn)["state"] == "down"
    cfg.set_state(conn, gate.PRESIDIO_KEY, {**rec, "at": time.time() - 1000})   # that one has stopped: no word since
    assert _check(conn)["state"] == "ok"


def test_the_mcp_server_says_so_at_its_start_and_tries_again(conn, archive, monkeypatch):
    from tealeaves.mcp_server import server
    _engine(monkeypatch, None)
    server._load_presidio()
    assert _check(conn)["state"] == "down"
    cfg.set_state(conn, gate.PRESIDIO_KEY, {**cfg.get_state(conn, gate.PRESIDIO_KEY), "at": time.time() - 400})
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
        cfg.set_state(other, gate.PRESIDIO_KEY, None)
        cfg.set_state(other, gate.PRESIDIO_KEY, {"at": 0, "by": "x"})
    with pytest.raises(an.PresidioUnavailable):
        a.pseudonymise("four", "mcp:people")
    assert _check(conn)["state"] == "down"
