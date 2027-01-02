"""The privacy level of each way out (#595): what leaves on Careful and on "My own decision", what stops it, and that going back
holds for the very next request. test_privacy_level_page.py has who can raise one. Invented names only. Needs DATABASE_URL (see conftest.py)."""
import json
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

from test_check_jobs import _archive, _as, _caller, keys  # noqa: E402, F401 - fixtures
from test_check_jobs import _cfg as _checks_cfg  # noqa: E402
from test_cov_mcp_server import _prepared, archive, secrets  # noqa: E402, F401 - fixtures
from test_every_check import (SENT, SWEPT, TEXT, Model, Names, _nothing_left, every_check, everywhere)  # noqa: E402, F401 - fixtures

from tealeaves import config as cfg, db  # noqa: E402
from tealeaves.privacy import gate, level, names, outbound  # noqa: E402

APPS = level.WAYS["apps"]
ON = {"recall": "ok", "presidio": "ok", "name_model": "ok", "extra_check": "ok", "reader": "lan"}


@pytest.fixture()
def checks(monkeypatch):
    """The gate's checks, as set here: {key: state}."""
    states = dict(ON)
    monkeypatch.setattr(gate, "status", lambda conn, c: {
        "open": all(states[k] == v for k, v in ON.items()),
        "checks": [{"key": k, "ok": v in ("ok", "lan") or (k, v) == ("presidio", "off"), "state": v} for k, v in states.items()]})
    return states


def _set(conn, **values):
    for key, value in values.items():
        cfg.set_ui_setting(conn, key.replace("__", "."), value)
    conn.commit()


def _on(conn, outside="careful", apps="careful"):
    _set(conn, analysis__outside__privacy_level=outside, mcp__privacy_level=apps)


