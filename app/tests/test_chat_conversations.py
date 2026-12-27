"""Every conversation of a chat (#450): the list on the chat's page, newest first and paged in the database, and the link
to it from a person's page. Made-up people. Needs DATABASE_URL (see conftest.py)."""
import os
import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")

T0 = datetime(2026, 3, 1, 10, tzinfo=timezone.utc)


def _get(url):
    from fastapi.testclient import TestClient
    from tealeaves.api.app import app
    return TestClient(app).get(url)


def _flat(html):
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def _rows(html) -> list[str]:
    part = re.search(r'<section class="wide" id="conversations">(.*?)</section>', html, re.S)
    return [_flat(r) for r in re.findall(r"<tr>(<td.*?)</tr>", part.group(1), re.S)] if part else []


def _chat(conn, person="Kit", n=3, title=None, kind="direct", start=T0) -> tuple[int, int | None, list[int]]:
    """(chat, person, conversations): one a day, the first without a summary."""
    pid = conn.execute("INSERT INTO persons (display_name) VALUES (%s) RETURNING id", (person,)).fetchone()[0] \
        if isinstance(person, str) else person
    cid = conn.execute("""INSERT INTO chats (platform, platform_chat_id, kind, title, counterpart_person_id)
                          VALUES ('telegram', %s, %s, %s, %s) RETURNING id""",
                       (f"{title or person}-{kind}", kind, title or person, pid if kind == "direct" else None)).fetchone()[0]
    sids = []
    for i in range(n):
        at = start + timedelta(days=i)
        mid = conn.execute("""INSERT INTO messages (chat_id, platform_message_id, sender_person_id, is_me, sent_at, body)
                              VALUES (%s, %s, %s, false, %s, 'made up') RETURNING id""", (cid, str(i), pid, at)).fetchone()[0]
        sids.append(conn.execute(
            """INSERT INTO sessions (chat_id, started_at, ended_at, first_message_id, last_message_id, message_count,
                                     gap_hours, content_hash) VALUES (%s, %s, %s, %s, %s, %s, 6, 'h') RETURNING id""",
            (cid, at, at, mid, mid, i + 1)).fetchone()[0])
        if i:
            conn.execute("""INSERT INTO findings (kind, job_key, session_id, chat_id, person_id, route, model, prompt_version, payload)
                            VALUES ('summary', %s, %s, %s, %s, 'local', 'local-reader', 'v1', jsonb_build_object('summary', %s::text))""",
                         (f"summary|{sids[-1]}", sids[-1], cid, pid if kind == "direct" else None, f"Plan number {i}."))
    conn.commit()
    return cid, pid, sids


def test_a_chats_page_lists_every_conversation_newest_first(conn):
    cid, _pid, sids = _chat(conn)
    page = _get(f"/chats/{cid}").text
    assert _rows(page) == ["3 Mar 2026 10:00 Plan number 2. 3", "2 Mar 2026 10:00 Plan number 1. 2",
                           "1 Mar 2026 10:00 No summary , the conversation of 1 Mar 2026 10:00 1"]
    assert re.findall(r'href="/conversations/(\d+)"', page) == [str(s) for s in reversed(sids)]
    for s in sids:
        assert _get(f"/conversations/{s}").status_code == 200
    assert "1–3 of 3" in page and "Next" not in page


def test_a_long_list_is_paged_in_the_database(conn):
    from tealeaves import ask
    cid, _pid, sids = _chat(conn, n=120)
    first, second, last = (_get(f"/chats/{cid}?page={p}").text for p in (1, 2, 99))
    assert [len(_rows(p)) for p in (first, second, last)] == [50, 50, 20]
    assert "101–120 of 120" in last and f'href="/chats/{cid}?page=2#conversations"' in last
    got = [r["id"] for p in (1, 2, 3) for r in ask.in_chat(conn, cid, p)["rows"]]
    assert got == sids[::-1]
    assert ask.in_chat(conn, cid, -4)["page"] == 1
    # the summaries are looked up for the page's own rows, not for the whole chat
    assert len(ask.in_chat(conn, cid, 1, per_page=7)["rows"]) == 7


