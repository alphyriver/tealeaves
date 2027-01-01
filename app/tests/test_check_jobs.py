"""Claude's ratings and picks through the MCP server's work tools (#41, from #176): the switches, starting batches,
the check tools (check_list, check_next, check_submit) end to end, the approval of the first task of each kind, the last check that
no name is left, the swapped second look at each pair, items left out, the token scopes, the pages, the worker's
wiring and the bake-off's notes.

The privacy test seeds a person with a distinctive name and a nickname, written into the messages and into each
item's subject line, and checks that none of it is in any task, the approval preview or the outbound log.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("psycopg")

from tealeaves.privacy.anonymiser import Anonymiser  # noqa: E402

REAL_CLEAN = Anonymiser._clean_all
needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
T0 = datetime(2026, 11, 1, 10, tzinfo=timezone.utc)
NAME, NICK = "Wilhelmina Quaresma-Okonkwo", "Minnow"
SECRETS = ("Wilhelmina", "Quaresma", "Okonkwo", NICK, "Test Owner", "a conversation with")
BASE_YAML = "anonymiser:\n  presidio: false\n  llm_sweep: false\n  regions: [sg]\n"  # Singapore data (#204)
ON = {"check_labels": "mcp", "check_short": "mcp", "check_pairs": "mcp"}  # every kind of check switched on


def _routes(**over) -> str:
    """config.yaml lines under analysis: for the switches, every kind on unless over says otherwise."""
    return "  routes:\n" + "".join(f"    {k}: {v}\n" for k, v in {**ON, **over}.items())


ON_YAML = BASE_YAML + "analysis:\n" + _routes()
NEVER_YAML = ON_YAML + "  outside:\n    require_preview: never\n"



@pytest.fixture(autouse=True)
def _gate(gate_open):
    """Label tasks go out only while the privacy gate is open (#3); test_privacy_gate.py covers it shut."""

def _cfg(**over):
    from tealeaves import config as cfg
    base = {"analysis": {"routes": dict(ON)}, "anonymiser": {"presidio": False, "llm_sweep": False}}
    if "analysis__routes" in over:
        over["analysis__routes"] = {**ON, **over["analysis__routes"]}
    for k, v in over.items():
        cur = base
        parts = k.split("__")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = v
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, base))


