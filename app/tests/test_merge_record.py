"""What a merge keeps and records (#406): what the owner decided about follow-ups, also when the same chat is here twice; what
each entry held before; and what the confirmation page says so that the right entries are merged."""
import os
import re
from datetime import timedelta
from html import unescape

import pytest

pytest.importorskip("psycopg")

from test_follow_ups import NOW, SECOND, TABLE, _chat, _client, _mid, _model, _run, _suggested, _today  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (Postgres)")


def _flat(html):
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _finding(conn, pid):
    return conn.execute("SELECT id FROM findings WHERE kind = 'open_loop' AND person_id = %s", (pid,)).fetchone()[0]


@pytest.fixture
def twice(conn):
    """One conversation with Ana here twice, on two entries, with a follow-up found in the first and marked done there:
    (the entry kept, the entry that goes, the follow-up)."""
    from tealeaves import follow_ups
    _chat_id, keep = _chat(conn, 77, "Ana", [(5, [TABLE, "great", SECOND])])
    _copy, gone = _chat(conn, 78, "Ana", [(5, [TABLE, "great", SECOND])])
    _run(conn, gone, _model([(TABLE, "Book a table for Friday", {})]))
    fid = follow_ups.save(conn, _finding(conn, gone), "done", _today(conn))["id"]
    conn.commit()
    return keep, gone, fid


def test_a_merge_keeps_what_was_decided_in_both_copies_of_a_chat(conn, twice):
    from tealeaves import follow_ups, people_merge
    keep, gone, fid = twice
    people_merge.merge_all(conn, (keep, gone), keep)
    conn.commit()
    linked = conn.execute("""SELECT array_agg(m.body), count(DISTINCT m.chat_id) FROM follow_up_messages l
                             JOIN messages m ON m.id = l.message_id WHERE l.follow_up_id = %s""", (fid,)).fetchone()
    assert linked == ([TABLE, TABLE], 2)  # the same message in the other copy, and no other one
    # the next run reads both copies: it finds the closed one in each, and a second booking that nobody decided about
    copies = conn.execute("SELECT id FROM sessions ORDER BY id").fetchall()
    llm = _model([(TABLE, "Reserve Friday's table", {})])
    first = llm.answers["open_loops"]
    llm.answers["open_loops"] = lambda user: {"loops": [
        {**loop, "session_ref": ref, "text": text, "messages": [n]}
        for loop in first(user)["loops"] for ref in ("S1", "S2")
        for text, n in (("Reserve Friday's table", 1), ("Book a table for the party", 3))], "found": []}
    assert len(copies) == 2 and _run(conn, keep, llm)["known"] == 2
    assert _suggested(conn) == ["Book a table for the party"] * 2
    assert follow_ups.counts(conn, _today(conn))["closed"] == 1


def test_only_the_very_same_message_is_a_copy(conn, twice):
    from tealeaves import follow_ups
    keep, gone, fid = twice
    conn.execute("UPDATE follow_ups SET person_id = %s", (keep,))
    twin = conn.execute("SELECT max(id) FROM messages WHERE body = %s", (TABLE,)).fetchone()[0]
    source = _mid(conn, TABLE) if _mid(conn, TABLE) != twin else twin
    other = conn.execute("""SELECT m.id FROM messages m JOIN chats ch ON ch.id = m.chat_id
                            WHERE m.body = %s AND ch.counterpart_person_id = %s""", (TABLE, keep)).fetchone()[0]
    assert source and other
    for change in ("body = body || '!'", "sent_at = sent_at + interval '2 seconds'", "is_me = NOT is_me"):
        conn.execute("SAVEPOINT s")
        conn.execute(f"UPDATE messages SET {change} WHERE id = %s", (other,))
        assert follow_ups.link_copies(conn, keep) == 0, change
        conn.execute("ROLLBACK TO SAVEPOINT s")
    assert follow_ups.link_copies(conn, keep) == 1 and follow_ups.link_copies(conn, keep) == 0


def test_the_confirmation_counts_what_moves_and_what_cannot_be_matched(conn, twice):
    keep, gone, fid = twice
    page = _flat(_client().get(f"/people/{keep}/merge/{gone}").text)
    assert "What you decided about follow-ups moves too: 1 kept, snoozed or closed." in page and "gone, so" not in page
    assert "start open again" not in page and "the way back is a backup from before" in page
    conn.execute("DELETE FROM follow_up_messages")
    conn.commit()
    page = _flat(_client().get(f"/people/{keep}/merge/{gone}").text)
    assert "The message 1 of them came from is gone, so a later run may suggest that one again." in page


