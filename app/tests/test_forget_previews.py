"""Forget and the approval previews (#275): a payload held for approval on the Requests page is pseudonymised text made
from someone's conversations, so forgetting them deletes it, waiting or decided, in Forget's own transaction.

A preview is linked to what it was made from: the check item (its row goes with the item), the people and the
conversations. A preview with no link that still shows a forgotten person's stand-in goes too. An unrelated preview
stays. Deleting a chat deletes the previews made from it. Approving a preview while it is being deleted approves
nothing, and a check task being held while its item is deleted isn't held.

The database tests need DATABASE_URL (see conftest.py) and are skipped without it.
"""
import os
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

pytest.importorskip("psycopg")

from test_check_jobs import NAME, ON_YAML, T0, _archive, _as, _caller, _cfg  # noqa: E402

needs_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")
MIGRATION = Path(__file__).resolve().parents[1] / "tealeaves" / "migrations" / "044_outbound_pending_sources.sql"


@pytest.fixture(autouse=True)
def _gate(gate_open):
    """Label tasks go out only while the privacy gate is open (#3)."""


@pytest.fixture()
def keys(tmp_path, monkeypatch):
    from cryptography.fernet import Fernet
    (tmp_path / "pseudonym.key").write_text(Fernet.generate_key().decode())
    monkeypatch.setenv("SECRETS_DIR", str(tmp_path))
    monkeypatch.setenv("TEALEAVES_CONFIG", str(tmp_path / "config.yaml"))
    (tmp_path / "config.yaml").write_text(ON_YAML)  # the first task of each kind waits for approval
    return tmp_path


def _held(conn) -> int:
    from tealeaves import check_jobs
    from tealeaves.mcp_server import server
    check_jobs.start(conn, _cfg(analysis__routes={"check_pairs": "none", "check_short": "none"}))
    conn.commit()
    out = _as(_caller(conn), server.check_next)
    assert out["tasks"] == [] and "waits for approval" in out["notes"][0]
    return conn.execute("SELECT id FROM outbound_pending").fetchone()[0]


def _clean(payload: dict, replacements=()):
    from tealeaves.privacy.anonymiser import CleanPayload
    return CleanPayload(payload, list(replacements), "mcp:check_next", every_check=True, left_on=frozenset({"presidio", "name_model", "extra_check"}), _minted=True)


def _person(conn, name: str) -> int:
    return conn.execute("INSERT INTO persons (display_name, tracked) VALUES (%s, true) RETURNING id",
                        (name,)).fetchone()[0]


def _group(conn, arch, other: int) -> int:
    """A group chat of you, the archive's person and someone else, with one conversation all three spoke in."""
    chat = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind) VALUES ('telegram', 'g', 'group')
                           RETURNING id""").fetchone()[0]
    ids = []
    for k, who in enumerate((arch["me"], arch["pid"], other)):
        ids.append(conn.execute(
            """INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body, word_count)
               VALUES (%s, %s, %s, %s, %s, 'see you all there', 4) RETURNING id""",
            (chat, f"g{k}", who, who == arch["me"], T0 + timedelta(days=60, minutes=k))).fetchone()[0])
    return conn.execute(
        """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                 gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, 3, 1, 'g') RETURNING id""",
        (chat, T0 + timedelta(days=60), T0 + timedelta(days=60, minutes=3), ids[0], ids[-1])).fetchone()[0]


def _item(conn, person_ids, session_id) -> int:
    bid = conn.execute("""INSERT INTO check_batches (kind, purpose, title) VALUES ('session_labels', 'labels',
                          'The reviewing model''s labels: 1 conversation') RETURNING id""").fetchone()[0]
    return conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, session_id, subject)
                           VALUES (%s, 0, %s, %s, 'a conversation') RETURNING id""",
                        (bid, person_ids, session_id)).fetchone()[0]


@needs_db
def test_forget_deletes_a_waiting_preview_of_their_direct_chat(conn, keys):
    from tealeaves.privacy import forget
    arch = _archive(conn)
    _held(conn)
    forget.forget(conn, arch["pid"])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_forget_deletes_an_approved_preview_too(conn, keys):
    from tealeaves.privacy import forget
    arch = _archive(conn)
    held = _held(conn)
    conn.execute("UPDATE outbound_pending SET status = 'approved', decided_at = now() WHERE id = %s", (held,))
    conn.commit()
    forget.forget(conn, arch["pid"])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_a_preview_links_to_its_check_item_people_and_conversation(conn, keys):
    arch = _archive(conn)
    held = _held(conn)
    item, people, sessions = conn.execute(
        "SELECT check_item_id, person_ids, session_ids FROM outbound_pending WHERE id = %s", (held,)).fetchone()
    row = conn.execute("SELECT person_ids, session_id FROM check_items WHERE id = %s", (item,)).fetchone()
    assert people == row[0] == [arch["pid"]] and sessions == [row[1]] and row[1] in arch["sessions"]