@pytest.fixture()
def keys(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text(NEVER_YAML)
    return tmp_path


def _archive(conn, long=3, short=3):
    """You and one person with a distinctive name and nickname, in a direct chat: `long` conversations of seven
    messages that say the name and the nickname, and `short` two-message ones with nothing that keeps a summary."""
    from tealeaves import config as cfg
    from tealeaves.importers.common import word_count
    me = conn.execute("INSERT INTO persons (display_name, tracked) VALUES ('Test Owner', true) RETURNING id"
                      ).fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    pid = conn.execute("INSERT INTO persons (display_name, nicknames, tracked) VALUES (%s, %s, true) RETURNING id",
                       (NAME, [NICK])).fetchone()[0]
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', 'w', 'direct', %s) RETURNING id""", (pid,)).fetchone()[0]
    n, sessions, shorts = 0, [], []

    def session(start, bodies):
        nonlocal n
        ids = []
        for k, body in enumerate(bodies):
            n += 1
            ids.append(conn.execute(
                """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body,
                                         word_count) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                (chat, str(n), me if k % 2 == 0 else pid, k % 2 == 0, start + timedelta(minutes=k), body,
                 word_count(body))).fetchone()[0])
        return conn.execute(
            """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                     gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, %s, 1, 'h') RETURNING id""",
            (chat, start, start + timedelta(minutes=len(ids)), ids[0], ids[-1], len(ids))).fetchone()[0]

    talk = [f"hi {NICK}, how was the trip", f"great, {NAME.split()[0]} here says hello", "did you see the hills",
            "yes! Quaresma-Okonkwo family came along", "that sounds lovely", "it was, thanks Test Owner",
            "see you soon"]
    for s in range(long):
        sessions.append(session(T0 + timedelta(days=s), talk))
    for s in range(short):
        shorts.append(session(T0 + timedelta(days=30 + s), [f"nice one {NICK}", "thank you"]))
    conn.commit()
    return {"me": me, "pid": pid, "chat": chat, "sessions": sessions, "shorts": shorts}


def _model_pairs(conn, arch, n=2):
    from tealeaves import checks
    bid = checks.create_pairs(
        conn, "model", "Model comparison: 2 conversations", "Which summary reads truer to the conversation?",
        {"a": {"label": "local-reader"}, "b": {"label": "local-reader-alt"}},
        [{"subject": f"a conversation with {NAME}, {k + 1} Nov 2026", "person_ids": [arch["pid"]],
          "session_id": arch["sessions"][k], "text_a": f"GOOD summary {k} of {NICK}",
          "text_b": f"weak summary {k} of {NAME}"} for k in range(n)], seed=4)
    conn.commit()
    return bid


def _reply(task: dict, pick=None) -> dict:
    """What a stand-in Claude answers for one task."""
    if task["kind"] == "conversation labels":
        return {"follow_up_questions_me": 2, "follow_up_questions_them": 1, "self_disclosure_me": 0,
                "self_disclosure_them": 3, "disagreement": True}
    if task["kind"] == "short conversation":
        return {"plan": True, "personal": False, "disagreement": False}
    if pick:
        return {"pick": pick(task)}
    return {"pick": "first" if "GOOD" in task["summary_1"] else "second"}


def _clean_with(monkeypatch, clean) -> None:
    """clean(self, text, sweep, caps) in place of the anonymiser's cleaning of each text; _clean_one is the real one."""
    monkeypatch.setattr(Anonymiser, "_clean_all", lambda self, texts, sweep, caps, *_args: {
        t: ("", *clean(self, t, sweep, caps)) for t in texts})


def _clean_one(self, text, sweep, caps=False):
    return REAL_CLEAN(self, [text], sweep, caps, set())[text][1:]


def _caller(conn, scope=("check_list", "check_next", "check_submit")):
    from tealeaves.mcp_server import tokens
    name = f"app {conn.execute('SELECT count(*) FROM mcp_tokens').fetchone()[0] + 1}"
    tid, _value = tokens.create(conn, name, list(scope))
    conn.commit()
    return tokens.Caller(tid, name, tuple(scope))


def _as(caller, fn, *args, **kw):
    from tealeaves.mcp_server import tokens
    mark = tokens.CURRENT.set(caller)
    try:
        return fn(*args, **kw)
    finally:
        tokens.CURRENT.reset(mark)


def _label_all(caller, pick=None, limit=5):
    """Run the stand-in Claude as an MCP client: take tasks and answer them until nothing is left."""
    from tealeaves.mcp_server import server
    seen = []
    for _ in range(50):
        out = _as(caller, server.check_next, limit=limit)
        seen.append(out)
        if not out["tasks"]:
            return seen
        for task in out["tasks"]:
            res = _as(caller, server.check_submit, task["task"], _reply(task, pick), model="example-reviewer-1")
            assert "error" not in res, res
    raise AssertionError("labelling never ended")


# ---------------------------------------------------------------- routes

def test_a_kind_of_work_is_off_until_switched_on_and_needs_the_mcp_server():
    from tealeaves import check_jobs
    from tealeaves import config as cfg
    assert {cfg.check_route(cfg.Config(cfg.DEFAULTS), j) for j in cfg.CHECK_JOB_TYPES} == {"none"}  # unset: off
    assert not check_jobs.on(cfg.Config(cfg.DEFAULTS))
    assert cfg.check_route(_cfg(), "check_labels") == "mcp"
    assert cfg.check_route(_cfg(mcp={"enabled": False}), "check_labels") == "none"
    assert cfg.check_route(_cfg(analysis__routes={"check_short": "none"}), "check_short") == "none"
    assert cfg.check_route(_cfg(analysis__routes={"check_pairs": "outside"}), "check_pairs") == "none"
    assert not set(cfg.CHECK_JOB_TYPES) & set(cfg.JOB_TYPES_WITH_ROUTE)  # not offered on the Settings page
    assert check_jobs.on(_cfg()) and not check_jobs.on(_cfg(mcp={"enabled": False}))


def test_name_left_matches_as_the_anonymiser_does():
    from tealeaves.check_jobs import name_left
    assert name_left("hello wilhelmina quaresma-okonkwo", [NAME])
    assert not name_left("hello Person_004", [NAME])
    assert not name_left("@Ana and Anabelle", ["Ana"]) and name_left("Ana said", ["Ana"])
    assert name_left("我和美玲去吃饭", ["美玲"])


def test_check_tools_have_a_scope_of_their_own():
    from tealeaves.mcp_server import tokens
    assert set(tokens.CHECK_TOOLS) == {"check_list", "check_next", "check_submit"}
    assert not set(tokens.CHECK_TOOLS) & set(tokens.PRESETS["all"][1])
    assert tokens.PRESETS["checks"] == ("Checks by the reviewing model", tuple(tokens.CHECK_TOOLS))
    assert tokens.scope_label(list(tokens.CHECK_TOOLS)) == "Checks by the reviewing model"


# ---------------------------------------------------------------- starting

@needs_db
def test_start_makes_a_reviewer_batch_for_each_kind_with_none(conn):
    from tealeaves import check_jobs, checks
    arch = _archive(conn)
    pairs = _model_pairs(conn, arch)  # model comparisons come from model-bakeoff, not from start
    out = check_jobs.start(conn, _cfg())
    batches = {b["kind"]: b for b in checks.batches(conn)}
    assert batches["session_labels"]["title"] == "The reviewing model's labels: 3 conversations"
    assert batches["short_sessions"]["title"] == "The reviewing model's labels: 3 short conversations"
    assert batches["pairs"]["id"] == pairs and batches["pairs"]["title"].endswith(" (the reviewing model's labels)")
    assert out["check_pairs"] == "nothing to do" and out["check_labels"].startswith("batch ")
    assert check_jobs.start(conn, _cfg()) == {"check_labels": "nothing to do", "check_short": "nothing to do",
                                              "check_pairs": "nothing to do", "check_traits": "off", "check_politeness": "off"}
    assert len(checks.batches(conn)) == 3
    assert check_jobs.start(conn, _cfg(mcp={"enabled": False})) == {
        "check_labels": "off", "check_short": "off", "check_pairs": "off", "check_traits": "off", "check_politeness": "off"}
    assert {b["id"] for b in check_jobs.unfinished(conn)} == {b["id"] for b in batches.values()}


@needs_db
def test_start_says_when_nothing_can_be_labelled_yet(conn):
    from tealeaves import check_jobs, checks
    from tealeaves import config as cfg
    me = conn.execute("INSERT INTO persons (display_name) VALUES ('Test Owner') RETURNING id").fetchone()[0]
    cfg.set_state(conn, "me_person_id", me)
    out = check_jobs.start(conn, _cfg())
    assert out["check_labels"].startswith("not yet: no conversation of six messages")
    assert out["check_short"].startswith("not yet:") and out["check_pairs"] == "nothing to do"
    conn.rollback()
    _archive(conn, short=0)
    out = check_jobs.start(conn, _cfg(analysis__routes={"check_short": "none"}))
    assert out["check_labels"].startswith("batch ") and out["check_short"] == "off"
    assert [b["kind"] for b in checks.batches(conn)] == ["session_labels"]


# ---------------------------------------------------------------- the tools, end to end

@needs_db
def test_outside_labels_every_kind_over_mcp_and_no_real_name_is_ever_served(conn, keys):
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    pairs = _model_pairs(conn, arch)
    check_jobs.start(conn, _cfg())
    conn.commit()
    caller = _caller(conn)
    listed = _as(caller, server.check_list)["batches"]
    assert [(b["kind"], b["to_label"]) for b in listed] == [
        ("summary pair", 2), ("conversation labels", 3), ("short conversation", 3)]
    seen = _label_all(caller)
    tasks = [t for out in seen for t in out["tasks"]]
    assert len(tasks) == 2 * 2 + 3 + 3  # two looks at each pair
    assert seen[-1]["notes"] == ["Nothing to do right now."]
    first = tasks[0]
    assert set(first) == {"task", "kind", "instructions", "answer_schema", "conversation", "summary_1", "summary_2"}
    assert first["task"].endswith(".1") and tasks[1]["task"].endswith(".2")
    assert (first["summary_1"], first["summary_2"]) == (tasks[1]["summary_2"], tasks[1]["summary_1"])  # swapped
    assert "answer_schema" in first["instructions"] and "Self" in first["instructions"]
    text = json.dumps(seen, ensure_ascii=False).lower()
    for secret in SECRETS:
        assert secret.lower() not in text
    assert "person_" in text
    logged = conn.execute("SELECT purpose, what FROM outbound_log").fetchall()
    assert {p for p, _w in logged} >= {"mcp:check_list", "mcp:check_next", "mcp:check_submit"}
    assert not any(s.lower() in w.lower() for _p, w in logged for s in SECRETS)
    for bid in [b["batch"] for b in listed]:
        assert checks.get_batch(conn, bid)["finished"]
    rows = conn.execute(
        """SELECT b.kind, i.answer, i.label_model, i.prompt_version, i.label_token_id, i.subject
           FROM check_items i JOIN check_batches b ON b.id = i.batch_id ORDER BY b.id, i.position""").fetchall()
    assert {(r[2], r[4]) for r in rows} == {("example-reviewer-1", caller.id)}
    by_kind = {}
    for kind, answer, *_rest in rows:
        by_kind.setdefault(kind, []).append(answer)
    assert by_kind["session_labels"][0] == {"follow_up_questions_me": 2, "follow_up_questions_them": 1,
                                           "self_disclosure_me": 0, "self_disclosure_them": 3, "disagreement": True}
    assert by_kind["short_sessions"][0] == {"plan": True, "personal": False, "disagreement": False}
    assert all(a == {"pick": "a", "orders": ["a", "a"]} for a in by_kind["pairs"])  # GOOD is side a, both looks
    assert {r[3] for r in rows} == {"check_labels.v2", "check_short.v2", "check_pairs.v2"}
    assert all(NAME in r[5] for r in rows)  # the subject line names the person, for the page only
    assert checks.pair_result(conn, checks.get_batch(conn, pairs))["a"] == 2


@needs_db
def test_two_different_picks_on_a_pair_count_as_about_the_same(conn, keys):
    from tealeaves import check_jobs, checks
    arch = _archive(conn)
    bid = _model_pairs(conn, arch, n=3)
    check_jobs.start(conn, _cfg(analysis__routes={"check_labels": "none", "check_short": "none"}))
    conn.commit()
    _label_all(_caller(conn), pick=lambda task: "first")
    answers = [r[0] for r in conn.execute("SELECT answer FROM check_items WHERE batch_id = %s", (bid,))]
    assert all(a["pick"] == "same" and sorted(a["orders"]) == ["a", "b"] for a in answers)
    assert checks.pair_result(conn, checks.get_batch(conn, bid)) == {"a": 0, "b": 0, "same": 3, "decided": 0}


@needs_db
def test_the_first_task_of_each_kind_waits_for_your_approval_with_no_name_in_the_preview(conn, keys):
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    from tealeaves.privacy import outbound
    (keys / "config.yaml").write_text(ON_YAML)  # "let me approve a kind for 30 days", the default
    _archive(conn)
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_short": "none"}))
    conn.commit()
    caller = _caller(conn)
    out = _as(caller, server.check_next)
    assert out["tasks"] == [] and "waits for approval in tealeaves" in out["notes"][0]
    job_type, destination, job_id, payload = conn.execute(
        "SELECT job_type, destination, job_id, payload FROM outbound_pending").fetchone()
    assert (job_type, destination, job_id) == ("check_labels", "mcp", None)
    preview = json.dumps(payload, ensure_ascii=False).lower()
    assert "person_" in preview and not any(s.lower() in preview for s in SECRETS)
    bid = next(b["id"] for b in checks.batches(conn))
    assert check_jobs.state(conn, _cfg(), checks.get_batch(conn, bid)) == "held"
    _as(caller, server.check_next)  # asking again doesn't add a second preview
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 1
    # you approve that one: it goes, and the next of the kind waits again
    conn.execute("UPDATE outbound_pending SET status = 'approved'")
    conn.commit()
    out = _as(caller, server.check_next, limit=5)
    assert len(out["tasks"]) == 1 and "waits" in out["notes"][0]
    # you approve the kind: the rest go
    outbound.approve_type(conn, "check_labels")
    conn.commit()
    assert len(_as(caller, server.check_next, limit=5)["tasks"]) == 3
    assert outbound.purpose_label("check_labels") == "The reviewing model's labels for a conversation"


@needs_db
def test_a_task_you_declined_or_one_with_a_name_left_is_left_out(conn, keys, monkeypatch):
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    from tealeaves.privacy.anonymiser import Anonymiser, CleanPayload
    (keys / "config.yaml").write_text(ON_YAML)
    _archive(conn)
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_labels": "none"}))
    conn.commit()
    caller = _caller(conn)
    _as(caller, server.check_next)
    conn.execute("UPDATE outbound_pending SET status = 'rejected'")
    conn.commit()
    out = _as(caller, server.check_next)  # the declined one is left out; the next waits for approval
    batch = next(b for b in checks.batches(conn))
    assert batch["total"] == 2 and batch["rule"]["left_out_declined"] == 1 and "waits" in out["notes"][0]
    real = Anonymiser.pseudonymise
    monkeypatch.setattr(Anonymiser, "pseudonymise", lambda self, payload, purpose, sweep=None, keep=frozenset(),
                        every_check=False, **more: (
        CleanPayload(payload, [], purpose, every_check=True, left_on=frozenset({"presidio", "name_model", "extra_check"}), _minted=True) if purpose == "mcp:check_next"
        else real(self, payload, purpose, sweep, keep, every_check, **more)))
    out = _as(caller, server.check_next)
    assert out["tasks"] == [] and out["notes"][0].startswith("A task was left out: a name was still in it")
    batch = checks.get_batch(conn, batch["id"])
    assert batch["total"] == 0 or batch["rule"]["left_out_name_left"] >= 1
    assert not any(s.lower() in json.dumps(out).lower() for s in SECRETS)


@needs_db
def test_a_name_of_someone_who_is_not_a_contact_never_reaches_the_reviewer(conn, keys):
    """#60: a first name of someone who isn't a contact, at the start of a sentence and in the middle of one, goes
    out as [NAME]; ordinary words and the stand-ins stay as they are, a town is a place stand-in (#130), and the notes
    say how many went."""
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn, short=0)
    first = conn.execute("SELECT first_message_id FROM sessions WHERE id = %s", (arch["sessions"][0],)).fetchone()[0]
    conn.execute("UPDATE messages SET body = %s WHERE id = %s",
                 ("Esperanza says hi! Lunch with Esperanza and Gwendolyn at toa payoh on Friday? Haha", first))
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_short": "none"}))
    conn.commit()
    out = _as(_caller(conn), server.check_next, limit=5)
    assert len(out["tasks"]) == 3
    text = json.dumps(out, ensure_ascii=False)
    assert "Esperanza" not in text and "Gwendolyn" not in text
    assert re.search(r"\[NAME\] says hi! Lunch with \[NAME\] and \[NAME\] at Place_\d{3} on Friday\? Haha", text)
    assert out["notes"] == ["3 capitalised words that aren't a known ordinary word became [NAME] before sending, in "
                            "case it was the name of someone who isn't a contact."]
    assert check_jobs._caps_note(1).startswith("1 capitalised word that isn't a known")
    logged = " ".join(w for (w,) in conn.execute("SELECT what FROM outbound_log"))
    assert "Esperanza" not in logged and "Gwendolyn" not in logged


@needs_db
def test_a_task_whose_conversation_layout_the_stand_ins_damaged_is_left_out(conn, keys, monkeypatch):
    """#132: a line header, a speaker's colon or a line break eaten by a stand-in keeps the task here."""
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    _archive(conn, short=0)
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_short": "none"}))
    conn.commit()
    real = _clean_one
    damaged = []

    def eats_a_header(self, text, sweep, caps=False):  # a bad saved find, as on 0.9.0-rc.1
        out, reps = real(self, text, sweep, caps)
        if "[Day" in out and not damaged:
            damaged.append(1)
            out = out.replace("[Day", "Place_011", 1)
        return out, reps

    _clean_with(monkeypatch, eats_a_header)
    out = _as(_caller(conn), server.check_next, limit=5)
    assert damaged and out["notes"][0] == "A task was left out: the stand-ins changed the conversation's layout."
    assert "Place_011" not in json.dumps(out)
    batch = next(b for b in checks.batches(conn))
    assert checks.get_batch(conn, batch["id"])["rule"]["left_out_structure"] == 1


@needs_db
def test_when_one_look_of_a_pair_is_left_out_its_other_look_is_not_served(conn, keys, monkeypatch):
    """#134: leaving out a pair's first look removes the item, so its second look can't be answered either."""
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    bid = _model_pairs(conn, arch, n=2)
    check_jobs.start(conn, _cfg(analysis__routes={"check_labels": "none", "check_short": "none"}))
    conn.commit()
    real = _clean_one
    damaged = []

    def eats_a_header_once(self, text, sweep, caps=False):
        out, reps = real(self, text, sweep, caps)
        if "[Day" in out and not damaged:
            damaged.append(1)
            out = out.replace("[Day", "Place_011", 1)
        return out, reps

    _clean_with(monkeypatch, eats_a_header_once)
    out = _as(_caller(conn), server.check_next, limit=5)
    assert damaged and out["notes"][0].startswith("A task was left out")
    kept = {r[0] for r in conn.execute("SELECT id FROM check_items WHERE batch_id = %s", (bid,))}
    served = [t["task"] for t in out["tasks"]]
    assert len(kept) == 1 and served == [f"C{iid}.{look}" for iid in kept for look in (1, 2)]


@needs_db
def test_when_a_pairs_second_look_is_left_out_its_first_is_taken_back(conn, keys, monkeypatch):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    bid = _model_pairs(conn, arch, n=2)
    check_jobs.start(conn, _cfg(analysis__routes={"check_labels": "none", "check_short": "none"}))
    conn.commit()
    real = _clean_one
    calls = []

    def eats_the_second_looks_header(self, text, sweep, caps=False):
        out, reps = real(self, text, sweep, caps)
        if "[Day" in out:
            calls.append(1)
            if len(calls) == 2:
                out = out.replace("[Day", "Place_011", 1)
        return out, reps

    _clean_with(monkeypatch, eats_the_second_looks_header)
    out = _as(_caller(conn), server.check_next, limit=5)
    kept = {r[0] for r in conn.execute("SELECT id FROM check_items WHERE batch_id = %s", (bid,))}
    assert len(kept) == 1 and [t["task"] for t in out["tasks"]] == [f"C{iid}.{look}" for iid in kept for look in (1, 2)]


@needs_db
def test_a_task_with_any_name_the_app_knows_left_in_it_is_left_out(conn, keys, monkeypatch):
    """#60: the last check before a task goes covers every name the app knows, not only the people in it."""
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    arch = _archive(conn, short=0)
    conn.execute("INSERT INTO persons (display_name) VALUES ('Ottoline Brackenbury')")
    first = conn.execute("SELECT first_message_id FROM sessions WHERE id = %s", (arch["sessions"][0],)).fetchone()[0]
    # at the start of a line inside a message, where JSON would put the name right after "\n"
    conn.execute("UPDATE messages SET body = %s WHERE id = %s", ("hello\nbrackenbury says hi", first))
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_short": "none"}))
    conn.commit()
    real = _clean_one

    def misses_others(self, text, sweep, caps=False):  # a pass that only knows the people in the conversation
        out, reps = real(self, text, sweep, caps)
        return out.replace("Person_002 says hi", "brackenbury says hi"), reps

    _clean_with(monkeypatch, misses_others)
    out = _as(_caller(conn), server.check_next, limit=5)
    assert len(out["tasks"]) == 2 and out["notes"][0].startswith("A task was left out: a name was still in it")
    assert "brackenbury" not in json.dumps(out).lower()
    batch = next(b for b in checks.batches(conn))
    assert checks.get_batch(conn, batch["id"])["rule"]["left_out_name_left"] == 1


# ---------- a contact called like a word in the app's own line headers (#562) ----------

def _label_tasks(conn, bodies=(), contact=None, person=None):
    """What check_next gives for one conversation, from Sunday 1 November 2026, whose messages from the second on have
    bodies. contact: someone else the app knows. person: what the person in it is called."""
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn, long=1, short=0)
    if contact:
        conn.execute("INSERT INTO persons (display_name) VALUES (%s)", (contact,))
    if person:
        conn.execute("UPDATE persons SET display_name = %s WHERE id = %s", (person, arch["pid"]))
    first = conn.execute("SELECT first_message_id FROM sessions WHERE id = %s", (arch["sessions"][0],)).fetchone()[0]
    for k, body in enumerate(bodies, 1):
        conn.execute("UPDATE messages SET body = %s WHERE id = %s", (body, first + k))
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_short": "none"}))
    conn.commit()
    return _as(_caller(conn), server.check_next, limit=5)