def _switch(conn, **switches):
    """A switch of a check, as Settings or config.yaml has it."""
    for key, on in switches.items():
        conn.execute("""INSERT INTO settings (key, value, source) VALUES (%s, %s, 'ui')
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (f"anonymiser.{key.replace('__', '.')}", json.dumps(on)))
    conn.commit()


def _ask_outside(conn, mode="never", text=TEXT, model=None):
    """One request of a job, with the settings as they are saved now."""
    from tealeaves.analysis import llm_jobs
    _set(conn, analysis__routes__session_summary="outside", analysis__outside__enabled=True, analysis__outside__require_preview=mode)
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'session_summary', gen_random_uuid(), 'running') RETURNING id").fetchone()[0]
    ctx = llm_jobs.Ctx(conn, cfg.Config.load(conn), model or Model(), job_id=job)
    ctx.budget = lambda *a, **k: type("Any", (), {"check": lambda self, user, **k: None})()
    return ctx.run("session_summary", "Summarise this.", text, [])


def _levels(conn, table="outbound_log"):
    return [r[0] for r in conn.execute(f"SELECT level FROM {table} ORDER BY id")]


# ---------------------------------------------------------------- what stops a text

def test_an_install_starts_on_careful_for_both_ways_out(conn):
    c = cfg.Config.load(conn)
    assert [level.of(c, way) for way in level.WAYS] == [level.CAREFUL] * 2 and level.raised(conn, c) == []


def test_careful_stops_at_every_check_and_my_own_decision_at_what_should_work():
    """Every reason the gate can give, so that a new one has to be put on one side or the other."""
    lifted = {(key, state) for key, state in gate.REASONS if not level.stops({"key": key, "ok": False, "state": state}, level.OWN_DECISION)}
    assert lifted == {(key, state) for key, state in gate.REASONS if key in ("recall", "reader")} | {("name_model", "off"), ("extra_check", "off")}
    assert all(level.stops({"key": key, "ok": False, "state": state}, level.CAREFUL) for key, state in gate.REASONS)
    assert level.stops({"key": "a_new_check", "ok": False, "state": "down"}, level.OWN_DECISION)


@pytest.mark.parametrize("state", ["low", "old", "not_measured", "other_model"])
def test_a_low_or_missing_figure_stops_text_on_careful_alone(conn, archive, checks, state):
    checks["recall"] = state
    with pytest.raises(outbound.GateShut, match="waits until the privacy checks pass: "):
        _ask_outside(conn)
    _on(conn, apps="own_decision")       # the other way's level changes nothing here
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn)
    assert SENT == [] and _levels(conn) == []
    _on(conn, outside="own_decision")
    _ask_outside(conn)
    ((route, messages),) = SENT
    assert route == "outside" and _levels(conn) == [level.OWN_DECISION]
    _nothing_left(messages)              # every check is on, so each still replaced what it finds


@pytest.mark.parametrize("key, state", [("presidio", "down"), ("name_model", "down"), ("name_model", "outside"),
                                        ("extra_check", "down"), ("extra_check", "outside")])
def test_a_check_that_is_on_and_does_not_work_stops_text_on_both_levels(conn, archive, checks, key, state):
    checks[key] = state
    for outside in ("careful", "own_decision"):
        _on(conn, outside=outside)
        with pytest.raises(outbound.GateShut):
            _ask_outside(conn)
    assert SENT == [] and SWEPT == [] and _levels(conn) == []


def test_a_check_that_is_switched_off_is_not_asked_for_on_my_own_decision(conn, archive, checks, monkeypatch):
    checks.update(name_model="off", extra_check="off", reader="unknown", recall="not_measured")
    _switch(conn, llm_sweep=False)
    monkeypatch.setattr(names, "for_anonymiser", lambda c: None)
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn)
    _on(conn, outside="own_decision")
    _ask_outside(conn)
    said = json.dumps(SENT[0][1]).lower()
    assert SWEPT == [] and "zorbina" not in said       # the check of capitals has no switch
    assert "quellmark" in said and "toviq" in said     # which the two that are off would have found


def test_one_check_off_leaves_the_others_on(conn, archive, checks):
    checks["name_model"] = "off"
    _on(conn, outside="own_decision")
    _ask_outside(conn)
    assert "quellmark" not in json.dumps(SENT[0][1]).lower() and SWEPT


def test_an_extra_check_that_cannot_run_keeps_the_text_here(conn, archive, checks, monkeypatch):
    """The gate said yes, and by the time the text was read your own model wasn't known to be at home."""
    from tealeaves.privacy import anonymiser
    monkeypatch.setattr(anonymiser.Anonymiser, "_reader_here", lambda self: False)
    _on(conn, outside="own_decision")
    with pytest.raises(anonymiser.ExtraCheckNotRun):
        _ask_outside(conn)
    _switch(conn, name_model__enabled=True, llm_sweep=False)
    monkeypatch.setattr(names, "for_anonymiser", lambda c: None)
    with pytest.raises(names.NameModelUnavailable):
        _ask_outside(conn)
    assert SENT == [] and _levels(conn) == []


@pytest.mark.parametrize("value", ["false", "off", None, 0])
def test_only_off_itself_switches_the_extra_check_off(conn, archive, checks, value):
    _switch(conn, llm_sweep=value)
    _on(conn, outside="own_decision")
    _ask_outside(conn)
    _nothing_left(SENT[0][1])


@pytest.mark.parametrize("on", ["careful", "own_decision"])
def test_nobody_who_is_kept_out_or_forgotten_is_sent_on_either_level(conn, archive, checks, on):
    from tealeaves.privacy.anonymiser import Anonymiser
    _on(conn, outside=on)
    if on == "careful":
        _switch(conn, name_model__enabled=True)
        clean = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True)
    else:
        clean = _ready(conn)
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key) VALUES ('gpu', 'topics', 't') RETURNING id").fetchone()[0]
    for change in ("excluded = true", "excluded = false, forgotten_at = now()"):
        conn.execute(f"UPDATE persons SET {change} WHERE id = %s", (archive["ana"],))
        with pytest.raises(outbound.NotAllowed, match="excluded person"):
            outbound.send_to_outside(conn, cfg.Config.load(conn), Model(), job, "topics", clean, [], {}, [archive["ana"]])
    assert SENT == [] and _levels(conn) == []


# ---------------------------------------------------------------- connected apps, and the reviewing model's tasks

