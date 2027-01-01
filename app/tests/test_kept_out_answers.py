"""A chat kept out stops reaching connected apps at once (#307), before any job has run again: what was made from it
stays stored until then. The jobs then retire what they made from it. Invented names only.

Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import json
import os

import pytest

from test_cov_llm_jobs import FakeLLM, _cfg, _ctx, _seed, _summarise
from test_cov_mcp_server import _fake_embedder, _finding, _prepared, _token, archive, secrets  # noqa: F401 - fixtures

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

WORDS = ("dinner", "thanks", "photos", "book a table", "patient")


def _keep_out(conn, pid, out=True):
    conn.execute("UPDATE chats SET excluded = %s, skipped_reason = %s WHERE counterpart_person_id = %s",
                 (out, "excluded" if out else None, pid))
    conn.commit()


def _read(conn, pid, *sids):
    """Record what the person's topics read, as the topics job does."""
    conn.execute("""UPDATE findings SET payload = payload || %s::jsonb WHERE kind = 'topic' AND person_id = %s""",
                 (json.dumps({"session_ids": list(sids)}), pid))
    conn.commit()


def _answers(who):
    from tealeaves.mcp_server import server as s
    return {"person_profile": s.person_profile(who), "self_profile": s.self_profile(), "open_loops": s.open_loops(),
            "topics": s.topics(), "summaries": s.summaries(), "search": s.search("dinner")["matches"]}


def test_nothing_made_from_a_chat_kept_out_is_answered(archive, conn, gate_open, monkeypatch):
    _fake_embedder(monkeypatch)
    conn.execute("INSERT INTO embeddings (scope, ref_id, model, vector, finding_id) SELECT 'session', session_id, "
                 "'bge-m3', %s::vector, id FROM findings WHERE kind = 'summary'", (json.dumps([1.0] + [0.0] * 1023),))
    _read(conn, archive["ana"], archive["session"])
    who = _token(conn, archive["ana"])
    _prepared(conn)
    before = _answers(who)
    said = json.dumps(before)
    assert all(w in said for w in WORDS)  # so the check below can fail
    _keep_out(conn, archive["ana"])
    after = _answers(who)
    assert {k: [w for w in WORDS if w in json.dumps(v)] for k, v in after.items()} == {k: [] for k in after}
    assert after["person_profile"]["labels"] is None and after["self_profile"]["labels"] is None
    assert after["person_profile"]["topics"] == [] and after["topics"]["total"] == 0
    assert after["person_profile"]["open_loops"] == [] and after["self_profile"]["owes"] == []
    _keep_out(conn, archive["ana"], out=False)
    assert _answers(who) == before  # nothing was deleted, so allowing it again brings all of it back