HELD = "A task was left out: a name was still in it after the stand-ins."


def _misses_the_line(monkeypatch, typed):
    """The anonymiser leaves the line that ends with typed as it was."""
    def misses(self, text, sweep, caps=False):
        out, reps = _clean_one(self, text, sweep, caps)
        return "\n".join(was if was.endswith(typed) else now for was, now in zip(text.split("\n"), out.split("\n"))), reps

    _clean_with(monkeypatch, misses)


@needs_db
@pytest.mark.parametrize("who", [{"contact": "Wei Sun"}, {"contact": "Quillon Day"}, {"person": "Sun"}])
def test_the_days_in_the_apps_own_line_headers_are_no_names(conn, keys, who):
    out = _label_tasks(conn, ["shall we ask Sun\nSun can drive"], **who)
    assert len(out["tasks"]) == 1 and HELD not in out["notes"]
    lines = out["tasks"][0]["conversation"].split("\n")
    assert len(lines) == 8 and all(re.match(r"\[Day 0 Sun \d\d:\d\d\] \w+: ", ln) for ln in lines[:2] + lines[3:])
    assert "Sun" not in lines[1].split(": ", 1)[1] + lines[2]


@needs_db
@pytest.mark.parametrize("typed", ["[Day 0 Wei 18:00] hello", "[Day 0 Sun 18:00] hello", "[Day 0 Sun 18:02] someone: hello",
                                   "#3 [2026-11-01 Sun 18:02] someone: hello"])
