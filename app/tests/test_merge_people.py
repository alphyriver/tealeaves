"""Merging two people who are the same person (tealeaves.people_merge), against a real Postgres.

Uses the seed from test_chat_delete: the same contact imported twice, once from an uploaded HTML export
(a person known only by display name) and once from the Telegram pull (a numeric id).
Needs DATABASE_URL (see conftest.py); skipped without it.
"""
import os

import pytest

from test_chat_delete import _chat, _import, _seed, count

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _client():
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app)


def test_the_person_known_by_id_stays(conn):
    from tealeaves import people_merge
    s = _seed(conn)
    assert people_merge.which_stays(conn, s["html_person"], s["api_person"]) == (s["api_person"], s["html_person"])
    assert people_merge.which_stays(conn, s["api_person"], s["html_person"]) == (s["api_person"], s["html_person"])


def test_merge_moves_everything_and_later_imports_land_on_the_kept_person(conn):
    from tealeaves import people_merge
    s = _seed(conn)
    keep, gone = s["api_person"], s["html_person"]
    conn.execute("UPDATE persons SET nicknames = '{Annie}', tracked = true WHERE id = %s", (gone,))
    conn.execute("UPDATE persons SET display_name = 'Ana Tan' WHERE id = %s", (keep,))
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('label', 'lbl', %s, 'local', 'm', 'v1', '{}')""", (gone,))
    conn.execute("INSERT INTO annotations (at, person_id, kind, text) VALUES (now(), %s, 'life_event', 'moved')", (gone,))
    before = count(conn, "SELECT count(*) FROM messages")
    res = people_merge.merge(conn, keep, gone, name="Ana Tan")
    conn.commit()
    assert res["kept"] == keep and res["name"] == "Ana Tan"
    assert count(conn, "SELECT count(*) FROM persons WHERE id = %s", gone) == 0
    assert count(conn, "SELECT count(*) FROM messages") == before
    assert count(conn, "SELECT count(*) FROM messages WHERE sender_person_id = %s", gone) == 0
    assert count(conn, "SELECT count(*) FROM chats WHERE counterpart_person_id = %s", keep) == 2
    assert count(conn, "SELECT count(*) FROM handles WHERE person_id = %s", keep) == 2
    assert count(conn, "SELECT count(*) FROM annotations WHERE person_id = %s", keep) == 1
    # The summary of the HTML copy's conversation moved; the label made for the person who went is gone.
    assert count(conn, "SELECT count(*) FROM findings WHERE kind = 'summary' AND person_id = %s", keep) == 1
    assert count(conn, "SELECT count(*) FROM findings WHERE kind = 'label'") == 0
    name, nicknames, tracked = conn.execute(
        "SELECT display_name, nicknames, tracked FROM persons WHERE id = %s", (keep,)).fetchone()
    assert name == "Ana Tan" and set(nicknames) == {"Annie", "Ana"} and tracked is True
    queued = {r[0] for r in conn.execute("SELECT type FROM jobs WHERE scope->>'person_id' = %s", (str(keep),))}
    assert {"open_loops", "topics", "person_labels"} <= queued
    # A later upload of the same HTML export lands on the kept person instead of making a new one.
    people = count(conn, "SELECT count(*) FROM persons")
    _import(conn, "desktop_html", [_chat("h-abc", "Ana", "name:Ana", "name:Ana", n=6)], "hash-2")
    assert count(conn, "SELECT count(*) FROM persons") == people
    assert count(conn, "SELECT count(*) FROM messages WHERE sender_person_id = %s", keep) > 0


def test_merge_refuses_yourself_the_same_person_and_other_names(conn):
    from tealeaves import db, people_merge
    s = _seed(conn)
    with pytest.raises(ValueError):
        people_merge.merge(conn, s["api_person"], s["api_person"])
    with pytest.raises(ValueError):
        people_merge.merge(conn, s["api_person"], db.me_person_id(conn))
    with pytest.raises(ValueError):
        people_merge.merge(conn, s["api_person"], s["html_person"], name="Someone else")
    with pytest.raises(LookupError):
        people_merge.merge(conn, s["api_person"], 999999)
    assert people_merge.preview(conn, s["api_person"], db.me_person_id(conn)) is None


def test_merge_from_the_person_page(conn):
    s = _seed(conn)
    client = _client()
    page = client.get(f"/people/{s['html_person']}").text
    assert f'href="/people/{s["html_person"]}/merge"' in page
    pick = client.get(f"/people/{s['html_person']}/merge").text
    assert "People with the same name or nickname" in pick and f'/people/{s["html_person"]}/merge/{s["api_person"]}' in pick
    confirm = " ".join(client.get(f"/people/{s['html_person']}/merge/{s['api_person']}").text.split())
    assert "Kept: <b>Ana</b>" in confirm and "known to Telegram by id" in confirm
    assert "known only by the name shown in an HTML export" in confirm
    assert "Name to keep" not in confirm  # both are called Ana
    res = client.post(f"/people/{s['html_person']}/merge/{s['api_person']}", follow_redirects=False)
    assert res.status_code == 303 and res.headers["location"].startswith(f"/people/{s['api_person']}?msg=Merged+into+Ana")
    assert count(conn, "SELECT count(*) FROM persons WHERE id = %s", s["html_person"]) == 0
    res = client.get(f"/people/{s['html_person']}/merge/{s['api_person']}", follow_redirects=False)
    assert res.status_code == 303 and "can%27t+be+merged" in res.headers["location"]


# ---------------------------------------------------------------- everything that hangs on a person (#673)

MOVES = {"messages.sender_person_id", "chats.counterpart_person_id", "handles.person_id", "chat_members.person_id",
         "sessions.initiator_person_id", "reactions.person_id", "annotations.person_id", "follow_ups.person_id",
         "questions.person_id", "person_merges.person_id", "pseudonyms.person_id",
         "check_items.person_ids", "outbound_pending.person_ids", "outside_answers.person_ids"}
MADE_AGAIN = {"metric_rollups.person_id", "edges.person_a", "edges.person_b"}  # both people's, from the messages
SAID = {"findings.person_id": "topics, suggested follow-ups and readings",  # summaries and answers move
        "person_photos.person_id": "profile picture",  # one of the two
        "metric_rollups_history.person_id": "earlier analysis run"}


def test_every_table_with_a_person_in_it_is_moved_or_named_on_the_page(conn):
    """A new one fails here until a merge does something with it: people_merge.merge, and the page that asks. It is found by its
    foreign key, or by "person" in the column's name."""
    import re
    from pathlib import Path

    from tealeaves import people_merge
    found = {f"{t}.{c}" for t, c in conn.execute(
        """SELECT k.conrelid::regclass::text, a.attname FROM pg_constraint k
           JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY(k.conkey)
           WHERE k.contype = 'f' AND k.confrelid = 'persons'::regclass
           UNION SELECT table_name, column_name FROM information_schema.columns
           WHERE table_schema = 'public' AND column_name LIKE '%person%' AND table_name NOT LIKE 'grafana%'
             AND table_name IN (SELECT relname FROM pg_class WHERE relkind = 'r')""")}
    assert found == MOVES | MADE_AGAIN | SAID.keys()
    source = Path(people_merge.__file__).read_text()
    assert set(people_merge._LISTS) == {x.partition(".")[0] for x in MOVES if x.endswith("person_ids")}
    merge = source.split("def merge(")[1].split("def to_claim")[0]
    for column in MOVES:
        table, _, name = column.partition(".")
        assert name == "person_ids" or table == "chat_members" and "INSERT INTO chat_members" in merge \
            or re.search(rf"UPDATE {table} SET {name} = %\(k\)s", merge), column
    assert all(f"DELETE FROM {x.partition('.')[0]} " in merge for x in MADE_AGAIN | {"findings.x", "metric_rollups_history.x"})
    page = (Path(people_merge.__file__).parent / "api/templates/person_merge_confirm.html").read_text()
    assert all(words in page for words in SAID.values())