def _second_chat(conn, pid, name):
    """Another one-to-one chat with a conversation; returns (chat, conversation)."""
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                           VALUES ('telegram', %s, 'direct', %s) RETURNING id""", (name, pid)).fetchone()[0]
    mid = conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                          VALUES (%s, %s, %s, false, now() - interval '20 days', 'hi') RETURNING id""",
                       (chat, name, pid)).fetchone()[0]
    sid = conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash)
           VALUES (%s, now() - interval '20 days', now() - interval '20 days', %s, %s, 1, 1, %s) RETURNING id""",
        (chat, mid, mid, name)).fetchone()[0]
    conn.commit()
    return chat, sid


def _record(conn, kind, *sids):
    """Record what a reading read, as the jobs do."""
    conn.execute("UPDATE findings SET input_ref = %s WHERE kind = %s", (json.dumps({"session_ids": list(sids)}), kind))
    conn.commit()


def test_a_reading_that_also_read_other_chats_waits_until_it_is_made_again(archive, conn, gate_open):
    """Your own profile reads every chat: its scores were made from all of them, so none of it is answered."""
    from tealeaves.mcp_server import server as s
    _chat, other = _second_chat(conn, archive["ben"], "ben2")
    conn.execute("UPDATE findings SET payload = %s WHERE kind = 'self_profile'",
                 (json.dumps({"curiosity": {"value": 0.6, "evidence": [other]}}),))
    _record(conn, "self_profile", other, archive["session"])
    assert s.self_profile()["labels"]["ratings"]["curiosity"]["value"] == 0.6
    _keep_out(conn, archive["ana"])  # read, though not cited
    assert s.self_profile()["labels"] is None
    _record(conn, "self_profile", other)  # made again without it
    assert s.self_profile()["labels"]["ratings"]["curiosity"]["value"] == 0.6


def test_with_two_chats_only_the_one_kept_out_goes(archive, conn, gate_open):
    from tealeaves.mcp_server import server as s
    who = _token(conn, archive["ana"])
    chat, other = _second_chat(conn, archive["ana"], "ana2")
    _record(conn, "open_loop", other, archive["session"])
    _record(conn, "label", archive["session"])
    _read(conn, archive["ana"], archive["session"])
    conn.execute("UPDATE messages SET sent_at = now() WHERE chat_id = %s", (chat,))
    conn.commit()
    assert s.person_profile(who)["last_contact_days_ago"] == 0
    conn.execute("UPDATE chats SET skipped_reason = 'size' WHERE id = %s", (chat,))  # skipped counts as kept out
    conn.commit()
    got = s.person_profile(who)
    assert got["last_contact_days_ago"] == 3 and got["labels"] and len(got["topics"]) == 2
    assert got["open_loops"] == []  # found by reading both


@pytest.mark.parametrize("keep_out", [True, False], ids=["stub kept", "removed"])
def test_deleting_a_chat_takes_what_was_made_from_it(archive, conn, gate_open, keep_out):
    """The person stays, as they are in a group too. Nothing left could tell what a reading read, so it goes first."""
    from tealeaves import chats
    from tealeaves.mcp_server import server as s
    _keep_out(conn, archive["ben"], out=False)
    conn.execute("DELETE FROM chats WHERE counterpart_person_id = %s", (archive["cleo"],))  # no other chat kept out
    group = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', 'g1', 'group')
                            RETURNING id""").fetchone()[0]
    conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                    VALUES (%s, 'g1', %s, false, now(), 'hi')""", (group, archive["ana"]))
    for kind in ("label", "self_profile", "open_loop"):
        _record(conn, kind, archive["session"])
    _read(conn, archive["ana"], archive["session"])
    old = _finding(conn, "label", {"warmth": {"value": 0.1}}, archive["ana"])  # retired by the current one
    conn.execute("""UPDATE findings SET superseded_by = (SELECT min(id) FROM findings WHERE kind = 'label'),
                                        input_ref = %s, job_key = 'old' WHERE id = %s""",
                 (json.dumps({"session_ids": [archive["session"]]}), old))
    conn.commit()
    who = _token(conn, archive["ana"])
    assert s.person_profile(who)["labels"] and s.self_profile()["labels"]
    chat = conn.execute("SELECT id FROM chats WHERE counterpart_person_id = %s", (archive["ana"],)).fetchone()[0]
    out = chats.delete(conn, chat, keep_out=keep_out)
    conn.commit()
    assert archive["ana"] not in out["people"]
    got = s.person_profile(who)
    assert got["labels"] is None and got["topics"] == [] and got["open_loops"] == []
    assert s.self_profile()["labels"] is None and s.topics()["total"] == 0
    queued = {(t, sc.get("person_id")) for t, sc in conn.execute("SELECT type, scope FROM jobs")}
    assert {("topics", archive["ana"]), ("open_loops", archive["ana"]), ("person_labels", archive["ana"]),
            ("self_profile", None)} <= queued


def test_deleting_a_chat_leaves_readings_of_other_chats(archive, conn, gate_open):
    from tealeaves import chats
    from tealeaves.mcp_server import server as s
    who = _token(conn, archive["ana"])
    chat, _other = _second_chat(conn, archive["ana"], "ana2")
    for kind in ("label", "self_profile", "open_loop"):
        _record(conn, kind, archive["session"])
    _read(conn, archive["ana"], archive["session"])
    before = s.person_profile(who)
    chats.delete(conn, chat)
    conn.commit()
    after = s.person_profile(who)
    assert after["labels"] == before["labels"] and after["topics"] == before["topics"] and after["labels"]
    assert after["open_loops"] == before["open_loops"] and s.self_profile()["labels"]


def test_forgetting_someone_takes_your_profile_that_read_them(archive, conn, gate_open):
    from tealeaves.mcp_server import server as s
    from tealeaves.privacy.forget import forget
    conn.execute("DELETE FROM chats WHERE counterpart_person_id = %s", (archive["cleo"],))
    _record(conn, "self_profile", archive["session"])
    assert s.self_profile()["labels"]
    forget(conn, archive["ana"])
    conn.commit()
    assert s.self_profile()["labels"] is None


def test_a_trait_check_of_a_chat_kept_out_is_not_served(conn, gate_open):
    """The task holds the summaries a reading was made from, so it goes as a conversation's task does."""
    from tealeaves import check_jobs
    from test_check_jobs import _archive, _cfg as _check_cfg
    from test_check_traits import TRAITS_ON, _label, _summaries
    arch = _archive(conn)
    _summaries(conn, arch)
    _label(conn, arch["pid"], arch["sessions"], {"openness": 4})
    check_jobs.start(conn, _check_cfg(analysis__routes=TRAITS_ON))
    bid = conn.execute("SELECT id FROM check_batches WHERE kind = 'traits'").fetchone()[0]
    assert check_jobs.drop_unsendable(conn, bid) == 0
    conn.execute("UPDATE chats SET excluded = true, skipped_reason = 'excluded' WHERE id = %s", (arch["chat"],))
    assert check_jobs.drop_unsendable(conn, bid) == 1