@needs_db
def test_forget_deletes_a_preview_of_a_shared_group_conversation_and_leaves_an_unrelated_one(conn, keys):
    from tealeaves.privacy import forget, outbound
    arch = _archive(conn)
    other = _person(conn, "Example Other")
    group_session = _group(conn, arch, other)
    # a group conversation whose check item names only the other person: the preview still shows its messages
    shown = _item(conn, [other], group_session)
    assert outbound.hold_for_mcp(conn, _cfg(), "check_labels", _clean({"task": f"C{shown}", "conversation": "a"}),
                                 check_item_id=shown, person_ids=[other], session_ids=[group_session]) == "held"
    # the other person's own direct conversation has nothing to do with the forgotten person
    solo = _item(conn, [other], None)
    assert outbound.hold_for_mcp(conn, _cfg(), "check_traits", _clean({"task": f"C{solo}", "summaries": "b"}),
                                 check_item_id=solo, person_ids=[other]) == "held"
    conn.commit()
    forget.forget(conn, arch["pid"])
    conn.commit()
    assert [r[0] for r in conn.execute("SELECT check_item_id FROM outbound_pending")] == [solo]


@needs_db
def test_a_preview_showing_their_stand_in_goes_even_with_no_link(conn, keys):
    from tealeaves.privacy import forget, outbound
    arch = _archive(conn)
    other = _person(conn, "Example Other")
    for pid, token in ((arch["pid"], "Person_901"), (other, "Person_902")):
        conn.execute("""INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, person_id)
                        VALUES ('person', '\\x00', %s, %s, %s)""", (token, token, pid))
    for token in ("Person_901", "Person_902"):
        assert outbound.hold_for_mcp(
            conn, _cfg(), "check_labels", _clean({"conversation": f"{token}: hello"},
                                                 [{"kind": "person", "token": token, "source": "known"}])) == "held"
    conn.commit()
    forget.forget(conn, arch["pid"])
    conn.commit()
    assert [r[0]["body"]["conversation"] for r in conn.execute("SELECT payload FROM outbound_pending")] == [
        "Person_902: hello"]