def _question(conn, pid):
    """A question about someone on Ask, with its answer."""
    fid = conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                          VALUES ('answer', 'answer:1', NULL, 'local', 'm', 'v1', '{"answer": "On Friday.", "cited": []}') RETURNING id""").fetchone()[0]
    return conn.execute("INSERT INTO questions (question, person_id, finding_id) VALUES ('When do we meet?', %s, %s) RETURNING id",
                        (pid, fid)).fetchone()[0]


def test_questions_move_with_their_answers_and_forget_still_takes_them(conn):
    from tealeaves import ask, people_merge
    from tealeaves.privacy import forget
    s = _seed(conn)
    keep, gone = s["api_person"], s["html_person"]
    qid = _question(conn, gone)
    people_merge.merge(conn, keep, gone)
    conn.commit()
    q = ask.get(conn, qid)
    assert (q["person_id"], q["answer"]) == (keep, "On Friday.")
    forget.forget(conn, keep)
    conn.commit()
    assert count(conn, "SELECT count(*) FROM questions") == count(conn, "SELECT count(*) FROM findings WHERE kind = 'answer'") == 0


def test_what_waits_to_be_sent_or_checked_goes_on_under_the_merged_person(conn):
    from tealeaves import people_merge
    from tealeaves.privacy import forget
    s = _seed(conn)
    keep, gone = s["api_person"], s["html_person"]
    batch = conn.execute("INSERT INTO check_batches (kind, purpose, title) VALUES ('pairs', 'x', 'invented') RETURNING id").fetchone()[0]
    for n, people in enumerate(([gone], [gone, keep], [keep])):
        conn.execute("INSERT INTO check_items (batch_id, position, person_ids, subject) VALUES (%s, %s, %s, 'x')", (batch, n, people))
    people_merge.merge(conn, keep, gone)
    conn.commit()
    assert conn.execute("SELECT person_ids FROM check_items ORDER BY position").fetchall() == [([keep],)] * 3
    forget.forget(conn, keep)
    conn.commit()
    assert count(conn, "SELECT count(*) FROM check_items") == 0


def test_the_page_names_what_a_merge_takes_away(conn):
    from tealeaves import people_merge
    s = _seed(conn)
    keep, gone = s["api_person"], s["html_person"]
    conn.execute("UPDATE persons SET display_name = 'Ana Tan' WHERE id = %s", (keep,))

    def said():
        conn.commit()
        page = " ".join(_client().get(f"/people/{gone}/merge/{keep}").text.split())
        assert "a comparison with an earlier analysis run lists them as new" in page and "questions on Ask with the answers move" in page
        return page.partition('data-key="goes">')[2].partition("</ul>")[0]
    assert said() == ""
    conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                    VALUES ('label', 'lbl', %s, 'local', 'm', 'v1', '{}')""", (gone,))
    job = conn.execute("""INSERT INTO jobs (queue, dedupe_key, type, scope, status) VALUES ('gpu', 'x', 'topics', jsonb_build_object('person_id', %s::bigint), 'awaiting_approval')
                          RETURNING id""", (gone,)).fetchone()[0]
    conn.execute("""INSERT INTO outbound_pending (job_id, job_type, destination, payload, replacements, person_ids)
                    VALUES (%s, 'topics', 'x', '{}', '[]', %s)""", (job, [gone]))
    assert "readings of Ana. They aren't made again until you track the merged person" in said()
    assert "1 request that waits for your approval" in said() and "picture" not in said()
    conn.execute("UPDATE persons SET tracked = true WHERE id = %s", (gone,))
    assert said() == ""  # they are made again
    for pid in (keep, gone):
        conn.execute("INSERT INTO person_photos (person_id, telegram_photo_id, bytes, mime) VALUES (%s, %s, 'x', 'image/jpeg')", (pid, pid))
    assert "profile picture of Ana. The merged person keeps one" in said()
    conn.execute("UPDATE persons SET excluded = true, tracked = false WHERE id = %s", (gone,))
    assert "pictures of Ana Tan and Ana, as the merged person stays kept out" in said()
    assert "until you include and track the merged person" in said()
    people_merge.merge(conn, keep, gone)
    assert count(conn, "SELECT count(*) FROM person_photos") == 0


def test_a_rating_of_the_one_who_stays_isnt_replaced_by_the_others(conn):
    from psycopg.types.json import Jsonb

    from tealeaves import checks, people_merge
    s = _seed(conn)
    batch = conn.execute("INSERT INTO check_batches (kind, purpose, title) VALUES ('traits', 'x', 'invented') RETURNING id").fetchone()[0]
    for n, (pid, score) in enumerate(((s["api_person"], 5), (s["html_person"], 1))):
        fid = conn.execute("""INSERT INTO findings (kind, job_key, person_id, route, model, prompt_version, payload)
                              VALUES ('label', %s, %s, 'local', 'm', 'v1', '{}') RETURNING id""", (f"l{n}", pid)).fetchone()[0]
        conn.execute("""INSERT INTO check_items (batch_id, position, person_ids, finding_id, subject, answer, answered_at)
                        VALUES (%s, %s, %s, %s, 'x', %s, now())""", (batch, n, [pid], fid, Jsonb({"formality": {"score": score}})))
    people_merge.merge(conn, s["api_person"], s["html_person"])
    assert checks._formality_ratings(conn, batch) == {s["api_person"]: 5.0}