@pytest.mark.parametrize("read", [None, [999_999]], ids=["never recorded", "grouped again since"])
def test_what_cant_be_looked_up_is_left_out_while_a_chat_is_kept_out(archive, conn, gate_open, read):
    from tealeaves.mcp_server import server as s
    if read:
        _read(conn, archive["ana"], *read)
    assert s.topics()["total"] == 2
    _keep_out(conn, archive["ben"])
    assert s.topics()["total"] == 2  # someone else's chat changes nothing
    _keep_out(conn, archive["ana"])
    assert s.topics()["total"] == 0


def _reading(user):
    return {"big_five": {}, "communication_style": {}}


@pytest.mark.parametrize("job, kind", [("person_labels", "label"), ("self_profile", "self_profile")])
def test_the_job_retires_a_reading_of_a_chat_kept_out_and_makes_it_again(conn, job, kind):
    from tealeaves.analysis import llm_jobs
    chat_id, pid = _seed(conn, sessions=4)
    _summarise(conn, chat_id)
    run = {"person_labels": llm_jobs.job_person_labels, "self_profile": llm_jobs.job_self_profile}[job]
    c = _cfg(analysis__label_min_words=1)
    scope = {"person_id": pid} if job == "person_labels" else {}

    def current():
        return conn.execute("SELECT count(*) FROM findings WHERE kind = %s AND superseded_by IS NULL",
                            (kind,)).fetchone()[0]

    run(_ctx(conn, llm=FakeLLM({job: _reading}), c=c), scope)
    assert current() == 1
    quiet = _cfg(analysis__label_min_words=10**9)  # someone quiet lately keeps their last reading
    assert "skipped" in run(_ctx(conn, llm=FakeLLM({job: _reading}), c=quiet), scope) and current() == 1
    _keep_out(conn, pid)
    assert "skipped" in run(_ctx(conn, llm=FakeLLM({job: _reading}), c=c), scope) and current() == 0
    _keep_out(conn, pid, out=False)
    run(_ctx(conn, llm=FakeLLM({job: _reading}), c=c), scope)
    assert current() == 1