def test_connected_apps_have_a_level_of_their_own(conn, everywhere, checks):
    from tealeaves.mcp_server import server
    checks["recall"] = "low"
    _on(conn, outside="own_decision")
    with pytest.raises(server.Refused, match="only once every privacy check before free text leaves passes, and now too few names"):
        server.summaries()
    assert "had tea with" not in json.dumps(server.person_profile(everywhere))
    _on(conn, apps="own_decision")
    _prepared(conn)
    for out in (server.summaries(), server.person_profile(everywhere), server.search("tea")):
        assert "had tea with" in json.dumps(out)
        _nothing_left(out)
    assert _levels(conn)[-3:] == [level.OWN_DECISION] * 3
    server.import_status()
    assert _levels(conn)[-1] is None           # no text from your conversations
    checks["presidio"] = "down"
    with pytest.raises(server.Refused, match="only once each privacy check that is switched on works, and now the name finder"):
        server.summaries()


def test_the_reviewing_models_tasks_follow_the_apps_level(conn, keys, checks):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    _archive(conn)
    conn.execute("UPDATE messages SET body = body || '. ' || %s", (TEXT,))
    check_jobs.start(conn, _checks_cfg())
    conn.commit()
    caller = _caller(conn)
    _switch(conn, llm_sweep=True)
    checks["recall"] = "not_measured"
    out = _as(caller, server.check_next, limit=5)
    assert out["tasks"] == [] and "haven't been measured" in out["notes"][0]
    _on(conn, apps="own_decision")
    tasks = _as(caller, server.check_next, limit=5)["tasks"]
    assert tasks and all("had tea with" in t["conversation"] for t in tasks)
    _nothing_left(tasks)
    assert _levels(conn)[-1] == level.OWN_DECISION


def test_going_back_while_tasks_are_made_sends_none(conn, keys, checks, monkeypatch):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    from tealeaves.privacy.anonymiser import Anonymiser
    _archive(conn)
    check_jobs.start(conn, _checks_cfg())
    conn.commit()
    caller = _caller(conn)
    _switch(conn, llm_sweep=False)
    _on(conn, apps="own_decision")
    make = Anonymiser.pseudonymise

    def then_back(self, *a, **k):
        clean = make(self, *a, **k)
        cfg.set_ui_setting(self.conn, APPS, "careful")
        return clean
    monkeypatch.setattr(Anonymiser, "pseudonymise", then_back)
    try:
        out = json.dumps(_as(caller, server.check_next, limit=5))
    except server.Refused as e:
        out = str(e)
    assert "had tea with" not in out and "was changed in tealeaves while the tasks were made" in out
    conn.rollback()
    assert _levels(conn) == [None]         # only the app's own words, no text


# ---------------------------------------------------------------- going back, and a switch in between

def _ready(conn, purpose="outside:topics"):
    """A text made ready on My own decision, with the extra check off."""
    from tealeaves.privacy.anonymiser import Anonymiser
    _switch(conn, llm_sweep=False, name_model__enabled=True)
    clean = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).pseudonymise(TEXT, purpose=purpose, every_check=True, own_decision="outside")
    assert not clean.every_check and clean.left_on == {"presidio", "name_model"}
    return clean


@pytest.mark.parametrize("change", ["back to careful", "the extra check on"])
def test_a_text_that_was_made_before_a_change_is_made_again(conn, archive, checks, change):
    _on(conn, "own_decision", "own_decision")
    clean = _ready(conn)
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'topics', 't', 'running') RETURNING id").fetchone()[0]
    c = cfg.Config.load(conn)             # which the job has held since it started
    _on(conn) if change == "back to careful" else _switch(conn, llm_sweep=True)
    with pytest.raises(outbound.GateShut, match="was changed while this was made ready"):
        outbound.send_to_outside(conn, c, Model(), job, "topics", clean, [], {}, [])
    with pytest.raises(level.Changed):
        outbound.hold_for_mcp(conn, c, "check_labels", clean)
    with pytest.raises(level.Changed):
        outbound.log_mcp(conn, clean, "summaries")
    with pytest.raises(level.Changed):    # the tasks in an answer that is the app's own words but for them
        outbound.log_mcp(conn, clean, "check_next", text=False, parts=[clean])
    assert SENT == [] and _levels(conn) == [] and _levels(conn, "outbound_pending") == []