@pytest.mark.parametrize("missed", [False, True])
def test_a_line_in_a_message_that_looks_like_a_header_is_still_checked(conn, keys, monkeypatch, typed, missed):
    """Its name is replaced, and the last check sees one that was missed there."""
    if missed:
        _misses_the_line(monkeypatch, typed)
    out = _label_tasks(conn, ["look:\n" + typed], contact="Wei Sun")
    if missed:
        assert out["tasks"] == [] and out["notes"][0] == HELD
    else:
        line = out["tasks"][0]["conversation"].split("\n")[2]
        assert line.endswith("hello") and re.search(r"\[NAME\]|Person_\d{3}", line) and "Wei" not in line and "Sun" not in line


@needs_db
@pytest.mark.parametrize("missed", ["Self: Sun, great", "Self: great, Sun", "Self: great\nSun"])
def test_a_name_that_was_missed_after_a_header_is_still_seen(conn, keys, monkeypatch, missed):
    def misses(self, text, sweep, caps=False):
        out, reps = _clean_one(self, text, sweep, caps)
        return out.replace("Self: great\nbye", missed if "\n" in missed else missed + "\nbye"), reps

    _clean_with(monkeypatch, misses)
    out = _label_tasks(conn, ["ok", "great\nbye"], contact="Wei Sun")
    assert out["tasks"] == [] and out["notes"][0] == HELD