@pytest.mark.parametrize("job", ["open_loops", "topics", "person_labels", "self_profile"])
def test_a_chat_deleted_during_the_model_call_leaves_no_reading(conn, job):
    """The delete can't find what isn't stored yet, so the job stores nothing and runs again."""
    from tealeaves import chats
    from tealeaves.analysis import llm_jobs
    from tealeaves.db import connect
    from tealeaves.privacy.outbound import SourceGone
    chat_id, pid = _seed(conn, sessions=3)
    _summarise(conn, chat_id)
    conn.commit()

    def answer(user):
        with connect() as other:
            chats.delete(other, chat_id, delete_people=False)
            other.commit()
        return {"open_loops": {"loops": []}, "topics": {"topics": [{"name": "x", "sessions": ["S1"]}]}}.get(job, _reading(user))

    before = conn.execute("SELECT count(*) FROM findings WHERE kind <> 'summary'").fetchone()[0]
    conn.commit()
    with pytest.raises(SourceGone):
        getattr(llm_jobs, f"job_{job}")(_ctx(conn, llm=FakeLLM({job: answer}), c=_cfg(analysis__label_min_words=1)),
                                        {"person_id": pid} if job != "self_profile" else {})
    conn.rollback()
    assert conn.execute("SELECT count(*) FROM findings WHERE kind <> 'summary'").fetchone()[0] == before == 0


def _claimed(conn, job_type, scope):
    from tealeaves import jobs
    conn.execute("DELETE FROM jobs")
    jid = jobs.enqueue(conn, job_type, scope)
    conn.execute("UPDATE jobs SET status = 'running', attempts = 1, started_at = now() WHERE id = %s", (jid,))
    conn.commit()
    return jid


def _states(conn, job_type):
    return [r[0] for r in conn.execute("SELECT status FROM jobs WHERE type = %s ORDER BY id", (job_type,))]


@pytest.mark.parametrize("queued", [True, False], ids=["already queued again", "not queued"])
def test_the_worker_runs_a_job_again_when_its_chat_was_deleted_meanwhile(conn, monkeypatch, queued):
    """The delete has usually queued a copy already; a second waiting copy isn't allowed."""
    from tealeaves import jobs, worker
    from tealeaves.privacy.outbound import SourceGone
    _chat, pid = _seed(conn, sessions=1)
    scope = {"person_id": pid}
    jid = _claimed(conn, "topics", scope)

    def gone(*a, **k):
        if queued:
            jobs.enqueue(conn, "topics", scope)
            conn.commit()
        raise SourceGone("deleted meanwhile")

    monkeypatch.setattr(worker, "run_job", gone)
    worker._run("gpu", conn, _cfg(), jid, "topics", scope, 1)
    assert _states(conn, "topics") == ["done", "pending"]


@pytest.mark.parametrize("ends", ["fail", "wait_for_model", "hold"])
def test_a_job_that_goes_back_in_the_queue_gives_way_to_a_newer_copy(conn, ends):
    from tealeaves import jobs
    jid = _claimed(conn, "rollups", {})
    jobs.enqueue(conn, "rollups", {})
    getattr(jobs, ends)(conn, jid, *{"fail": (1, "boom"), "wait_for_model": ("down", 60),
                                     "hold": ("waiting_gate", "a check is shut")}[ends])
    conn.commit()
    assert _states(conn, "rollups") == ["done", "pending"]


def test_keeping_a_chat_out_has_your_own_profile_read_again(conn):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    chat_id, _pid = _seed(conn, sessions=1)
    TestClient(app).post("/chats/pulling", data={"pull": "out", "chat": chat_id}, follow_redirects=False)
    assert conn.execute("SELECT count(*) FROM jobs WHERE type = 'self_profile' AND status = 'pending'").fetchone()[0] == 1


