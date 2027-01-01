"""Fixes for the bugs the coverage tests found (#109): Try again on a job whose work is queued again, the word
"unknown", a failed model sweep, a confidence in words, model-bakeoff before the first import, a declined payload
after its kind is approved, and the synthetic export's order. Needs DATABASE_URL (see conftest.py) except where noted.
"""
import os
from datetime import datetime
from urllib.parse import unquote_plus

import pytest
from cryptography.fernet import Fernet

from tealeaves import config as cfg

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def _job(conn, status, key="session_summary:7"):
    return conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status, attempts, last_error) "
                        "VALUES ('gpu', 'session_summary', %s, %s, 3, 'boom') RETURNING id", (key, status)).fetchone()[0]


# ---------- Try again ----------

@needs_db
def test_try_again_on_work_queued_again_clears_the_failed_copy(conn):
    failed, queued = _job(conn, "failed"), _job(conn, "pending")
    conn.commit()
    res = _client().post(f"/jobs/{failed}/retry", follow_redirects=False)
    assert res.status_code == 303
    assert "already queued again" in unquote_plus(res.headers["location"])
    assert conn.execute("SELECT id, status FROM jobs ORDER BY id").fetchall() == [(queued, "pending")]


@needs_db
def test_try_again_puts_a_failed_job_back_and_leaves_other_jobs_alone(conn):
    failed, done = _job(conn, "failed"), _job(conn, "done", key="session_summary:8")
    conn.commit()
    c = _client()
    assert c.post(f"/jobs/{failed}/retry", follow_redirects=False).headers["location"] == "/status"
    assert conn.execute("SELECT status, attempts, last_error, finished_at FROM jobs WHERE id = %s",
                        (failed,)).fetchone() == ("pending", 0, None, None)  # the failed try's error is cleared
    res = c.post(f"/jobs/{done}/retry", follow_redirects=False)
    assert "isn't waiting to be tried again" in unquote_plus(res.headers["location"])
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (done,)).fetchone()[0] == "done"
    assert "isn't waiting" in unquote_plus(c.post("/jobs/999999/retry", follow_redirects=False).headers["location"])


# ---------- the anonymiser ----------

def _anon(conn, llm=None):
    from tealeaves.privacy import anonymiser as an
    c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"anonymiser": {"presidio": False}}))
    return an.Anonymiser(conn, c, keyring=an.Keyring(Fernet.generate_key().decode()), llm=llm)


def _person(conn, name, nicknames=()):
    return conn.execute("INSERT INTO persons (display_name, nicknames) VALUES (%s, %s) RETURNING id",
                        (name, list(nicknames))).fetchone()[0]


@needs_db
def test_the_word_unknown_and_a_bare_id_are_not_names(conn):
    one = _person(conn, "Unknown 8123")
    _person(conn, "Unknown")
    nameless = _person(conn, "Unknown 8124", nicknames=["Big Kev"])
    a = _anon(conn)
    out, reps = a.clean_text("The cause is unknown; Unknown 8123 joined, ticket 8123. Big Kev came.", False)
    toks = [a.person_token(one), a.person_token(nameless)]
    assert out == f"The cause is unknown; {toks[0]} joined, ticket 8123. {toks[1]} came."
    assert [r.token for r in reps] == toks


class FlakyModel:
    def __init__(self):
        self.calls, self.down = 0, True

    def complete_json(self, job_type, messages, schema, route, with_names=True):
        self.calls += 1
        if self.down:
            raise RuntimeError("model down")
        return {"items": [{"text": "Uncle Lim", "kind": "person"}]}


@needs_db
def test_a_failed_sweep_is_tried_again_and_a_good_one_is_kept(conn):
    from tealeaves.privacy import anonymiser as an
    an._sweep_cache_clear()
    model = FlakyModel()
    a = _anon(conn, llm=model)
    assert a.clean_text("Uncle Lim says hi", True)[0] == "Uncle Lim says hi"  # sweep failed: passes 1 and 2 only
    model.down = False
    assert a.clean_text("Uncle Lim says hi", True)[0] == "Person_001 says hi"  # tried again, not the cached failure
    # Uncle Lim is now a saved find, so the text the sweep reads is "Person_001 says hi": asked once, then cached.
    a.clean_text("Uncle Lim says hi", True)
    a.clean_text("Uncle Lim says hi", True)
    assert model.calls == 3
    an._sweep_cache_clear()