def test_groups_have_a_list_and_a_chat_left_out_has_none(conn):
    cid, _pid, _sids = _chat(conn, title="Trip", kind="group")
    assert len(_rows(_get(f"/chats/{cid}").text)) == 3
    one, pid, _sids = _chat(conn, "Moe")
    for change, undo in ((f"UPDATE chats SET excluded = true WHERE id = {one}", f"UPDATE chats SET excluded = false WHERE id = {one}"),
                         (f"UPDATE persons SET excluded = true WHERE id = {pid}", f"UPDATE persons SET excluded = false WHERE id = {pid}")):
        assert len(_rows(_get(f"/chats/{one}").text)) == 3 and "See every conversation" in _get(f"/people/{pid}").text
        conn.execute(change)
        conn.commit()
        page = _get(f"/chats/{one}")
        why = "this chat is" if "chats" in change else "Moe is"
        assert page.status_code == 200 and not _rows(page.text)
        assert f"They aren't listed while {why} left out of the analysis." in _flat(page.text).replace("&#39;", "'")
        assert f"/chats/{one}#conversations" not in _get(f"/people/{pid}").text
        conn.execute(undo)
        conn.commit()


def test_a_person_links_to_the_list_of_their_chat(conn):
    cid, pid, _sids = _chat(conn)
    link = f'<a href="/chats/{cid}#conversations">See every conversation</a>'
    page = _get(f"/people/{pid}").text
    assert page.count(link) == 1 and link in page.split('id="recent"')[1].split("</section>")[0]
    # with nothing summarised there is no Recent conversations, so the link is under Where you left off
    conn.execute("DELETE FROM findings")
    conn.commit()
    page = _get(f"/people/{pid}").text
    assert page.count(link) == 1 and link in page.split('id="left-off"')[1].split("</section>")[0]


def test_a_person_with_two_chats_links_to_both(conn):
    """After a merge, two one-to-one chats can belong to one person."""
    a, pid, _sids = _chat(conn)
    b, _pid, _sids = _chat(conn, pid, title="Kit's old phone", start=T0 - timedelta(days=90))
    page = _get(f"/people/{pid}").text
    assert (f'<a href="/chats/{a}#conversations">See every conversation in the chat Kit, last on 3 Mar 2026</a></p>'
            f'<p><a href="/chats/{b}#conversations">See every conversation in the chat Kit&#39;s old phone, last on 3 Dec 2025</a>') in page


def test_a_person_known_from_groups_only_has_no_link(conn):
    _cid, pid, _sids = _chat(conn, title="Trip", kind="group")
    assert "See every conversation" not in _get(f"/people/{pid}").text


def test_a_page_without_a_summary_links_the_dates(conn):
    """A group is never summarised, so a column that says so on every row would tell nothing."""
    cid, _pid, sids = _chat(conn, title="Trip", kind="group")
    conn.execute("DELETE FROM findings")
    conn.commit()
    page = _get(f"/chats/{cid}").text
    assert _rows(page)[0] == "3 Mar 2026 10:00 3" and "No summary" not in page and "What it was about" not in page
    assert f'<a href="/conversations/{sids[0]}">1 Mar 2026 10:00</a>' in page
    # and a conversation of the group leads back to the list
    assert f'<p class="crumb"><a href="/chats/{cid}#conversations">Trip</a></p>' in _get(f"/conversations/{sids[0]}").text


def test_a_chats_page_counts_its_own_messages_only(conn):
    from tealeaves import config as cfg
    from tealeaves.api import chats_page
    one, _pid, _sids = _chat(conn)
    _chat(conn, "Moe", n=5)
    c = cfg.Config.load(conn)
    every = {r["id"]: r for r in chats_page.rows(conn, c, cfg.tz(c))}
    assert chats_page.one(conn, c, cfg.tz(c), one) == every[one] and every[one]["messages"] == 3
    assert [r["id"] for r in chats_page.rows(conn, c, cfg.tz(c), only=one)] == [one]
    assert chats_page.one(conn, c, cfg.tz(c), 0) is None