def test_the_upgrade_clears_readings_of_chats_deleted_before_it(archive, conn):
    """048, allowed by the owner: only what was made from a one-to-one chat they deleted, and their own profile if it
    was made before they forgot someone."""
    from pathlib import Path

    import tealeaves
    from tealeaves import jobs
    sql = (Path(tealeaves.__file__).parent / "migrations" / "048_readings_of_deleted_chats.sql").read_text()
    ana, ben, me, here, gone = archive["ana"], archive["ben"], archive["me"], archive["session"], 999_999
    conn.execute("DELETE FROM findings WHERE kind IN ('label', 'topic', 'self_profile')")

    def person(name, **chat):
        pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
        conn.execute("INSERT INTO handles (person_id, platform, platform_user_id) VALUES (%s, 'telegram', %s)",
                     (pid, f"user{name}"))
        return pid

    def stub(chat_id, reason="deleted"):
        conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, excluded, skipped_reason, deleted_at)
                        VALUES ('telegram', %s, 'direct', true, %s, now() - interval '5 days')""", (chat_id, reason))

    def chat_of(pid, chat_id):
        conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, counterpart_person_id)
                        VALUES ('telegram', %s, 'direct', %s)""", (chat_id, pid))

    def reading(kind, pid, sids, days, where="input_ref", by=None):
        fid = _finding(conn, kind, {"session_ids": sids} if where == "payload" else {}, pid)
        conn.execute("""UPDATE findings SET created_at = now() - make_interval(days => %s), superseded_by = %s,
                                            input_ref = %s, job_key = %s WHERE id = %s""",
                     (days, by, json.dumps({"session_ids": sids}) if where == "input_ref" else None, f"k{fid}", fid))
        return fid

    def left():
        conn.execute("DROP INDEX findings_superseded_by")
        conn.execute(sql)
        ids = {r[0] for r in conn.execute("SELECT id FROM findings WHERE kind IN ('label', 'topic', 'self_profile')")}
        conn.commit()  # drops the migration's own table
        return ids

    cleo, dan = person("701"), person("702")  # Cleo's only chat is deleted; Dan has a second one
    chat_of(cleo, "701-other")
    chat_of(dan, "702-other")
    keep = {reading("label", ben, [here, gone], 9), reading("topic", ana, [gone], 9),  # their chats are here still
            reading("label", dan, [here, gone], 1), reading("topic", dan, [here], 9)}  # made since; cites nothing gone
    cleos = {reading("label", cleo, [gone], 9), reading("topic", cleo, [], 9)}
    out = {reading("topic", dan, [gone], 9, "payload"), reading("self_profile", me, [gone, here], 9)}
    older = reading("label", cleo, [here], 20, by=min(cleos))  # replaced by one that goes
    everything = keep | cleos | out | {older}
    again = {("person_labels", ben), ("topics", ana), ("person_labels", dan), ("topics", dan), ("self_profile", None)}

    def waiting():
        return {(t, sc.get("person_id")) for t, sc in conn.execute("SELECT type, scope FROM jobs WHERE status = 'pending'")}

    conn.execute("DELETE FROM jobs")
    assert left() == everything  # no chat was ever deleted: conversations were only grouped again
    forgotten = person("703")
    conn.execute("UPDATE persons SET forgotten_at = now() - interval '15 days' WHERE id = %s", (forgotten,))
    stub("somebody", "forgotten")
    assert left() == everything  # the profile was made after the Forget: it is only made again
    assert waiting() == again | {("person_labels", cleo)}  # whatever cites a missing conversation is made again
    conn.execute("DELETE FROM jobs")
    conn.execute("DELETE FROM chats WHERE counterpart_person_id = %s", (cleo,))  # deleted without keeping it out
    assert left() == keep | out
    stub("702")
    assert left() == keep
    assert waiting() == again
    assert all(k == jobs.dedupe_key(t, sc) for t, sc, k in conn.execute("SELECT type, scope, dedupe_key FROM jobs"))
    # a profile made before a Forget goes, its replaced copy too; one that cites nothing missing stays
    conn.execute("DELETE FROM chats WHERE skipped_reason = 'deleted'")
    current = reading("self_profile", me, [gone, here], 20)
    reading("self_profile", me, [gone], 25, by=current)
    intact = reading("self_profile", me, [here], 30, by=current)
    since = reading("self_profile", me, [gone], 9)
    assert left() == keep | {intact, since}
    assert conn.execute("SELECT superseded_by FROM findings WHERE id = %s", (intact,)).fetchone()[0] == intact
    conn.execute("DELETE FROM findings WHERE id = ANY(%s)", ([intact, since],))
    stub("702")
    # an older reading of someone who keeps a chat stays replaced
    first = reading("topic", dan, [here], 30)
    newer = reading("topic", dan, [gone], 9)
    conn.execute("UPDATE findings SET superseded_by = %s WHERE id = %s", (newer, first))
    assert left() == keep | {first}
    assert conn.execute("SELECT superseded_by FROM findings WHERE id = %s", (first,)).fetchone()[0] == first
