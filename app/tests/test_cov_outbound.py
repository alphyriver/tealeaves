"""The only door out of the server (tealeaves.privacy.outbound), against a real Postgres.

Covers the send gates: only a pseudonymised payload, never an excluded person, the monthly token budget,
the preview modes (per_job_type, always, never) with held, approved and rejected payloads, approvals of a whole
kind that expire after 30 days, budget waits going back in the queue, and the outbound_log row written for
every send and MCP response. The model client is a stand-in; nothing leaves the machine.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os
from datetime import datetime, timedelta, timezone

import pytest

from tealeaves import config as cfg
from tealeaves.privacy import outbound
from tealeaves.privacy.anonymiser import CleanPayload

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

SCHEMA = {"type": "object"}
MESSAGES = [{"role": "user", "content": "Person_001: see you Saturday"}]


@pytest.fixture(autouse=True)
def _gate(gate_open):
    """Nothing goes to the outside model while the privacy gate is shut (#235); test_outside_gate.py covers it shut."""


def _cfg(mode="per_job_type", budget=2_000_000):
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, {"analysis": {"outside": {
        "require_preview": mode, "monthly_token_budget": budget}}}))


def _clean(body=None, purpose="session_summary"):
    body = body if body is not None else {"messages": ["Person_001: see you Saturday", "Self: ok"]}
    return CleanPayload(body, [{"kind": "person", "token": "Person_001", "source": "known"}], purpose, every_check=True, left_on=frozenset({"presidio", "name_model", "extra_check"}), _minted=True)


class Model:
    def __init__(self):
        self.calls = []

    def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
        self.calls.append((job_type, route, gate))
        return {"summary": "fine"}


def _job(conn, job_type="session_summary", status="pending"):
    return conn.execute("INSERT INTO jobs (queue, type, dedupe_key, status) VALUES ('gpu', %s, %s, %s) RETURNING id",
                        (job_type, f"{job_type}:{datetime.now().timestamp()}", status)).fetchone()[0]


def _send(conn, c, model, job_id, clean=None, job_type="session_summary", person_ids=()):
    return outbound.send_to_outside(conn, c, model, job_id, job_type, clean or _clean(), MESSAGES, SCHEMA,
                                   list(person_ids))


def _log_rows(conn):
    return conn.execute("SELECT destination, purpose, job_id, approved_by, preview_shown, replacements, what, "
                        "size_bytes, token_count, payload_hash, token_id FROM outbound_log ORDER BY id").fetchall()


# ---------- what may be sent ----------

def test_only_a_pseudonymised_payload_can_go(conn):
    model = Model()
    job = _job(conn)
    with pytest.raises(PermissionError, match="that the anonymiser made"):
        outbound.send_to_outside(conn, _cfg(), model, job, "t", {"messages": ["Ana"]}, MESSAGES, SCHEMA, [])
    forged = CleanPayload({"messages": ["Ana"]}, [], "t")  # made by hand, not by pseudonymise()
    with pytest.raises(PermissionError):
        _send(conn, _cfg(), model, job, forged)
    with pytest.raises(PermissionError, match="MCP results must come from the anonymiser"):
        outbound.log_mcp(conn, forged, "person_profile")
    assert model.calls == [] and _log_rows(conn) == []


def test_a_job_with_an_excluded_person_never_goes(conn):
    keep = conn.execute("INSERT INTO persons (display_name) VALUES ('Ana') RETURNING id").fetchone()[0]
    out = conn.execute("INSERT INTO persons (display_name, excluded) VALUES ('Bo', true) RETURNING id").fetchone()[0]
    outbound.approve_type(conn, "session_summary")
    model = Model()
    job = _job(conn)
    with pytest.raises(PermissionError, match="excluded"):
        _send(conn, _cfg(), model, job, person_ids=[keep, out])
    assert model.calls == [] and _log_rows(conn) == []
    assert _send(conn, _cfg(), model, job, person_ids=[keep]) == {"summary": "fine"}


def test_over_the_monthly_budget_nothing_goes(conn):
    outbound.approve_type(conn, "session_summary")
    conn.execute("INSERT INTO llm_usage (route, model, prompt_tokens, completion_tokens) VALUES "
                 "('outside', 'outside-reader', 9000, 500), ('local', 'local-reader', 999999, 0), "
                 "('outside', 'outside-reader', 99999, 0)")
    conn.execute("UPDATE llm_usage SET at = now() - interval '40 days' WHERE prompt_tokens = 99999")
    assert outbound.month_tokens(conn) == 9500  # Claude only, this month only
    model = Model()
    with pytest.raises(outbound.OverBudget, match="500 of this month's outside model budget of 10,000 are left"):
        _send(conn, _cfg(budget=10_000), model, _job(conn))
    assert model.calls == [] and _log_rows(conn) == []
    assert _send(conn, _cfg(budget=0), model, _job(conn)) == {"summary": "fine"}  # 0 means no limit


