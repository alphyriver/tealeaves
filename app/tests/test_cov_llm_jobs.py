"""The LLM jobs in tealeaves.analysis.llm_jobs, run end to end against a real Postgres with a stand-in model.

Covers session summaries (map step, checkpoints, what is queued next), open loops, topics, person labels, the
Self profile and session embeddings: what each stores (kind, route, model, prompt version, evidence), when each
skips, how older versions are superseded, and that on the Claude route real names never reach the model and
the answer is stored with real names again. _clean_labels, the time format and the small helpers are also
tested on their own, without a database.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import json
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

NOW = datetime.now(timezone.utc).replace(microsecond=0)
LUNCH = ("I think we should go to the market on Saturday and then have lunch with you because "
         "it is really nice there and we can also walk by the river after that")
REPLY = ("Yes that sounds good to me but I might be late so maybe we can meet at the station "
         "before noon and then we just go together from there")


def _cfg(**over):
    from tealeaves import config as cfg
    base = {"analysis": {"label_min_words": 50, "routes": {}}, "anonymiser": {"presidio": False, "llm_sweep": False}}
    for k, v in over.items():
        cur = base
        parts = k.split("__")
        for p in parts[:-1]:
            cur = cur.setdefault(p, {})
        cur[parts[-1]] = v
    return cfg.Config(cfg._deep_merge(cfg.DEFAULTS, base))


class FakeLLM:
    """Answers each job type with valid JSON that cites the S-refs it was given; records every call."""

    local_alias, outside_alias, embed_alias = "local-reader", "outside-reader", "local-embed"
    answered = frozenset()   # as LLM keeps it: the names of the models that gave an answer

    def __init__(self, answers=None, dims=1024):
        self.calls, self.answers, self.dims = [], answers or {}, dims

    def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
        self.calls.append({"job_type": job_type, "route": route, "messages": messages})
        out = self._answer(job_type, messages)
        self.answered |= {self.outside_alias if route == "outside" else self.local_alias}
        return out

    def _answer(self, job_type, messages):
        user = "\n".join(m["content"] for m in messages if m["role"] == "user")
        if job_type == "anonymiser_sweep":
            return {"items": []}
        if job_type in self.answers:
            return self.answers[job_type](user)
        refs = sorted(set(re.findall(r"\bS\d+\b", user)), key=lambda r: int(r[1:])) or ["S1"]
        if job_type == "session_summary":
            who = (re.findall(r"\b(?:Person|Name)_\d{3}\b", user) or ["They"])[0]
            return {"summary": f"{who} planned lunch at the market.", "topics": ["lunch"], "mood": "positive",
                    "disagreement": True, "counts": {"self_disclosure_me": 1, "follow_up_questions_them": 1}}
        if job_type == "open_loops":
            return {"loops": [{"text": "book the table", "owner": "Me", "session_ref": refs[0], "status": "weird"},
                              {"text": "bring the umbrella", "owner": "Ana", "session_ref": refs[-1],
                               "kind": "plan", "status": "done"},
                              {"text": "made up", "owner": "me", "session_ref": "S999"}]}
        if job_type == "topics":
            return {"topics": [" Weekend Plans ", "", "ghost"],
                    "sessions": [{"ref": r, "topics": [0, 1, 9]} for r in refs[:2]]   # "" and position 9: ignored
                                + [{"ref": "S999", "topics": [2]}]}                    # not a session it read
        if job_type in ("person_labels", "self_profile"):
            r = lambda s, q="": {"score": s, "confidence": 0.95, "evidence": refs[:2], "quote": q}  # noqa: E731
            return {"big_five": {"openness": r(4, "we can meet at the station"), "extraversion": r(9),
                                 "agreeableness": {"score": 3, "evidence": []}},
                    "communication_style": {"warmth": r(4, "we can meet at the station")},
                    "responsiveness": r(3), "values": [{"value": "benevolence", "confidence": 0.9, "evidence": refs[:1]}],
                    "interests": ["food"]}
        raise AssertionError(f"unexpected job type {job_type}")

    def embed_identity(self):
        return "ollama/bge-m3", "aaaa"

    def embed_on_your_network(self):
        pass

    def embed(self, texts):
        self.answered |= {self.embed_alias}
        return [[0.01] * self.dims for _ in texts]


class SmallLLM(FakeLLM):
    """A FakeLLM whose model has a small context window, to make the token budget (#81) split and trim."""

    def __init__(self, context, answers=None):
        super().__init__(answers)
        self.context = context

    def context_tokens(self, route="local"):
        return self.context


def _seed(conn, sessions=4, name="Ana", tracked=True, body_me=LUNCH, body_them=REPLY, start=None):
    """A direct chat with name: `sessions` conversations three days apart, ending a few days ago."""
    from test_chat_delete import _import
    from tealeaves.analysis.sessions import build_sessions
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    start = start or NOW - timedelta(days=3 * sessions + 2)
    msgs, n = [], 0
    for s in range(sessions):
        for k in range(4):
            n += 1
            mine = k % 2 == 0
            msgs.append(ParsedMessage(platform_message_id=str(n), sent_at=start + timedelta(days=3 * s, minutes=5 * k),
                                      sender_platform_id="user1" if mine else "user77",
                                      sender_name="Me" if mine else name,
                                      body=f"{body_me} {n}" if mine else f"{body_them} {n}"))
    _import(conn, "api", [ParsedChat(platform_chat_id="77", kind="direct", title=name, member_count=2,
                                     member_count_source="api", counterpart_platform_id="user77",
                                     counterpart_name=name, messages=msgs)])
    chat_id, pid = conn.execute("SELECT id, counterpart_person_id FROM chats WHERE platform_chat_id = '77'").fetchone()
    conn.execute("UPDATE persons SET tracked = %s WHERE id = %s", (tracked, pid))
    build_sessions(conn, chat_id, 3)
    conn.execute("DELETE FROM jobs")
    conn.commit()
    return chat_id, pid


def _ctx(conn, llm=None, c=None, run_id=None):
    from tealeaves.analysis import llm_jobs
    return llm_jobs.Ctx(conn, c or _cfg(), llm or FakeLLM(), job_id=None, run_id=run_id)


def _summarise(conn, chat_id, **kw):
    from tealeaves.analysis import llm_jobs
    ctx = _ctx(conn, **kw)
    return ctx, llm_jobs.job_session_summary(ctx, {"chat_id": chat_id})


def _jobs(conn):
    return sorted((t, json.dumps(s, sort_keys=True)) for t, s in conn.execute("SELECT type, scope FROM jobs"))


# ---------------------------------------------------------------- helpers without a database

def test_prompts_load_with_their_version_and_fill_named_fields():
    from tealeaves.analysis import llm_jobs
    for name in ("session_summary", "open_loops", "topics", "person_labels", "self_profile"):
        version, body = llm_jobs.load_prompt(name)
        assert re.fullmatch(rf"{name}\.v\d+", version) and body and not body.startswith("---")
    assert llm_jobs.fill("{owner} and {other}, {owner}", owner="Me", other=3) == "Me and 3, Me"


def test_map_strings_reaches_every_nested_string_and_leaves_numbers():
    from tealeaves.analysis.llm_jobs import _map_strings
    out = _map_strings({"a": "x", "b": ["y", {"c": "z", "n": 2}], "t": None}, str.upper)
    assert out == {"a": "X", "b": ["Y", {"c": "Z", "n": 2}], "t": None}


def test_times_are_relative_days_or_full_dates_in_the_set_timezone():
    from zoneinfo import ZoneInfo
    from tealeaves.analysis import llm_jobs
    ctx = llm_jobs.Ctx.__new__(llm_jobs.Ctx)
    ctx.tz = ZoneInfo("Asia/Singapore")
    ts = datetime(2026, 12, 3, 16, 30, tzinfo=timezone.utc)  # 00:30 on the 4th in Singapore
    ctx.c = _cfg(anonymiser__dates="relative")
    assert llm_jobs._fmt_time(ts, ctx, datetime(2026, 12, 1, 4, tzinfo=timezone.utc)) == "Day 3 Fri 00:30"
    assert llm_jobs._fmt_time(ts, ctx, None) == "2026-12-04 Fri 00:30"
    ctx.c = _cfg(anonymiser__dates="exact")
    assert llm_jobs._fmt_time(ts, ctx, ts) == "2026-12-04 Fri 00:30"


def test_model_for_marks_stand_ins_and_names_the_outside_alias():
    from tealeaves.analysis import llm_jobs
    ctx = llm_jobs.Ctx.__new__(llm_jobs.Ctx)
    ctx.llm = FakeLLM()
    ctx.c = _cfg()
    assert ctx.model_for("local") == "local-reader" and ctx.model_for("outside") == "outside-reader"
    ctx.c = _cfg(analysis__own_model_reads="stand_ins")
    assert ctx.model_for("local") == "local-reader+stand-ins"


def test_clean_labels_keeps_only_evidenced_ratings_and_caps_confidence():
    from tealeaves.analysis.llm_jobs import CONF_CAP_BAD_QUOTE, _clean_labels
    refs = {"S1": 11, "S2": 22, "S3": 33}
    sample = "(S1) honestly I would rather stay home tonight and rest\n(S2) okay"
    res = {
        "big_five": {
            "openness": {"score": 7, "confidence": 0.99, "evidence": ["S1", "S2", "S3", "S1"],
                         "quote": "I would rather stay home tonight"},
            "conscientiousness": {"score": 2, "confidence": 0.9, "evidence": ["S1"],
                                  "quote": "I would rather stay home tonight"},   # same quote again
            "extraversion": {"score": 0, "confidence": 0.9, "evidence": ["S2", "S3"], "quote": "not in the text at all"},
            "agreeableness": {"score": 3, "evidence": ["S9"]},                      # unknown ref: dropped
            "neuroticism": {"score": "high", "evidence": ["S1"]},                    # no number: dropped
            "emotional_stability": "nonsense",
        },
        "communication_style": None,
        "responsiveness": {"score": 4, "evidence": ["S1", "S2"], "quote": "short"},
        "values": [{"value": "Benevolence", "confidence": 0.9, "evidence": ["S1"]}, {"value": "x", "evidence": []},
                   {"value": "family", "confidence": 0.9, "evidence": ["S1"]}, "bad"],  # not a value the prompt allows
        "humour_styles": {"teasing": 0.5, "affiliative": "lots", "self_deprecating": -0.2, "self_enhancing": 3,
                          "evidence": ["S2"]},
        "conflict_handling": {"style": "avoiding", "confidence": 1.4, "evidence": ["S3"]},
        "interests": [f"i{n}" for n in range(11)] + ["x" * 200],
        "style_by_contact": [{"person": "Ana", "note": "warmer"}, {"person": "Ben"}, "bad"],
    }
    out, conf = _clean_labels(res, refs, min_disagreements_ok=False, sample=sample)
    bf = out["big_five"]
    assert set(bf) == {"openness", "conscientiousness", "extraversion"}
    assert bf["openness"] == {"score": 5.0, "confidence": 0.9, "evidence": [11, 22, 33],
                              "quote": "I would rather stay home tonight"}
    # a quote already used, or one not in the messages, is dropped and the confidence falls
    assert "quote" not in bf["conscientiousness"] and bf["conscientiousness"]["confidence"] == CONF_CAP_BAD_QUOTE
    assert bf["extraversion"]["score"] == 1.0 and bf["extraversion"]["confidence"] == CONF_CAP_BAD_QUOTE
    assert out["communication_style"] == {}
    assert out["responsiveness"]["confidence"] == CONF_CAP_BAD_QUOTE  # too short a quote
    assert out["values"] == [{"value": "benevolence", "confidence": 0.5, "evidence": [11], "support": "weak"}]
    assert out["humour_styles"] == {"teasing": 0.5, "self_deprecating": 0.0, "self_enhancing": 1.0,  # shares: 0 to 1
                                    "evidence": [22], "support": "experimental"}
    assert "conflict_handling" not in out  # too few disagreements to rate it
    assert out["interests"] == [f"i{n}" for n in range(8)]
    assert out["style_by_contact"] == [{"person": "Ana", "note": "warmer"}]  # one without a note is dropped
    assert conf == pytest.approx((0.9 + 0.4 + 0.4 + 0.4) / 4)
    out2, _ = _clean_labels(res, refs, min_disagreements_ok=True, sample=sample)
    assert out2["conflict_handling"] == {"style": "avoiding", "confidence": 0.5, "evidence": [33], "support": "weak"}
    # held down by its evidence as every rating is, and the same conversation twice is one
    for given, held in ((["S3", "S3"], 0.5), (["S1", "S3"], 0.7), (["S1", "S2", "S3"], 0.9)):
        more = {**res, "conflict_handling": {"style": "avoiding", "confidence": 1.4, "evidence": given}}
        assert _clean_labels(more, refs, True, sample)[0]["conflict_handling"]["confidence"] == held
    odd = {**res, "conflict_handling": {"style": "shouting", "confidence": 0.4, "evidence": ["S3"]},
           "interests": ["  ", "x" * 200], "style_by_contact": {"Ana": "warmer"}}
    out3, _ = _clean_labels(odd, refs, min_disagreements_ok=True, sample=sample)
    assert "conflict_handling" not in out3 and "style_by_contact" not in out3  # not an allowed style; not a list
    assert out3["interests"] == ["x" * 60]


def test_clean_labels_with_nothing_usable_has_zero_confidence():
    from tealeaves.analysis.llm_jobs import _clean_labels
    out, conf = _clean_labels({"big_five": {}}, {"S1": 1}, True)
    assert out == {"big_five": {}, "communication_style": {}} and conf == 0.0


# ---------------------------------------------------------------- session summaries

@needs_db
def test_session_summary_writes_one_finding_per_session_and_queues_the_reduce_steps(conn):
    chat_id, pid = _seed(conn)
    ctx, res = _summarise(conn, chat_id)
    assert res == {"chat_id": chat_id, "summarised": 4, "pending_before": 4,
                   "read": {"conversations": 4, "in_part": 0, "original": 16, "selected": 16, "sent": 16}}
    rows = conn.execute(
        """SELECT f.session_id, f.person_id, f.route, f.model, f.prompt_version, f.payload, f.input_ref, s.content_hash
           FROM findings f JOIN sessions s ON s.id = f.session_id WHERE f.kind = 'summary' ORDER BY s.started_at"""
    ).fetchall()
    assert len(rows) == 4
    for sid, person, route, model, version, payload, ref, chash in rows:
        assert person == pid and route == "local" and model == "local-reader"
        assert version.startswith("session_summary.v") and payload["mood"] == "positive"
        assert ref["content_hash"] == chash and len(ref["message_ids"]) == 4
    # the model read a dated transcript with real names on the local route
    first = ctx.llm.calls[0]["messages"]
    assert first[0]["content"].startswith("You read one conversation") and "Me is the archive's owner" in first[0]["content"]
    assert re.match(r"\[Day 0 \w{3} \d\d:\d\d\] Me: I think", first[1]["content"]) and "] Ana: Yes" in first[1]["content"]
    assert _jobs(conn) == sorted([("embed_sessions", "{}"), ("open_loops", json.dumps({"person_id": pid})),
                                  ("topics", json.dumps({"person_id": pid})),
                                  ("person_labels", json.dumps({"person_id": pid})),
                                  ("self_profile", "{}"), ("rollups", "{}")])


@needs_db
def test_session_summary_does_not_redo_summarised_sessions_until_the_model_changes(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, _ = _seed(conn, sessions=2)
    _summarise(conn, chat_id)
    _, again = _summarise(conn, chat_id)
    assert again["summarised"] == 0 and again["pending_before"] == 0
    other = FakeLLM()
    other.local_alias = "bigger-reader"
    _, redo = _summarise(conn, chat_id, llm=other)
    assert redo["summarised"] == 2
    live = conn.execute("SELECT model FROM findings WHERE kind = 'summary' AND superseded_by IS NULL").fetchall()
    old = conn.execute("SELECT count(*) FROM findings WHERE kind = 'summary' AND superseded_by IS NOT NULL").fetchone()[0]
    assert live == [("bigger-reader",), ("bigger-reader",)] and old == 2
    version = llm_jobs.load_prompt("session_summary")[0]
    assert llm_jobs.sessions_needing_summary(conn, chat_id, version, ["bigger-reader"]) == []


@needs_db
def test_session_summary_skips_excluded_chats_and_media_only_sessions(conn):
    chat_id, _ = _seed(conn, sessions=2)
    conn.execute("UPDATE messages SET body = NULL, media_type = 'photo' WHERE chat_id = %s AND sent_at < %s",
                 (chat_id, NOW - timedelta(days=5)))
    _, res = _summarise(conn, chat_id)
    assert res["summarised"] == 1 and res["pending_before"] == 2
    conn.execute("UPDATE chats SET excluded = true WHERE id = %s", (chat_id,))
    conn.execute("DELETE FROM jobs")
    _, res = _summarise(conn, chat_id)
    assert res == {"skipped": "chat excluded or skipped"} and _jobs(conn) == []
    _, res = _summarise(conn, 999999)
    assert res == {"skipped": "chat excluded or skipped"}


@needs_db
def test_session_summary_shows_media_as_a_placeholder_and_unknown_senders_by_a_stand_in_name(conn):
    chat_id, _ = _seed(conn, sessions=1)
    first = conn.execute("SELECT min(id) FROM messages WHERE chat_id = %s", (chat_id,)).fetchone()[0]
    conn.execute("UPDATE messages SET body = NULL, media_type = 'voice_message' WHERE id = %s", (first,))
    conn.execute("UPDATE messages SET sender_person_id = NULL WHERE id = %s", (first + 1,))
    ctx, _ = _summarise(conn, chat_id)
    lines = ctx.llm.calls[0]["messages"][1]["content"].splitlines()
    assert lines[0].endswith("Me: <voice_message>") and "] Unknown: Yes" in lines[1]


@needs_db
def test_group_chat_summary_queues_no_reduce_steps_for_a_person(conn):
    chat_id, _ = _seed(conn, sessions=1)
    conn.execute("UPDATE chats SET kind = 'group' WHERE id = %s", (chat_id,))
    _summarise(conn, chat_id)
    assert _jobs(conn) == [("embed_sessions", "{}"), ("rollups", "{}"), ("self_profile", "{}")]


@needs_db
def test_outside_route_sends_only_stand_ins_and_stores_real_names(conn, tmp_path, monkeypatch, gate_open):
    from cryptography.fernet import Fernet
    from tealeaves import config as cfg
    cfg.set_ui_setting(conn, "anonymiser.presidio", False)  # also for what is read when it is sent
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, pid = _seed(conn, sessions=1)
    from conftest import goes_outside
    goes_outside(conn, "session_summary")
    c = _cfg(analysis__routes={"session_summary": "outside"}, analysis__outside={"enabled": True, "require_preview": "never"})
    ctx, res = _summarise(conn, chat_id, c=c)
    assert res["summarised"] == 1
    sent = [call for call in ctx.llm.calls if call["route"] == "outside"]
    assert len(sent) == 1
    text = json.dumps(sent[0]["messages"])
    assert "Ana" not in text and re.search(r"Person_\d{3}", text) and "Self" in text
    route, model, payload = conn.execute(
        "SELECT route, model, payload FROM findings WHERE kind = 'summary'").fetchone()
    assert (route, model) == ("outside", "outside-reader")
    assert payload["summary"] == "Ana planned lunch at the market."
    log = conn.execute("SELECT destination, approved_by, preview_shown FROM outbound_log").fetchall()
    assert log == [("outside", "preview_off", False)]


@needs_db
def test_own_model_on_stand_ins_reads_no_names_and_marks_the_model(conn, tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, _ = _seed(conn, sessions=1)
    ctx, _ = _summarise(conn, chat_id, c=_cfg(analysis__own_model_reads="stand_ins"))
    call = ctx.llm.calls[0]
    assert call["route"] == "local" and "Ana" not in json.dumps(call["messages"])
    route, model, payload = conn.execute("SELECT route, model, payload FROM findings WHERE kind = 'summary'").fetchone()
    assert (route, model) == ("local", "local-reader+stand-ins") and payload["summary"].startswith("Ana planned")
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0  # nothing left the machine


@needs_db
def test_outside_route_never_runs_for_an_excluded_person(conn, tmp_path, monkeypatch, gate_open):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    chat_id, pid = _seed(conn, sessions=1)
    conn.execute("UPDATE persons SET excluded = true WHERE id = %s", (pid,))
    c = _cfg(analysis__routes={"session_summary": "outside"}, analysis__outside={"enabled": True, "require_preview": "never"})
    # The summary job stops at the person check (#240); send_to_outside refuses an excluded person too (outbound tests).
    ctx, res = _summarise(conn, chat_id, c=c)
    assert res == {"skipped": "not tracked or excluded"} and ctx.llm.calls == []
    assert conn.execute("SELECT count(*) FROM outbound_log").fetchone()[0] == 0


# ---------------------------------------------------------------- open loops

@needs_db
def test_open_loops_keep_only_evidenced_loops_with_owner_and_status_normalised(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn)
    _summarise(conn, chat_id)
    ctx = _ctx(conn)
    assert llm_jobs.job_open_loops(ctx, {"person_id": pid}) == {
        "person_id": pid, "loops": 2, "fit": "1 call",
        "read": {"conversations": 4, "in_part": 0, "original": 16, "selected": 16, "sent": 16}}
    rows = conn.execute(
        """SELECT f.payload, f.session_id, f.person_id, f.input_ref FROM findings f
           JOIN sessions s ON s.id = f.session_id WHERE f.kind = 'open_loop' ORDER BY s.started_at""").fetchall()
    sids = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at", (chat_id,))]
    assert [r[0] for r in rows] == [
        {"text": "book the table", "owner": "me", "kind": "promise", "status": "open"},
        {"text": "bring the umbrella", "owner": "them", "kind": "plan", "status": "done"}]
    assert [r[1] for r in rows] == [sids[0], sids[-1]] and rows[0][2] == pid
    assert sorted(rows[0][3]["session_ids"]) == sorted(sids)
    assert rows[0][3]["fit"] == {"chunks": 1, "sessions_shortened": 0}
    prompt = ctx.llm.calls[0]["messages"]
    assert "=== S1 (Day " in prompt[1]["content"] and "Ana" in prompt[0]["content"]


@needs_db
def test_open_loops_split_long_histories_into_several_calls(conn):
    from tealeaves.analysis import llm_jobs
    from tealeaves.analysis import budget
    chat_id, pid = _seed(conn, sessions=8, body_me=LUNCH * 4, body_them=REPLY * 4)
    _summarise(conn, chat_id)
    ctx = _ctx(conn, llm=SmallLLM(6000))  # chunks by tokens, so a small window splits the history (#81)
    res = llm_jobs.job_open_loops(ctx, {"person_id": pid})
    calls = [c for c in ctx.llm.calls if c["job_type"] == "open_loops"]
    assert len(calls) >= 2 and res["fit"] == f"{len(calls)} calls"
    room = budget.Budget(ctx.llm, "local", "open_loops", calls[0]["messages"][0]["content"]).tokens
    assert all(budget.estimate_tokens(c["messages"][1]["content"]) <= room for c in calls)
    seen = [set(re.findall(r"=== (S\d+)", c["messages"][1]["content"])) for c in calls]
    assert set().union(*seen) == {f"S{i}" for i in range(1, 9)} and not seen[0] & seen[1]


@needs_db
def test_open_loops_skip_untracked_excluded_and_unsummarised_people(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=1, tracked=False)
    ctx = _ctx(conn)
    assert llm_jobs.job_open_loops(ctx, {"person_id": pid}) == {"skipped": "not tracked or excluded"}
    assert llm_jobs.job_topics(ctx, {"person_id": pid}) == {"skipped": "not tracked or excluded"}
    assert llm_jobs.job_person_labels(ctx, {"person_id": pid}) == {"skipped": "not tracked or excluded"}
    assert llm_jobs.job_open_loops(ctx, {"person_id": 999999}) == {"skipped": "not tracked or excluded"}
    # untracked people are fine once analysis.tracked_only_llm is off, but nothing is summarised yet
    loose = _ctx(conn, c=_cfg(analysis__tracked_only_llm=False))
    assert llm_jobs.job_open_loops(loose, {"person_id": pid}) == {"person_id": pid, "loops": 0}
    assert llm_jobs.job_topics(loose, {"person_id": pid}) == {"topics": 0}
    conn.execute("UPDATE persons SET tracked = true, excluded = true WHERE id = %s", (pid,))
    assert llm_jobs.job_open_loops(loose, {"person_id": pid}) == {"skipped": "not tracked or excluded"}
    assert ctx.llm.calls == [] and loose.llm.calls == []


@needs_db
def test_the_person_jobs_leave_out_an_excluded_or_deleted_direct_chat(conn):
    """#237: its summaries stay stored, but open loops, topics and labels no longer read them."""
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=2)
    _summarise(conn, chat_id)
    ctx = _ctx(conn)
    assert len(llm_jobs._person_sessions(ctx, pid, None, None)) == 2
    for change in ("excluded = true, skipped_reason = 'excluded'", "deleted_at = now(), skipped_reason = 'deleted'",
                   "skipped_reason = 'bot'"):
        conn.execute(f"UPDATE chats SET {change} WHERE id = %s", (chat_id,))
        assert llm_jobs._person_sessions(ctx, pid, None, None) == []
        assert llm_jobs.job_open_loops(ctx, {"person_id": pid}) == {"person_id": pid, "loops": 0}
        assert llm_jobs.job_topics(ctx, {"person_id": pid}) == {"topics": 0}
        conn.execute("UPDATE chats SET excluded = false, deleted_at = NULL, skipped_reason = NULL WHERE id = %s",
                     (chat_id,))
    assert ctx.llm.calls == []


@needs_db
def test_a_new_model_supersedes_the_older_open_loops_without_deleting_them(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=2)
    _summarise(conn, chat_id)
    llm_jobs.job_open_loops(_ctx(conn), {"person_id": pid})
    llm_jobs.job_open_loops(_ctx(conn), {"person_id": pid})  # same job again replaces its own rows
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'open_loop'").fetchone()[0] == 2
    newer = FakeLLM()
    newer.local_alias = "newer-reader"
    llm_jobs.job_open_loops(_ctx(conn, llm=newer), {"person_id": pid})
    rows = conn.execute(
        "SELECT model, superseded_by IS NOT NULL FROM findings WHERE kind = 'open_loop' ORDER BY id").fetchall()
    assert rows == [("local-reader", True), ("local-reader", True), ("newer-reader", False), ("newer-reader", False)]



@needs_db
def test_open_loops_and_topics_with_nothing_left_to_read_are_retired(conn):
    """#238: once the person's only chat is excluded, the next run finds no conversations; their earlier loops
    and topics stop being current instead of staying on show."""
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=2)
    _summarise(conn, chat_id)
    llm_jobs.job_open_loops(_ctx(conn), {"person_id": pid})
    llm_jobs.job_topics(_ctx(conn), {"person_id": pid})
    current = "SELECT count(*) FROM findings WHERE kind = %s AND person_id = %s AND superseded_by IS NULL"
    assert conn.execute(current, ("open_loop", pid)).fetchone()[0] == 2
    assert conn.execute(current, ("topic", pid)).fetchone()[0] > 0
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded' WHERE id = %s", (chat_id,))
    ctx = _ctx(conn)
    assert llm_jobs.job_open_loops(ctx, {"person_id": pid}) == {"person_id": pid, "loops": 0}
    assert llm_jobs.job_topics(ctx, {"person_id": pid}) == {"topics": 0}
    assert ctx.llm.calls == []
    for kind in ("open_loop", "topic"):
        assert conn.execute(current, (kind, pid)).fetchone()[0] == 0


# ---------------------------------------------------------------- topics

@needs_db
def test_topics_merge_names_and_keep_only_known_sessions(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=3)
    _summarise(conn, chat_id)
    ctx = _ctx(conn, run_id=None)
    assert llm_jobs.job_topics(ctx, {"person_id": pid}) == {"person_id": pid, "topics": 1, "fit": "1 call"}
    sids = [r[0] for r in conn.execute("SELECT id, started_at FROM sessions WHERE chat_id = %s ORDER BY started_at",
                                       (chat_id,))]
    payload, start, end, ref = conn.execute(
        "SELECT payload, window_start, window_end, input_ref FROM findings WHERE kind = 'topic'").fetchone()
    assert payload["name"] == "weekend plans" and payload["session_ids"] == sorted(sids[:2]) and payload["count"] == 2
    assert ref == {"session_ids": sorted(sids[:2]), "fit": {"batches": 1}} and start < end
    body = ctx.llm.calls[-1]["messages"][1]["content"]
    assert body.startswith("S1 (") and "planned lunch at the market. [topics: lunch]" in body


@needs_db
def test_topics_from_several_batches_are_merged_by_name(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=151)  # summaries go to the model in batches that fit its window
    _summarise(conn, chat_id)
    answers = iter([{"topics": ["Food"], "sessions": [{"ref": "S1", "topics": [0]}]},
                    {"topics": ["food"], "sessions": [{"ref": "S151", "topics": [0]}, {"ref": "S1", "topics": [0]}]}])
    ctx = _ctx(conn, llm=SmallLLM(12_000, {"topics": lambda user: next(answers)}))
    assert llm_jobs.job_topics(ctx, {"person_id": pid})["topics"] == 1
    payload = conn.execute("SELECT payload FROM findings WHERE kind = 'topic'").fetchone()[0]
    sids = [r[0] for r in conn.execute("SELECT id FROM sessions WHERE chat_id = %s ORDER BY started_at", (chat_id,))]
    assert payload["name"] == "food" and payload["session_ids"] == sorted([sids[0], sids[150]])
    lines = [c["messages"][1]["content"].count("\n") + 1 for c in ctx.llm.calls]
    # the window holds all 151, but each call reads only as many as its largest answer has room for (#48)
    assert len(lines) == 2 and sum(lines) == 151 and lines[0] == llm_jobs.topics_per_call(
        ctx.budget("topics", llm_jobs.fill(llm_jobs.load_prompt("topics")[1], owner="Me", other="Ana")), "S151")


class TopicsLLM(SmallLLM):
    """Answers topics calls in turn from `steps`: a dict is the answer; an exception is raised after setting the
    last answer's text, usage and finish reason, as the real client keeps them (#59). Records each call's schema."""

    def __init__(self, context, steps):
        super().__init__(context)
        self.steps, self.schemas = iter(steps), []

    def complete_json(self, job_type, messages, schema, route="local", gate=None, with_names=True):
        if job_type != "topics":
            return super().complete_json(job_type, messages, schema, route, gate)
        self.calls.append({"job_type": job_type, "route": route, "messages": messages})
        self.schemas.append(schema)
        step = next(self.steps)
        if isinstance(step, Exception):
            self.last_text = ('{"topics": ["a secret topic", "b"], "sessions": [{"ref": "S1", "topics": [0, 1]}, '
                              '{"ref": "S2", "topics": [0]}, {"ref": "S1", "topics": [1')
            self.last_usage, self.last_finish_reason = {"completion_tokens": 4096}, "length"
            raise step
        return step


@needs_db
def test_topics_keep_the_batches_that_worked_and_say_why_one_failed_in_counts(conn):
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError
    chat_id, pid = _seed(conn, sessions=151)
    _summarise(conn, chat_id)
    llm = TopicsLLM(12_000, [{"topics": ["food"], "sessions": [{"ref": "S1", "topics": [0]}]},
                             LLMError("topics: output did not match schema after retry: cut off")])
    out = llm_jobs.job_topics(_ctx(conn, llm=llm), {"person_id": pid})
    assert out["topics"] == 1 and out["failed_calls"] == 1 and out["fit"] == "2 calls"
    err = out["errors"][0]
    assert err.startswith("call 2 of 2: topics: output did not match schema after retry: cut off")
    assert err.endswith("(2 topics, 3 sessions listed, 2 distinct)")
    assert "secret" not in err  # counts only, never the answer's text
    ref = conn.execute("SELECT input_ref FROM findings WHERE kind = 'topic'").fetchone()[0]
    assert ref["fit"] == {"batches": 2, "failed": 1}
    first, second = llm.schemas  # each call's schema allows only as many sessions as it read
    lines = [c["messages"][1]["content"].count("\n") + 1 for c in llm.calls]
    assert first["properties"]["sessions"]["maxItems"] == lines[0]
    assert second["properties"]["sessions"]["maxItems"] == lines[1] == 151 - lines[0]


@needs_db
def test_topics_fail_when_no_call_gave_topics_and_stop_when_the_server_is_down(conn):
    from tealeaves.analysis import llm_jobs
    from tealeaves.llm import LLMError, ModelServerDown
    chat_id, pid = _seed(conn, sessions=3)
    _summarise(conn, chat_id)
    with pytest.raises(LLMError, match=r"topics: no call gave topics; call 1 of 1: cut off \(2 topics"):
        llm_jobs.job_topics(_ctx(conn, llm=TopicsLLM(12_000, [LLMError("cut off")])), {"person_id": pid})
    with pytest.raises(ModelServerDown):
        llm_jobs.job_topics(_ctx(conn, llm=TopicsLLM(12_000, [ModelServerDown("down")])), {"person_id": pid})
    assert conn.execute("SELECT count(*) FROM findings WHERE kind = 'topic'").fetchone()[0] == 0


def test_answer_shape_says_nothing_without_a_kept_answer():
    from tealeaves.analysis import llm_jobs
    assert llm_jobs._answer_shape(object()) == ""


# ---------------------------------------------------------------- labels and the Self profile

@needs_db
def test_person_labels_need_enough_words_and_summaries(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=2)
    ctx = _ctx(conn, c=_cfg(analysis__label_min_words=100000))
    assert llm_jobs.job_person_labels(ctx, {"person_id": pid})["skipped"].startswith("only ")
    ctx = _ctx(conn)
    assert llm_jobs.job_person_labels(ctx, {"person_id": pid}) == {"skipped": "no summaries yet"}
    assert ctx.llm.calls == []


@needs_db
def test_person_labels_store_cleaned_ratings_with_words_and_confidence(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=3)
    _summarise(conn, chat_id)
    ctx = _ctx(conn)
    res = llm_jobs.job_person_labels(ctx, {"person_id": pid})
    assert res["person_id"] == pid and res["traits"] == 2
    payload, conf, model, version = conn.execute(
        "SELECT payload, confidence, model, prompt_version FROM findings WHERE kind = 'label'").fetchone()
    words = conn.execute("SELECT sum(word_count) FROM messages WHERE sender_person_id = %s", (pid,)).fetchone()[0]
    assert payload["words_in_window"] == words and model == "local-reader" and version.startswith("person_labels.v")
    assert payload["big_five"]["openness"]["quote"] == "we can meet at the station"
    assert payload["big_five"]["extraversion"]["score"] == 5.0 and "agreeableness" not in payload["big_five"]
    # the same quote twice keeps only the first; two sessions of evidence cap confidence at 0.7
    assert "quote" not in payload["communication_style"]["warmth"]
    assert payload["big_five"]["openness"]["confidence"] == 0.7
    assert payload["values"][0]["value"] == "benevolence" and payload["interests"] == ["food"]
    assert "conflict_handling" not in payload  # three disagreements are fewer than five
    assert conf == pytest.approx(res["confidence"], abs=0.01) and 0 < conf <= 0.7
    body = ctx.llm.calls[-1]["messages"][1]["content"]
    assert body.startswith("Session summaries:\nS1: ") and "Messages written by Ana:" in body
    assert "(S1) Yes that sounds good" in body or "(S2) Yes that sounds good" in body
    assert "I think we should" not in body.split("Messages written by Ana:")[1]  # only their messages


@needs_db
def test_self_profile_skips_without_summaries_or_words(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=2)
    few = _cfg(analysis__label_min_words=1)
    assert llm_jobs.job_self_profile(_ctx(conn, c=few), {}) == {"skipped": "no summaries yet"}
    _summarise(conn, chat_id)
    res = llm_jobs.job_self_profile(_ctx(conn, c=_cfg(analysis__label_min_words=100000)), {})
    assert res["skipped"].startswith("only ") and "of your words" in res["skipped"]
    # Untracked: their chat neither counts your words nor gives summaries, unless analysis.tracked_only_llm is off.
    conn.execute("UPDATE persons SET tracked = false WHERE id = %s", (pid,))
    assert llm_jobs.job_self_profile(_ctx(conn, c=few), {}) == {"skipped": "only 0 of your words in the window"}
    loose = _cfg(analysis__label_min_words=1, analysis__tracked_only_llm=False)
    assert "skipped" not in llm_jobs.job_self_profile(_ctx(conn, c=loose), {})


@needs_db
def test_self_profile_reads_your_messages_and_style_by_contact(conn):
    from tealeaves import db
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=5)
    _summarise(conn, chat_id)
    conn.execute(
        """INSERT INTO metric_rollups (scope, person_id, period, period_start, metric, value)
           VALUES ('self_by_person', %s, 'all', '1970-01-01', 'msg_length_diff', 2.345),
                  ('self_by_person', %s, 'all', '1970-01-01', 'msg_length', 9)""", (pid, pid))
    ctx = _ctx(conn)
    res = llm_jobs.job_self_profile(ctx, {})
    assert res["traits"] == 2
    person, payload, version = conn.execute(
        "SELECT person_id, payload, prompt_version FROM findings WHERE kind = 'self_profile'").fetchone()
    assert person == db.me_person_id(conn) and version.startswith("self_profile.v")
    words = conn.execute("SELECT sum(word_count) FROM messages WHERE is_me").fetchone()[0]
    assert payload["words_in_window"] == words and payload["big_five"]["openness"]["evidence"]
    body = ctx.llm.calls[-1]["messages"][1]["content"]
    assert "S1 (with Ana): " in body and "Messages written by Me:" in body
    assert "Style by contact (difference from your average):\nAna: msg_length_diff 2.35" in body
    assert "msg_length 9" not in body
    assert "Yes that sounds good" not in body.split("Messages written by Me:")[1].split("Style by")[0]