@needs_db
def test_a_job_about_someone_else_runs_again_when_its_request_is_deleted(conn, keys):
    """Its request showed the forgotten person, so it goes. The job is about someone else and stays: left waiting for
    an approval that can't come, it would never run and would block a new one like it."""
    from psycopg.types.json import Jsonb

    from tealeaves import jobs
    from tealeaves.privacy import forget
    arch = _archive(conn)
    other = _person(conn, "Example Other")
    conn.execute("""INSERT INTO pseudonyms (kind, real_value_enc, real_value_hash, token, person_id)
                    VALUES ('person', '\\x00', 'h', 'Person_901', %s)""", (arch["pid"],))
    theirs, others = (jobs.enqueue(conn, "topics", {"person_id": p}) for p in (arch["pid"], other))
    for job, token in ((theirs, "Person_900"), (others, "Person_901")):
        conn.execute("UPDATE jobs SET status = 'awaiting_approval' WHERE id = %s", (job,))
        conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                        VALUES (%s, 'topics', 'outside', %s, %s)""",
                     (job, Jsonb({"hash": token, "body": {}}), Jsonb([{"kind": "person", "token": token}])))
    conn.commit()
    forget.forget(conn, arch["pid"])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0
    assert conn.execute("SELECT id, status FROM jobs WHERE id = ANY(%s)", ([theirs, others],)).fetchall() == [
        (others, "pending")]


@needs_db
def test_forgetting_twice_deletes_nothing_more(conn, keys):
    from tealeaves.privacy import forget, outbound
    arch = _archive(conn)
    other = _person(conn, "Example Other")
    _held(conn)
    solo = _item(conn, [other], None)
    outbound.hold_for_mcp(conn, _cfg(), "check_traits", _clean({"task": f"C{solo}", "summaries": "b"}),
                          check_item_id=solo, person_ids=[other])
    conn.commit()
    forget.forget(conn, arch["pid"])
    conn.commit()
    forget.forget(conn, arch["pid"])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 1


@needs_db
def test_deleting_a_chat_deletes_the_previews_made_from_it(conn, keys):
    from tealeaves import chats
    arch = _archive(conn)
    _held(conn)
    chats.delete(conn, arch["chat"])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_approving_a_preview_while_it_is_forgotten_approves_nothing(conn, keys):
    from tealeaves.api.pages import requests
    from tealeaves.privacy import forget
    arch = _archive(conn)
    held = _held(conn)
    forget.forget(conn, arch["pid"])  # not committed yet: the approval waits for it
    said = []
    t = threading.Thread(target=lambda: said.append(requests._decide(held, "approve")))
    t.start()
    time.sleep(0.5)
    assert t.is_alive(), "the approval should wait for Forget's transaction"
    conn.commit()
    t.join(10)
    assert said == ["That request is no longer waiting."]
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_a_task_held_while_its_item_is_being_forgotten_is_not_held(conn, keys):
    from tealeaves import db
    from tealeaves.privacy import forget, outbound
    arch = _archive(conn)
    item = _item(conn, [arch["pid"]], arch["sessions"][0])
    conn.commit()
    forget.forget(conn, arch["pid"])  # deletes the item; not committed yet
    out = []

    def hold():
        with db.connect() as other:
            out.append(outbound.hold_for_mcp(other, _cfg(), "check_labels", _clean({"task": f"C{item}"}),
                                             check_item_id=item, person_ids=[arch["pid"]]))
            other.commit()

    t = threading.Thread(target=hold)
    t.start()
    time.sleep(0.5)
    conn.commit()
    t.join(10)
    assert out == ["gone"]
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_the_upgrade_links_old_previews_and_deletes_those_whose_item_is_gone(conn, keys):
    """Previews from before #275 have no link. The migration finds a check task's item from its task id, and
    deletes a check task's preview whose item no longer exists, such as one left behind by an earlier Forget."""
    from psycopg.types.json import Jsonb
    arch = _archive(conn)
    other = _person(conn, "Example Other")
    kept = _item(conn, [other], None)
    for task in (f"C{kept}.1", "C999999"):
        conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                        VALUES (NULL, 'check_labels', 'mcp', %s, '[]')""",
                     (Jsonb({"hash": task, "body": {"task": task}}),))
    conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements)
                    VALUES (NULL, 'ask', 'mcp', %s, '[]')""", (Jsonb({"hash": "x", "body": {"q": "x"}}),))
    sql = MIGRATION.read_text().split("-- Rows from before this migration", 1)[1]
    conn.execute(sql)
    rows = conn.execute("""SELECT payload->'body'->>'task', check_item_id, person_ids FROM outbound_pending
                           ORDER BY id""").fetchall()
    assert rows == [(f"C{kept}.1", kept, [other]), (None, None, [])]
    assert arch  # the archive's own rows are untouched
    assert NAME


def _outside(conn, job, session_ids, person_ids=(), token="Person_900"):
    """Hold an outside model request, as a job on that route does."""
    from tealeaves.privacy import outbound
    clean = _clean({"user": f"{token}: hello"}, [{"kind": "person", "token": token, "source": "known"}])
    kind = conn.execute("SELECT type FROM jobs WHERE id = %s", (job,)).fetchone()[0]
    outbound.send_to_outside(conn, _cfg(), None, job, kind, clean, [], {}, list(person_ids), session_ids)


@needs_db
@pytest.mark.parametrize("kind", ["open_loops", "self_profile"])
@pytest.mark.parametrize("recorded", ["yes", "no", "grouped again"])
def test_deleting_a_chat_deletes_requests_from_it_when_the_person_is_in_another_chat(conn, keys, kind, recorded):
    """The person stays (they are in a group too), and the job names no chat: the request is found by the
    conversations it was made from, or, held before those were recorded, by whom the chat is with."""
    from tealeaves import chats, jobs
    from tealeaves.privacy import outbound
    arch = _archive(conn)
    other = _person(conn, "Example Other")
    _group(conn, arch, other)
    about = [] if kind == "self_profile" else [arch["pid"]]
    job = jobs.enqueue(conn, kind, {"person_id": arch["pid"]} if about else {})
    with pytest.raises(outbound.HeldForApproval):
        _outside(conn, job, arch["sessions"][:1] if recorded != "no" else (), about)
    if recorded == "grouped again":  # an older message joined the conversation: the same chat, under a new id
        conn.execute("DELETE FROM sessions WHERE id = %s", (arch["sessions"][0],))
    unrelated = jobs.enqueue(conn, "topics", {"person_id": other})
    with pytest.raises(outbound.HeldForApproval):
        _outside(conn, unrelated, (), [other], token="Person_901")
    conn.commit()
    chats.delete(conn, arch["chat"])
    conn.commit()
    assert conn.execute("SELECT 1 FROM persons WHERE id = %s", (arch["pid"],)).fetchone()
    assert [r[0] for r in conn.execute("SELECT job_id FROM outbound_pending")] == [unrelated]


