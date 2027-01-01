"""The privacy level As written (#595): real names and messages leave, only while it is on, and never those of people who were
forgotten or kept out. test_privacy_level.py has the other two levels. Invented names only. Needs DATABASE_URL (see conftest.py)."""
import json
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_check_jobs import _archive, _as, _caller, keys  # noqa: E402, F401 - fixtures
from test_check_jobs import _cfg as _checks_cfg  # noqa: E402
from test_cov_mcp_server import _person, archive, secrets  # noqa: E402, F401 - fixtures
from test_every_check import (SENT, SWEPT, TEXT, Model, _nothing_left, every_check, everywhere)  # noqa: E402, F401 - fixtures
from test_privacy_level import APPS, _ask_outside, _levels, _on, _page, _switch, checks  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg  # noqa: E402
from tealeaves.privacy import level, outbound  # noqa: E402
from tealeaves.privacy.anonymiser import Anonymiser, ForgottenUnknown  # noqa: E402
from tealeaves.privacy.as_written import AsWritten  # noqa: E402

SAID = "Ana Example told Cleo Example that Zorbina is at 12 Elm Street, call +65 6123 4567"
WRITTEN = SAID.replace("Cleo Example", "[NAME]")   # the archive has Cleo kept out


def _made(conn, text=SAID, way="outside") -> AsWritten:
    return Anonymiser(conn, cfg.Config.load(conn), llm=Model()).as_written({"user": text}, purpose=f"{way}:topics", way=way)


def _job(conn) -> int:
    return conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'topics', gen_random_uuid(), 'running') RETURNING id").fetchone()[0]


# ---------------------------------------------------------------- what leaves

def test_a_job_sends_the_text_as_it_is_and_no_check_is_asked(conn, archive, checks):
    for key in ("recall", "presidio", "name_model", "extra_check"):
        checks[key] = "down"
    _on(conn, outside="as_written")
    res, route, _model = _ask_outside(conn, text=SAID)
    ((sent_to, messages),) = SENT
    assert sent_to == route == "outside" and messages[-1]["content"] == WRITTEN and res["summary"] == WRITTEN
    assert SWEPT == [] and _levels(conn) == [level.AS_WRITTEN]
    assert conn.execute("SELECT replacements, caught FROM outbound_log").fetchone() == (1, 0)


def test_only_the_highest_level_makes_such_a_text(conn, archive):
    for outside, apps in (("careful", "as_written"), ("own_decision", "careful")):
        _on(conn, outside, apps)
        with pytest.raises(level.Changed):
            _made(conn)
    _on(conn, apps="as_written")
    assert _made(conn, way="apps").payload == {"user": WRITTEN}


def test_no_door_takes_it_on_another_level_or_for_the_other_way(conn, archive, checks):
    _on(conn, "as_written", "as_written")
    c, job = cfg.Config.load(conn), _job(conn)
    clean, for_apps = _made(conn), _made(conn, way="apps")
    with pytest.raises(outbound.NotAllowed):
        outbound.send_to_outside(conn, c, Model(), job, "topics", for_apps, [], {}, [])
    for door in (lambda: outbound.log_mcp(conn, clean, "topics"), lambda: outbound.hold_for_mcp(conn, c, "check_labels", clean),
                 lambda: outbound.log_mcp(conn, for_apps, "get_metrics", text=False),
                 lambda: outbound.log_mcp(conn, AsWritten({}, [], "mcp:topics", "apps"), "topics")):
        with pytest.raises(outbound.NotAllowed):
            door()
    for lower in ("own_decision", "careful"):
        _on(conn, lower, lower)
        with pytest.raises(outbound.GateShut, match="was changed while this was made ready"):
            outbound.send_to_outside(conn, c, Model(), job, "topics", clean, [], {}, [])
        with pytest.raises(level.Changed):
            outbound.log_mcp(conn, for_apps, "topics")
    assert SENT == [] and _levels(conn) == []


def test_going_back_holds_for_a_further_try(conn, archive, checks):
    class Busy(Model):
        def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
            _on(conn, outside="own_decision")
            gate.still()
    _on(conn, outside="as_written")
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn, text=SAID, model=Busy())


def test_a_text_with_stand_ins_never_counts_as_one_as_written(conn, archive, checks):
    """Made on My own decision, and sent while As written is on by then."""
    _switch(conn, name_model__enabled=True, llm_sweep=False)
    _on(conn, outside="own_decision")
    clean = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True, own_decision="outside")
    _on(conn, outside="as_written")
    assert level.fits(conn, clean, "outside") == level.OWN_DECISION


# ---------------------------------------------------------------- whom you keep out or forgot

def test_a_name_they_share_is_theirs_only_where_it_stands_alone(conn, archive):
    """Cleo Example is kept out, and Ana Example isn't."""
    _on(conn, outside="as_written")
    assert _made(conn, "Ana Example and Cleo met example, said Ana").payload["user"] == "Ana Example and [NAME] met [NAME], said Ana"


def test_someone_forgotten_is_not_named_to_anyone(conn, archive, checks):
    from tealeaves.privacy import forget
    forget.forget(conn, _person(conn, "Milo Quorvix"))
    conn.commit()
    _on(conn, outside="as_written")
    _ask_outside(conn, text="milo quorvix and Ana Example, then QUORVIX")
    assert SENT[0][1][-1]["content"] == "[NAME] and Ana Example, then [NAME]"


def test_without_the_key_that_says_who_was_forgotten_nothing_goes(conn, archive, checks, monkeypatch):
    _on(conn, "as_written", "as_written")
    checks["forgotten_names"] = "other_key"
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn, text=SAID)
    del checks["forgotten_names"]           # the gate looked before the key was changed
    real = Anonymiser._read_gone

    def waiting(self):
        real(self)
        self.gone = type("Waiting", (), {"waiting": True, "__bool__": lambda s: True, "spans": lambda s, t: []})()
    monkeypatch.setattr(Anonymiser, "_read_gone", waiting)
    with pytest.raises(ForgottenUnknown):
        _made(conn)
    assert SENT == []