# ---------- preview modes ----------

def test_a_kind_not_yet_approved_waits_for_you_once(conn):
    model, job, clean = Model(), _job(conn), _clean()
    for _ in range(2):  # asking again doesn't queue a second copy
        with pytest.raises(outbound.HeldForApproval, match="session_summary"):
            _send(conn, _cfg(), model, job, clean)
    rows = conn.execute("SELECT job_type, destination, status, payload, replacements FROM outbound_pending").fetchall()
    assert len(rows) == 1
    job_type, dest, status, payload, reps = rows[0]
    assert (job_type, dest, status) == ("session_summary", "outside", "pending")
    assert payload == {"hash": clean.hash(), "body": clean.payload, "messages": MESSAGES}
    assert reps == clean.replacements
    assert model.calls == [] and _log_rows(conn) == []


def test_once_you_approve_the_payload_it_goes_and_is_logged(conn):
    model, job, clean = Model(), _job(conn), _clean()
    with pytest.raises(outbound.HeldForApproval):
        _send(conn, _cfg(), model, job, clean)
    conn.execute("UPDATE outbound_pending SET status = 'approved', decided_at = now()")
    assert _send(conn, _cfg(), model, job, clean) == {"summary": "fine"}
    assert [c[:2] for c in model.calls] == [("session_summary", "outside")] and isinstance(model.calls[0][2], outbound.Gate)
    (dest, purpose, job_id, by, shown, reps, what, size, tokens, h, token_id), = _log_rows(conn)
    assert (dest, purpose, job_id, by, shown, reps) == ("outside", "session_summary", job, "preview", True, 1)
    assert what == "Conversation summary: 2 messages" and size == len(clean.json().encode())
    assert tokens == len(clean.json()) // 3 + 1500 and h == clean.hash() and token_id is None


def test_a_changed_payload_needs_a_new_look(conn):
    model, job = Model(), _job(conn)
    with pytest.raises(outbound.HeldForApproval):
        _send(conn, _cfg(), model, job, _clean())
    conn.execute("UPDATE outbound_pending SET status = 'approved'")
    with pytest.raises(outbound.HeldForApproval):
        _send(conn, _cfg(), model, job, _clean({"messages": ["something else"]}))
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 2


def test_a_rejected_payload_never_goes(conn):
    model, job = Model(), _job(conn)
    with pytest.raises(outbound.HeldForApproval):
        _send(conn, _cfg(), model, job)
    conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    with pytest.raises(PermissionError, match="rejected"):
        _send(conn, _cfg(), model, job)
    assert model.calls == [] and _log_rows(conn) == []


def test_a_payload_approved_with_its_kind_goes_as_previewed(conn):
    model, job = Model(), _job(conn)
    with pytest.raises(outbound.HeldForApproval):
        _send(conn, _cfg(), model, job)
    conn.execute("UPDATE outbound_pending SET status = 'approved_by_type'")
    assert _send(conn, _cfg(), model, job) == {"summary": "fine"}
    assert [(r[3], r[4]) for r in _log_rows(conn)] == [("preview", True)]


def test_an_approved_kind_goes_without_a_preview(conn):
    outbound.approve_type(conn, "session_summary")
    model = Model()
    _send(conn, _cfg(), model, _job(conn))
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0
    assert [(r[3], r[4]) for r in _log_rows(conn)] == [("job_type_approval", False)]
    with pytest.raises(outbound.HeldForApproval):  # another kind still asks
        _send(conn, _cfg(), model, _job(conn, "topics"), _clean(purpose="topics"), job_type="topics")


def test_always_mode_asks_even_for_an_approved_kind(conn):
    outbound.approve_type(conn, "session_summary")
    model = Model()
    with pytest.raises(outbound.HeldForApproval):
        _send(conn, _cfg("always"), model, _job(conn))
    assert model.calls == []


def test_never_mode_sends_without_asking_and_says_so_in_the_log(conn):
    model = Model()
    assert _send(conn, _cfg("never"), model, _job(conn)) == {"summary": "fine"}
    assert [(r[3], r[4]) for r in _log_rows(conn)] == [("preview_off", False)]
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


# ---------- approvals of a whole kind ----------

def _set_raw(conn, value):
    cfg.set_state(conn, "outside_approved_job_types", value)


def test_approvals_expire_after_thirty_days(conn):
    now = datetime.now(timezone.utc)
    _set_raw(conn, {"topics": (now - timedelta(days=29)).isoformat(),
                    "open_loops": (now - timedelta(days=31)).isoformat()})
    assert outbound.approved_types(conn) == ["topics"]
    assert outbound.APPROVAL_DAYS == 30


