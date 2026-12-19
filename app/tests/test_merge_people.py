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