@needs_db
@pytest.mark.parametrize("last,missed", [("ok", False), ("ok\n[Day 0 Sun 18:00] hello", False),
                                         ("ok\n[Day 0 Sun 18:00] hello", True)])
def test_the_headers_are_still_found_when_the_middle_of_a_conversation_is_left_out(conn, keys, monkeypatch, last, missed):
    from tealeaves import check_jobs

    class Small(check_jobs.tb.Budget):
        def fits(self, text):
            return len(text) <= 300

    monkeypatch.setattr(check_jobs.tb, "Budget", Small)
    if missed:
        _misses_the_line(monkeypatch, "hello")
    out = _label_tasks(conn, ["a\nb\nleft out\n" * 20] * 2 + ["ok", "ok", "ok", last], contact="Wei Sun")
    if missed:
        assert out["tasks"] == [] and out["notes"][0] == HELD
        return
    lines = out["tasks"][0]["conversation"].split("\n")
    assert "left out" not in lines and all(ln.startswith("[Day 0 Sun ") or "Sun" not in ln for ln in lines)


def test_only_the_headers_before_the_apps_own_messages_are_passed_over():
    from tealeaves.check_jobs import _own_headers, _without_headers
    head = "[Day 3 Sun 18:00]"
    messages = [f"{head} Ana: hi\n{head} Ana: typed", f"{head} Self: east", f"{head} Self: coast", "no header"]
    text = "\n".join(messages)
    assert _own_headers(text, messages) == {0: head, 2: head, 3: head}
    assert _without_headers(text, {0: head, 2: head, 3: head}) == (
        f"[] Ana: hi\n{head} Ana: typed\n[] Self: east\n[] Self: coast\nno header")
    cut = text[:text.index("coast") - 12] + " […]"  # in the middle of the last header
    assert _own_headers(cut, messages) == {0: head, 2: head}
    assert _own_headers(messages[0], messages) == {0: head}  # cut before the others
    assert _without_headers(f"{head} Ana: hi", {0: "[Day 4 Mon 18:00]", 5: head}) == f"{head} Ana: hi"


@needs_db
def test_instructions_and_answer_schema_go_out_exactly_as_written(conn, keys, monkeypatch):
    """#56: saved Presidio finds that are words of the instructions or of the schema ("integer", "archive") must not
    change a task's fixed text: only the conversation and the summaries are pseudonymised."""
    from tealeaves import check_jobs, config as cfg
    from tealeaves.analysis import llm_jobs
    from tealeaves.privacy import anonymiser as an
    monkeypatch.setattr(an, "COMMON_ENGLISH", frozenset())  # so these words count as finds, as on a server before #56
    arch = _archive(conn)
    _model_pairs(conn, arch)
    check_jobs.start(conn, _cfg())
    anon = an.Anonymiser(conn, cfg.Config.load(conn))
    for kind, word in (("person", "integer"), ("org", "boolean"), ("person", "archive"), ("place", "string"),
                       ("person", "disagreement")):
        anon.token_for(kind, word, "presidio")
    assert an.Anonymiser(conn, cfg.Config.load(conn)).clean_text("an integer, the archive", False)[0] != \
        "an integer, the archive"  # the saved finds still match ordinary text
    conn.commit()
    tasks = [t for out in _label_all(_caller(conn)) for t in out["tasks"]]
    # trait ratings are off here and read summaries, not a conversation: test_check_traits covers their fixed text
    assert {t["kind"] for t in tasks} == set(check_jobs.KIND_WORDS.values()) - {"trait rating", "politeness rating"}
    for task in tasks:
        job = {v: k for k, v in check_jobs.KIND_WORDS.items()}[task["kind"]]
        assert task["instructions"] == llm_jobs.fill(llm_jobs.load_prompt(job)[1], owner="Self")
        assert json.dumps(task["answer_schema"], sort_keys=True) == json.dumps(check_jobs.SCHEMAS[job], sort_keys=True)
        assert "Person_" in task["conversation"] or "Self" in task["conversation"]
    text = json.dumps(tasks, ensure_ascii=False).lower()
    assert not any(s.lower() in text for s in SECRETS)