# ---------------------------------------------------------------- embeddings

@needs_db
def test_embed_sessions_stores_one_vector_per_summary_once(conn):
    from tealeaves.analysis import llm_jobs
    chat_id, _ = _seed(conn, sessions=3)
    _summarise(conn, chat_id)
    conn.execute("DELETE FROM jobs")
    assert llm_jobs.job_embed_sessions(_ctx(conn), {}) == {"embedded": 3}
    rows = conn.execute("SELECT scope, model, count(*) FROM embeddings GROUP BY 1, 2").fetchall()
    assert rows == [("session", "local-embed", 3)]
    assert llm_jobs.job_embed_sessions(_ctx(conn), {}) == {"embedded": 0}
    assert _jobs(conn) == []  # fewer than 500, so no follow-up batch


@needs_db
def test_embed_sessions_refuses_vectors_of_the_wrong_size(conn):
    from tealeaves.llm import LLMError
    from tealeaves.analysis import llm_jobs
    chat_id, _ = _seed(conn, sessions=1)
    _summarise(conn, chat_id)
    with pytest.raises(LLMError, match="gives 768 numbers for each text, and the search index needs 1,024"):
        llm_jobs.job_embed_sessions(_ctx(conn, llm=FakeLLM(dims=768)), {})


def test_every_llm_job_type_has_a_handler_and_a_schema():
    from tealeaves import jobs
    from tealeaves.analysis import llm_jobs
    assert set(llm_jobs.HANDLERS) - {"embed_sessions", "embed_passages", "prepare_for_apps", "app_messages_read"} == set(llm_jobs.SCHEMAS) - {"period_notes", "topic_group", "follow_up_check"}
    assert set(llm_jobs.HANDLERS) <= jobs.MODEL_TYPES