def test_presidio_switched_on_while_a_job_runs_holds_for_it_on_careful_too(conn, archive, checks):
    from tealeaves.privacy.anonymiser import Anonymiser
    _on(conn)
    _switch(conn, presidio=False, name_model__enabled=True, llm_sweep=True)
    c = cfg.Config.load(conn)             # which the job has held since it started
    clean = Anonymiser(conn, c, llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True)
    assert level.fits(conn, clean, "outside") == level.fits(conn, clean, "apps") == level.CAREFUL
    _switch(conn, presidio=True)
    for way in ("outside", "apps"):
        with pytest.raises(level.Changed):
            level.fits(conn, clean, way)


def test_asking_about_every_request_holds_for_a_job_that_runs(conn, archive, checks):
    from tealeaves.privacy.anonymiser import Anonymiser
    _on(conn)
    _switch(conn, name_model__enabled=True, llm_sweep=True)
    _set(conn, analysis__outside__enabled=True, analysis__outside__require_preview="never")
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'topics', 't', 'running') RETURNING id").fetchone()[0]
    c = cfg.Config.load(conn)             # which the job has held since it started
    clean = Anonymiser(conn, c, llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True)
    _set(conn, analysis__outside__require_preview="always")
    with pytest.raises(outbound.HeldForApproval):
        outbound.send_to_outside(conn, c, Model(), job, "topics", clean, [], {}, [])
    assert SENT == []


def test_going_back_holds_for_an_answer_that_is_being_made(conn, everywhere, checks, monkeypatch):
    from tealeaves.mcp_server import server
    from tealeaves.privacy.anonymiser import Anonymiser
    _switch(conn, llm_sweep=False)
    _on(conn, apps="own_decision")
    make = Anonymiser.pseudonymise

    def then_back(self, *a, **k):
        clean = make(self, *a, **k)
        cfg.set_ui_setting(self.conn, APPS, "careful")
        return clean
    monkeypatch.setattr(Anonymiser, "pseudonymise", then_back)
    with pytest.raises(server.Refused, match="The privacy level or a check was changed while this was made ready. Ask again."):
        server.summaries()
    conn.rollback()
    assert _levels(conn) == []


def test_a_job_that_waited_goes_on_by_itself_on_the_level_that_lets_it(conn, checks):
    checks["recall"] = "low"
    _set(conn, analysis__routes__topics="outside", analysis__outside__enabled=True)
    job = conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', 'topics', 't', 'waiting_gate') RETURNING id").fetchone()[0]
    assert outbound.release_gate_waits(conn, cfg.Config.load(conn)) == 0
    _on(conn, apps="own_decision")
    assert outbound.release_gate_waits(conn, cfg.Config.load(conn)) == 0
    _on(conn, outside="own_decision")
    assert outbound.release_gate_waits(conn, cfg.Config.load(conn)) == 1
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "pending"


def test_a_check_that_was_off_when_the_text_was_made_and_is_on_now(conn, archive, checks):
    """Presidio has no part in every_check, so a text that got the extra check and the name model had passed without it."""
    from tealeaves.privacy.anonymiser import Anonymiser
    _switch(conn, presidio=False, name_model__enabled=True, llm_sweep=True)
    _on(conn, outside="own_decision")
    clean = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True,
                                                                             own_decision="outside")
    assert level.fits(conn, clean, "outside") == level.OWN_DECISION
    _switch(conn, presidio=True)
    with pytest.raises(level.Changed):
        level.fits(conn, clean, "outside")


def test_a_gate_that_was_open_on_a_higher_level_does_not_count_on_a_lower_one(conn, archive, checks):
    _on(conn, outside="own_decision")
    checks["recall"] = "low"
    c = cfg.Config.load(conn)
    opened = outbound.check_gate(conn, c)
    from tealeaves.privacy.anonymiser import Anonymiser
    _switch(conn, name_model__enabled=True, llm_sweep=True)
    clean = Anonymiser(conn, cfg.Config.load(conn), llm=Model()).pseudonymise(TEXT, purpose="outside:topics", every_check=True,
                                                                             own_decision="outside")
    assert opened == level.OWN_DECISION and clean.every_check
    _on(conn)
    with pytest.raises(level.Changed):      # it got every check, and Careful asks for the measured names too
        level.fits(conn, clean, "outside", opened)