def test_the_sweep_cache_knows_a_model_by_its_gateway_and_alias_and_stays_bounded(monkeypatch):
    from types import SimpleNamespace

    from tealeaves.privacy import anonymiser as an
    from tealeaves.privacy import gate
    an._sweep_cache_clear()
    calls = []

    def model(alias):
        return SimpleNamespace(base="http://gw", local_alias=alias, complete_json=lambda *a, **k: (
            calls.append(alias) or {"items": []}))

    an._sweep_cached(model("a"), "same text")
    an._sweep_cached(model("a"), "same text")  # a new client for the same model: answered from the cache
    an._sweep_cached(model("b"), "same text")  # another model: asked again
    assert calls == ["a", "b"]
    # the model behind the name (#457): another one is asked again, and nothing is kept or read while it can't be told
    behind = {}
    monkeypatch.setattr(gate, "reader_model", lambda c: behind["now"])
    for now, asked in (({"model": "x", "revision": "1"}, 1), ({"model": "x", "revision": "1"}, 0),
                       ({"model": "x", "revision": "2"}, 1), ({"model": "y", "revision": "1"}, 1), (None, 1), (None, 1),
                       ({"model": "y", "revision": "1"}, 0), ({"model": "x", "revision": "1"}, 1)):   # back to an old one
        behind["now"] = now
        calls.clear()
        client = model("a")
        client.c = object()
        an._sweep_cached(client, "same text")
        assert len(calls) == asked, now
    # seen to change while it answered: whose answer it is isn't known, so it isn't kept
    seen = iter([{"model": "x", "revision": "1"}] + [{"model": "z", "revision": "1"}] * 3)
    monkeypatch.setattr(gate, "reader_model", lambda c: next(seen))
    calls.clear()
    an._sweep_cached(client, "other text")
    an._sweep_cached(client, "other text")
    assert len(calls) == 2
    monkeypatch.setattr(an, "SWEEP_CACHE_SIZE", 2)
    for n in range(5):
        an._sweep_cached(model("a"), f"text {n}")
    assert len(an._SWEEP_CACHE) == 2
    an._sweep_cache_clear()


# ---------- the model's numbers ----------

def test_a_confidence_in_words_drops_only_that_rating():
    from tealeaves.analysis.llm_jobs import _clean_labels, _number
    refs = {"S1": 11}
    res = {"big_five": {"openness": {"score": 4, "confidence": "high", "evidence": ["S1"]},
                        "agreeableness": {"score": 3, "confidence": 0.6, "evidence": ["S1"]}},
           "values": [{"value": "benevolence", "confidence": "very", "evidence": ["S1"]},
                      {"value": "achievement", "evidence": ["S1"]}]}
    out, _ = _clean_labels(res, refs, min_disagreements_ok=True)
    assert "openness" not in out["big_five"] and out["big_five"]["agreeableness"]["score"] == 3
    assert [v["value"] for v in out["values"]] == ["achievement"] and out["values"][0]["confidence"] == 0.3
    assert (_number(None, 0.5), _number("0.7", 0.5), _number(True, 0.5), _number([], 0.5)) == (0.5, 0.7, None, None)


@needs_db
def test_nothing_runs_before_the_owner_is_known(conn, monkeypatch, capsys):
    from tealeaves import __main__ as cli
    from tealeaves.analysis import llm_jobs
    with pytest.raises(llm_jobs.NoOwner, match="aren't known yet"):
        llm_jobs.Ctx(conn, cfg.Config(cfg.DEFAULTS), llm=None, job_id=0)
    monkeypatch.setattr("tealeaves.llm.LLM", lambda c, conn=None: object())
    with pytest.raises(SystemExit, match="model-bakeoff: you aren't known yet"):
        cli.main(["model-bakeoff", "-n", "1"])


# ---------- a declined payload ----------

@needs_db
def test_a_declined_payload_stays_declined_after_its_kind_is_approved_or_previews_go_off(conn, gate_open):
    from tealeaves.privacy import outbound
    from tealeaves.privacy.outbound import CleanPayload
    clean = CleanPayload({"messages": ["Person_001: hi"]}, [], "session_summary", every_check=True, left_on=frozenset({"presidio", "name_model", "extra_check"}), _minted=True)
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'session_summary', 'k') "
                       "RETURNING id").fetchone()[0]

    class Model:
        calls = 0

        def complete_json(self, *a, **k):
            Model.calls += 1
            return {}

    def send(mode):
        c = cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"outside": {"require_preview": mode}}}))
        return outbound.send_to_outside(conn, c, Model(), job, "session_summary", clean, [], {}, [])

    with pytest.raises(outbound.HeldForApproval):
        send("per_job_type")
    conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    outbound.approve_type(conn, "session_summary")
    for mode in ("per_job_type", "never", "always"):
        with pytest.raises(PermissionError, match="rejected"):
            send(mode)
    assert Model.calls == 0
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0


# ---------- the synthetic export ----------

def test_the_synthetic_export_keeps_ids_and_times_in_order():
    from tealeaves import synth
    for later in (False, True):
        data = synth.build(later=later)
        for chat in data["chats"]["list"]:
            msgs = chat["messages"]
            ids = [m["id"] for m in msgs]
            assert ids == sorted(ids), chat["name"]
            times = [datetime.fromisoformat(m["date"]) for m in msgs]
            assert times == sorted(times), chat["name"]
            if chat["type"] == "private_supergroup":
                assert msgs[0].get("action") == "create_group"