def test_the_confirmation_shows_where_and_when_each_entry_was_seen(conn, twice):
    from test_chat_delete import _import
    from tealeaves.importers.common import ParsedChat, ParsedMessage
    keep, gone, _fid = twice
    _import(conn, "api", [ParsedChat(platform_chat_id=f"g{n}", kind="group", title=f"Group {n}", member_count=5,
                                     member_count_source="api", counterpart_platform_id=None, counterpart_name=None,
                                     messages=[ParsedMessage(platform_message_id=str(k), sent_at=NOW - timedelta(days=40 + n),
                                                             sender_platform_id="user78", sender_name="Ana", body="hi")
                                               for k in range(5 - n)]) for n in range(5)])
    conn.commit()
    page = _flat(_client().get(f"/people/{keep}/merge/{gone}").text)
    day = lambda d: f"{NOW - timedelta(days=d):%-d %b %Y}"  # noqa: E731
    assert f"From {day(5)} to {day(5)}, one to one." in page
    assert f"From {day(44)} to {day(5)}, one to one and in Group 0, Group 1, Group 2 and 2 more groups." in page


def test_a_merge_is_recorded_with_what_each_entry_held(conn, twice):
    from tealeaves import people_merge
    from tealeaves.privacy import forget
    keep, gone, _fid = twice
    assert "Merged once" not in _client().get(f"/people/{keep}").text
    _client().post(f"/people/{keep}/merge/{gone}")
    [m] = people_merge.merges(conn, keep)
    assert m["entries"] == [{"name": "Ana", "kept": True, "by_id": True, "messages": 3, "chats": 1},
                            {"name": "Ana", "kept": False, "by_id": True, "messages": 3, "chats": 1}]
    page = _flat(_client().get(f"/people/{keep}").text)
    assert "Merged once, last on" in page and "Ana, 3 messages in 1 chat (kept); Ana, 3 messages in 1 chat." in page
    # merged into someone else later, the record goes along; Forget deletes it, as it holds names
    _other, third = _chat(conn, 70, "Ana T", [(3, ["hello"])])
    people_merge.merge_all(conn, (keep, third), keep)
    conn.commit()
    assert [len(m["entries"]) for m in people_merge.merges(conn, keep)] == [2, 2]
    assert "Merged 2 times" in _client().get(f"/people/{keep}").text
    _x, fourth = _chat(conn, 71, "Ana F", [(3, ["hello"])])
    people_merge.merge(conn, fourth, keep)
    assert len(people_merge.merges(conn, fourth)) == 2
    forget.forget(conn, fourth)
    assert conn.execute("SELECT count(*) FROM person_merges").fetchone()[0] == 0
    assert conn.execute("SELECT has_table_privilege('grafana_ro', 'person_merges', 'SELECT')").fetchone()[0] is False


def test_a_followup_stays_listed_while_one_copy_of_its_chat_is_in(conn, twice):
    """Keeping out the copy it was saved in must not hide it: the other copy has the same message, and isn't suggested."""
    from tealeaves import follow_ups, people_merge
    keep, gone, fid = twice
    people_merge.merge_all(conn, (keep, gone), keep)
    conn.execute("UPDATE follow_ups SET state = 'kept'")
    its_chat = conn.execute("SELECT chat_id FROM follow_ups").fetchone()[0]

    def where():
        row = follow_ups.listed(conn, "kept", _today(conn))[0]
        return conn.execute("SELECT chat_id FROM sessions WHERE id = %s", (row["sid"],)).fetchone()[0]
    assert where() == its_chat  # the link opens the chat it was saved in
    conn.execute("UPDATE chats SET excluded = true WHERE id = %s", (its_chat,))
    assert where() not in (None, its_chat) and [f["id"] for f in follow_ups.to_check(conn, keep)] == [fid]
    conn.execute("UPDATE chats SET excluded = true")
    assert follow_ups.listed(conn, "kept", _today(conn)) == [] == follow_ups.to_check(conn, keep)


def test_a_decision_is_known_under_the_other_name_too(conn):
    """The two entries had different names, and a run after the merge words the follow-up with the one that is kept."""
    from tealeaves import follow_ups, people_merge
    _chat_id, keep = _chat(conn, 77, "Ana", [(5, [TABLE, "great", SECOND])])
    _copy, gone = _chat(conn, 78, "Bea", [(5, [TABLE, "great", SECOND])])
    _run(conn, gone, _model([(TABLE, "Remind Bea about the table", {})]))
    follow_ups.save(conn, _finding(conn, gone), "done", _today(conn))
    people_merge.merge_all(conn, (keep, gone), keep, "Ana")
    conn.commit()
    assert _run(conn, keep, _model([(TABLE, "Remind Ana about the table", {})]))["known"] >= 1
    assert _suggested(conn) == []