def test_old_style_approval_lists_start_their_thirty_days_now(conn):
    _set_raw(conn, ["topics", "session_summary"])
    got = outbound.approvals(conn)
    assert sorted(got) == ["session_summary", "topics"]
    assert all(datetime.now(timezone.utc) - at < timedelta(minutes=1) for at in got.values())


def test_unreadable_approval_times_are_dropped_and_naive_ones_read_as_utc(conn):
    naive = (datetime.now(timezone.utc) - timedelta(days=1)).replace(tzinfo=None).isoformat()
    _set_raw(conn, {"topics": "not a date", "ask": None, "self_profile": naive})
    got = outbound.approvals(conn)
    assert list(got) == ["self_profile"] and got["self_profile"].tzinfo == timezone.utc


def test_approving_again_renews_and_revoking_keeps_the_others(conn):
    old = (datetime.now(timezone.utc) - timedelta(days=20)).isoformat()
    _set_raw(conn, {"topics": old, "ask": old})
    outbound.approve_type(conn, "topics")
    got = outbound.approvals(conn)
    assert got["topics"] > got["ask"]
    outbound.revoke_type(conn, "topics")
    assert outbound.approved_types(conn) == ["ask"]
    assert outbound.approved_types(conn) == ["ask"]


def test_no_approvals_at_all(conn):
    assert outbound.approvals(conn) == {} and outbound.approved_types(conn) == []


# ---------- budget waits ----------

def test_budget_waits_go_back_in_the_queue_when_there_is_room(conn):
    assert outbound.release_budget_waits(conn, _cfg(budget=100)) == 0  # nothing waits
    waiting = [_job(conn, status="waiting_budget"), _job(conn, "topics", status="waiting_budget")]
    other = _job(conn, "ask", status="failed")
    conn.execute("INSERT INTO llm_usage (route, model, prompt_tokens, completion_tokens) "
                 "VALUES ('outside', 'c', 80, 30)")
    outside = {"analysis": {"routes": {"session_summary": "outside", "topics": "outside"}}}
    c = cfg.Config(cfg._deep_merge(_cfg(budget=100).data, outside))
    assert outbound.release_budget_waits(conn, c) == 0  # 110 used of 100
    assert outbound.release_budget_waits(conn, _cfg(budget=0)) == 2  # no limit now
    rows = dict(conn.execute("SELECT id, status FROM jobs").fetchall())
    assert [rows[j] for j in waiting] == ["pending", "pending"] and rows[other] == "failed"


# ---------- MCP responses ----------

def test_mcp_responses_are_logged_with_the_token_that_asked(conn):
    clean = _clean({"traits": {"warmth": 0.7}, "notes": []}, purpose="mcp:person_profile")
    tok = conn.execute("INSERT INTO mcp_tokens (name, token_hash, last4, scope) VALUES ('laptop', 'h', 'abcd', '{}') "
                       "RETURNING id").fetchone()[0]
    a = outbound.log_mcp(conn, clean, "person_profile")
    b = outbound.log_mcp(conn, clean, "person_profile", token_id=tok)
    rows = _log_rows(conn)
    assert [r[0] for r in rows] == ["mcp", "mcp"] and a < b
    dest, purpose, job_id, by, shown, reps, what, size, tokens, h, token_id = rows[1]
    assert (purpose, job_id, by, shown, reps) == ("mcp:person_profile", None, "mcp_token", False, 1)
    assert what == "MCP person profile: 1 trait" and tokens == len(clean.json()) // 4
    assert rows[0][-1] is None and token_id == tok


# ---------- how a send is described ----------

def test_descriptions_use_counts_and_labels_only():
    assert outbound.purpose_label(None) == "Request" and outbound.purpose_label("") == "Request"
    assert outbound.purpose_label("person_labels") == "How someone comes across"
    assert outbound.purpose_label("weekly_digest") == "Weekly digest"
    assert outbound.purpose_label("outside:session_summary") == "Conversation summary"  # as it is logged (#438)
    assert outbound.describe("outside:topics", {"system": "s", "user": "u"}) == "Topics"
    assert outbound.purpose_label("mcp:search_messages") == "MCP search messages"
    assert outbound.counts([1]) == "1 item" and outbound.counts([1, 2, 3]) == "3 items"
    assert outbound.counts("Ana said hi") == "" and outbound.counts({"text": "Ana", "empty": []}) == ""
    many = {f"part_{i}": [1] * (i + 1) for i in range(6)}
    assert outbound.counts(many) == "1 part 0, 2 part 1, 3 part 2, 4 part 3"  # at most four parts
    assert outbound.counts({"messages": list(range(1200))}) == "1,200 messages"
    assert outbound.describe("ask", {"question": "who is Ana?"}) == "A question you asked"