@pytest.mark.parametrize("sweep, for_apps, on", [(False, True, True), (True, False, True), (False, False, False)])
def test_either_switch_of_the_extra_check_has_it_read_for_connected_apps(conn, sweep, for_apps, on):
    _switch(conn, llm_sweep=sweep, llm_sweep_mcp=for_apps)
    c = cfg.Config.load(conn)
    assert ("extra_check" in gate.left_on(c, "apps")) is on and ("extra_check" in gate.left_on(c, "outside")) is sweep


def test_a_further_try_asks_again_whether_the_text_may_leave(conn, archive, checks):
    """The gateway was busy, and meanwhile the level went back to Careful."""
    still = []

    class Busy(Model):
        def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
            if route == "outside":
                still.append(gate.still)
            return super().complete_json(job_type, messages, schema, route, gate, with_names)
    _on(conn, outside="own_decision")
    checks["recall"] = "low"
    _ask_outside(conn, model=Busy())
    still[0]()
    assert conn.info.transaction_status.name == "IDLE"   # nothing stays open while the model reads
    _on(conn)
    with pytest.raises(outbound.GateShut):
        still[0]()


def test_going_back_just_before_the_first_try_stops_it(conn, archive, checks, monkeypatch):
    """The last look was before the log was written."""
    _on(conn, outside="own_decision")
    checks["recall"] = "low"
    log, sent = outbound._log, []

    def back(*a, **more):
        log(*a, **more)
        with db.connect() as other:
            cfg.set_ui_setting(other, level.WAYS["outside"], "careful")
            other.commit()

    class Sent(Model):
        def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
            sent.append(route)
            return super().complete_json(job_type, messages, schema, route, gate, with_names)
    monkeypatch.setattr(outbound, "_log", back)
    with pytest.raises((outbound.GateShut, level.Changed)):
        _ask_outside(conn, model=Sent())
    assert "outside" not in sent


def test_the_others_that_go_too_are_counted_by_level(conn, archive, checks):
    from tealeaves.api.pages.requests import _waiting_kinds
    for now, n in (("careful", 3), ("own_decision", 1)):
        _on(conn, outside=now)
        for i in range(n):
            with pytest.raises(outbound.HeldForApproval):
                _ask_outside(conn, mode="per_job_type", text=f"{TEXT} on {now} {'again ' * i}")
            conn.commit()
    ids = [r[0] for r in conn.execute("SELECT id FROM outbound_pending ORDER BY id")]
    assert _waiting_kinds(conn) == [("Conversation summary", 3), ("Conversation summary on My own decision", 1)]
    assert _waiting_kinds(conn, ids[0]) == [("Conversation summary", 3)] and _waiting_kinds(conn, ids[-1]) == [("Conversation summary on My own decision", 1)]


def test_what_the_tries_cost_is_kept_when_a_further_one_may_not_go(conn, archive, checks):
    class Busy(Model):
        def complete_json(self, job_type, messages, schema=None, route="local", gate=None, with_names=True):
            if route != "outside":
                return super().complete_json(job_type, messages, schema, route, gate, with_names)
            _on(conn)
            cfg.set_state(conn, "what_it_cost", 1)
            return gate.still()
    _on(conn, outside="own_decision")
    checks["recall"] = "low"
    with pytest.raises(outbound.GateShut):
        _ask_outside(conn, model=Busy())
    conn.rollback()
    assert cfg.get_state(conn, "what_it_cost") == 1


# ---------------------------------------------------------------- an approval counts on the level it was given on

def test_an_approval_for_a_kind_counts_on_its_level_alone(conn, archive, checks):
    from tealeaves.api.pages.requests import _decide
    for now in ("careful", "own_decision"):
        _on(conn, outside=now)
        with pytest.raises(outbound.HeldForApproval):
            _ask_outside(conn, mode="per_job_type")
        conn.commit()
        pid = conn.execute("SELECT max(id) FROM outbound_pending").fetchone()[0]
        conn.commit()
        _decide(pid, "approve_type")
        conn.rollback()
        sent = len(SENT)
        _ask_outside(conn, mode="per_job_type", text=TEXT + " once more")
        assert len(SENT) == sent + 1
    assert _levels(conn, "outbound_pending") == [level.CAREFUL, level.OWN_DECISION]
    _on(conn)                             # and back: the first approval is still there
    _ask_outside(conn, mode="per_job_type", text=TEXT + " and back")
    assert set(outbound.approvals_by_level(conn)) == {("session_summary", 1), ("session_summary", 2)}