@needs_db
def test_check_submit_refuses_what_isnt_an_open_task_of_the_reviewers(conn, keys):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    pairs = _model_pairs(conn, arch, n=1)
    check_jobs.start(conn, _cfg(analysis__routes={"check_labels": "none"}))
    conn.commit()
    caller = _caller(conn)
    short_task = next(t for t in _as(caller, server.check_next, limit=5)["tasks"] if t["kind"] == "short conversation")
    pair_item = conn.execute("SELECT id FROM check_items WHERE batch_id = %s", (pairs,)).fetchone()[0]

    def err(task, answer):
        try:
            _as(caller, server.check_submit, task, answer, model="example-reviewer-1")
        except server.Refused as e:
            return str(e)
        raise AssertionError(f"{task} was saved")

    assert err("nonsense", {}).startswith("unknown task")
    assert err("C999999", {"plan": True}).startswith("unknown task")
    assert err(f"C{pair_item}", {"pick": "first"}).startswith("unknown task")  # a pair needs its look
    assert err(short_task["task"] + ".1", {"plan": True}).startswith("unknown task")
    no_match = "the answer doesn't match answer_schema at "   # the field and the rule, and nothing of the answer
    assert err(short_task["task"], {"plan": "Wilhelmina"}) in (
        no_match + 'plan: type "boolean"', no_match + 'the answer: required ["personal", "disagreement"]')
    assert err(short_task["task"], {"plan": True, "Wilhelmina": 1}) == \
        no_match + 'the answer: required ["personal", "disagreement"]'
    assert err(f"C{pair_item}.1", {"pick": "Wilhelmina"}) == no_match + 'pick: enum ["first", "second", "same"]'
    ok = _as(caller, server.check_submit, f"C{pair_item}.1", {"pick": "first"})
    assert ok == {"saved": f"C{pair_item}.1", "left": 1}
    assert err(f"C{pair_item}.1", {"pick": "first"}) == "this task is already answered"
    assert _as(caller, server.check_submit, short_task["task"],
               {"plan": False, "personal": False, "disagreement": False}, model="  ")["left"] == 2
    assert err(short_task["task"], {"plan": True, "personal": False, "disagreement": False}) == \
        "this task is already answered"
    assert conn.execute("SELECT label_model FROM check_items WHERE answered_at IS NOT NULL").fetchone()[0] == \
        "not given"
    (keys / "config.yaml").write_text(BASE_YAML + "analysis:\n" + _routes(check_pairs="none"))
    assert err(f"C{pair_item}.2", {"pick": "first"}) == "this kind of check is switched off in tealeaves"
    (keys / "config.yaml").write_text(NEVER_YAML)
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (arch["pid"],))
    conn.commit()
    assert err(f"C{pair_item}.2", {"pick": "first"}) == "this task is no longer available"


@needs_db
def test_items_that_may_not_go_are_left_out_and_an_empty_batch_is_dropped(conn, keys):
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    check_jobs.start(conn, _cfg(analysis__routes={"check_short": "none"}))
    first = conn.execute("SELECT min(id) FROM check_items").fetchone()[0]
    conn.execute("UPDATE check_items SET session_id = NULL WHERE id = %s", (first,))
    conn.commit()
    caller = _caller(conn)
    out = _as(caller, server.check_next, limit=5)
    assert len(out["tasks"]) == 2
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (arch["pid"],))
    conn.commit()
    assert _as(caller, server.check_next)["notes"] == ["Nothing to do right now."]
    assert not checks.batches(conn)  # nothing left that may go, so the batch went too
    assert _as(caller, server.check_list) == {"batches": []}


@needs_db
def test_check_next_with_nobody_known_yet_and_by_batch(conn, keys):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    caller = _caller(conn)
    assert _as(caller, server.check_next) == {"tasks": [], "notes": ["Nothing to do yet."]}
    arch = _archive(conn)
    pairs = _model_pairs(conn, arch, n=1)
    check_jobs.start(conn, _cfg())
    conn.commit()
    tasks = _as(caller, server.check_next, batch=pairs, limit=9)["tasks"]
    assert [t["kind"] for t in tasks] == ["summary pair", "summary pair"]


@needs_db
def test_check_next_sweeps_with_the_local_model_where_that_is_on(conn, keys, monkeypatch):
    import tealeaves.llm
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    closed = []

    class Sweeper:
        local_alias, outside_alias = "local-reader", "outside-reader"

        def __init__(self, c, conn=None):
            self.http = type("H", (), {"close": lambda _self: closed.append(True)})()
            self.base = "x"

        def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
            return {"items": [{"text": "the hills", "kind": "place"}]}

    monkeypatch.setattr(tealeaves.llm, "LLM", Sweeper)
    (keys / "config.yaml").write_text("anonymiser:\n  presidio: false\n  llm_sweep: true\n"
                                      "analysis:\n" + _routes() + "  outside:\n    require_preview: never\n")
    _archive(conn, short=0)
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none"}))
    conn.commit()
    task = _as(_caller(conn), server.check_next, limit=1)["tasks"][0]
    assert "the hills" not in task["conversation"] and "Place_" in task["conversation"] and closed == [True]


# ---------------------------------------------------------------- scopes and whose labels

@needs_db
def test_only_a_token_given_the_check_tools_can_use_them(conn, keys):
    import anyio
    from mcp.server.mcpserver.exceptions import ToolError
    from tealeaves.mcp_server import server, tokens
    reader = _caller(conn, scope=tuple(tokens.PRESETS["all"][1]))

    async def go(caller, name, args):
        mark = tokens.CURRENT.set(caller)
        try:
            return await server.server.call_tool(name, args)
        finally:
            tokens.CURRENT.reset(mark)

    for name in tokens.CHECK_TOOLS:
        with pytest.raises(ToolError, match="may not use"):
            anyio.run(go, reader, name, {})
    auth = server.TokenAuth(None, server_token=lambda: "server-secret", per_minute=5)
    assert not set(tokens.CHECK_TOOLS) & set(auth._who("server-secret").scope)
    res = anyio.run(go, _caller(conn), "check_list", {})
    assert not res.is_error


@needs_db
def test_the_figures_say_whose_labels_they_are(conn, keys):
    from tealeaves import agreement, check_jobs
    _archive(conn)
    check_jobs.start(conn, _cfg(analysis__routes={"check_short": "none", "check_pairs": "none"}))
    conn.commit()
    _label_all(_caller(conn))
    assert agreement.label_sources(conn) == {"reviewer": 3, "models": ["example-reviewer-1"]}
    assert agreement.whose(agreement.label_sources(conn)) == "the reviewing model's labels"


# ---------------------------------------------------------------- pages, worker, bake-off