def test_a_request_about_someone_who_is_kept_out_is_not_sent(conn, archive, checks):
    _on(conn, outside="as_written")
    with pytest.raises(outbound.NotAllowed, match="excluded person"):
        outbound.send_to_outside(conn, cfg.Config.load(conn), Model(), _job(conn), "topics", _made(conn), [], {}, [archive["cleo"]])


def test_forget_deletes_what_waits_with_a_name_in_it(conn, archive, checks):
    """Nothing in the text is replaced, so the request says itself who is named in it."""
    milo = _person(conn, "Milo Quorvix")
    _on(conn, outside="as_written")
    with pytest.raises(outbound.HeldForApproval):
        _ask_outside(conn, mode="always", text="Milo Quorvix has a key")
    conn.commit()
    assert outbound.made_from(conn, [archive["ana"]]) == (0, 0) and outbound.made_from(conn, [milo]) == (1, 0)
    assert outbound.purge_previews(conn, [milo]) == 1


def test_forget_deletes_an_answer_that_names_them(conn, archive, checks):
    from tealeaves.analysis import llm_jobs
    _on(conn, outside="as_written")
    job, milo = _job(conn), _person(conn, "Milo Quorvix")
    clean = _made(conn, "Milo Quorvix has a key")
    from test_privacy_level import _set
    _set(conn, analysis__outside__enabled=True, analysis__outside__require_preview="never")
    outbound.send_to_outside(conn, cfg.Config.load(conn), Model(), job, "topics", clean, [{"content": "Milo Quorvix"}], llm_jobs.SCHEMAS["topics"], [])
    assert conn.execute("SELECT person_ids FROM outside_answers").fetchall() == [([milo],)]
    outbound.purge_previews(conn, [milo])
    assert conn.execute("SELECT count(*) FROM outside_answers").fetchone()[0] == 0


# ---------------------------------------------------------------- connected apps

def test_an_app_gets_the_names_and_still_asks_with_stand_ins(conn, everywhere, checks):
    from tealeaves.mcp_server import server
    checks["recall"] = "low"
    _on(conn, apps="as_written")
    for out in (server.person_profile(everywhere), server.summaries(), server.search("tea")):
        assert TEXT in json.dumps(out) and out["names"] == {everywhere: "Ana Example"}
    people = server.list_people()
    assert set(people["names"].values()) == {"Ana Example", "Ben Example"} and "Cleo" not in json.dumps(people)
    assert _levels(conn)[-4:] == [level.AS_WRITTEN] * 4 and SWEPT == []
    assert "names" not in server.import_status()
    _on(conn)
    assert "Ana" not in json.dumps(server.list_people())


def test_someone_forgotten_while_an_answer_is_made_stops_it(conn, everywhere, archive, checks, monkeypatch):
    from tealeaves.mcp_server import server
    _on(conn, apps="as_written")
    make = Anonymiser.as_written

    def then_kept_out(self, *a, **k):
        clean = make(self, *a, **k)
        self.conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (archive["ben"],))
        return clean
    monkeypatch.setattr(Anonymiser, "as_written", then_kept_out)
    with pytest.raises(server.Refused, match="removed or changed"):
        server.list_people()


def test_the_label_tasks_keep_their_stand_ins(conn, keys, checks):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    _archive(conn)
    conn.execute("UPDATE messages SET body = body || '. ' || %s", (TEXT,))
    check_jobs.start(conn, _checks_cfg())
    conn.commit()
    caller = _caller(conn)
    _switch(conn, llm_sweep=True)
    _on(conn, apps="as_written")
    out = _as(caller, server.check_next, limit=5)
    assert out["tasks"] and "names" not in out
    _nothing_left(out)
    assert _levels(conn)[-1] == level.OWN_DECISION
    checks["presidio"] = "down"                # their checks still have to work
    assert _as(caller, server.check_next, limit=5)["tasks"] == []


# ---------------------------------------------------------------- the pages

def test_a_waiting_request_shows_the_text_with_its_names(conn, archive, checks):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    _on(conn, outside="as_written")
    with pytest.raises(outbound.HeldForApproval):
        _ask_outside(conn, mode="per_job_type", text=SAID)
    conn.commit()
    pid = conn.execute("SELECT max(id) FROM outbound_pending").fetchone()[0]
    conn.commit()
    page = _page(TestClient(app), f"/requests/waiting/{pid}")
    assert 'Ana Example told <mark class="tok">[NAME]</mark> that' in page and "It goes with the real names and messages. Names left out, of people you forgot or keep out: 1." in page


def test_forget_and_delete_say_what_left_as_written(conn):
    from tealeaves import leftovers
    for to, on in (("outside", 3), ("outside", None), ("mcp", 2), ("mcp", 3)):
        conn.execute("""INSERT INTO outbound_log (destination, purpose, payload_hash, replacements, approved_by, level)
                        VALUES (%s, 'outside:topics', 'x', 0, 'preview', %s)""", (to, on))
    left = {x.key: x.text for x in leftovers.can_stay(conn, cfg.Config.load(conn))}
    assert {"as_written_outside", "outside", "as_written_mcp", "apps"} <= set(left)
    conn.execute("DELETE FROM outbound_log WHERE coalesce(level, 1) < 3")
    left = {x.key for x in leftovers.can_stay(conn, cfg.Config.load(conn))}
    assert {"as_written_outside", "as_written_mcp"} <= left and not {"outside", "apps"} & left