def test_approving_a_kind_lets_only_those_of_its_level_go(conn, archive, checks):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    from tealeaves.api.pages.requests import _decide
    for now in ("careful", "own_decision"):
        _on(conn, outside=now)
        with pytest.raises(outbound.HeldForApproval):
            _ask_outside(conn, mode="per_job_type", text=f"{TEXT} on {now}")
        conn.commit()
    old, new = [r[0] for r in conn.execute("SELECT id FROM outbound_pending ORDER BY id")]
    conn.commit()
    assert _decide(new, "approve_type") == ("Approved. Conversation summary requests go without asking for 30 days on My own decision.")
    conn.rollback()
    assert conn.execute("SELECT status FROM outbound_pending WHERE id = %s", (old,)).fetchone()[0] == "pending"
    conn.commit()
    assert _decide(old, "approve_type") == "Approved. Conversation summary requests go without asking for 30 days on Careful, which is off now."
    conn.rollback()
    with TestClient(app, follow_redirects=False) as c:
        c.post("/requests/approved/session_summary/stop", data={"on": 2})
    conn.rollback()
    assert set(outbound.approvals_by_level(conn)) == {("session_summary", 1)}


def test_an_approval_from_before_is_one_on_careful(conn):
    from datetime import datetime, timezone
    at = datetime.now(timezone.utc).isoformat()
    cfg.set_state(conn, "outside_approved_job_types", {"topics": at, "self_profile@2": at, "open_loops@no": at})
    assert outbound.approved_types(conn) == ["self_profile", "topics"]
    assert outbound.approved_types(conn, level.CAREFUL) == ["topics"]
    outbound.revoke_type(conn, "topics")
    outbound.approve_type(conn, "self_profile")
    assert set(outbound.approvals_by_level(conn)) == {("self_profile", 1), ("self_profile", 2)}
    outbound.revoke_type(conn, "self_profile", level.OWN_DECISION)
    assert set(outbound.approvals_by_level(conn)) == {("self_profile", 1)}


# ---------------------------------------------------------------- what Requests says

def _page(c, path) -> str:
    from html import unescape
    return unescape(" ".join(c.get(path).text.split()))


def test_requests_says_what_stays_and_on_which_level_a_text_left(conn, archive, checks):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    c = TestClient(app)
    checks["recall"] = "not_measured"
    both = "Not every check passes yet, so requests to the outside model wait, and conversations and summaries don't go to"
    assert both in _page(c, "/requests")
    _on(conn, outside="own_decision")
    page = _page(c, "/requests")
    assert "Not every check passes yet, so conversations and summaries don't go to" in page and both not in page
    _on(conn, "own_decision", "own_decision")
    assert "Not every check passes, and on My own decision text leaves all the same." in _page(c, "/requests")
    assert "only a check that is on and doesn't work stops them" in _page(c, "/requests/checks")
    with pytest.raises(outbound.HeldForApproval):
        _ask_outside(conn, mode="always")
    conn.commit()
    pid = conn.execute("SELECT max(id) FROM outbound_pending").fetchone()[0]
    conn.commit()
    assert "On My own decision.</p>" in _page(c, "/requests") and "It was made on My own decision." in _page(c, f"/requests/waiting/{pid}")
    _ask_outside(conn)
    assert "On My own decision</span>" in _page(c, "/requests")
    outbound.approve_type(conn, "topics")
    conn.commit()
    assert "That counts on Careful only, which is off now." in _page(c, "/requests")


def test_a_database_that_has_the_later_migration_gets_this_one(conn):
    """074 was merged first, so an install from before this has it already."""
    conn.execute("ALTER TABLE outbound_log DROP COLUMN level")
    conn.execute("ALTER TABLE outbound_pending DROP COLUMN level")
    conn.execute("ALTER TABLE auth_sessions DROP COLUMN confirmed_at")
    conn.execute("DELETE FROM schema_migrations WHERE name LIKE '073%'")
    conn.commit()
    assert db.migrate() == ["073_privacy_level.sql"]
    conn.execute("SELECT level FROM outbound_log UNION SELECT level FROM outbound_pending")