@needs_db
def test_checks_page_shows_reviewers_progress_and_whose_labels_they_are(conn, keys):
    from fastapi.testclient import TestClient
    from tealeaves import check_jobs, checks
    from tealeaves.api.app import app
    client = TestClient(app)
    arch = _archive(conn)
    (keys / "config.yaml").write_text(ON_YAML + "mcp:\n  enabled: false\n")
    page = client.get("/checks").text
    assert page.count("It starts once labelling by the reviewing model is switched on.") == 4
    (keys / "config.yaml").write_text(NEVER_YAML)
    check_jobs.start(conn, _cfg())
    conn.commit()
    ids = {b["kind"]: b["id"] for b in checks.batches(conn)}
    page = client.get(f"/checks/{ids['session_labels']}").text
    assert "The reviewing model checks the local model&#39;s work through the MCP server" in page or \
        "The reviewing model checks the local model's work through the MCP server" in page
    assert 'href="/requests/sent"' in page and "Waiting for the reviewing model:" in page
    assert 'href="/apps#reviewer-checks"' in page and "<form" not in page.split("<main ")[1].split('data-key="all"')[0]
    assert "6 tasks wait in the checks titled “The reviewing model's labels”" in page
    assert check_jobs.PASTE_PROMPT in page.replace("&#39;", "'") and 'data-copy="reviewer-prompt"' in page
    assert "See progress" in page and "Where you and Claude both label a conversation" not in page
    assert "to do</span>" not in page  # nothing is yours to do
    conn.execute("""INSERT INTO outbound_pending (job_type, destination, payload, replacements)
                    VALUES ('check_labels', 'mcp', '{}', '[]')""")
    conn.commit()
    assert "Review the waiting request" in client.get(f"/checks/{ids['session_labels']}").text
    (keys / "config.yaml").write_text(BASE_YAML + "analysis:\n" + _routes(check_labels="none"))
    page = client.get(f"/checks/{ids['session_labels']}").text
    assert "This kind of check is switched off" in page and 'href="/settings/sharing#reviewer-checks"' in page
    assert 'id="reviewer-prompt"' not in page
    (keys / "config.yaml").write_text(NEVER_YAML)
    conn.execute("DELETE FROM outbound_pending")
    bid = _model_pairs(conn, arch)
    check_jobs.start(conn, _cfg())
    conn.commit()
    page = client.get(f"/checks/{bid}").text
    assert "Waiting for the reviewing model:" in page and "<h2>Result</h2>" not in page
    _label_all(_caller(conn))
    page = client.get(f"/checks/{ids['session_labels']}").text
    assert "<h2>The reviewing model's labels so far</h2>" in page and "The reviewing model found a disagreement in 3 of 3" in page
    assert "Labelled by the reviewing model through the MCP server (example-reviewer-1, as it reported itself)" in page
    page = client.get(f"/checks/{ids['short_sessions']}").text
    assert "<h2>The reviewing model's labels so far</h2>" in page and "3 of 3 short conversations held" in page
    page = client.get(f"/checks/{bid}").text
    assert "<h2>Result</h2>" in page and "Judged by the reviewing model through the MCP server (example-reviewer-1" in page
    r = client.post(f"/checks/{bid}/items/1", data={"pick": "first"}, follow_redirects=False)
    assert r.status_code in (404, 405)  # nothing is answered on the page (#39)



@needs_db
def test_apps_offers_the_ratings_and_picks_preset_unticked(conn, keys):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    page = TestClient(app).get("/apps").text
    assert '<option value="checks">Checks by the reviewing model</option>' in page and 'id="reviewer-checks"' in page
    assert 'value="check_next"> Checks to do' in page  # offered, but not ticked for a custom token
    assert 'value="get_metrics" checked>' in page


@needs_db
def test_worker_queues_check_start_where_outside_labels(conn, keys):
    from tealeaves import checks, worker
    _archive(conn)
    worker._queue_check_start(conn, _cfg(mcp={"enabled": False}))
    assert conn.execute("SELECT count(*) FROM jobs").fetchone()[0] == 0
    worker.h_post_import(conn, _cfg(), 1, {"chat_ids": []})
    assert ("check_start",) in conn.execute("SELECT type FROM jobs").fetchall()
    out = worker.run_job(conn, _cfg(), None, 1, "check_start", {})
    assert out["check_labels"].startswith("batch ") and checks.batches(conn)


@needs_db
@pytest.mark.usefixtures("models_here")
def test_bakeoff_starts_reviewers_labels_says_they_are_unfinished_and_hands_over_the_pairs(conn, keys, monkeypatch,
                                                                                        capsys):
    import tealeaves.llm
    from tealeaves import checks
    from tealeaves.__main__ import main
    _archive(conn)

    class TwoModels:
        requests = ()

        def __init__(self, c, conn=None):
            pass

        def unload_models(self):
            pass

        def chat(self, model, messages, schema=None, max_tokens=None):
            return json.dumps({"summary": "they talked", "mood": "warm", "counts": {"follow_up_questions_me": 1}}), {}

    monkeypatch.setattr(tealeaves.llm, "LLM", TwoModels)
    main(["model-bakeoff", "-n", "2"])
    out = capsys.readouterr().out
    assert "pairs, which the reviewing model judges next." in out
    assert "The reviewing model is still labelling conversations (0 of 3 done), so scoring used only those" in out
    assert "No labelled conversations yet: switch on labelling by the reviewing model under Settings, Sharing" in out
    (model,) = [b for b in checks.batches(conn) if b["purpose"] == "model"]
    assert model["title"].endswith("(the reviewing model's labels)")
    assert model["sides"]["whose"] == "the reviewing model's labels"


def test_hold_for_mcp_takes_only_a_pseudonymised_payload():
    from tealeaves.privacy import outbound
    from tealeaves.privacy.anonymiser import CleanPayload
    with pytest.raises(PermissionError, match="only a pseudonymised payload"):
        outbound.hold_for_mcp(None, _cfg(), "check_labels", CleanPayload({"x": 1}, [], "mcp:check_next"))
    with pytest.raises(PermissionError):
        outbound.hold_for_mcp(None, _cfg(), "check_labels", {"x": 1})


# ---------------------------------------------------------------- the work queue (#41)

def test_kinds_are_named_by_key_or_words_and_an_unknown_one_is_refused():
    from tealeaves import check_jobs
    assert check_jobs.kind_for("") is None and check_jobs.kind_for(None) is None
    assert check_jobs.kind_for("check_short").job == "check_short"
    assert check_jobs.kind_for("  Summary   Pairs ").job == "check_pairs"
    assert check_jobs.kind_for("conversation labels").schema is check_jobs.SCHEMAS["check_labels"]
    with pytest.raises(check_jobs.TaskError, match="unknown kind: use one from check_list"):
        check_jobs.kind_for("mood ratings")


@needs_db
def test_check_list_and_check_next_keep_to_one_kind(conn, keys):
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    arch = _archive(conn)
    _model_pairs(conn, arch, n=1)
    check_jobs.start(conn, _cfg())
    conn.commit()
    caller = _caller(conn)
    listed = _as(caller, server.check_list, kind="short conversation")["batches"]
    assert [(b["kind"], b["to_label"]) for b in listed] == [("short conversation", 3)]
    tasks = _as(caller, server.check_next, kind="check_pairs", limit=5)["tasks"]
    assert [t["kind"] for t in tasks] == ["summary pair", "summary pair"]
    for fn in (server.check_list, server.check_next):
        with pytest.raises(server.Refused, match="unknown kind"):
            _as(caller, fn, kind="moods")
    assert check_jobs.waiting(conn, _cfg()) == 2 + 3 + 3  # both looks at the pair, then 3 and 3
    assert check_jobs.waiting(conn, _cfg(analysis__routes={"check_labels": "none"})) == 2 + 3