@needs_db
def test_a_traits_task_names_the_conversations_its_label_was_made_from(conn, keys):
    from tealeaves import chats, check_jobs
    from tealeaves.privacy import outbound
    arch = _archive(conn)
    _group(conn, arch, _person(conn, "Example Other"))
    label = conn.execute(
        """INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, input_ref, payload)
           VALUES ('label', 'k', %s, 'local', 'local-reader', 'v1', jsonb_build_object('session_ids', %s::bigint[]), '{}')
           RETURNING id""", (arch["pid"], arch["sessions"][:2] + [999999])).fetchone()[0]
    item = _item(conn, [arch["pid"]], None)
    conn.execute("UPDATE check_items SET finding_id = %s WHERE id = %s", (label, item))
    sources = check_jobs._sources(conn, (item, None, [arch["pid"]], None, None, None, label))
    assert sorted(sources) == sorted(arch["sessions"][:2])  # one deleted since doesn't count
    assert outbound.hold_for_mcp(conn, _cfg(), "check_traits", _clean({"task": f"C{item}"}), check_item_id=item,
                                 person_ids=[arch["pid"]], session_ids=sources) == "held"
    conn.commit()
    chats.delete(conn, arch["chat"])
    conn.commit()
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_nothing_is_held_or_sent_from_a_conversation_deleted_meanwhile(conn, keys):
    from tealeaves import chats, jobs
    from tealeaves.privacy import outbound
    arch = _archive(conn)
    job = jobs.enqueue(conn, "self_profile", {})
    conn.commit()
    chats.delete(conn, arch["chat"])
    conn.commit()
    with pytest.raises(outbound.SourceGone):
        _outside(conn, job, arch["sessions"])
    assert outbound.hold_for_mcp(conn, _cfg(), "check_labels", _clean({"task": "x"}),
                                 session_ids=arch["sessions"]) == "gone"
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0


@needs_db
def test_a_chat_deleted_while_a_request_is_being_held_waits_and_then_deletes_it(conn, keys):
    from tealeaves import chats, db, jobs
    from tealeaves.privacy import outbound
    arch = _archive(conn)
    job = jobs.enqueue(conn, "self_profile", {})
    conn.commit()
    with pytest.raises(outbound.HeldForApproval):
        _outside(conn, job, arch["sessions"])  # held, not committed yet

    def delete():
        with db.connect() as other:
            chats.delete(other, arch["chat"])
            other.commit()

    t = threading.Thread(target=delete)
    t.start()
    time.sleep(0.5)
    assert t.is_alive(), "the delete should wait for the request being held"
    jobs.finish(conn, job, "awaiting_approval")
    conn.commit()
    t.join(10)
    assert conn.execute("SELECT count(*) FROM outbound_pending").fetchone()[0] == 0
    assert conn.execute("SELECT status FROM jobs WHERE id = %s", (job,)).fetchone()[0] == "pending"


@needs_db
def test_the_upgrade_deletes_requests_about_someone_already_forgotten_or_a_deleted_chat(conn, keys):
    from psycopg.types.json import Jsonb

    from tealeaves import jobs
    arch = _archive(conn)
    gone = _person(conn, "Forgotten person")
    conn.execute("UPDATE persons SET forgotten_at = now() WHERE id = %s", (gone,))
    made = [jobs.enqueue(conn, "topics", {"person_id": gone}), jobs.enqueue(conn, "session_summary", {"chat_id": 999999}),
            jobs.enqueue(conn, "topics", {"person_id": arch["pid"]}),
            jobs.enqueue(conn, "session_summary", {"chat_id": arch["chat"]}),
            # scopes the app never writes say nothing about a deleted chat or a forgotten person
            *(jobs.enqueue(conn, "session_summary", {"chat_id": odd}) for odd in (None, "x", [1], 1.5)),
            *(jobs.enqueue(conn, "topics", {"person_id": odd}) for odd in (None, "x"))]
    for job in made:
        conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements, status)
                        VALUES (%s, 'topics', 'outside', %s, '[]', 'approved')""", (job, Jsonb({"hash": "h", "body": {}})))
    conn.execute(MIGRATION.read_text().split("-- Rows from before this migration", 1)[1])
    assert [r[0] for r in conn.execute("SELECT job_id FROM outbound_pending ORDER BY job_id")] == made[2:]