@needs_db
def test_every_refused_call_is_recorded_with_why_and_nothing_is_saved(conn, keys):
    import anyio
    from mcp.server.mcpserver.exceptions import ToolError
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server, tokens
    _archive(conn, long=0)
    check_jobs.start(conn, _cfg(analysis__routes={"check_labels": "none", "check_pairs": "none"}))
    conn.commit()
    caller = _caller(conn)
    task = _as(caller, server.check_next, limit=1)["tasks"][0]

    async def go(name, args):
        mark = tokens.CURRENT.set(caller)
        try:
            return await server.server.call_tool(name, args)
        finally:
            tokens.CURRENT.reset(mark)

    for name, args, why in (
            ("check_submit", {"task": "C999999", "answer": {}}, "unknown task"),
            ("check_submit", {"task": task["task"], "answer": {"plan": "yes"}}, "the answer doesn't match"),
            ("check_list", {"kind": "moods"}, "unknown kind")):
        with pytest.raises(ToolError, match=why):
            anyio.run(go, name, args)
    rows = conn.execute("SELECT tool, status, detail, token_id FROM mcp_calls WHERE status <> 'ok' ORDER BY id"
                        ).fetchall()
    assert [(t, s, tid) for t, s, _d, tid in rows] == [("check_submit", "refused", caller.id)] * 2 + [
        ("check_list", "refused", caller.id)]
    assert rows[0][2].startswith("unknown task") and rows[1][2].startswith("the answer doesn't match answer_schema")
    assert conn.execute("SELECT count(*) FROM check_items WHERE answered_at IS NOT NULL").fetchone()[0] == 0
    res = anyio.run(go, "check_submit", {"task": task["task"], "model": "example-reviewer-1",
                                        "answer": {"plan": True, "personal": False, "disagreement": False}})
    assert not res.is_error
    assert conn.execute("SELECT status FROM mcp_calls ORDER BY id DESC LIMIT 1").fetchone()[0] == "ok"


@needs_db
def test_tokens_keep_their_check_tools_through_both_renames(conn):
    from importlib import resources
    from tealeaves.mcp_server import tokens
    old, _ = tokens.create(conn, "old labeller", [])
    reader, _ = tokens.create(conn, "reader", ["list_people"])
    conn.execute("UPDATE mcp_tokens SET scope = %s WHERE id = %s",
                 (["list_people", "check_list", "check_next", "check_submit"], old))
    conn.execute(resources.files("tealeaves.migrations").joinpath("022_work_tools.sql").read_text())
    scopes = dict(conn.execute("SELECT id, scope FROM mcp_tokens").fetchall())
    assert scopes == {old: ["list_people", "work_list", "work_next", "work_submit"], reader: ["list_people"]}
    # a token still holding the work names reads as the check tools until 040 rewrites it (#162)
    assert tokens.scope_label(scopes[old]) == "List people (as stand-ins), Checks waiting for the reviewing model, " \
        "Checks to do (conversation text with stand-ins), Save the reviewing model's answers to checks"
    conn.execute(resources.files("tealeaves.migrations").joinpath("040_check_tools.sql").read_text())
    scopes = dict(conn.execute("SELECT id, scope FROM mcp_tokens").fetchall())
    assert scopes == {old: ["list_people", "check_list", "check_next", "check_submit"], reader: ["list_people"]}


@needs_db
def test_settings_switch_each_kind_of_work_and_start_off(conn, keys):
    from fastapi.testclient import TestClient
    from tealeaves import config as cfg
    from tealeaves.api import settings_page as sp
    from tealeaves.api.app import app
    (keys / "config.yaml").write_text(BASE_YAML)
    page = TestClient(app).get("/settings/sharing").text
    assert 'id="reviewer-checks"' in page and "Checks by the reviewing model" in page
    fields = [f for f in sp.BY_ID["sharing"].rows if f.id == "reviewer-checks"][0].fields
    assert [f.key for f in fields] == [f"analysis.routes.{j}" for j in cfg.CHECK_JOB_TYPES]
    c = cfg.Config.load(conn)
    assert [sp.current(c, f) for f in fields] == ["none"] * 5
    assert sp.parse(fields[0], "mcp", "none") == "mcp" and sp.words(fields[0], "mcp") == "On"
    cfg.set_ui_setting(conn, "analysis.routes.check_short", "mcp")
    c = cfg.Config.load(conn)
    assert [sp.current(c, f) for f in fields] == ["none", "mcp", "none", "none", "none"]
    assert [cfg.check_route(c, j) for j in cfg.CHECK_JOB_TYPES] == ["none", "mcp", "none", "none", "none"]


@needs_db
def test_a_task_presidio_cant_read_doesnt_hold_up_the_next(conn, keys, monkeypatch):
    """#454: it is skipped, and at the third time left out and counted; and an answer that is saved says so, also while Presidio is down."""
    from tealeaves import check_jobs, checks
    from tealeaves.mcp_server import server
    from tealeaves.privacy import anonymiser
    (keys / "config.yaml").write_text(NEVER_YAML.replace("presidio: false", "presidio: true"))
    _archive(conn)
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_labels": "none"}))
    conn.commit()
    asked = []

    class Engine:
        supported_languages = ["en"]
        down = False

        def analyze(self, text, language, entities):
            asked.append(text)
            if self.down or text == asked[0]:
                raise ValueError(text)
            return []
    monkeypatch.setattr(anonymiser, "_PRESIDIO", {"engine": Engine()})
    caller = _caller(conn)
    items = lambda: conn.execute("SELECT count(*) FROM check_items").fetchone()[0]  # noqa: E731
    before = items()
    for _ in range(2):
        out = _as(caller, server.check_next)
        assert out["tasks"] and "A task was skipped for now: the name finder couldn't read it." in out["notes"]
        assert items() == before
        conn.commit()
    out = _as(caller, server.check_next)
    assert out["tasks"] and "A task was left out: the name finder couldn't read it." in out["notes"]
    assert items() == before - 1
    assert checks.batches(conn)[0]["rule"]["left_out_unread"] == 1
    Engine.down = True
    task = out["tasks"][0]
    assert _as(caller, server.check_submit, task["task"], _reply(task, 1), model="example-reviewer-1")["saved"] == task["task"]
